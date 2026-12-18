"""C1b: (1) job-object facts of this process tree, (2) does the daemon survive when the CONSOLE
that hosted the hook is closed? The hook runs in a new hidden console (CREATE_NEW_CONSOLE + SW_HIDE),
then WM_CLOSE is posted to that console window (same as the user closing the terminal window)."""
import ctypes, http.client, json, os, subprocess, sys, time
from ctypes import wintypes
HERE = os.path.dirname(os.path.abspath(__file__))
BASH = r"C:\Program Files\Git\bin\bash.exe"
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)


def job_facts():
    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class IOC(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("a", "b", "c", "d", "e", "f")]

    class EXT(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("IoInfo", IOC), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]
    info = EXT()
    ok = k32.QueryInformationJobObject(None, 9, ctypes.byref(info), ctypes.sizeof(info), None)
    if not ok:
        return f"QueryInformationJobObject failed: {ctypes.get_last_error()}"
    f = info.Basic.LimitFlags
    return (f"innermost job LimitFlags=0x{f:x} KILL_ON_JOB_CLOSE={bool(f & 0x2000)} BREAKAWAY_OK={bool(f & 0x800)} "
            f"SILENT_BREAKAWAY_OK={bool(f & 0x1000)}")


def health():
    try:
        c = http.client.HTTPConnection("127.0.0.1", 47812, timeout=0.3)
        c.request("GET", "/health")
        return json.loads(c.getresponse().read())
    except Exception:
        return None


def kill():
    h = health()
    if h:
        subprocess.run(["taskkill", "/F", "/PID", str(h["pid"])], capture_output=True)
    for _ in range(50):
        if not health():
            return
        time.sleep(0.1)


print(job_facts())
for m in sys.argv[1:] or ["plain", "nowindow", "pythonw-noflags", "pythonw", "detached", "base-detached"]:
    kill()
    open(os.path.join(HERE, "state", "daemon.log"), "w").close()
    si = subprocess.STARTUPINFO()
    si.dwFlags = subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    # the "terminal": a hidden console running bash, which runs the hook and then stays open like a shell
    term = subprocess.Popen([BASH, "-c", f"python launcher.py --method {m} > state/hook_out.txt 2>&1; sleep 30"],
                            cwd=HERE, creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=si)
    t = time.perf_counter()
    h = None
    while time.perf_counter() - t < 8:
        h = health()
        if h and h["ready"]:
            break
        time.sleep(0.05)
    line = open(os.path.join(HERE, "state", "daemon.log")).readline().strip()
    facts = line[line.find("console_hwnd"):]
    # find the terminal's console window: attach to it briefly
    k32.FreeConsole()
    hwnd = None
    if k32.AttachConsole(term.pid):
        k32.GetConsoleWindow.restype = ctypes.c_void_p
        hwnd = k32.GetConsoleWindow()
        k32.FreeConsole()
    before = bool(h)
    if hwnd:
        u32.PostMessageW(ctypes.c_void_p(hwnd), 0x0010, 0, 0)  # WM_CLOSE
    time.sleep(2.5)
    term_alive = term.poll() is None
    after = health()
    print(f"{m:16s} daemon up: {before} | terminal console hwnd={hwnd} closed -> terminal bash still alive: {term_alive} | "
          f"daemon alive after console close: {bool(after)}\n{'':16s} daemon: {facts}")
    if term_alive:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(term.pid)], capture_output=True)
kill()
print("done; listener left:", bool(health()))
