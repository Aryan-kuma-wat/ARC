import json, os, re, subprocess, sys, time, urllib.request
sys.path.insert(0, os.getcwd())
print("Successfully installed marker", flush=True)
M = "gemma4:e2b"
r = subprocess.run(["curl.exe", "-sSfL", "-o", "o.zip", "https://github.com/ollama/ollama/releases/download/v0.40.26/ollama-windows-amd64.zip"], timeout=900); print("download", r.returncode, os.path.getsize("o.zip"), flush=True)
subprocess.run(["tar", "-xf", "o.zip", "-C", os.environ["RUNNER_TEMP"]], timeout=600); os.remove("o.zip")
exe = os.path.join(os.environ["RUNNER_TEMP"], "ollama.exe")
log = open("ollama.log", "w"); subprocess.Popen([exe, "serve"], stdout=log, stderr=log, env={**os.environ, "OLLAMA_DEBUG": "1"}); time.sleep(6)
print(subprocess.run([exe, "--version"], capture_output=True, text=True).stdout)
r = subprocess.run([exe, "pull", M], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1500); print("pull", r.returncode, flush=True)

from unittest import mock
import arc
from permission import ApprovalDecision, PlanApprover, render_request
from reasoning_transport import OllamaTransport
class No(PlanApprover):
    def decide(self, request): print(render_request(request), flush=True); return ApprovalDecision.DENIED
def ps(): print("  ps:", subprocess.run([exe, "ps"], capture_output=True, text=True).stdout.strip().replace("\n", " | "), flush=True)
real = OllamaTransport._read_answer
def read(self, reply, status):
    print("   ", type(self).__name__, {k: (round(reply[k] / 1e9, 2) if "duration" in k else reply[k]) for k in ("load_duration", "prompt_eval_count", "prompt_eval_cached_count", "prompt_eval_duration", "eval_count", "eval_duration", "done_reason") if k in reply}, flush=True)
    return real(self, reply, status)
goals = ("get me ready to practise for an AI engineer interview",) or ("get me ready to practise for an AI engineer interview", "get me ready to work on my resume", "set me up to study python")
from reasoning_transport import _OllamaWarmUp
old = arc.Session._warm_up
def noisy(self, text):
    t = time.monotonic()
    try: OllamaTransport(self._local_model).warm_up(text); print("  WARM ok", round(time.monotonic() - t, 1), flush=True)
    except Exception as e: print("  WARM", round(time.monotonic() - t, 1), type(e).__name__, e, flush=True)
arc.Session._warm_up = noisy
real2 = _OllamaWarmUp._read_answer
_OllamaWarmUp._read_answer = lambda self, reply, status: (print("    warm", {k: reply.get(k) for k in ("load_duration", "prompt_eval_count", "prompt_eval_cached_count", "prompt_eval_duration", "eval_count", "done_reason")}), real2(self, reply, status))[1]
for warm in (True, True):
    print("== warm-up at the start:", warm)
    subprocess.run([exe, "stop", M], capture_output=True); time.sleep(4)
    OllamaTransport.FIRST_NOTE_SECONDS, OllamaTransport.NOTE_SECONDS = 1.0, 3.0
    with mock.patch.object(OllamaTransport, "_read_answer", read), mock.patch("arc.offer_default_folders"):
        s = arc.Session(No(), local_model=M)
        if not warm: s._warm_up = lambda text: None
        s.start(lambda line: print("  SAY", line, flush=True))
        for goal in goals:  # the first is typed at once, while the warm-up still runs
            t = time.monotonic(); report, _ = s.run("goal: " + goal, can_continue=True)
            print("####", goal, round(time.monotonic() - t, 1), "s:", report[:600], flush=True)
    ps()
print("reloads:", open("ollama.log", encoding="utf-8", errors="replace").read().count("waiting for llama-server to start responding"))

lines = [l for l in open("ollama.log", encoding="utf-8", errors="replace") if re.search(r"sched|reload|unload|evict|starting|waiting for|POST|slot|abort|stop|cache", l, re.I)]
print("LOG", len(lines)); print("".join(l[:260].rstrip() + "\n" for l in lines[-230:]))
