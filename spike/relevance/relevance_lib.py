"""Relevance spike: search + cheap LLM-free features for a "prior session" hit.

Uses the index built by session_index.py (copy in this folder, DB in index_tmp/rel.db).
"""
import math, re, sqlite3, unicodedata, json, os
from pathlib import Path

DB = Path(__file__).resolve().parent / "index_tmp" / "rel.db"

STOP = set("""
der die das und oder ist sind ein eine einen einem einer eines mit von fuer fur auf den dem des nicht auch wie was wir ich du es im in zu
bitte mach mal noch dann wenn soll kann aber als also am an auch aus bei bin bis da dass damit dann dort durch er sie ihr ihm ihn ihre
euch uns unser mein meine dein deine sein seine kein keine keinen hat habe haben hatte hatten wird werden wurde wurden worden war waren
waere ware sei seid man mehr nur schon sehr so ueber uber um unter vom vor zum zur zwischen jetzt hier doch denn weil ob nach noch nun
oben unten immer wieder ja nein nee okay gut danke gerne dies diese dieser dieses diesen diesem jede jeder jedes alle alles allem allen
etwas nichts viel viele wenig ganz gar genau einfach eigentlich vielleicht irgendwie halt eben mir mich dir dich sich wo wann warum wieso
weshalb welche welcher welches wer wem wen muss musst muessen mussen sollte sollten koennte konnte konnen koennen kannst willst will wollen
moechte mochte machen macht gemacht mache geht gehen gibt geben kommt kommen sehen sieht siehe schau lass lasst tun tut dabei dazu davon
dafuer dafur daran darauf darin dadurch deshalb trotzdem sonst bzw etc usw ggf zb erst erstmal direkt gleich bereits beim ins ans aufs
ohne gegen waehrend wahrend sowie sodass somit jedoch zwar hin her mal neu neue neuen neuer neues andere anderen anderer anderes beide
the and for with that this are was you can not have from but a an of to is it on at by be as or if we i me my our your its they them their
there here then than so do does did done has had will would should could may might must shall been being were what which who whom whose
when where why how all any both each few more most other some such no nor only own same too very just also into out up down over under
again further once about above after before between through during against these those am he she his her him us let lets get got make
made use used using need needs want wants like please thanks thank yes yeah ok now still already one two new see look try
""".split())

MAX_DF_SHARE = 0.05   # terms in more than 5 % of all chunks count as non-informative
MAX_TERMS = 12

_tok = re.compile(r"[0-9A-Za-z_À-ɏͰ-ϿЀ-ӿ]+")
_raw = re.compile(r"[0-9A-Za-z_À-ɏ][0-9A-Za-z_À-ɏ.\-/\\:]*[0-9A-Za-z_À-ɏ]|[0-9A-Za-z_À-ɏ]")
_file_ext = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,5}$")


_IMG = ("png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "ico")
_boiler = re.compile(r"Note: the following image file is larger than.*?(?:before answering:|$)|\(image, included in this message\)|"
                     r"\((?:image|file|pdf)[^)]{0,40}\)|Attached files:|Files attached:|\[Image #\d+\]|\[Pasted text[^\]]*\]", re.S)
_S = "[" + chr(92) * 2 + "/]"          # character class: backslash or slash
_NQ = "[^" + chr(34) + chr(10) + "]"
_qpath = re.compile("@?" + chr(34) + "([A-Za-z]:" + _S + _NQ + "{1,300}|" + _NQ + "*" + _S + _NQ + "{1,300})" + chr(34))
_W = "[0-9A-Za-z_.()+~$%-]"
_path = re.compile("@?(?:[A-Za-z]:)?(?:" + _S + "{1,2}" + _W + "+){2,}" + _S + "?|@?[A-Za-z]:" + _S + _W + "*|@?(?:[0-9A-Za-z_.-]+" + _S + "){2,}[0-9A-Za-z_.-]*")
_url = re.compile("https?://([^ ]+)")
_datenum = re.compile("(?<![0-9A-Za-z_])(?:20[0-9][0-9]|[0-9]{7,})(?![0-9A-Za-z_])")
_pastename = re.compile("(paste|screenshot|image|img)[-_ ]?[0-9]", re.I)
_broken = re.compile("[^ ]*" + chr(0xfffd) + "[^ ]*")
_lineref = re.compile("#L[0-9]+(?:-L?[0-9]+)?")


def _base(m):
    p = m.group(1) if m.lastindex else m.group(0)
    b = re.split(_S, p.rstrip(chr(92) + "/"))[-1]
    ext = b.rsplit(".", 1)[-1].lower() if "." in b else ""
    if ext in _IMG or _pastename.match(b): return " "
    return " " + b + " "


def clean(text):
    """Removes attachment boilerplate, pasted-image paths and directory parts of paths (keeps the file name)."""
    text = _boiler.sub(" ", text)
    text = _broken.sub(" ", text)      # words damaged by a lost encoding (U+FFFD)
    text = _url.sub(lambda m: " " + re.sub(_S, " ", m.group(1)) + " ", text)
    text = _qpath.sub(_base, text)
    text = _path.sub(_base, text)
    text = _lineref.sub(" ", text)
    return _datenum.sub(" ", text)


def fold(s):
    s = unicodedata.normalize("NFKD", s.lower())
    return "".join(ch for ch in s if not unicodedata.combining(ch))


def tokens(text):
    """Approximates the FTS5 unicode61 tokenizer (tokenchars '_', diacritics removed)."""
    return _tok.findall(fold(text))


def ident_like(raw):
    """CamelCase, snake_case, letters+digits, dotted name / file name with extension, error-code-like."""
    if "_" in raw.strip("_"): return True
    if re.search(r"[a-z][A-Z]", raw) or re.search(r"[A-Z]{2,}[a-z]", raw): return True
    if re.search(r"[A-Za-z]", raw) and re.search(r"\d", raw): return True
    if _file_ext.search(raw) and len(raw) > 4 and "/" not in raw[-6:]: return True
    if re.search(r"[A-Za-z0-9]\.[A-Za-z]", raw): return True
    if "/" in raw or "\\" in raw: return True
    return False


class Engine:
    def __init__(self, db=DB):
        self.c = sqlite3.connect(db)
        self.c.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunk_v USING fts5vocab(chunk, row)")
        self.n = self.c.execute("SELECT count(*) FROM chunk").fetchone()[0]
        self._df = {}
        self.sess = {r[0]: r[1:] for r in self.c.execute("SELECT id, cwd, first_ts, first_prompt, files FROM session")}

    def df(self, term):
        d = self._df.get(term)
        if d is None:
            r = self.c.execute("SELECT doc FROM chunk_v WHERE term = ?", (term,)).fetchone()
            d = self._df[term] = r[0] if r else 0
        return d

    def idf(self, term):
        d = self.df(term)
        return math.log((self.n - d + 0.5) / (d + 0.5) + 1.0)

    def analyse(self, prompt):
        """-> dict(all_terms, terms (query terms), idents, seq (folded token sequence))"""
        idents = set()
        prompt = clean(prompt)
        for raw in _raw.findall(prompt):
            if ident_like(raw):
                for t in tokens(raw):
                    if len(t) >= 3: idents.add(t)
        seq = tokens(prompt)
        cand = []
        for t in dict.fromkeys(seq):
            if len(t) < 3 or t in STOP: continue
            if t.isdigit() and len(t) < 4: continue
            cand.append(t)
        info = [t for t in cand if 0 < self.df(t) <= MAX_DF_SHARE * self.n]
        unknown = [t for t in cand if self.df(t) == 0]
        info.sort(key=lambda t: self.df(t))
        return {"cand": cand, "terms": info[:MAX_TERMS], "n_info": len(info), "n_unknown": len(unknown), "idents": idents, "seq": seq}

    def search(self, prompt, cwd=None, before_ts=None, exclude=(), limit_rows=300):
        """Top hit + features. `exclude` = set of session ids that must not match (own session / its forks)."""
        a = self.analyse(prompt)
        f = {"n_prompt_tokens": len(a["seq"]), "n_cand": len(a["cand"]), "n_terms": len(a["terms"]),
             "n_unknown": a["n_unknown"], "n_ident_q": len([t for t in a["terms"] if t in a["idents"]])}
        terms = a["terms"]
        if not terms:
            return None, f
        q = " OR ".join('"%s"' % t for t in terms)
        sql = "SELECT rowid, session, bm25(chunk) AS score, ts, role FROM chunk WHERE chunk MATCH ?"
        args = [q]
        if before_ts:
            sql += " AND ts < ?"; args.append(before_ts)
        sql += " ORDER BY score LIMIT ?"; args.append(limit_rows)
        rows = [r for r in self.c.execute(sql, args) if r[1] not in exclude]
        if not rows:
            return None, f
        per = {}
        for r in rows:
            per.setdefault(r[1], []).append(r)
        order = sorted(per, key=lambda s: per[s][0][2])
        best = per[order[0]]
        rowid, sid, score, ts, role = best[0]
        text = self.c.execute("SELECT text FROM chunk WHERE rowid = ?", (rowid,)).fetchone()[0]
        ctoks = tokens(text); cset = set(ctoks)
        matched = [t for t in terms if t in cset]
        idfs = {t: self.idf(t) for t in terms}
        sum_q = sum(idfs.values())
        sum_m = sum(idfs[t] for t in matched)
        # bigrams: adjacent prompt tokens (>=3 chars, at least one query term) adjacent in the chunk
        tset = set(terms)
        pairs = {(x, y) for x, y in zip(a["seq"], a["seq"][1:]) if len(x) >= 3 and len(y) >= 3 and (x in tset or y in tset)
                 and not (x in STOP and y in STOP)}
        cpairs = set(zip(ctoks, ctoks[1:]))
        bi = len(pairs & cpairs)
        # session level: distinct terms over the session's top-3 chunks
        top3 = best[:3]
        sess_terms = set(matched)
        for r in top3[1:]:
            t2 = set(tokens(self.c.execute("SELECT text FROM chunk WHERE rowid = ?", (r[0],)).fetchone()[0]))
            sess_terms |= {t for t in terms if t in t2}
        scwd, sfirst_ts, sfirst_prompt, sfiles = self.sess.get(sid, (None, None, None, "[]"))
        # prompt identifiers that occur in the names of files edited in the hit session
        fnames = set()
        for p in json.loads(sfiles or "[]"):
            fnames |= set(tokens(os.path.basename(p.replace("\\", "/"))))
        fp_terms = set(tokens(sfirst_prompt or ""))
        second = per[order[1]][0][2] if len(order) > 1 else 0.0
        f.update({
            "bm25": score, "bm25_per_term": score / len(terms),
            "n_match": len(matched), "share_match": len(matched) / len(terms),
            "idf_sum": sum_m, "idf_max": max((idfs[t] for t in matched), default=0.0), "idf_share": sum_m / sum_q if sum_q else 0.0,
            "idf_sum_q": sum_q,
            "n_ident_match": len([t for t in matched if t in a["idents"]]),
            "n_rare_match": len([t for t in matched if self.df(t) <= 0.002 * self.n]),
            "bigrams": bi, "n_pairs": len(pairs),
            "same_project": int(bool(cwd) and bool(scwd) and cwd.lower().rstrip("\\/") == scwd.lower().rstrip("\\/")),
            "sess_chunks": len(best), "sess_top3": sum(r[2] for r in top3),
            "sess_n_match": len(sess_terms), "sess_share_match": len(sess_terms) / len(terms),
            "gap2": second - score, "ratio2": (second / score) if score else 0.0, "n_sessions": len(order),
            "file_match": len(fnames & a["idents"]), "firstprompt_match": len(fp_terms & tset),
            "hit_role_user": int(role == "user"), "chunk_len": len(ctoks),
        })
        hit = {"session": sid, "rowid": rowid, "ts": ts, "role": role, "text": text, "matched": matched, "terms": terms}
        return hit, f
