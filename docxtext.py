# -*- coding: utf-8 -*-
"""
استيراد ملفات Word (docx) مباشرة من بنيتها الداخلية:
  - النص كما هو (مع التشكيل) دون OCR
  - العناوين من أنماط Word (العنوان 1، 2…) أو من الحجم/الغلظ/التوسيط والكلمات المفتاحية
  - الهوامش الحقيقية (footnotes.xml) مربوطة بمواضعها
  - الصفحات من فواصل الصفحات التي حفظها Word، أو تقسيم تقريبي إن لم توجد
"""
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter

import arabic as A
import structure as S

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MC_FALLBACK = "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback"
PAGE = "\f"
CHARS_PER_PAGE = 1800


def _val(el, tag, attr="val"):
    if el is None:
        return None
    x = el.find(W + tag)
    return x.get(W + attr) if x is not None else None


def _on(el, tag):
    """خاصية تشغيل/إيقاف مثل <w:b/> أو <w:b w:val="0"/>."""
    if el is None:
        return None
    x = el.find(W + tag)
    if x is None:
        return None
    v = x.get(W + "val")
    return v not in ("0", "false", "off")


def _read(z, name):
    try:
        return ET.fromstring(z.read(name))
    except KeyError:
        return None


class Styles:
    def __init__(self, root):
        self.s = {}
        self.default_size = 11.0
        if root is None:
            return
        dd = root.find(f"{W}docDefaults/{W}rPrDefault/{W}rPr")
        sz = _val(dd, "sz") or _val(dd, "szCs")
        if sz:
            self.default_size = int(sz) / 2
        self.default_para = None
        for st in root.findall(W + "style"):
            sid = st.get(W + "styleId")
            if st.get(W + "type") == "paragraph" and st.get(W + "default") in ("1", "true"):
                self.default_para = sid
            name = (_val(st, "name") or sid or "")
            ppr, rpr = st.find(W + "pPr"), st.find(W + "rPr")
            self.s[sid] = {
                "name": name, "based": _val(st, "basedOn"),
                "outline": _val(ppr, "outlineLvl"),
                "size": (_val(rpr, "szCs") or _val(rpr, "sz")),
                "bold": _on(rpr, "bCs") if _on(rpr, "bCs") is not None else _on(rpr, "b"),
                "jc": _val(ppr, "jc"),
            }

    def get(self, sid, key):
        seen = 0
        while sid and sid in self.s and seen < 10:
            v = self.s[sid].get(key)
            if v is not None:
                return v
            sid = self.s[sid].get("based")
            seen += 1
        return None

    def heading_level(self, sid):
        """مستوى العنوان من النمط (0 = عنوان 1)."""
        if not sid:
            return None
        ol = self.get(sid, "outline")
        if ol is not None and ol.isdigit() and int(ol) < 9:
            return int(ol)
        name = (self.s.get(sid, {}).get("name") or sid).lower()
        m = re.match(r"^(?:heading|عنوان|titre|überschrift)\s*(\d)$", name.strip())
        if m:
            return int(m.group(1)) - 1
        if name.strip() in ("title", "العنوان"):
            return 0
        return None


def _footnotes(z):
    root = _read(z, "word/footnotes.xml")
    out = {}
    if root is None:
        return out
    for fn in root.findall(W + "footnote"):
        if fn.get(W + "type") in ("separator", "continuationSeparator", "continuationNotice"):
            continue
        fid = fn.get(W + "id")
        parts = []
        for p in fn.iter(W + "p"):
            parts.append("".join(t.text or "" for t in p.iter(W + "t")))
        out[fid] = re.sub(r"\s+", " ", " ".join(parts)).strip()
    return out


def _restart_each_page(z):
    root = _read(z, "word/settings.xml")
    if root is None:
        return False
    fp = root.find(W + "footnotePr")
    return _val(fp, "numRestart") == "eachPage"


def _iter_body(body):
    """الفقرات بالترتيب، بما فيها فقرات الجداول."""
    for el in body:
        if el.tag == W + "p":
            yield el
        elif el.tag == W + "tbl":
            for p in el.iter(W + "p"):
                yield p
        elif el.tag == W + "sdt":
            for p in el.iter(W + "p"):
                yield p


def _para_items(p, use_rendered):
    """يعيد قائمة عناصر: نص، أو PAGE، أو ("fn", id) — مع تجاهل نسخ Fallback المكررة."""
    items = []
    skip = set()
    for fb in p.iter(MC_FALLBACK):
        for d in fb.iter():
            skip.add(id(d))
    for el in p.iter():
        if id(el) in skip:
            continue
        tag = el.tag
        if tag == W + "t":
            items.append(el.text or "")
        elif tag == W + "tab":
            items.append(" ")
        elif tag == W + "br":
            items.append(PAGE if el.get(W + "type") == "page" else " ")
        elif tag == W + "lastRenderedPageBreak" and use_rendered:
            items.append(PAGE)
        elif tag == W + "footnoteReference":
            items.append(("fn", el.get(W + "id")))
        elif tag == W + "noBreakHyphen":
            items.append("-")
    return items


def extract(path):
    with zipfile.ZipFile(path) as z:
        doc = _read(z, "word/document.xml")
        if doc is None:
            raise ValueError("ملف Word غير صالح")
        styles = Styles(_read(z, "word/styles.xml"))
        fns = _footnotes(z)
        restart = _restart_each_page(z)
        core = _read(z, "docProps/core.xml")
    body = doc.find(W + "body")
    rendered = sum(1 for _ in body.iter(W + "lastRenderedPageBreak"))
    use_rendered = rendered >= 2

    # ---------- الفقرات
    paras = []
    for p in _iter_body(body):
        ppr = p.find(W + "pPr")
        sid = _val(ppr, "pStyle") or styles.default_para
        if ppr is not None and _on(ppr, "pageBreakBefore"):
            paras.append({"page": True})
        items = _para_items(p, use_rendered)
        # الحجم والغلظ
        sizes, bolds, nchar = Counter(), [], 0
        for r in p.iter(W + "r"):
            rpr = r.find(W + "rPr")
            txt = "".join(t.text or "" for t in r.findall(W + "t"))
            if not txt.strip():
                continue
            sz = _val(rpr, "szCs") or _val(rpr, "sz") or styles.get(sid, "size")
            size = int(sz) / 2 if sz else styles.default_size
            sizes[size] += len(txt)
            b = _on(rpr, "bCs")
            if b is None:
                b = _on(rpr, "b")
            if b is None:
                b = bool(styles.get(sid, "bold"))
            bolds.append((b, len(txt)))
            nchar += len(txt)
        size = sizes.most_common(1)[0][0] if sizes else styles.default_size
        bold = nchar > 0 and sum(n for b, n in bolds if b) > nchar * 0.7
        jc = _val(ppr, "jc") or styles.get(sid, "jc")
        lvl = _val(ppr, "outlineLvl")
        level = int(lvl) if lvl and lvl.isdigit() and int(lvl) < 9 else styles.heading_level(sid)
        paras.append({"items": items, "size": size, "bold": bold, "center": jc == "center", "level": level, "nchar": nchar})
        sect = ppr.find(W + "sectPr") if ppr is not None else None
        if sect is not None and _val(sect, "type") in (None, "nextPage", "oddPage", "evenPage") and not use_rendered:
            paras.append({"page": True})

    # ---------- حجم المتن
    sc = Counter()
    for p in paras:
        if not p.get("page") and p["nchar"]:
            sc[p["size"]] += p["nchar"]
    bsize = sc.most_common(1)[0][0] if sc else styles.default_size

    # ---------- تقسيم الصفحات
    pages = [{"lines": [], "fns": [], "heads": []}]
    fn_counter = 0
    chars_on_page = 0

    def new_page():
        nonlocal chars_on_page, fn_counter
        pages.append({"lines": [], "fns": [], "heads": []})
        chars_on_page = 0
        if restart:
            fn_counter = 0

    for p in paras:
        if p.get("page"):
            if pages[-1]["lines"]:
                new_page()
            continue
        segs = [[]]
        for it in p["items"]:
            if it == PAGE:
                segs.append(PAGE)
                segs.append([])
            else:
                segs[-1].append(it)
        first_seg = True
        for seg in segs:
            if seg == PAGE:
                if pages[-1]["lines"]:
                    new_page()
                continue
            buf = []
            for it in seg:
                if isinstance(it, tuple):
                    fn_counter += 1
                    buf.append(f"({A.to_arabic_digits(fn_counter)})")
                    pages[-1]["fns"].append({"n": fn_counter, "text": fns.get(it[1], "")})
                else:
                    buf.append(it)
            text = re.sub(r"\s+", " ", "".join(buf)).strip()
            if not text:
                continue
            is_head = False
            title_like = len(text) <= 120 and "(" not in text[-4:]
            if first_seg and p["level"] is not None and title_like:
                is_head = True
                kind, lv = S.heading_kind(text)
                level = lv if kind else min(7, p["level"] + 1)
                kind = kind or "عنوان"
            elif first_seg and title_like and len(text) <= 90:
                kind, lv = S.heading_kind(text)
                big = p["size"] >= bsize * 1.15
                if (kind and (len(text.split()) <= 12)) or ((big or (p["bold"] and p["center"])) and S.plausible_heading(text, None, False)):
                    is_head = True
                    level = lv if kind else None
                    kind = kind or "عنوان"
            if is_head:
                pages[-1]["lines"].append("## " + text)
                pages[-1]["heads"].append({"title": text, "kind": kind, "level": level, "size": p["size"]})
            else:
                pages[-1]["lines"].append(text)
            chars_on_page += len(text)
            first_seg = False
        # فقرة طويلة جداً بلا فواصل صفحات: قسّمها على عدة صفحات عند حدود الكلمات
        if not use_rendered and pages[-1]["lines"] and len(pages[-1]["lines"][-1]) > CHARS_PER_PAGE * 1.4:
            long = pages[-1]["lines"].pop()
            chunks, cur = [], ""
            for w in long.split(" "):
                if len(cur) + len(w) + 1 > CHARS_PER_PAGE and cur:
                    chunks.append(cur)
                    cur = w
                else:
                    cur = (cur + " " + w).strip()
            if cur:
                chunks.append(cur)
            for k, ch in enumerate(chunks):
                if k > 0:
                    new_page()
                pages[-1]["lines"].append(ch)
                chars_on_page = len(ch)
        if not use_rendered and chars_on_page >= CHARS_PER_PAGE:
            new_page()
    if not pages[-1]["lines"] and len(pages) > 1:
        pages.pop()

    # مستويات العناوين غير المعرّفة: حسب الحجم
    hs = sorted({round(h["size"]) for pg in pages for h in pg["heads"] if h["level"] is None}, reverse=True)
    rank = {s: i for i, s in enumerate(hs)}
    for pg in pages:
        for h in pg["heads"]:
            if h["level"] is None:
                h["level"] = min(7, 2 + rank.get(round(h["size"]), 3))

    results, toc = [], []
    for i, pg in enumerate(pages):
        results.append({"text": "\n".join(pg["lines"]), "footnotes": pg["fns"], "printed": i + 1,
                        "printed_guess": not use_rendered, "headings": pg["heads"], "reason": ""})
        for h in pg["heads"]:
            toc.append({"title": h["title"], "level": h["level"], "kind": h["kind"], "page": i, "source": "docx"})

    meta = {}
    if core is not None:
        for el in core:
            tag = el.tag.split("}")[-1]
            if tag in ("title", "creator") and (el.text or "").strip():
                meta[tag] = el.text.strip()
    first_text = " ".join(" ".join(pg["lines"][:10]) for pg in pages[:4])
    return {"results": results, "toc": toc, "meta": meta, "first_text": first_text, "bsize": bsize,
            "paged_by_word": use_rendered, "n": len(results)}
