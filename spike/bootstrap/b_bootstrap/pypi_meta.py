"""PyPI metadata helpers (JSON API + HTTP range read of wheel central directory; no full downloads)."""
import io, json, sys, urllib.request, zipfile
UA = {"User-Agent": "pypi-meta-check/0.1"}
def meta(pkg, ver=None):
    url = f"https://pypi.org/pypi/{pkg}/json" if not ver else f"https://pypi.org/pypi/{pkg}/{ver}/json"
    return json.load(urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30))
class HttpFile(io.RawIOBase):
    def __init__(s, url):
        s.url, s.pos = url, 0
        r = urllib.request.urlopen(urllib.request.Request(url, method="HEAD", headers=UA), timeout=30)
        s.size = int(r.headers["Content-Length"])
    def seekable(s): return True
    def readable(s): return True
    def tell(s): return s.pos
    def seek(s, off, wh=0):
        s.pos = off if wh == 0 else s.pos + off if wh == 1 else s.size + off
        return s.pos
    def read(s, n=-1):
        if n < 0: n = s.size - s.pos
        if n == 0 or s.pos >= s.size: return b""
        h = dict(UA, Range=f"bytes={s.pos}-{min(s.pos+n, s.size)-1}")
        d = urllib.request.urlopen(urllib.request.Request(s.url, headers=h), timeout=60).read()
        s.pos += len(d); return d
    def readinto(s, b):
        d = s.read(len(b)); b[:len(d)] = d; return len(d)
def wheel_names(url):
    return [(i.filename, i.file_size) for i in zipfile.ZipFile(io.BufferedReader(HttpFile(url), 1 << 16)).infolist()]
if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "matrix":
        for pkg in sys.argv[2:]:
            name, _, ver = pkg.partition("==")
            m = meta(name, ver or None)
            files = [f["filename"] for f in m["urls"]]
            win = [f for f in files if "win_amd64" in f]
            pure = [f for f in files if f.endswith("none-any.whl")]
            row = {}
            for py in ("311", "312", "313", "314"):
                hit = [f for f in win if f"cp{py}-" in f] or [f for f in win if "abi3" in f and int(f.split("-")[2].split(".")[0][2:]) <= int(py)] or pure
                row[py] = hit[0] if hit else "NONE"
            print(f"{name} {m['info']['version']} requires_python={m['info']['requires_python']}")
            for k, v in row.items(): print(f"   cp{k}: {v}")
    elif cmd == "dlls":   # dlls <pkg> [ver] : list DLLs in win_amd64 wheels
        name = sys.argv[2]; ver = sys.argv[3] if len(sys.argv) > 3 else None
        m = meta(name, ver)
        wheels = [f for f in m["urls"] if "win_amd64" in f["filename"]]
        print(f"{name} {m['info']['version']}: {len(wheels)} win_amd64 wheels")
        for f in wheels[-1:]:
            print("  ", f["filename"], f["size"])
            for n, sz in wheel_names(f["url"]):
                if n.lower().endswith((".dll", ".pyd")) and ("ssl" in n.lower() or "crypto" in n.lower() or name == "ladybug" or "lbug" in n.lower()):
                    print("      ", n, sz)
    elif cmd == "versions":
        m = meta(sys.argv[2])
        vs = list(m["releases"].keys())
        print(vs[-25:])
