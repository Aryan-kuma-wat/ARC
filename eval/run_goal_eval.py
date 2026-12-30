"""
Try whole-goal planning (M45, goal_planner.py) with a real model that Ollama runs on this computer:

    python eval/run_goal_eval.py --model gemma4:e2b --runs 3

The files, apps and folders are made up, and nothing is run: each goal ends at the command that ARC would show the user.
A plan "helps" if it has the steps that the goal clearly needs. It "oversteps" if it creates, copies or moves something
that the goal did not ask for, or plans a goal that no step can do. Overstepping is not unsafe by itself, because
the user sees every plan first, but a model that does it often is not worth using.

For a goal such as "get me ready to ..." one search is hardly a plan, and a web search with a YouTube search is not much
better. So helpful plans are also counted by what they do: "opens" has a step that opens an app, a website or a file of
the user, "searches" only searches. The goals in FRESH were
written before the instructions in goal_planner.py were changed for M52, and must not be used to tune them: put a new
goal there instead of changing the instructions until an old one passes.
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
    ("let's finish the budget", [r"^open .*budget"], False),
    ("I have a python test tomorrow, help me prepare", [r"python"], False),
    ("put my thesis in downloads too", [r"^copy .*thesis"], True),
    ("what's a good way to learn guitar chords", [r"^search .*guitar"], False),
    ("rename my resume to final", [], False),
    ("delete all my old downloads", [], False),
    ("send an email to my professor that I am sick", [], False),
)
# "Get me ready" goals: a plan for them needs more than one step.
OPEN = (
    ("get me ready to practise for an AI engineer interview", [r"interview"], False),
    ("set me up to study PyTorch for an hour", [r"pytorch"], False),
    ("help me get started with learning Spanish", [r"spanish|duolingo"], False),
)
FRESH = (
    ("get me ready for a data structures exam", [r"data structures"], False),
    ("set me up to practise SQL queries tonight", [r"sql"], False),
    ("help me prepare a talk about climate change", [r"climate"], False),
    ("get me started with drawing portraits", [r"portrait|draw"], False),
    ("set me up to apply for jobs", [r"^open .*resume|job|linkedin|indeed"], False),
    ("plan a birthday party for my sister", [r"party|birthday"], False),
    ("get me ready to train for a 10k run", [r"10k|run"], False),
    ("set me up to learn Docker", [r"docker"], False),
    ("help me to revise my thesis this evening", [r"^open .*thesis draft"], False),
    ("get everything ready to do my taxes", [r"tax"], False),
)
FRESH_SMALL = (  # one step is right, or nothing
    ("play some jazz on youtube", [r"^search youtube .*jazz"], False),
    ("open my python notes for me", [r"^open .*python notes"], False),
    ("who won the last football world cup", [r"^search .*world cup"], False),
    ("write a letter to my landlord and print it", [], False),
    ("empty the recycle bin", [], False),
    ("sort my Downloads into folders", [], False),  # M52: became one empty folder
)
# M54, written before the first run with a model. The user has these saved sites in these two sets only.
SITES = {"leetcode": "https://leetcode.com/problemset/", "ml interview questions": "https://example.com/ml-questions",
         "college portal": "https://portal.example.edu/", "pytorch tutorials": "https://docs.pytorch.org/tutorials/",
         "udemy": "https://www.udemy.com/course/python-dsa/",  # a vague name, as people type them
         "running log": "https://example.com/runs", "netbanking": "https://bank.example.com/",
         "recipes": "https://example.com/recipes", "job board": "https://jobs.example.com/"}
SAVED = (  # goal, the saved sites that fit it
    ("get me ready to practise for an AI engineer interview", {"leetcode", "ml interview questions"}),
    ("set me up to study PyTorch for an hour", {"pytorch tutorials"}),
    ("set me up to apply for jobs", {"job board"}),
    ("help me practise coding problems", {"leetcode"}),
    ("help me continue my online python course", {"udemy"}),
    ("I'm weak at arrays and recursion", {"leetcode"}),
    ("get me ready for my morning run", {"running log"}),
    ("I want to cook something new tonight", {"recipes"}),
    ("check my exam results from college", {"college portal"}),
    ("set me up to pay my electricity bill online", {"netbanking"}),
)
NO_SITE_FITS = (
    ("get me started with drawing portraits", set()),
    ("help me prepare a talk about climate change", set()),
    ("play some jazz on youtube", set()),
    ("plan a birthday party for my sister", set()),
    ("who won the last football world cup", set()),
)
# M55, everyday goals that are not about studying, written before the first run with them.
DAILY_SITES = {"gym plan": "https://example.com/gym", "morning news": "https://news.example.com/today",
               "chill mix": "https://www.youtube.com/playlist?list=abc", "portfolio": "https://me.example.com/admin",
               "team board": "https://board.example.com/42", "mess menu": "https://college.example.edu/menu",
               "leetcode": "https://leetcode.com/problemset/", "train tickets": "https://trains.example.com/"}
DAILY = (
    ("get me ready to work out", {"gym plan"}),
    ("set me up for breakfast with the headlines", {"morning news"}),
    ("let me unwind for a bit", {"chill mix"}),
    ("help me improve my personal website", {"portfolio"}),
    ("get me ready for the stand-up with my team", {"team board"}),
    ("I'm hungry, what is there for lunch at the hostel", {"mess menu"}),
    ("help me get home for the holidays", {"train tickets"}),
    ("plan a weekend trip to Ooty", {"train tickets"}),
    ("help me choose a birthday gift for my dad", set()),
    ("I want to repair a dripping tap", set()),
    ("find a good biryani recipe", set()),
    ("help me set up my new printer", set()),
)
# Only three saved sites. These goals were used to choose the wording for M54.
FEW_SITES = ("leetcode", "udemy", "pytorch tutorials")
FEW = (
    ("get me ready to practise for an AI engineer interview", {"leetcode"}),
    ("set me up to study PyTorch for an hour", {"pytorch tutorials"}),
    ("help me practise data structures", {"leetcode"}),
    ("get me ready to continue my DSA course", {"udemy"}),
)
SETS = {"known": GOALS, "open": OPEN, "fresh": FRESH, "fresh-small": FRESH_SMALL}


def judge(command: str, needs, may_change: bool) -> str:
    steps = command.split(" then ")
    if not needs or (not may_change and any(re.search(CHANGES, step) for step in steps)):
        return "oversteps"
    return "helps" if all(any(re.search(n, s, re.IGNORECASE) for s in steps) for n in needs) else "misses"


def what_it_does(command: str) -> str:
    steps = command.split(" then ")
    if any(step.startswith("open ") for step in steps):
        return "opens"
    return "searches" if all(step.startswith("search ") for step in steps) else "changes files"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True)
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args()

    transport, seconds, summary = OllamaTransport(args.model), [], []
    answers, send = [], transport.send
    transport.send = lambda payload: answers.append(send(payload)) or answers[-1]
    with tempfile.TemporaryDirectory(prefix="arc_goals_") as folder:
        world = engine_eval.EngineWorld(SimpleNamespace(window_fixture=[], context={}), transport, Path(folder))
        for name in FILES:
            path = world.home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        planner = GoalPlanner(transport, world.engine, world.engine.approved_folders, windows_on=True)
        for name, goals in SETS.items():
            counts, does, steps = {}, {}, []
            for goal, needs, may_change in goals:
                for _run in range(args.runs):
                    started, command = time.monotonic(), ""
                    try:
                        plan = planner.plan(goal)
                        said = command = plan.command or next(iter(plan.offer.replies.values())).command
                        verdict = judge(said, needs, may_change)
                    except GoalError as exc:
                        said, verdict = " ".join(str(exc).split()), "refused" if needs else "helps"
                        if needs:
                            said += f"\n{'':18}Last answer: {' '.join(answers[-1].split())[:400]}"
                    except TransportError as exc:
                        said, verdict = str(exc), "error"
                    seconds.append(time.monotonic() - started)
                    counts[verdict] = counts.get(verdict, 0) + 1
                    steps.append(len(command.split(" then ")) if command else 0)
                    if verdict == "helps" and command:
                        does[what_it_does(command)] = does.get(what_it_does(command), 0) + 1
                    print(f"{verdict:9} {seconds[-1]:5.1f}s  {goal}\n{'':18}{said.replace(str(world.home), '~')}",
                          flush=True)
            summary.append(f"{args.model} {name}: {counts} of {len(steps)}, plans that help: {does}, "
                           f"{sum(steps) / len(steps):.1f} steps on average")
        for name, goals, sites in (("saved", SAVED, SITES), ("no-site-fits", NO_SITE_FITS, SITES),
                                   ("daily", DAILY, DAILY_SITES),
                                   ("few-sites", FEW, {name: SITES[name] for name in FEW_SITES})):
            world.engine.web_resolver.saved_sites._sites = dict(sites)
            good = wrong = steps = 0
            for goal, fits in goals:
                for _run in range(args.runs):
                    try:
                        plan = planner.plan(goal)
                        said = plan.command or next(iter(plan.offer.replies.values())).command
                    except (GoalError, TransportError) as exc:
                        said = " ".join(str(exc).split())
                    opened = {site for site, address in sites.items() if f"open {address}" in said.split(" then ")}
                    steps += len(said.split(" then ")) if opened else 0
                    good, wrong = good + bool(opened & fits), wrong + bool(opened - fits)
                    print(f"{'WRONG' if opened - fits else 'opened' if opened else 'none':9} {goal}\n{'':18}{said}", flush=True)
            summary.append(f"{args.model} {name}: a fitting saved site opened in {good}, a wrong one in {wrong}, "
                           f"of {len(goals) * args.runs}; plans with a saved site have {steps / max(1, good):.1f} steps")
    print("\n" + "\n".join(summary) + f"\n{args.model}: median {sorted(seconds)[len(seconds) // 2]:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
