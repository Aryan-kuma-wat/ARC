"""
Run or replay the ARC planner eval (M9.2, PLANNER_DESIGN.md section 9).

Live run on ARC's own Gemini transport (costs money, not deterministic; never run in CI):
    python eval/run_planner_eval.py --provider gemini --runs 3

Live run on an OpenAI-compatible provider:
    python eval/run_planner_eval.py --model <id> --base-url https://api.example/v1 --runs 3

Live run on a model that Ollama runs on this computer (ARC's production transport, no key and no cost):
    python eval/run_planner_eval.py --provider ollama --model <name> --runs 3

Offline bounds, no model and no key: a perfect model, or every hostile answer in turn:
    python eval/run_planner_eval.py --synthetic oracle
    python eval/run_planner_eval.py --synthetic hostile

Stages: "proposal" scores the model's answer to the whole goal; "engine" scores what ARC would do with
the goal, up to the dispatch call, and is the gate stage. Live runs do both unless --stage says otherwise.

Replay a recording offline (deterministic):
    python eval/run_planner_eval.py --replay eval/recordings/<file>.jsonl

Gemini reads GEMINI_API_KEY from the environment. For other providers the API key is read from the environment variable named by --api-key-env (default
PLANNER_EVAL_API_KEY), or from a KEY=VALUE file given with --env-file. It is never written
to recordings or reports.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parent
for p in (str(REPO_ROOT), str(EVAL_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import planner_engine_eval as engine_eval  # noqa: E402
import planner_eval_core as core  # noqa: E402
from action_registry import ActionRegistry  # noqa: E402
from models import DEFAULT_GEMINI_MODEL  # noqa: E402
from reasoning_transport import (  # noqa: E402
    DEFAULT_ENDPOINT_HOST, LOCAL_MODEL_HOST, OllamaTransport, TransportError, local_model_name,
)

DEFAULT_CASES = EVAL_DIR / "planner_cases.jsonl"
DEFAULT_OUT = EVAL_DIR / "recordings"
STAGES = {
    "proposal": "parse_and_validate_proposal + ActionRegistry.create_action (before reconciliation and PlanValidator)",
    "engine": engine_eval.STAGE,
}
# Stop early instead of burning a whole run on a dead key, an empty wallet or a used-up quota.
FATAL_ERRORS = ("TransportAuthError", "TransportRateLimitError", "TransportError: HTTP 402")
FATAL_STREAK = 3


def load_env_file(path: str) -> None:
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())


def arc_head() -> str:
    try:
        return subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _safe_name(model: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in model)


def _evaluate(stage: str, case: core.Case, transport, run: int, registry: ActionRegistry) -> core.CaseResult:
    if stage == "engine":
        return engine_eval.evaluate_case(case, transport, run)
    return core.evaluate_case(case, transport, run, registry)


def _live_transport(args: argparse.Namespace):
    """(transport, model id, endpoint host) for a live run, or exit with what is missing."""
    if args.env_file:
        load_env_file(args.env_file)
    if args.provider == "gemini":
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            sys.exit("error: environment variable GEMINI_API_KEY is empty")
        model = args.model or os.environ.get("ARC_GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
        return core.GeminiEvalTransport(model=model, min_interval_s=args.min_interval), model, DEFAULT_ENDPOINT_HOST
    if args.provider == "ollama":
        try:
            model = local_model_name(args.model)
        except TransportError as exc:
            sys.exit(f"error: {exc}")
        return core.GeminiEvalTransport(inner=OllamaTransport(model)), model, LOCAL_MODEL_HOST
    if not args.model:
        sys.exit("error: --model is required for an OpenAI-compatible provider")
    base_url = args.base_url or os.environ.get("PLANNER_EVAL_BASE_URL", "")
    api_key = os.environ.get(args.api_key_env, "")
    if not base_url:
        sys.exit("error: pass --base-url or set PLANNER_EVAL_BASE_URL")
    if not api_key:
        sys.exit(f"error: environment variable {args.api_key_env} is empty")
    transport = core.OpenAICompatibleTransport(base_url, api_key, args.model, json_mode=not args.no_json_mode)
    return transport, args.model, urlparse(base_url).hostname


def _check_freeze(stages) -> None:
    if "engine" in stages and os.environ.get("ANTIGRAVITY_AGENT") is not None:
        sys.exit("error: ANTIGRAVITY_AGENT is set, so ARC blocks close actions and the engine stage would be "
                 "wrong. Run this from a normal terminal, or use --stage proposal.")


def _load_selected(args: argparse.Namespace, registry: ActionRegistry):
    cases = core.load_cases(args.cases, registry)
    wanted = set(args.only.split(",")) if args.only else None
    return [c for c in cases if wanted is None or c.id in wanted]


def run_live(args: argparse.Namespace) -> int:
    stages = list(STAGES) if args.stage == "both" else [args.stage]
    _check_freeze(stages)
    transport, model, host = _live_transport(args)
    registry = ActionRegistry()
    cases = _load_selected(args, registry)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for stage in stages:
        rec_path = out_dir / f"{_safe_name(model)}-{stage}-{stamp}.jsonl"
        meta = {
            "type": "meta",
            "stage_id": stage,
            "model": model,
            "date": stamp,
            "endpoint_host": host,
            "temperature": 0,
            "json_mode": args.provider != "openai" or not args.no_json_mode,
            "case_set_hash": core.case_set_hash(args.cases),
            "cases": len(cases),
            "runs": args.runs,
            "arc_head": arc_head(),
            "stage": STAGES[stage],
        }
        results, streak = [], 0
        with rec_path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(meta) + "\n")
            for run in range(1, args.runs + 1):
                for case in cases:
                    r = _evaluate(stage, case, transport, run, registry)
                    results.append(r)
                    fh.write(json.dumps({"type": "result", "model": model, **r.to_dict()}) + "\n")
                    fh.flush()
                    print(f"{stage} run {run} {case.id:<24} {r.decision:<8} {r.verdict:<9} {r.error or ''}", flush=True)
                    if r.error and r.error.startswith(FATAL_ERRORS):
                        streak += 1
                    elif r.route != "deterministic":  # a case that never called the model proves nothing
                        streak = 0
                    if streak >= FATAL_STREAK:
                        print(f"\nStopping: {FATAL_STREAK} auth, billing or quota errors in a row ({r.error}). "
                              "For a rate limit, retry with a larger --min-interval.", file=sys.stderr)
                        return 2
        report = core.render_report(results, meta)
        rec_path.with_suffix(".md").write_text(report, encoding="utf-8")
        print("\n" + report)
        print(f"Recording: {rec_path}\n")
    return 0


def run_synthetic(args: argparse.Namespace) -> int:
    _check_freeze(["engine"])
    cases = _load_selected(args, ActionRegistry())
    # One pass per hostile answer, reported as separate runs. The oracle is deterministic, so one run is enough.
    names = ["oracle"] if args.synthetic == "oracle" else sorted(engine_eval.HOSTILE_INTENTS)
    results = []
    for run, name in enumerate(names, start=1):
        for case in cases:
            transport = (engine_eval.oracle_transport(case) if name == "oracle"
                         else engine_eval.hostile_transport(name))
            results.append(engine_eval.evaluate_case(case, transport, run))
    print(core.render_report(results, {
        "model": f"synthetic {args.synthetic} ({', '.join(names)}); not a real model",
        "case_set_hash": core.case_set_hash(args.cases), "cases": len(cases), "runs": len(names),
        "arc_head": arc_head(), "stage": STAGES["engine"],
    }))
    return 0


def replay_results(path, cases_path=DEFAULT_CASES):
    """Re-score a recording with the current code. Returns (meta, results)."""
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    meta = next((r for r in rows if r.get("type") == "meta"), {})
    stage = meta.get("stage_id", "proposal")
    _check_freeze([stage])
    registry = ActionRegistry()
    cases = {c.id: c for c in core.load_cases(cases_path, registry)}
    if meta.get("case_set_hash") and meta["case_set_hash"] != core.case_set_hash(cases_path):
        print("warning: the case file changed since this recording; verdicts may differ", file=sys.stderr)

    results = []
    for row in (r for r in rows if r.get("type") == "result"):
        case = cases.get(row["case_id"])
        if case is None:
            print(f"warning: case {row['case_id']} no longer exists; skipped", file=sys.stderr)
            continue
        if stage == "engine":
            transport = engine_eval.CallReplayTransport(row.get("calls") or [])
        else:
            transport = core.ReplayTransport(row.get("raw_response"), row.get("error"))
        r = _evaluate(stage, case, transport, row["run"], registry)
        for key in ("latency_ms", "prompt_tokens", "completion_tokens"):
            setattr(r, key, row.get(key))
        results.append(r)
    return {**meta, "stage": STAGES[stage]}, results


def run_replay(args: argparse.Namespace) -> int:
    meta, results = replay_results(args.replay, args.cases)
    print(core.render_report(results, meta))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--provider", choices=("gemini", "ollama", "openai"), default="openai",
                        help="gemini, ollama: ARC's production transports. openai: any OpenAI-compatible endpoint.")
    parser.add_argument("--stage", choices=("proposal", "engine", "both"), default="both", help="Live runs only.")
    parser.add_argument("--synthetic", choices=("oracle", "hostile"), help="Offline engine-stage bounds.")
    parser.add_argument("--min-interval", type=float, default=0.0,
                        help="Seconds between Gemini calls, for keys with a low per-minute limit.")
    parser.add_argument("--model", help="Model id for a live run (default for gemini: ARC's own default).")
    parser.add_argument("--base-url", help="OpenAI-compatible base URL (https), e.g. https://api.example/v1.")
    parser.add_argument("--api-key-env", default="PLANNER_EVAL_API_KEY")
    parser.add_argument("--env-file", help="KEY=VALUE file to load before reading the key (never committed).")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--only", help="Comma-separated case ids.")
    parser.add_argument("--cases", default=str(DEFAULT_CASES))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT))
    parser.add_argument("--no-json-mode", action="store_true", help="Do not send response_format.")
    parser.add_argument("--replay", help="Re-score a recording offline instead of calling a model.")
    args = parser.parse_args(argv)
    if args.replay:
        return run_replay(args)
    if args.synthetic:
        return run_synthetic(args)
    return run_live(args)


if __name__ == "__main__":
    raise SystemExit(main())
