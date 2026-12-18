"""Spike daemon: stdlib http.server on a fixed localhost port.
Order: bind port (= lock) -> pid file -> serve /health (ready=false) -> import ladybug + open DB -> ready=true.
Exit codes: 3 = port already in use."""
import argparse, ctypes, json, os, socket, sys, threading, time, traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP = "codeparsec-spike"
T0 = time.perf_counter()
ap = argparse.ArgumentParser()
ap.add_argument("--port", type=int, default=47812)
ap.add_argument("--state", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
ap.add_argument("--idle-seconds", type=float, default=0)       # 0 = never
ap.add_argument("--reuse", action="store_true")                # experiment: stdlib default SO_REUSEADDR
ap.add_argument("--no-db", action="store_true")
ap.add_argument("--tag", default="")
args = ap.parse_args()
os.makedirs(args.state, exist_ok=True)
LOG = os.path.join(args.state, "daemon.log")
PID = os.path.join(args.state, "daemon.pid")


def log(msg):
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{time.strftime('%H:%M:%S')} pid={os.getpid()} {args.tag} +{time.perf_counter()-T0:.3f}s {msg}\n")


def find_openssl_dir():
    """Directory holding libcrypto-3-x64.dll: Git for Windows (registry read, then PATH)."""
    roots = []
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, "SOFTWARE\\GitForWindows") as k:
                    roots.append(winreg.QueryValueEx(k, "InstallPath")[0])
            except OSError:
                pass
    except ImportError:
        pass
    import shutil
    g = shutil.which("git")
    if g:
        roots.append(os.path.dirname(os.path.dirname(os.path.realpath(g))))
    for r in roots:
        for sub in ("ucrt64", "mingw64"):
            d = os.path.join(r, sub, "bin")
            if os.path.isfile(os.path.join(d, "libcrypto-3-x64.dll")):
                return d
    return None


state = {"ready": False, "last": time.time(), "requests": 0, "started": time.time(), "db_error": None}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path != "/health":            # /health does not reset the idle timer
            state["last"] = time.time()
            state["requests"] += 1
        if self.path in ("/health", "/ping"):
            body = json.dumps({"app": APP, "pid": os.getpid(), "ready": state["ready"], "tag": args.tag,
                               "uptime": round(time.time() - state["started"], 2), "requests": state["requests"],
                               "db_error": state["db_error"]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = args.reuse          # stdlib default is True -> SO_REUSEADDR

    def server_bind(self):
        if not args.reuse:
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def main():
    k32 = ctypes.windll.kernel32
    u32 = ctypes.windll.user32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.GetConsoleWindow.restype = ctypes.c_void_p
    in_job = ctypes.c_int(0)
    k32.IsProcessInJob(ctypes.c_void_p(k32.GetCurrentProcess()), None, ctypes.byref(in_job))
    hwnd = k32.GetConsoleWindow()
    vis = bool(hwnd and u32.IsWindowVisible(ctypes.c_void_p(hwnd)))
    log(f"start exe={sys.executable} ppid={os.getppid()} console_hwnd={hwnd} console_visible={vis} "
        f"in_job={in_job.value} stdout={type(sys.stdout).__name__}")
    try:
        srv = Server(("127.0.0.1", args.port), H)
    except OSError as e:
        log(f"bind failed -> exit 3: {e}")
        sys.exit(3)
    with open(PID, "w") as f:
        f.write(str(os.getpid()))
    log("bound, pid file written")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    if not args.no_db:
        try:
            d = find_openssl_dir()
            log(f"openssl dir: {d}")
            if d:
                os.add_dll_directory(d)
            import ladybug
            db = ladybug.Database(os.path.join(args.state, "spike.lbdb"))
            conn = ladybug.Connection(db)
            log(f"ladybug {ladybug.__version__} db open, RETURN 1 -> {conn.execute('RETURN 1').get_next()}")
        except Exception as e:
            state["db_error"] = f"{type(e).__name__}: {e}"[:300]
            log("DB init failed: " + state["db_error"])
    state["ready"] = True
    state["last"] = time.time()
    log("ready")
    while True:
        time.sleep(0.5)
        if args.idle_seconds and time.time() - state["last"] > args.idle_seconds:
            log(f"idle for {args.idle_seconds}s -> shutting down")
            break
    srv.shutdown()
    srv.server_close()
    try:
        if open(PID).read() == str(os.getpid()):
            os.remove(PID)
    except OSError:
        pass
    log("exit 0")


try:
    main()
except SystemExit:
    raise
except BaseException:
    log("CRASH\n" + traceback.format_exc())
    raise
