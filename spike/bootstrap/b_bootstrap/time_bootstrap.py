"""Times venv creation + install. usage: time_bootstrap.py pip|uv <venv_dir> <cache_dir>"""
import os, subprocess, sys, time
kind, venv, cache = sys.argv[1], os.path.abspath(sys.argv[2]), os.path.abspath(sys.argv[3])
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
req = os.path.join(root, "requirements.txt")
env = dict(os.environ, PIP_CACHE_DIR=cache, UV_CACHE_DIR=cache, PIP_DISABLE_PIP_VERSION_CHECK="1")
py = os.path.join(venv, "Scripts", "python.exe")
def run(cmd):
    t = time.perf_counter()
    r = subprocess.run(cmd, env=env, capture_output=True, text=True)
    dt = time.perf_counter() - t
    if r.returncode: print("FAILED", cmd, r.stdout[-500:], r.stderr[-800:])
    return dt
if kind == "pip":
    a = run([sys.executable, "-m", "venv", venv])
    b = run([py, "-m", "pip", "install", "-q", "-r", req])
else:
    a = run(["uv", "venv", "--python", sys.executable, venv])
    b = run(["uv", "pip", "install", "--python", py, "-r", req])
c = run([py, "-c", "import os;os.add_dll_directory('C:/Program Files/Git/ucrt64/bin');import ladybug,tree_sitter,tree_sitter_c_sharp,tree_sitter_php,tree_sitter_python,google.protobuf"])
print(f"{kind}: venv {a:.2f}s  install {b:.2f}s  total {a+b:.2f}s  first-import-all {c:.2f}s")
