"""helper: ctl.py health | listeners | kill | ping"""
import http.client, json, subprocess, sys, time
P = 47812


def get(path="/health"):
    try:
        c = http.client.HTTPConnection("127.0.0.1", P, timeout=1)
        c.request("GET", path)
        return json.loads(c.getresponse().read())
    except Exception as e:
        return f"{type(e).__name__}: {e}"


def listeners():
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    res = []
    for l in out.splitlines():
        p = l.split()
        if len(p) >= 5 and p[1].endswith(f":{P}") and p[2].endswith(":0"):
            res.append(p[4])
    return res


cmd = sys.argv[1]
if cmd == "health":
    print(get())
elif cmd == "ping":
    print(get("/ping"))
elif cmd == "listeners":
    print("listeners on", P, ":", listeners())
elif cmd == "kill":
    for pid in set(listeners()):
        r = subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True, text=True)
        print((r.stdout + r.stderr).strip())
    time.sleep(0.5)
    print("listeners after kill:", listeners())
