"""Rename / whitespace-only / binary / --file paths: not present in the 40 real commits, so tested synthetically. Also source breakdown by extension."""
import collections, os, subprocess, sys
from diffreader import render, split
sys.stdout.reconfigure(encoding="utf-8")
D = "\n".join([
 "diff --git a/Assets/A.cs b/Assets/Sub/A.cs", "similarity index 100%", "rename from Assets/A.cs", "rename to Assets/Sub/A.cs",
 "diff --git a/Assets/B.cs b/Assets/B.cs", "index 111..222 100644", "--- a/Assets/B.cs", "+++ b/Assets/B.cs",
 "@@ -10,7 +10,7 @@ class B", " ctx1", " ctx2", " ctx3", "-    int x=1;", "+\tint x = 1;\r", " ctx4", " ctx5", " ctx6",
 "@@ -40,6 +40,7 @@ class B", " c1", " c2", " c3", "+real();", " c4", " c5", " c6",
 "diff --git a/Assets/C.cs b/Assets/C.cs", "index 111..222 100644", "--- a/Assets/C.cs", "+++ b/Assets/C.cs",
 "@@ -1,2 +1,2 @@", "-a ", "+a", " b",
 "diff --git a/x.png b/x.png", "index 1..2 100644", "Binary files a/x.png and b/x.png differ",
 "diff --git a/Assets/D.cs b/Assets/E.cs", "similarity index 90%", "rename from Assets/D.cs", "rename to Assets/E.cs", "index 1..2 100644",
 "--- a/Assets/D.cs", "+++ b/Assets/E.cs", "@@ -5,3 +5,3 @@", " k", "-old", "+new", " k2", ""])
out, st = render(D, 1)
print(out)
print("--file x.png ->", render(D, None, file="x.png")[0].strip().replace("\n", " | "))
if "--ext" in sys.argv:
    REPO = os.environ.get("SPIKE_UNITY_PROJECT", "").rstrip("/") + "/"
    agg = collections.Counter(); n = collections.Counter(); dele = collections.Counter()
    for h in subprocess.run(["git", "--no-optional-locks", "-C", REPO, "log", "-40", "--format=%H"], capture_output=True).stdout.decode().split():
        raw = subprocess.run(["git", "--no-optional-locks", "-C", REPO, "show", h], capture_output=True).stdout.decode("utf-8", "replace")
        for f in split(raw)[1]:
            if f.category == "source":
                e = os.path.splitext(f.path)[1] or "(none)"
                agg[e] += f.raw_chars; n[e] += 1
                if f.status == "D": dele[e] += f.raw_chars
    for e, v in agg.most_common(8): print(f"{e:8} files={n[e]:4} raw_chars={v:8} deleted-file share={dele[e]/v:.0%}")
