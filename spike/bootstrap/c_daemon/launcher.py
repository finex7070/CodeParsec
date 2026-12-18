"""SessionStart hook launcher. Returns fast; starts the daemon detached unless a healthy one answers.
Exit codes: 0 = running or started, 2 = port occupied by a foreign process, 4 = spawn/startup error."""
import argparse, http.client, json, os, socket, subprocess, sys, time
T0 = time.perf_counter()
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
APP = "codeparsec-spike"
ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=47812)
ap.add_argument("--method", default="pythonw",
                choices=["detached", "pythonw", "pythonw-noflags", "plain", "inherit", "breakaway", "nowindow", "pythonw-nowindow", "base-detached"])
ap.add_argument("--venv", default=os.path.join(ROOT, "venv_uv"))
ap.add_argument("--wait", action="store_true", help="measurement only: wait until /health says ready")
ap.add_argument("--probe", default="bind", choices=["bind", "http"])
a, daemon_args = ap.parse_known_args()


def health(timeout=0.5):
    """-> dict (ours), 'refused', 'timeout' or 'foreign: ...'"""
    try:
        c = http.client.HTTPConnection("127.0.0.1", a.port, timeout=timeout)
        c.request("GET", "/health")
        r = c.getresponse()
        body = r.read(2000)
        c.close()
        try:
            j = json.loads(body)
            if isinstance(j, dict) and j.get("app") == APP:
                return j
        except ValueError:
            pass
        return f"foreign: HTTP {r.status} {body[:60]!r}"
    except ConnectionRefusedError:
        return "refused"
    except (socket.timeout, TimeoutError):
        return "timeout"
    except (OSError, http.client.HTTPException) as e:
        return f"foreign: {type(e).__name__}: {e}"


def port_free():
    s = socket.socket()
    try:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", a.port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def owner():
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            p = line.split()
            if len(p) >= 5 and p[1].endswith(f":{a.port}") and p[2].endswith(":0"):
                return p[4]
    except Exception:
        pass
    return "?"


def spawn():
    F = subprocess
    exe = "pythonw.exe" if a.method.startswith("pythonw") else "python.exe"
    cmd = [os.path.join(a.venv, "Scripts", exe), os.path.join(HERE, "daemon.py"),
           "--port", str(a.port), "--tag", a.method] + daemon_args
    kw = dict(stdin=F.DEVNULL, stdout=F.DEVNULL, stderr=F.DEVNULL, close_fds=True, cwd=HERE)
    full = F.DETACHED_PROCESS | F.CREATE_NEW_PROCESS_GROUP | F.CREATE_NO_WINDOW
    if a.method in ("detached", "pythonw"):
        kw["creationflags"] = full
    elif a.method == "breakaway":
        kw["creationflags"] = full | F.CREATE_BREAKAWAY_FROM_JOB
    elif a.method in ("nowindow", "pythonw-nowindow"):   # hidden console instead of no console
        kw["creationflags"] = F.CREATE_NO_WINDOW | F.CREATE_NEW_PROCESS_GROUP
    elif a.method == "base-detached":   # base interpreter directly (no venv redirector), venv via sys.path
        kw["creationflags"] = full
        cmd[0] = sys.executable
        kw["env"] = dict(os.environ, PYTHONPATH=os.path.join(a.venv, "Lib", "site-packages"))
    elif a.method == "inherit":      # bad example: child inherits the launcher's std handles
        kw = dict(cwd=HERE)
    # "plain" and "pythonw-noflags": DEVNULL handles but no creation flags
    return subprocess.Popen(cmd, **kw).pid


def done(code, msg):
    print(f"[launcher {a.method}] {msg} ({(time.perf_counter()-T0)*1000:.0f} ms)")
    sys.stdout.flush()
    os._exit(code)


if a.probe == "http":
    h = health()
    if isinstance(h, dict):
        done(0, f"already running pid={h['pid']} ready={h['ready']}")
free = port_free()
if not free:
    h = None
    deadline = time.perf_counter() + 1.0
    while time.perf_counter() < deadline:          # covers a daemon that is just starting / another launcher's probe
        h = health(0.4)
        if isinstance(h, dict):
            done(0, f"already running pid={h['pid']} ready={h['ready']}")
        if h == "refused" and port_free():
            free = True
            break
        if isinstance(h, str) and h.startswith("foreign"):
            break
        time.sleep(0.1)
    if not free:
        done(2, f"ERROR port {a.port} is occupied by a foreign process (listener pid {owner()}): {h}")
try:
    pid = spawn()
except OSError as e:
    done(4, f"ERROR spawn failed: {e}")
if a.wait:
    t = time.perf_counter()
    first = None
    while time.perf_counter() - t < 15:
        h = health(0.3)
        if isinstance(h, dict):
            first = first or (time.perf_counter() - T0)
            if h["ready"]:
                done(0, f"started pid={h['pid']} (popen pid {pid}); first /health after {first*1000:.0f} ms, "
                        f"ready after {(time.perf_counter()-T0)*1000:.0f} ms; db_error={h['db_error']}")
        time.sleep(0.02)
    done(4, "ERROR daemon did not become ready within 15 s (see state/daemon.log)")
done(0, f"spawned popen-pid={pid}, not waiting")
