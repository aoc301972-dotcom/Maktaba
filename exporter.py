# -*- coding: utf-8 -*-
"""التصدير: Word و TXT و JSON و PDF — للكتب كاملة أو لنتائج البحث."""
import json
import os
import re
import sys
import time

import arabic as A


# ------------------------------------------------------------------ جمع البيانات
def book_data(db, book_id, volumes=None, page_from=None, page_to=None):
    b = db.one("SELECT * FROM books WHERE id=?", (book_id,))
    if not b:
        raise ValueError("الكتاب غير موجود")
    where, args = ["book_id=?"], [book_id]
    if volumes:
        where.append(f"volume IN ({','.join('?' * len(volumes))})"); args += list(volumes)
    pages = db.q(f"SELECT * FROM pages WHERE {' AND '.join(where)} ORDER BY volume, pidx", tuple(args))
    if page_from is not None or page_to is not None:
        lo, hi = page_from or 0, page_to or 10 ** 9
        pages = [p for p in pages if lo <= (p["printed"] or p["pidx"] + 1) <= hi]
    for p in pages:
        p["footnotes"] = json.loads(p["footnotes"] or "[]")
    toc = db.q("SELECT volume, pidx, level, kind, title FROM toc WHERE book_id=? ORDER BY volume, pidx, ord", (book_id,))
    vols = sorted({p["volume"] for p in pages})
    return b, pages, toc, len(vols) > 1 or (db.one("SELECT COUNT(DISTINCT volume) c FROM files WHERE book_id=?", (book_id,)) or {"c": 1})["c"] > 1


def page_label(p, multi):
    pg = p.get("printed") or (p["pidx"] + 1)
    s = ("ج" + A.to_arabic_digits(p["volume"]) + " ") if multi else ""
    return s + "ص" + A.to_arabic_digits(pg)


def _plain(t):
    return (t or "").replace("## ", "")


# ------------------------------------------------------------------ TXT / JSON
def export_txt(db, book_id, path, opts=None):
    opts = opts or {}
    b, pages, toc, multi = book_data(db, book_id, opts.get("volumes"))
    out = [b["title"], b.get("author") or "", "=" * 40, ""]
    for p in pages:
        if opts.get("markers", True):
            out.append(f"[{page_label(p, multi)}]")
        for line in (p["text"] or "").split("\n"):
            out.append(("■ " + line[3:]) if line.startswith("## ") else line)
        if p["footnotes"] and opts.get("footnotes", True):
            out.append("ـــــــــــــ")
            for f in p["footnotes"]:
                out.append(f"({A.to_arabic_digits(f.get('n') or '')}) {f.get('text', '')}")
        out.append("")
    with open(path, "w", encoding="utf-8-sig") as fh:
        fh.write("\n".join(out))
    return path


def export_json(db, book_id, path, opts=None):
    opts = opts or {}
    b, pages, toc, multi = book_data(db, book_id, opts.get("volumes"))
    data = {"book": {k: b[k] for k in ("id", "title", "author", "author_death", "science", "topic", "tags", "muhaqqiq", "publisher", "edition")},
            "toc": toc,
            "pages": [{"volume": p["volume"], "page_index": p["pidx"] + 1, "printed": p["printed"], "citation": page_label(p, multi),
                       "text": p["text"], "footnotes": p["footnotes"], "method": p["method"], "reviewed": bool(p["reviewed"])} for p in pages],
            "exported": time.strftime("%Y-%m-%d %H:%M")}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    return path


# ------------------------------------------------------------------ Word
def _rtl_para(doc_or_cell, text="", style=None, size=None, bold=False, color=None, align="right", font="Noto Naskh Arabic"):
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    p = doc_or_cell.add_paragraph(style=style) if style else doc_or_cell.add_paragraph()
    p.alignment = {"right": WD_ALIGN_PARAGRAPH.RIGHT, "center": WD_ALIGN_PARAGRAPH.CENTER, "justify": WD_ALIGN_PARAGRAPH.JUSTIFY}[align]
    pPr = p._p.get_or_add_pPr()
    bidi = OxmlElement("w:bidi"); bidi.set(qn("w:val"), "1"); pPr.append(bidi)
    if text:
        _rtl_run(p, text, size, bold, color, font)
    return p


def _rtl_run(p, text, size=None, bold=False, color=None, font="Noto Naskh Arabic"):
    from docx.shared import Pt, RGBColor
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    r = p.add_run(text)
    r.bold = bold
    rPr = r._r.get_or_add_rPr()
    rt = OxmlElement("w:rtl"); rt.set(qn("w:val"), "1"); rPr.append(rt)
    fonts = rPr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts"); rPr.append(fonts)
    for a in ("w:cs", "w:ascii", "w:hAnsi"):
        fonts.set(qn(a), font)
    if bold:
        bcs = OxmlElement("w:bCs"); rPr.append(bcs)
    if size:
        r.font.size = Pt(size)
        szcs = OxmlElement("w:szCs"); szcs.set(qn("w:val"), str(int(size * 2))); rPr.append(szcs)
    if color:
        r.font.color.rgb = RGBColor(*color)
    return r


def _add_toc_field(doc):
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    p = doc.add_paragraph()
    r = p.add_run()
    for tag, attr in (("w:fldChar", "begin"), ("w:instrText", None), ("w:fldChar", "separate"), ("w:t", None), ("w:fldChar", "end")):
        e = OxmlElement(tag)
        if tag == "w:fldChar":
            e.set(qn("w:fldCharType"), attr)
        elif tag == "w:instrText":
            e.set(qn("xml:space"), "preserve"); e.text = 'TOC \\o "1-4" \\h \\z \\u'
        else:
            e.text = "انقر بالزر الأيمن هنا واختر «تحديث الحقل» لعرض الفهرس"
        r._r.append(e)


def export_docx(db, book_id, path, opts=None):
    from docx import Document
    from docx.shared import Pt, Cm
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    opts = opts or {}
    font = opts.get("font") or "Noto Naskh Arabic"
    fsize = float(opts.get("size") or 15)
    b, pages, toc, multi = book_data(db, book_id, opts.get("volumes"))
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    for m in ("left_margin", "right_margin"):
        setattr(sec, m, Cm(2.2))
    sp = sec._sectPr
    bidi = OxmlElement("w:bidi"); sp.append(bidi)
    # أنماط العناوين
    for i in range(1, 5):
        st = doc.styles[f"Heading {i}"]
        st.font.name = font
        st.font.size = Pt(fsize + 8 - i * 2)
        rpr = st.element.get_or_add_rPr()
        rf = rpr.find(qn("w:rFonts"))
        if rf is None:
            rf = OxmlElement("w:rFonts"); rpr.append(rf)
        rf.set(qn("w:cs"), font)
    _rtl_para(doc, b["title"], size=fsize + 14, bold=True, align="center", font=font)
    if b.get("author"):
        _rtl_para(doc, b["author"] + (f" (ت {b['author_death']})" if b.get("author_death") else ""), size=fsize + 4, align="center", font=font)
    meta = [("المحقق", b.get("muhaqqiq")), ("الناشر", b.get("publisher")), ("الطبعة", b.get("edition")), ("العلم", b.get("science"))]
    for k, v in meta:
        if v:
            _rtl_para(doc, f"{k}: {v}", size=fsize - 2, align="center", color=(90, 90, 90), font=font)
    if opts.get("toc", True) and toc:
        _rtl_para(doc, "الفهرس", style="Heading 1", font=font)
        _add_toc_field(doc)
    doc.add_page_break()
    for p in pages:
        if opts.get("markers", True):
            _rtl_para(doc, f"[{page_label(p, multi)}]", size=fsize - 6, color=(150, 150, 150), font=font)
        for line in (p["text"] or "").split("\n"):
            if not line.strip():
                continue
            if line.startswith("## "):
                t = line[3:].strip()
                lvl = 2
                for h in toc:
                    if h["title"] == t and h["volume"] == p["volume"] and h["pidx"] == p["pidx"]:
                        lvl = h["level"]
                        break
                hl = 1 if lvl <= 1 else 2 if lvl <= 3 else 3 if lvl <= 5 else 4
                _rtl_para(doc, t, style=f"Heading {hl}", font=font)
            else:
                para = _rtl_para(doc, "", align="justify", font=font)
                # أرقام الهوامش بخط أصغر مرتفع
                for part in re.split(r"(\([0-9\u0660-\u0669]{1,3}\))", line):
                    if not part:
                        continue
                    r = _rtl_run(para, part, fsize * (0.7 if re.fullmatch(r"\([0-9\u0660-\u0669]{1,3}\)", part) else 1), font=font)
                    if re.fullmatch(r"\([0-9\u0660-\u0669]{1,3}\)", part):
                        r.font.superscript = True
        if p["footnotes"] and opts.get("footnotes", True):
            _rtl_para(doc, "ــــــــــــــــ", size=fsize - 6, color=(140, 140, 140), font=font)
            for f in p["footnotes"]:
                _rtl_para(doc, f"({A.to_arabic_digits(f.get('n') or '')}) {f.get('text', '')}", size=fsize - 4, align="justify", font=font)
    doc.save(path)
    return path


# ------------------------------------------------------------------ PDF
def _has_presentation_forms(path):
    """تصدير PDF يرسم أشكال الحروف الموصولة (FE70–FEFC)؛ نتأكد أن الخط يحتويها."""
    try:
        from reportlab.pdfbase.ttfonts import TTFontFile
        cmap = TTFontFile(path).charToGlyph
        return all(cp in cmap for cp in (0xFE8E, 0xFEDF, 0xFEE0, 0xFEFB, 0xFEB3, 0xFEEA))
    except Exception:
        return False


def _bundled_dir():
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "fonts")


def _font_files(pref=None):
    win = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    bd = _bundled_dir()
    noto_r, noto_b = os.path.join(bd, "NotoNaskhArabic-Regular.ttf"), os.path.join(bd, "NotoNaskhArabic-Bold.ttf")
    if os.path.isfile(noto_r) and _has_presentation_forms(noto_r):
        return noto_r, noto_b if os.path.isfile(noto_b) and _has_presentation_forms(noto_b) else noto_r
    cands = []
    if pref:
        cands.append(pref)
    cands += [("trado.ttf", "tradbdo.ttf"), ("arial.ttf", "arialbd.ttf"), ("times.ttf", "timesbd.ttf"), ("tahoma.ttf", "tahomabd.ttf")]
    for reg, bold in cands:
        r, bb = os.path.join(win, reg), os.path.join(win, bold)
        if os.path.isfile(r):
            return r, bb if os.path.isfile(bb) else r
    for d in ("/usr/share/fonts/truetype/dejavu",):
        r, bb = os.path.join(d, "DejaVuSans.ttf"), os.path.join(d, "DejaVuSans-Bold.ttf")
        if os.path.isfile(r):
            return r, bb
    raise RuntimeError("لم يُعثر على خط عربي لإنشاء PDF")


class _PdfWriter:
    def __init__(self, path, font_pair, base=13):
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.pagesizes import A4
        self.pm = pdfmetrics
        reg, bold = font_pair
        pdfmetrics.registerFont(TTFont("AR", reg))
        pdfmetrics.registerFont(TTFont("ARB", bold))
        self.c = canvas.Canvas(path, pagesize=A4)
        self.W, self.H = A4
        self.m = 56
        self.y = self.H - self.m
        self.base = base
        self.pageno = 1

    def width(self, s, f, size):
        return self.pm.stringWidth(A.visual_line(s), f, size)

    def newpage(self):
        self.c.setFont("AR", 9)
        self.c.setFillGray(0.5)
        n = A.to_arabic_digits(self.pageno)
        self.c.drawCentredString(self.W / 2, 28, n)
        self.c.setFillGray(0)
        self.c.showPage()
        self.pageno += 1
        self.y = self.H - self.m

    def ensure(self, h):
        if self.y - h < self.m:
            self.newpage()

    def para(self, text, size=None, font="AR", align="justify", gray=0, gap_after=None, lh=1.75):
        size = size or self.base
        words = text.split()
        if not words:
            self.y -= size * 0.8
            return
        maxw = self.W - 2 * self.m
        space = self.pm.stringWidth(" ", font, size)
        lines, cur, curw = [], [], 0
        widths = {}
        for w in words:
            ww = widths.get(w) or self.width(w, font, size)
            widths[w] = ww
            add = ww + (space if cur else 0)
            if cur and curw + add > maxw:
                lines.append((cur, curw)); cur, curw = [w], ww
            else:
                cur.append(w); curw += add
        lines.append((cur, curw))
        self.c.setFillGray(gray)
        for k, (ws, lw) in enumerate(lines):
            self.ensure(size * lh)
            self.y -= size * lh
            self.c.setFont(font, size)
            last = k == len(lines) - 1
            if align == "center":
                s = A.visual_line(" ".join(ws))
                self.c.drawCentredString(self.W / 2, self.y, s)
                continue
            extra = 0
            if align == "justify" and not last and len(ws) > 1:
                extra = (maxw - lw) / (len(ws) - 1)
            x = self.W - self.m
            for w in ws:
                ww = widths[w]
                self.c.drawString(x - ww, self.y, A.visual_line(w))
                x -= ww + space + extra
        self.c.setFillGray(0)
        self.y -= gap_after if gap_after is not None else size * 0.35

    def rule(self, frac=0.3):
        self.ensure(10)
        self.y -= 6
        self.c.setLineWidth(0.5)
        self.c.line(self.W - self.m - (self.W - 2 * self.m) * frac, self.y, self.W - self.m, self.y)
        self.y -= 2

    def save(self):
        self.newpage() if self.y < self.H - self.m - 1 else None
        self.c.save()


def export_pdf(db, book_id, path, opts=None):
    opts = opts or {}
    b, pages, toc, multi = book_data(db, book_id, opts.get("volumes"))
    base = float(opts.get("size") or 13)
    w = _PdfWriter(path, _font_files(), base)
    strip = opts.get("strip_tashkeel", False)
    tx = (lambda s: A.strip_tashkeel(s)) if strip else (lambda s: s)
    w.y = w.H * 0.62
    w.para(tx(b["title"]), base + 14, "ARB", "center")
    if b.get("author"):
        w.para(tx(b["author"]), base + 3, "AR", "center")
    for k, v in (("المحقق", b.get("muhaqqiq")), ("الناشر", b.get("publisher")), ("العلم", b.get("science"))):
        if v:
            w.para(f"{k}: {v}", base - 2, "AR", "center", gray=0.35)
    w.newpage()
    for p in pages:
        if opts.get("markers", True):
            w.para(f"[{page_label(p, multi)}]", base - 4, "AR", "right", gray=0.55, gap_after=0)
        for line in (p["text"] or "").split("\n"):
            if not line.strip():
                continue
            if line.startswith("## "):
                w.ensure(base * 4)
                w.para(tx(line[3:].strip()), base + 3, "ARB", "center", gap_after=base * 0.5)
            else:
                w.para(tx(line), base)
        if p["footnotes"] and opts.get("footnotes", True):
            w.rule()
            for f in p["footnotes"]:
                w.para(tx(f"({A.to_arabic_digits(f.get('n') or '')}) {f.get('text', '')}"), base - 3, lh=1.6, gray=0.15)
        w.y -= base * 0.6
    w.save()
    return path


# ------------------------------------------------------------------ نتائج البحث
def export_results(results, path, kind, query=""):
    if kind == "json":
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"query": query, "results": results}, fh, ensure_ascii=False, indent=1)
        return path
    clean = lambda s: (s or "").replace("\u2063[[", "«").replace("]]\u2063", "»")
    if kind == "txt":
        out = [f"نتائج البحث عن: {query}", f"عدد النتائج: {len(results)}", ""]
        for i, r in enumerate(results, 1):
            out += [f"{i}. {r['cite']}", "   " + " ‹ ".join(r.get("path") or []), "   " + clean(r["snippet"]), ""]
        with open(path, "w", encoding="utf-8-sig") as fh:
            fh.write("\n".join(out))
        return path
    if kind == "docx":
        from docx import Document
        doc = Document()
        doc.sections[0]._sectPr.append(__import__("docx.oxml", fromlist=["OxmlElement"]).OxmlElement("w:bidi"))
        _rtl_para(doc, f"نتائج البحث عن: {query}", size=20, bold=True, align="center")
        _rtl_para(doc, f"عدد النتائج: {len(results)}", size=13, align="center", color=(100, 100, 100))
        for i, r in enumerate(results, 1):
            _rtl_para(doc, f"{i}. {r['cite']}", size=14, bold=True)
            if r.get("path"):
                _rtl_para(doc, " ‹ ".join(r["path"]), size=11, color=(110, 110, 110))
            para = _rtl_para(doc, "", align="justify")
            for part in re.split(r"(\u2063\[\[.*?\]\]\u2063)", r["snippet"]):
                if part.startswith("\u2063[["):
                    _rtl_run(para, part[3:-3], 14, bold=True, color=(180, 40, 40))
                elif part:
                    _rtl_run(para, part, 14)
        doc.save(path)
        return path
    raise ValueError("صيغة غير مدعومة")
