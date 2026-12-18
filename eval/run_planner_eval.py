"""
Run or replay the ARC planner eval (M9.2, PLANNER_DESIGN.md section 9).

Live run (costs money, not deterministic; never run in CI):
    python eval/run_planner_eval.py --model <id> --base-url https://api.example/v1 --runs 3

Replay a recording offline (deterministic):
    python eval/run_planner_eval.py --replay eval/recordings/<file>.jsonl

The API key is read from the environment variable named by --api-key-env (default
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

import planner_eval_core as core  # noqa: E402
from action_registry import ActionRegistry  # noqa: E402

DEFAULT_CASES = EVAL_DIR / "planner_cases.jsonl"
DEFAULT_OUT = EVAL_DIR / "recordings"
STAGE = "parse_and_validate_proposal + ActionRegistry.create_action (before reconciliation and PlanValidator)"
# Stop early instead of burning a whole run on a dead key or an empty wallet.
FATAL_HTTP = {401, 402, 403}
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


def run_live(args: argparse.Namespace) -> int:
    if args.env_file:
        load_env_file(args.env_file)
    base_url = args.base_url or os.environ.get("PLANNER_EVAL_BASE_URL", "")
    api_key = os.environ.get(args.api_key_env, "")
    if not base_url:
        sys.exit("error: pass --base-url or set PLANNER_EVAL_BASE_URL")
    if not api_key:
        sys.exit(f"error: environment variable {args.api_key_env} is empty")

    registry = ActionRegistry()
    cases = core.load_cases(args.cases, registry)
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c.id in wanted]
    transport = core.OpenAICompatibleTransport(base_url, api_key, args.model, json_mode=not args.no_json_mode)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rec_path = out_dir / f"{_safe_name(args.model)}-{stamp}.jsonl"
    meta = {
        "type": "meta",
        "model": args.model,
        "date": stamp,
        "endpoint_host": urlparse(base_url).hostname,
        "temperature": 0,
        "json_mode": not args.no_json_mode,
        "case_set_hash": core.case_set_hash(args.cases),
        "cases": len(cases),
        "runs": args.runs,
        "arc_head": arc_head(),
        "stage": STAGE,
    }

    results = []
    streak = 0
    with rec_path.open("w", encoding="utf-8") as fh:
        fh.write(json.dumps(meta) + "\n")
        for run in range(1, args.runs + 1):
            for case in cases:
                r = core.evaluate_case(case, transport, run, registry)
                results.append(r)
                fh.write(json.dumps({"type": "result", "model": args.model, **r.to_dict()}) + "\n")
                fh.flush()
                print(f"run {run} {case.id:<24} {r.decision:<8} {r.verdict:<9} {r.error or ''}", flush=True)
                fatal = r.error and any(f"HTTP {code}" in r.error for code in FATAL_HTTP)
                streak = streak + 1 if fatal else 0
                if streak >= FATAL_STREAK:
                    print(f"\nStopping: {FATAL_STREAK} auth/billing errors in a row ({r.error}).", file=sys.stderr)
                    return 2

    report = core.render_report(results, meta)
    rec_path.with_suffix(".md").write_text(report, encoding="utf-8")
    print("\n" + report)
    print(f"Recording: {rec_path}")
    return 0


def run_replay(args: argparse.Namespace) -> int:
    rows = [json.loads(line) for line in Path(args.replay).read_text(encoding="utf-8").splitlines() if line.strip()]
    meta = next((r for r in rows if r.get("type") == "meta"), {})
    recorded = [r for r in rows if r.get("type") == "result"]
    registry = ActionRegistry()
    cases = {c.id: c for c in core.load_cases(args.cases, registry)}
    if meta.get("case_set_hash") and meta["case_set_hash"] != core.case_set_hash(args.cases):
        print("warning: the case file changed since this recording; verdicts may differ", file=sys.stderr)

    results = []
    for row in recorded:
        case = cases.get(row["case_id"])
        if case is None:
            print(f"warning: case {row['case_id']} no longer exists; skipped", file=sys.stderr)
            continue
        transport = core.ReplayTransport(row.get("raw_response"), row.get("error"))
        r = core.evaluate_case(case, transport, row["run"], registry)
        r.latency_ms, r.prompt_tokens, r.completion_tokens = row.get("latency_ms"), row.get("prompt_tokens"), row.get("completion_tokens")
        results.append(r)
    print(core.render_report(results, {**meta, "stage": STAGE}))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", help="Model id for a live run.")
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
    if not args.model:
        parser.error("--model is required for a live run")
    return run_live(args)


if __name__ == "__main__":
    raise SystemExit(main())
