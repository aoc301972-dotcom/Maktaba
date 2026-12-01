# -*- coding: utf-8 -*-
"""
البحث المتقدم: كلمات، عبارة مطابقة، جذور، بداية الكلمة، تقارب، استبعاد،
مع التصفية بالمؤلف والعلم والموضوع والكتب، وإرجاع التوثيق ومسار العناوين.
"""
import json
import re

import arabic as A

MODES = ("all", "any", "phrase", "root", "prefix", "near")


def _q(tok):
    return '"' + tok.replace('"', "") + '"'


def build_query(text, mode="all", scope="both", exclude="", near=10):
    words = [w for w in A.tokens(A.normalize(text)) if w]
    if not words:
        return None, []
    cols = {"body": "body", "notes": "notes", "both": "{body notes}"}[scope]
    scols = {"body": "sbody", "notes": "snotes", "both": "{sbody snotes}"}[scope]

    def flex(w, star=""):
        """الكلمة كما هي، أو جذعها دون السوابق (و ف ب ك ل ال لل)."""
        st = A.light_stem(w)
        alts = [f"{cols}: {_q(w)}{star}", f"{scols}: {_q(w)}{star}"]
        if st != w:
            alts.append(f"{scols}: {_q(st)}{star}")
        return "(" + " OR ".join(alts) + ")"
    if mode == "root":
        roots = [A.root(w) for w in words]
        q = " AND ".join("roots:" + _q(r) for r in roots)
        hl = roots
    else:
        if mode == "phrase":
            core = _q(" ".join(words))
        elif mode == "any":
            core = None
            q = " OR ".join(flex(w) for w in words)
        elif mode == "prefix":
            core = None
            q = " AND ".join(flex(w, "*") for w in words)
        elif mode == "near" and len(words) > 1:
            core = "NEAR(" + " ".join(_q(w) for w in words) + f", {int(near)})"
        else:
            core = None
            q = " AND ".join(flex(w) for w in words)
        if core is not None:
            q = f"{cols}: ({core})"
        hl = words
    ex = [w for w in A.tokens(A.normalize(exclude or ""))]
    if ex:
        q = f"({q}) NOT ({cols}: ({' OR '.join(_q(w) for w in ex)}))" if mode != "root" else f"({q}) NOT ({' OR '.join(_q(w) for w in ex)})"
    return q, hl


def _filters(f):
    where, args = [], []
    if f.get("books"):
        ids = [int(x) for x in f["books"]]
        where.append(f"p.book_id IN ({','.join('?' * len(ids))})"); args += ids
    for k in ("author", "science", "topic"):
        if f.get(k):
            where.append(f"b.{k}=?"); args.append(f[k])
    if f.get("reviewed"):
        where.append("p.reviewed=1")
    return where, args


def highlight_original(text, terms, mode, max_len=260):
    """مقتطف من النص الأصلي (مع التشكيل) مع تمييز المطابقات."""
    plain = (text or "").replace("## ", "")
    if not terms:
        return plain[:max_len]
    spans = []
    for m in re.finditer(r"\S+", plain):
        w = m.group(0)
        nw = A.normalize(w)
        nw_letters = re.sub(r"[^\w]", "", nw)
        hit = False
        if mode == "root":
            hit = A.root(nw_letters) in terms if nw_letters else False
        elif mode == "phrase":
            hit = any(t in nw_letters for t in terms) and nw_letters != ""
        else:
            forms = A.stem_forms(nw_letters) if nw_letters else ()
            hit = any(nw_letters == t or any(f in (t, A.light_stem(t)) for f in forms) or (mode == "prefix" and any(f.startswith(A.light_stem(t)) for f in forms)) or nw_letters.startswith(t) or (len(t) > 2 and nw_letters.endswith(t)) or
                      (len(t) > 2 and re.fullmatch(r"(?:و|ف|ب|ك|ل|ال|وال|بال|فال|كال|لل)" + re.escape(t) + r"(?:ه|ها|هم|ات|ون|ين|ة)?", nw_letters))
                      for t in terms)
        if hit:
            spans.append((m.start(), m.end()))
    if not spans:
        return plain[:max_len]
    s0 = max(0, spans[0][0] - max_len // 2)
    s1 = min(len(plain), s0 + max_len)
    out, pos = [], s0
    for a, b in spans:
        if a < s0 or b > s1:
            continue
        out.append(plain[pos:a]); out.append("⁣[[" + plain[a:b] + "]]⁣"); pos = b
    out.append(plain[pos:s1])
    snippet = "".join(out).replace("\n", " ⁞ ")
    return ("…" if s0 > 0 else "") + snippet + ("…" if s1 < len(plain) else "")


def heading_path(db, book_id, volume, pidx):
    """مسار العناوين (الباب ‹ الفصل ‹ المبحث) حتى موضع الصفحة."""
    rows = db.q("SELECT level, title FROM toc WHERE book_id=? AND (volume<? OR (volume=? AND pidx<=?)) ORDER BY volume, pidx, ord",
                (book_id, volume or 1, volume or 1, pidx))
    stack = []
    for r in rows:
        while stack and stack[-1][0] >= r["level"]:
            stack.pop()
        stack.append((r["level"], r["title"]))
    return [t for _, t in stack][-4:]


def citation(b, p, multi_vol):
    parts = []
    if b.get("author"):
        parts.append(b["author"])
    parts.append(b["title"])
    if multi_vol and p.get("volume"):
        parts.append("ج" + A.to_arabic_digits(p["volume"]))
    pg = p.get("printed") or (p.get("pidx", 0) + 1)
    parts.append("ص" + A.to_arabic_digits(pg))
    return "، ".join(parts)


def search(db, text, mode="all", scope="both", exclude="", filters=None, limit=50, offset=0, near=10):
    q, terms = build_query(text, mode, scope, exclude, near)
    if not q:
        return {"total": 0, "results": [], "query": ""}
    where, args = _filters(filters or {})
    wsql = (" AND " + " AND ".join(where)) if where else ""
    base = f"FROM fts JOIN pages p ON p.id=fts.rowid JOIN books b ON b.id=p.book_id WHERE fts MATCH ?{wsql}"
    try:
        total = db.one(f"SELECT COUNT(*) c {base}", (q, *args))["c"]
        rows = db.q(f"SELECT p.id pid, p.book_id, p.volume, p.pidx, p.printed, p.text, p.footnotes, p.reviewed, p.method, "
                    f"b.title, b.author, b.science, bm25(fts, 10.0, 4.0, 2.0) score {base} ORDER BY score LIMIT ? OFFSET ?",
                    (q, *args, limit, offset))
    except Exception as e:
        return {"total": 0, "results": [], "query": q, "error": str(e)}
    multi = {}
    res = []
    for r in rows:
        bid = r["book_id"]
        if bid not in multi:
            multi[bid] = (db.one("SELECT COUNT(DISTINCT volume) c FROM files WHERE book_id=?", (bid,)) or {"c": 1})["c"] > 1
        snip = highlight_original(r["text"], terms, mode)
        in_notes = False
        if "[[" not in snip and r["footnotes"]:
            fn = json.loads(r["footnotes"] or "[]")
            ft = " ".join(f"({f.get('n') or ''}) {f.get('text', '')}" for f in fn)
            s2 = highlight_original(ft, terms, mode)
            if "[[" in s2:
                snip, in_notes = s2, True
        res.append({"pid": r["pid"], "book_id": bid, "title": r["title"], "author": r["author"], "science": r["science"],
                    "volume": r["volume"], "pidx": r["pidx"], "printed": r["printed"], "reviewed": r["reviewed"], "method": r["method"],
                    "snippet": snip, "in_notes": in_notes, "path": heading_path(db, bid, r["volume"], r["pidx"]),
                    "cite": citation(r, r, multi[bid])})
    return {"total": total, "results": res, "query": q, "terms": terms}
