"""Phase 0: Prototyp fuer den Such-Index ueber lokale Verlaeufe (SQLite FTS5 aus der Standardbibliothek).

Im Index stehen nur Prompts des Nutzers und Antworttexte des Modells, jeweils mit Datei und Byte-Position.
Tool-Ausgaben werden nicht indexiert.
"""
import json, re, sqlite3, sys, time
from pathlib import Path
from relevance_lib import clean

ROOT = Path.home() / ".claude" / "projects"
DB = Path(__file__).resolve().parent / "index_tmp" / "rel.db"
STOP = set("der die das und oder ist sind ein eine einen mit von fuer für auf den dem des nicht auch wie was wir ich du es im in zu the and for with that this are was you can not have from but bitte mach mal noch dann wenn soll kann".split())

TAGS = re.compile(r"<(system-reminder|ide_opened_file|ide_selection|ide_diagnostics|local-command-stdout|local-command-stderr|local-command-caveat)>.*?</\1>", re.S)
JUNK = ("<system-reminder>", "<local-command", "<command-name>", "<command-message>", "<task-notification>", "[Request interrupted",
        "This session is being continued", "[System]", "Caveat: The messages below", "<bash-input>", "<bash-stdout>", "<user-prompt-submit-hook>")

def connect():
    DB.parent.mkdir(exist_ok=True)
    c = sqlite3.connect(DB)
    c.executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS session(id TEXT PRIMARY KEY, file TEXT, cwd TEXT, first_ts TEXT, last_ts TEXT,
        first_prompt TEXT, files TEXT, size INTEGER, mtime REAL);
    CREATE VIRTUAL TABLE IF NOT EXISTS chunk USING fts5(text, session UNINDEXED, role UNINDEXED, ts UNINDEXED,
        pos UNINDEXED, tokenize="unicode61 tokenchars '_'");
    """)
    return c

def texts(d):
    m = d.get("message"); c = m.get("content") if isinstance(m, dict) else None
    if isinstance(c, str): yield c
    elif isinstance(c, list):
        for b in c:
            if isinstance(b, dict) and b.get("type") == "text": yield b.get("text", "")

def index_file(c, p):
    sid = p.stem; first_ts = last_ts = cwd = first_prompt = None; files = []; rows = []
    with p.open("rb") as f:
        while True:
            pos = f.tell(); raw = f.readline()
            if not raw: break
            if b'"type":"user"' not in raw and b'"type":"assistant"' not in raw: continue
            try: d = json.loads(raw)
            except Exception: continue
            t = d.get("type")
            if t not in ("user", "assistant") or d.get("isSidechain") or d.get("isMeta"): continue
            # verschaerft: keine Zusammenfassungen, Task-Meldungen, Peer-/System-Zeilen
            if d.get("isCompactSummary") or d.get("isVisibleInTranscriptOnly") or d.get("promptSource") == "system": continue
            o = d.get("origin")
            if t == "user" and isinstance(o, dict) and o.get("kind") not in (None, "human"): continue
            ts = d.get("timestamp"); first_ts = first_ts or ts; last_ts = ts or last_ts; cwd = cwd or d.get("cwd")
            if t == "assistant":
                for b in (d.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                        fp = (b.get("input") or {}).get("file_path")
                        if fp and fp not in files: files.append(fp)
            for txt in texts(d):
                if t == "user":
                    txt = clean(TAGS.sub(" ", txt))   # Anhang-Floskeln und Verzeichnisanteile von Pfaden entfernen
                txt = txt.strip()
                if len(txt) < 3 or txt.startswith(JUNK): continue
                if t == "user" and first_prompt is None: first_prompt = txt[:300]
                rows.append((txt[:4000], sid, t, ts, pos))
    if not rows: return 0
    st = p.stat()
    c.execute("DELETE FROM chunk WHERE session=?", (sid,))
    c.executemany("INSERT INTO chunk(text, session, role, ts, pos) VALUES (?,?,?,?,?)", rows)
    c.execute("INSERT OR REPLACE INTO session VALUES (?,?,?,?,?,?,?,?,?)",
              (sid, str(p), cwd, first_ts, last_ts, first_prompt, json.dumps(files[-20:]), st.st_size, st.st_mtime))
    return len(rows)

def build(full=False):
    c = connect()
    if full: c.execute("DELETE FROM chunk"); c.execute("DELETE FROM session"); c.commit()
    known = {r[0]: (r[1], r[2]) for r in c.execute("SELECT file, size, mtime FROM session")}
    n = files = skipped = 0
    for p in ROOT.glob("*/*.jsonl"):
        st = p.stat()
        if known.get(str(p)) == (st.st_size, st.st_mtime): skipped += 1; continue
        n += index_file(c, p); files += 1
    c.commit()
    return files, skipped, n

def query_terms(prompt):
    words = [w for w in re.findall(r"[\w]{3,}", prompt.lower()) if w not in STOP]
    return list(dict.fromkeys(words))[:12]

def search(c, prompt, cwd=None, exclude=None, limit=3):
    terms = query_terms(prompt)
    if not terms: return []
    q = " OR ".join('"%s"' % t.replace('"', "") for t in terms)
    sql = """SELECT chunk.session, bm25(chunk) AS score, chunk.ts, chunk.role, chunk.pos, snippet(chunk, 0, '', '', ' … ', 24),
                    s.cwd, s.first_prompt, s.files
             FROM chunk JOIN session s ON s.id = chunk.session
             WHERE chunk MATCH ? AND (? IS NULL OR s.cwd = ?) AND (? IS NULL OR chunk.session != ?)
             ORDER BY score LIMIT 40"""
    best = {}
    for r in c.execute(sql, (q, cwd, cwd, exclude, exclude)):
        if r[0] not in best: best[r[0]] = r
        if len(best) >= limit: break
    return list(best.values())

if __name__ == "__main__":
    if sys.argv[1:] in (["build"], ["rebuild"]):
        t = time.perf_counter(); r = build(sys.argv[1] == "rebuild")
        print("indexiert: %d Dateien, uebersprungen: %d, Abschnitte: %d in %.1f s" % (*r, time.perf_counter() - t))
        c = connect()
        print("Sessions:", c.execute("SELECT count(*) FROM session").fetchone()[0], "| Abschnitte:", c.execute("SELECT count(*) FROM chunk").fetchone()[0],
              "| Index-Groesse: %.1f MB" % (sum(f.stat().st_size for f in DB.parent.iterdir() if f.name.startswith(DB.name)) / 1e6))
    else:
        c = connect()
        prompts = sys.argv[1:] or ["Unity Addressables Build schlaegt fehl mit Fehler", "Plugin fuer Aufgaben-Tags", "NullReferenceException DoorController",
                                   "wie war das mit dem Docker Compose Volume fuer die Datenbank", "ja", "git rebase konflikt"]
        top_cwd = c.execute("SELECT cwd FROM session GROUP BY cwd ORDER BY count(*) DESC LIMIT 1").fetchone()[0]
        for pr in prompts:
            for label, cwd in (("alle Projekte", None), ("ein Projekt", top_cwd)):
                ts = []
                for _ in range(20):
                    t = time.perf_counter(); res = search(c, pr, cwd); ts.append((time.perf_counter() - t) * 1000)
                ts.sort()
                print("%-62s %-14s Treffer %d | Median %.1f ms, max %.1f ms | bester Score %s" % (pr[:60], label, len(res), ts[10], ts[-1], ("%.1f" % res[0][1]) if res else "-"))
