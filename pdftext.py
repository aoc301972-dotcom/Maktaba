# -*- coding: utf-8 -*-
"""
استخراج النص من ملفات PDF عبر PDFium مع مواضع الحروف وأحجام الخطوط،
ثم بناء أسطر بترتيب منطقي عربي صحيح (يعالج الملفات ذات الترتيب البصري المعكوس
وأشكال العرض المنفصلة).
"""
import ctypes
import re
import statistics
import unicodedata

import pypdfium2 as pdfium
import pypdfium2.raw as R

import arabic as A

MARK_RE = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")
LTR_CHAR = re.compile(r"[A-Za-z0-9٠-٩۰-۹]")
DIGIT_RE = re.compile(r"[0-9٠-٩۰-۹]")


class Line:
    __slots__ = ("text", "x0", "x1", "y0", "y1", "size", "bold", "n", "conf")

    def __init__(self, text, x0, x1, y0, y1, size, bold=False, n=0, conf=None):
        self.text, self.x0, self.x1, self.y0, self.y1 = text, x0, x1, y0, y1
        self.size, self.bold, self.n, self.conf = size, bold, n, conf

    def to_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}

    @staticmethod
    def from_dict(d):
        return Line(**d)


def open_pdf(path, password=None):
    return pdfium.PdfDocument(path, password=password)


def _font_name(tp_raw, i, buf):
    try:
        flags = ctypes.c_int(0)
        n = R.FPDFText_GetFontInfo(tp_raw, i, buf, len(buf), ctypes.byref(flags))
        return bytes(buf[: max(0, n - 1)]).decode("latin-1", "ignore") if n else ""
    except Exception:
        return ""


def page_chars(page):
    """قائمة الحروف مع صناديقها (إحداثيات من الأعلى)."""
    tp = page.get_textpage()
    W, H = page.get_size()
    n = tp.count_chars()
    raw = tp.raw
    buf = (ctypes.c_char * 128)()
    out = []
    last_font = ("", 0)
    for i in range(n):
        cp = R.FPDFText_GetUnicode(raw, i)
        if cp in (0, 0xFFFE, 0xFEFF) or cp in (10, 13):
            continue
        ch = chr(cp)
        try:
            l, b, r, t = tp.get_charbox(i, loose=True)
        except Exception:
            continue
        if r - l <= 0 and t - b <= 0 and ch != " ":
            continue
        size = R.FPDFText_GetFontSize(raw, i) or (t - b)
        try:
            w = R.FPDFText_GetFontWeight(raw, i)
        except Exception:
            w = -1
        if i % 40 == 0 or size != last_font[1]:
            fname = _font_name(raw, i, buf)
            last_font = (fname, size)
        fname = last_font[0]
        bold = (w is not None and w >= 600) or bool(re.search(r"bold|black|heavy|-bd|_bd", fname, re.I))
        out.append((ch, l, H - t, r, H - b, float(size), bold))
    tp.close()
    return out, W, H


def _bounds(obj):
    f = getattr(obj, "get_bounds", None) or getattr(obj, "get_pos")
    return f()


def page_rules(page):
    """خطوط أفقية (فواصل الهوامش) — إحداثيات y من الأعلى."""
    W, H = page.get_size()
    rules = []
    try:
        for obj in page.get_objects(filter=(R.FPDF_PAGEOBJ_PATH,), max_depth=2):
            l, b, r, t = _bounds(obj)
            if (r - l) > W * 0.12 and (t - b) < 3.5:
                rules.append(((H - t + H - b) / 2, l, r))
    except Exception:
        pass
    return rules


def page_image_ratio(page):
    W, H = page.get_size()
    area = 0.0
    try:
        for obj in page.get_objects(filter=(R.FPDF_PAGEOBJ_IMAGE,), max_depth=2):
            l, b, r, t = _bounds(obj)
            area += max(0, r - l) * max(0, t - b)
    except Exception:
        pass
    return min(1.0, area / max(1.0, W * H))


def _cluster_lines(chars):
    """تجميع الحروف في أسطر حسب الموضع العمودي."""
    bases = [c for c in chars if not MARK_RE.match(c[0])]
    marks = [c for c in chars if MARK_RE.match(c[0])]
    bases.sort(key=lambda c: (c[2] + c[4]) / 2)
    lines = []
    for c in bases:
        cy = (c[2] + c[4]) / 2
        tol = max(2.0, 0.45 * c[5])
        placed = False
        for ln in lines[-4:]:
            if abs(ln["cy"] - cy) <= tol and ln["size"] * 0.55 <= c[5] <= ln["size"] * 1.8 or (abs(ln["cy"] - cy) <= tol * 0.6):
                ln["chars"].append(c)
                k = len(ln["chars"])
                ln["cy"] = ln["cy"] + (cy - ln["cy"]) / k
                ln["size"] = max(ln["size"], c[5]) if c[0].strip() else ln["size"]
                placed = True
                break
        if not placed:
            lines.append({"cy": cy, "size": c[5], "chars": [c]})
    # التشكيل: ألحقه بأقرب حرف أساسي أفقياً
    for m in marks:
        mx = (m[1] + m[3]) / 2
        my = (m[2] + m[4]) / 2
        best, bd = None, 1e9
        for ln in lines:
            if abs(ln["cy"] - my) > ln["size"] * 1.2:
                continue
            for c in ln["chars"]:
                d = abs((c[1] + c[3]) / 2 - mx) + abs(ln["cy"] - my) * 0.3
                if d < bd:
                    bd, best = d, c
        if best is not None:
            _MARKS.setdefault(id(best), []).append(m[0])
    return lines


_MARKS = {}


def _line_text(ln):
    """ترتيب حروف السطر من اليمين لليسار وإدراج المسافات وتصحيح المقاطع اللاتينية."""
    chars = [c for c in ln["chars"] if c[0] != " "]
    if not chars:
        return "", None
    chars.sort(key=lambda c: -(c[1] + c[3]) / 2)
    sizes = [c[5] for c in chars if c[0].strip()]
    med = statistics.median(sizes) if sizes else 10
    out = []
    prev = None
    sup_open = False
    for c in chars:
        if prev is not None:
            gap = prev[1] - c[3]
            if gap > 0.2 * med:
                if sup_open:
                    out.append(")")
                    sup_open = False
                out.append(" ")
        is_sup = bool(DIGIT_RE.match(c[0])) and c[5] < med * 0.78
        if is_sup and not sup_open:
            out.append("(")
            sup_open = True
        elif not is_sup and sup_open:
            out.append(")")
            sup_open = False
        out.append(c[0])
        for mk in _MARKS.get(id(c), ()):
            out.append(mk)
        prev = c
    if sup_open:
        out.append(")")
    s = "".join(out)
    # المقاطع اللاتينية والأرقام رُتبت معكوسة بسبب الترتيب من اليمين — أعدها
    s = A._LTR_RUN.sub(lambda m: m.group(0)[::-1], s)
    s = fix_brackets(s)
    s = A.fix_forms(s)
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"\(\s*([0-9٠-٩]+)\s*\)", r"(\1)", s)
    return s, med


def _bracket_bad(s):
    depth, bad = 0, 0
    for ch in s:
        if ch in "([{«":
            depth += 1
        elif ch in ")]}»":
            depth -= 1
            if depth < 0:
                bad += 1
                depth = 0
    return bad + depth


def fix_brackets(s):
    """بعض الملفات تخزن الأقواس معكوسة بصرياً — اختر الصيغة المتوازنة."""
    if not re.search(r"[()\[\]{}«»]", s):
        return s
    m = s.translate(A.MIRROR)
    return m if _bracket_bad(m) < _bracket_bad(s) else s


def _is_ltr_line(ln):
    letters = [c[0] for c in ln["chars"] if c[0].isalpha()]
    if not letters:
        return False
    return sum(1 for ch in letters if "a" <= ch.lower() <= "z") / len(letters) > 0.6


def _ltr_text(ln):
    chars = sorted([c for c in ln["chars"]], key=lambda c: (c[1] + c[3]) / 2)
    sizes = [c[5] for c in chars if c[0].strip()] or [10]
    med = statistics.median(sizes)
    out, prev = [], None
    for c in chars:
        if c[0] == " ":
            continue
        if prev is not None and c[1] - prev[3] > 0.2 * med:
            out.append(" ")
        out.append(c[0])
        prev = c
    return A.fix_forms("".join(out)).strip(), med


def extract_page(page):
    """يعيد dict: lines, width, height, rules, chars, image_ratio, needs_ocr"""
    _MARKS.clear()
    chars, W, H = page_chars(page)
    lines = []
    for ln in _cluster_lines(chars):
        if _is_ltr_line(ln):
            text, med = _ltr_text(ln)
        else:
            text, med = _line_text(ln)
        if not text:
            continue
        cs = [c for c in ln["chars"] if c[0].strip()]
        x0 = min(c[1] for c in cs); x1 = max(c[3] for c in cs)
        y0 = min(c[2] for c in cs); y1 = max(c[4] for c in cs)
        bold = sum(1 for c in cs if c[6]) > len(cs) * 0.6
        lines.append(Line(text, x0, x1, y0, y1, round(med, 1), bold, len(cs)))
    lines.sort(key=lambda l: (l.y0 + l.y1) / 2)
    _MARKS.clear()
    text_all = " ".join(l.text for l in lines)
    img = page_image_ratio(page)
    n_letters = sum(1 for ch in text_all if ch.isalpha())
    needs_ocr = False
    reason = ""
    if n_letters < 25 and img > 0.3:
        needs_ocr, reason = True, "صفحة مصوّرة"
    elif n_letters >= 25 and A.garbage_ratio(text_all) > 0.25:
        needs_ocr, reason = True, "خط غير قابل للقراءة"
    elif n_letters >= 25 and A.arabic_ratio(text_all) < 0.2 and re.search(r"[À-ɏ]{3,}", text_all):
        needs_ocr, reason = True, "ترميز خاطئ"
    return {"lines": lines, "width": W, "height": H, "rules": page_rules(page), "image_ratio": img,
            "needs_ocr": needs_ocr, "reason": reason, "n_letters": n_letters}


def render_page(page, dpi=200, gray=False):
    scale = dpi / 72.0
    bmp = page.render(scale=scale, grayscale=gray)
    return bmp.to_pil()


def pdf_toc(pdf):
    """فهرس ملف PDF (الإشارات المرجعية) — متوافق مع إصدارات pypdfium2 المختلفة."""
    out = []
    try:
        items = pdf.get_toc(max_depth=8)
    except Exception:
        return out
    for item in items:
        try:
            if hasattr(item, "get_title"):
                title = item.get_title()
            else:
                title = getattr(item, "title", "")
            level = getattr(item, "level", 0) or 0
            idx = getattr(item, "page_index", None)
            if idx is None:
                dest = item.get_dest() if hasattr(item, "get_dest") else None
                idx = dest.get_index() if dest is not None else None
            title = A.fix_forms(title or "").strip()
            if title and idx is not None and idx >= 0:
                out.append({"title": title, "level": int(level), "page": int(idx)})
        except Exception:
            continue
    return out


def pdf_meta(pdf):
    try:
        m = pdf.get_metadata_dict()
        return {k: A.fix_forms(v) for k, v in m.items() if v}
    except Exception:
        return {}
