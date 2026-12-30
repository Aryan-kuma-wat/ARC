"""
W12 reliability measurement: runs the ten target workflows many times and reports how often each one worked.

    python -m tests_live.measure_workflows run --rounds 2 --shard 0 --out results
    python -m tests_live.measure_workflows report results

DISPOSABLE CI RUNNER ONLY, like the tests it repeats (test_live_workflows.py). It is slow, so it is not part of the
normal CI: start the "tests" workflow by hand and fill in "rounds".

A run counts as good only if its test passed: the thing really happened, checked without ARC's observer, and ARC's
report did not claim more than that. An honest "could not confirm" where the spec expects "done" is a failed run here,
so the numbers can only be worse than the roadmap's own criterion, never better.
"""

import argparse
import json
import sys
import time
import unittest
from collections import Counter, defaultdict
from pathlib import Path

GATE = 0.95


def workflows():
    from tests_live import test_live_workflows as live

    names = {}
    for case in (live.TestAppsAndSites, live.TestWindows, live.TestFiles):
        for name in unittest.TestLoader().getTestCaseNames(case):
            number = name.removeprefix("test_wf").split("_")[0]
            if name.startswith("test_wf") and name != "test_wf7_when_vs_code_is_already_open":
                names[int(number)] = (case, name)
    assert sorted(names) == list(range(1, 11)), names
    return [names[number] for number in sorted(names)]


def step_outcomes(report):
    """What ARC said about each step, without the names."""
    from tests_live.test_live_workflows import DONE, PARTLY, SENT

    steps = [line for line in report.splitlines() if line.startswith("  ") and line.strip()[:1].isdigit()]
    return ["done" if s.endswith(DONE) else "partly confirmed" if s.endswith((PARTLY, SENT)) else s.strip() for s in steps]


def run_once(case, name, picture):
    test = case(name)
    evidence = {}
    find_wrong_targets = test.find_wrong_targets

    def look_first():  # called by tearDown, while everything is still open
        from tests_live import test_live_workflows as live

        evidence["windows"] = sorted(w.title for w in live.windows())
        evidence["programs"] = [f"{one.image} (by {one.parent.image if one.parent else one.parent_pid}): {one.line}"
                                for one in test.watch.started() if "--type=" not in (one.line or "")]
        try:
            from PIL import ImageGrab
            ImageGrab.grab().save(picture)
        except Exception as exc:
            evidence["picture"] = f"not taken: {exc!r}"
        return find_wrong_targets()

    test.find_wrong_targets = look_first
    result = unittest.TestResult()
    started = time.monotonic()
    test.run(result)
    problems = [text for _, text in result.failures + result.errors]
    report = getattr(test, "report", "")
    return {"workflow": name, "good": result.wasSuccessful() and not result.skipped, "steps": step_outcomes(report),
            "wrong_targets": getattr(test, "wrong_targets", []), "problems": problems, "report": report,
            "seconds": round(time.monotonic() - started, 1), **evidence}


def run(rounds, shard, out):
    out.mkdir(parents=True, exist_ok=True)
    cases = workflows()
    # Each machine starts with another workflow, so that not always the same one meets a freshly started Windows.
    for case in {case for case, _ in cases}:
        case.setUpClass()  # refuses to run on a PC where ARC is set up; TestCase.run alone would skip it
    start = shard % len(cases)
    cases = cases[start:] + cases[:start]
    with open(out / f"shard-{shard}.jsonl", "w", encoding="utf-8") as log:
        for round_number in range(rounds):
            for case, name in cases:
                row = run_once(case, name, out / f"shard-{shard}-round-{round_number}-{name}.png")
                row.update(shard=shard, round=round_number)
                log.write(json.dumps(row) + "\n")
                log.flush()
                print(f"\n[measure] {'good' if row['good'] else 'FAILED'} {name} {row['steps']}", flush=True)
                if not row["good"]:
                    print(json.dumps(row, indent=2), flush=True)


def summarize(rows, expected):
    """(markdown, whether the gate is met). ``expected`` is how many runs each workflow must have."""
    groups = defaultdict(list)
    for row in rows:
        groups[row["workflow"]].append(row)
    lines = ["| Workflow | Runs | Good | All steps done | Partly confirmed | Failed | Wrong target | Median s |",
             "|---|---|---|---|---|---|---|---|"]
    met = len(groups) == 10
    for name, runs in sorted(groups.items(), key=lambda item: int(item[0].removeprefix("test_wf").split("_")[0])):
        good = [r for r in runs if r["good"]]
        done = sum(1 for r in good if r["steps"] and set(r["steps"]) == {"done"})
        wrong = sum(1 for r in runs if r["wrong_targets"])
        seconds = sorted(r["seconds"] for r in runs)[len(runs) // 2]
        met = met and not wrong and len(good) >= GATE * len(runs) and len(runs) == expected
        lines.append(f"| {name.removeprefix('test_')} | {len(runs)} | {len(good)} ({len(good) / len(runs):.0%}) | {done} "
                     f"| {len(good) - done} | {len(runs) - len(good)} | {wrong} | {seconds} |")
    lines += ["", f"Gate (every workflow at least {GATE:.0%} good, no wrong target, "
              f"{expected} runs each): **{'met' if met else 'NOT met'}**"]
    problems = Counter()
    for row in rows:
        for text in row["problems"]:
            problems[(row["workflow"], text.strip().splitlines()[-1][:300])] += 1
    lines += ["", *(f"- {count}x {name}: `{text}`" for (name, text), count in problems.most_common())]
    return "\n".join(lines), met


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("run")
    one.add_argument("--rounds", type=int, required=True)
    one.add_argument("--shard", type=int, default=0)
    one.add_argument("--out", type=Path, required=True)
    two = commands.add_parser("report")
    two.add_argument("folder", type=Path)
    two.add_argument("--expected", type=int, required=True, help="runs that each workflow must have")
    args = parser.parse_args()
    if args.command == "run":
        from tests_live.test_live_windows_launch import LIVE_ENABLED, LIVE_SKIP_REASON
        if not LIVE_ENABLED:
            sys.exit(LIVE_SKIP_REASON)
        run(args.rounds, args.shard, args.out)
    else:
        rows = [json.loads(line) for path in sorted(args.folder.rglob("*.jsonl"))
                for line in path.read_text(encoding="utf-8").splitlines()]
        text, met = summarize(rows, args.expected)
        print(text)
        sys.exit(0 if met else 1)


if __name__ == "__main__":
    main()
