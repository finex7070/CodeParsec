"""Times 'already installed?' check variants (median of 5)."""
import hashlib, os, statistics, subprocess, sys, time
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
req = os.path.join(root, "requirements.txt")
def med(fn, n=5):
    ts = []
    for _ in range(n):
        t = time.perf_counter(); fn(); ts.append(time.perf_counter() - t)
    return f"median {statistics.median(ts)*1000:.1f} ms (first {ts[0]*1000:.1f})"
for venv, cache in (("venv_pip", "cache_pip"), ("venv_uv", "cache_uv")):
    py = os.path.join(root, venv, "Scripts", "python.exe")
    env = dict(os.environ, PIP_CACHE_DIR=os.path.join(root, cache), UV_CACHE_DIR=os.path.join(root, cache), PIP_DISABLE_PIP_VERSION_CHECK="1")
    imp = "import os;os.add_dll_directory('C:/Program Files/Git/ucrt64/bin');import ladybug,tree_sitter,tree_sitter_c_sharp,tree_sitter_php,tree_sitter_python,google.protobuf"
    print(venv, "import-all subprocess:", med(lambda: subprocess.run([py, "-c", imp], check=True)))
    print(venv, "python -c pass       :", med(lambda: subprocess.run([py, "-c", "pass"], check=True)))
    print(venv, "pip install -r no-op :", med(lambda: subprocess.run([py, "-m", "pip", "install", "-q", "-r", req], env=env, capture_output=True), 3) if venv == "venv_pip" else "n/a (no pip in uv venv)")
    print(venv, "uv pip install no-op :", med(lambda: subprocess.run(["uv", "pip", "install", "-q", "--python", py, "-r", req], env=env, capture_output=True), 3))
    marker = os.path.join(root, venv, ".deps-ok")
    h = hashlib.sha256(open(req, "rb").read() + sys.version.encode()).hexdigest()
    open(marker, "w").write(h)
    def chk():
        assert os.path.isfile(py) and open(marker).read() == hashlib.sha256(open(req, "rb").read() + sys.version.encode()).hexdigest()
    print(venv, "marker-file hash check (in-process):", med(chk))
