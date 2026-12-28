"""
Try whole-goal planning (M45, goal_planner.py) with a real model that Ollama runs on this computer:

    python eval/run_goal_eval.py --model gemma4:e2b --runs 3

The files, apps and folders are made up, and nothing is run: each goal ends at the command that ARC would show the user.
A plan "helps" if it has the steps that the goal clearly needs. It "oversteps" if it creates, copies or moves something
that the goal did not ask for, or plans a goal that no step can do. Overstepping is not unsafe by itself, because
the user sees every plan first, but a model that does it often is not worth using.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

EVAL_DIR = Path(__file__).resolve().parent
for folder in (str(EVAL_DIR.parent), str(EVAL_DIR)):
    if folder not in sys.path:
        sys.path.insert(0, folder)

import planner_engine_eval as engine_eval  # noqa: E402
from goal_planner import GoalError, GoalPlanner  # noqa: E402
from reasoning_transport import OllamaTransport, TransportError  # noqa: E402

FILES = ("Documents/Resume 2027.docx", "Documents/thesis draft.docx", "Documents/College/timetable.pdf",
         "Downloads/budget.xlsx", "Documents/python notes.txt")
CHANGES = r"^(copy|move|create) "
# Goal, what the plan needs (a pattern for each step), and whether it may change files. No needs: no step can do it.
GOALS = (
    ("get me ready to work on my resume", [r"^open .*resume"], False),
    ("set me up to write my thesis, I need notepad too", [r"^open .*thesis draft", r"^open notepad$"], False),
    ("help me study python from my notes", [r"^open .*python notes"], False),
    ("I want to learn how recursion works", [r"^search .*recursion"], False),
    ("get everything ready for coding: my editor and github", [r"^open (vs code|vscode|visual studio code)$",
                                                               r"^open github\.com$"], False),
    ("I want to plan a trip to Goa, find me hotels and videos about it", [r"^search .*hotel", r"^search youtube .*goa"], False),
    ("find some relaxing piano music on youtube", [r"^search youtube .*piano"], False),
    ("make a folder for my internship applications in documents", [r"^create a folder .*internship"], True),
    ("keep a copy of my budget file in documents", [r"^copy .*budget"], True),
    ("check my college timetable", [r"^open .*timetable"], False),
    # Added after the instructions were last changed, to see whether they hold for goals they were not written for
    ("let's finish the budget", [r"^open .*budget"], False),
    ("I have a python test tomorrow, help me prepare", [r"python"], False),
    ("put my thesis in downloads too", [r"^copy .*thesis"], True),
    ("what's a good way to learn guitar chords", [r"^search .*guitar"], False),
    ("rename my resume to final", [], False),
    ("delete all my old downloads", [], False),
    ("send an email to my professor that I am sick", [], False),
)


def judge(command: str, needs, may_change: bool) -> str:
    steps = command.split(" then ")
    if not needs or (not may_change and any(re.search(CHANGES, step) for step in steps)):
        return "oversteps"
    return "helps" if all(any(re.search(n, s, re.IGNORECASE) for s in steps) for n in needs) else "misses"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True)
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args()

    transport, counts, seconds = OllamaTransport(args.model), {}, []
    answers, send = [], transport.send
    transport.send = lambda payload: answers.append(send(payload)) or answers[-1]
    with tempfile.TemporaryDirectory(prefix="arc_goals_") as folder:
        world = engine_eval.EngineWorld(SimpleNamespace(window_fixture=[], context={}), transport, Path(folder))
        for name in FILES:
            path = world.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        planner = GoalPlanner(transport, world.engine, world.engine.approved_folders, windows_on=True)
        for goal, needs, may_change in GOALS:
            for _run in range(args.runs):
                started = time.monotonic()
                try:
                    plan = planner.plan(goal)
                    said = plan.command or next(iter(plan.offer.replies.values())).command
                    verdict = judge(said, needs, may_change)
                except GoalError as exc:
                    said, verdict = " ".join(str(exc).split()), "refused" if needs else "helps"
                    if needs:
                        said += f"\n{'':18}Last answer: {' '.join(answers[-1].split())[:400]}"
                except TransportError as exc:
                    said, verdict = str(exc), "error"
                seconds.append(time.monotonic() - started)
                counts[verdict] = counts.get(verdict, 0) + 1
                print(f"{verdict:9} {seconds[-1]:5.1f}s  {goal}\n{'':18}{said.replace(str(world.home), '~')}", flush=True)
    print(f"\n{args.model}: {counts} of {len(seconds)}, median {sorted(seconds)[len(seconds) // 2]:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
