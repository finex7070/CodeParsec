"""C2 (simultaneous launchers), SO_REUSEADDR pitfall, C3 (stale pid, foreign listener), C4 (idle shutdown)."""
import http.client, json, os, socket, subprocess, sys, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "state", "daemon.log")
PIDF = os.path.join(HERE, "state", "daemon.pid")
VPY = os.path.join(os.path.dirname(HERE), "venv_uv", "Scripts", "pythonw.exe")
NOWIN = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP


def get(path="/health"):
    try:
        c = http.client.HTTPConnection("127.0.0.1", 47812, timeout=0.3)
        c.request("GET", path)
        return json.loads(c.getresponse().read())
    except Exception:
        return None


def listeners():
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    return sorted({l.split()[4] for l in out.splitlines()
                   if len(l.split()) >= 5 and l.split()[1].endswith(":47812") and l.split()[2].endswith(":0")})


def kill():
    for p in listeners():
        subprocess.run(["taskkill", "/F", "/PID", p], capture_output=True)
    for _ in range(50):
        if not listeners():
            return
        time.sleep(0.1)


def launcher(*extra):
    t = time.perf_counter()
    r = subprocess.run([sys.executable, "launcher.py", "--method", "pythonw", *extra], cwd=HERE,
                       capture_output=True, text=True, timeout=40)
    return time.perf_counter() - t, r.returncode, (r.stdout + r.stderr).strip()


def wait_ready(t=8):
    e = time.time() + t
    while time.time() < e:
        h = get()
        if h and h["ready"]:
            return h
        time.sleep(0.02)


print("=== C2: N launchers at the same moment (10 rounds each)")
for n in (2, 5):
    bad = 0
    times = []
    lost = 0
    for rnd in range(10):
        kill()
        open(LOG, "w").close()
        res = [None] * n
        barrier = threading.Barrier(n)

        def go(i):
            barrier.wait()
            res[i] = launcher("--wait")
        th = [threading.Thread(target=go, args=(i,)) for i in range(n)]
        [x.start() for x in th]
        [x.join() for x in th]
        time.sleep(0.3)
        ls = listeners()
        log = open(LOG).read()
        lost += log.count("bind failed")
        times += [r[0] for r in res]
        if len(ls) != 1 or any(r[1] != 0 for r in res):
            bad += 1
            print("  round", rnd, "PROBLEM listeners:", ls, [r[1:] for r in res])
    print(f"  n={n}: rounds with !=1 daemon or launcher error: {bad}/10 | daemons that lost the bind race and exited(3): {lost} "
          f"| launcher --wait time max {max(times)*1000:.0f} ms, median {sorted(times)[len(times)//2]*1000:.0f} ms")

print("=== pitfall: stdlib default allow_reuse_address=True (SO_REUSEADDR) on Windows")
kill()
open(LOG, "w").close()
ps = [subprocess.Popen([VPY, "daemon.py", "--reuse", "--no-db", "--tag", f"reuse{i}"], cwd=HERE, creationflags=NOWIN,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for i in range(2)]
time.sleep(1.5)
print("  two daemons with --reuse -> listeners:", listeners(), "| answers from pids:", sorted({(get() or {}).get("pid") for _ in range(20)}, key=str))
print("  log:", [l.split(" ", 3)[3].strip() for l in open(LOG) if "bound" in l or "bind failed" in l])
kill()
ps = [subprocess.Popen([VPY, "daemon.py", "--no-db", "--tag", f"excl{i}"], cwd=HERE, creationflags=NOWIN,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for i in range(2)]
time.sleep(1.5)
print("  two daemons with SO_EXCLUSIVEADDRUSE -> listeners:", listeners())
print("  log:", [l.split(" ", 3)[3].strip() for l in open(LOG) if "bound" in l or "bind failed" in l])

print("=== C3a: stale pid file (daemon killed hard)")
kill()
print("  pid file after hard kill exists:", os.path.exists(PIDF), "content:", open(PIDF).read() if os.path.exists(PIDF) else None)
dt, rc, out = launcher("--wait")
print(f"  launcher: rc={rc} {out} [{dt*1000:.0f} ms] | pid file now: {open(PIDF).read()} | health pid: {get()['pid']}")
kill()

print("=== C3b: port occupied by a foreign process")
for kind in ("silent TCP listener (accepts, never answers)", "foreign HTTP server (404 on /health)", "listener that never accepts"):
    if kind.startswith("silent"):
        code = "import socket,time;s=socket.socket();s.bind(('127.0.0.1',47812));s.listen(5);c=[]\nwhile True: c.append(s.accept())"
    elif kind.startswith("foreign HTTP"):
        code = "import http.server;http.server.HTTPServer(('127.0.0.1',47812),http.server.BaseHTTPRequestHandler).serve_forever()"
    else:
        code = "import socket,time;s=socket.socket();s.bind(('127.0.0.1',47812));s.listen(1);time.sleep(600)"
    f = subprocess.Popen([sys.executable, "-c", code], creationflags=NOWIN, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.8)
    dt, rc, out = launcher()
    print(f"  {kind}: rc={rc} [{dt*1000:.0f} ms]\n      {out}")
    f.kill()
    f.wait()
    time.sleep(0.3)

print("=== C4: idle shutdown (--idle-seconds 6)")
kill()
open(LOG, "w").close()
dt, rc, out = launcher("--wait", "--idle-seconds", "6")
print("  ", out)
t0 = time.time()
time.sleep(3)
print("   t=3s  GET /ping (counts as request):", bool(get("/ping")))
died = None
while time.time() - t0 < 25:
    if not get():          # /health polling must NOT keep it alive
        died = time.time() - t0
        break
    time.sleep(0.25)
print(f"   daemon gone at t={died and round(died,1)}s (expected ~3+6=9s) | listeners: {listeners()} | pid file exists: {os.path.exists(PIDF)}")
print("   log tail:", [l.strip().split(' ', 3)[3] for l in open(LOG).readlines()[-2:]])
dt, rc, out = launcher("--wait")
print("   restart after idle exit:", out)
kill()
print("final listeners:", listeners())
