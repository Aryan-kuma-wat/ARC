import json, os, re, subprocess, sys, time, urllib.request
sys.path.insert(0, os.getcwd())
print("Successfully installed marker", flush=True)
M = "gemma4:e2b"
r = subprocess.run(["curl.exe", "-sSfL", "-o", "o.zip", "https://github.com/ollama/ollama/releases/download/v0.40.26/ollama-windows-amd64.zip"], timeout=900); print("download", r.returncode, os.path.getsize("o.zip"), flush=True)
subprocess.run(["tar", "-xf", "o.zip", "-C", os.environ["RUNNER_TEMP"]], timeout=600); os.remove("o.zip")
exe = os.path.join(os.environ["RUNNER_TEMP"], "ollama.exe")
log = open("ollama.log", "w"); subprocess.Popen([exe, "serve"], stdout=log, stderr=log); time.sleep(6)
print(subprocess.run([exe, "--version"], capture_output=True, text=True).stdout)
r = subprocess.run([exe, "pull", M], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1500); print("pull", r.returncode, flush=True)
from reasoning_transport import OllamaTransport, HttpTransport, TransportError
def aborted(): return open("ollama.log", encoding="utf-8", errors="replace").read().count("aborting load")
def ps(): print("  ps:", subprocess.run([exe, "ps"], capture_output=True, text=True).stdout.strip().replace("\n", " | "), flush=True)
print("== 0.9.9 way: one request that hangs up while the model loads")
for n in (1, 2, 3):
    t = time.monotonic()
    try: print("  answer", HttpTransport.send(OllamaTransport(M, timeout=1.5), {"instructions": "Answer with JSON.", "goal": "hi"}))
    except TransportError as e: print("  try", n, round(time.monotonic() - t, 1), type(e).__name__, e)
    time.sleep(4); print("  aborted loads in Ollama's log:", aborted()); ps()
print("== new way with the same 1.5 s wait being part of the load")
for n in (1, 2):
    t = time.monotonic(); OllamaTransport(M).load(); print("  load", n, round(time.monotonic() - t, 1), "aborted", aborted()); ps()
subprocess.run([exe, "stop", M], capture_output=True); time.sleep(3)
os.environ["ARC_LOCAL_MODEL"] = M
for goal in ("goal: get me ready to practise for an AI engineer interview", "goal: get me ready to work on my resume", "goal: set me up to study python"):
    t = time.monotonic()
    r = subprocess.run([sys.executable, "arc.py", "--local", goal], input="n\n", capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    print("####", goal, round(time.monotonic() - t, 1), "s\n", r.stdout[-1800:], r.stderr[-500:], flush=True)
ps()
