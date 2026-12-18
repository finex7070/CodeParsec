"""C1 driver: for each start method: cold start through `bash -c "python launcher.py"` with stdout piped
(like a hook runner), time the hook, check survival after bash exited, read console facts from the log."""
import http.client, json, os, subprocess, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
BASH = r"C:\Program Files\Git\bin\bash.exe"
def health():
    try:
        c = http.client.HTTPConnection("127.0.0.1", 47812, timeout=0.3); c.request("GET", "/health")
        return json.loads(c.getresponse().read())
    except Exception as e: return None
def kill():
    h = health()
    if h: subprocess.run(["taskkill", "/F", "/PID", str(h["pid"])], capture_output=True)
    for _ in range(50):
        if not health(): return
        time.sleep(0.1)
def hook(method, extra=""):
    t = time.perf_counter()
    r = subprocess.run([BASH, "-c", f"python launcher.py --method {method} {extra}"], cwd=HERE, capture_output=True, text=True, timeout=60)
    return time.perf_counter() - t, (r.stdout + r.stderr).strip(), r.returncode
methods = sys.argv[1:] or ["detached", "nowindow", "pythonw", "pythonw-nowindow", "pythonw-noflags", "plain", "base-detached", "breakaway", "inherit"]
for m in methods:
    kill(); open(os.path.join(HERE, "state", "daemon.log"), "w").close()
    try:
        dt, out, rc = hook(m)
    except subprocess.TimeoutExpired:
        print(f"{m:17s} HOOK DID NOT RETURN within 60 s (pipe held open by daemon)"); continue
    t = time.perf_counter(); h = None
    while time.perf_counter() - t < 10:
        h = health()
        if h and h["ready"]: break
        time.sleep(0.01)
    ready_after = dt + (time.perf_counter() - t)
    time.sleep(1.0); alive = health()
    warm = [hook(m)[0] for _ in range(3)]
    line = open(os.path.join(HERE, "state", "daemon.log")).readline().strip()
    facts = line[line.find("ppid"):]
    print(f"{m:17s} hook(cold)={dt*1000:5.0f} ms rc={rc} | ready ~{ready_after*1000:5.0f} ms after hook start | alive after bash exit: {bool(alive)} | hook(warm) median={sorted(warm)[1]*1000:.0f} ms\n{'':17s} {out}\n{'':17s} {facts}")
kill()
