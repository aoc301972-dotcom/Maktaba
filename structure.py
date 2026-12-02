# -*- coding: utf-8 -*-
"""
الفهرسة الهيكلية:
  - حذف الترويسات والتذييلات المتكررة واستخراج رقم الصفحة المطبوع
  - فصل الهوامش عن المتن وربط أرقامها بمواضعها
  - اكتشاف العناوين: الأجزاء والكتب والأبواب والفصول والمباحث والمطالب...
  - بناء الفقرات
"""
import re
import statistics
from collections import Counter
from difflib import SequenceMatcher

import arabic as A

HEADING_KEYS = [
    ("جزء", 0, r"(?:الجزء|الجزء)"),
    ("كتاب", 1, r"كتاب"),
    ("قسم", 1, r"(?:القسم|قسم)"),
    ("باب", 2, r"(?:الباب|باب)"),
    ("مقدمة", 2, r"(?:المقدمة|مقدمة|مقدمه|المقدمه|تقديم|التمهيد|تمهيد|الخاتمة|خاتمة|الخاتمه|خاتمه|توطئة)"),
    ("فصل", 3, r"(?:الفصل|فصل)"),
    ("مبحث", 4, r"(?:المبحث|مبحث)"),
    ("مطلب", 5, r"(?:المطلب|مطلب)"),
    ("فرع", 6, r"(?:الفرع|فرع)"),
    ("مسألة", 7, r"(?:المسألة|المسالة|مسألة|مسالة|المسأله)"),
]
KIND_LEVEL = {k: lv for k, lv, _ in HEADING_KEYS}
_HEAD_RE = [(k, lv, re.compile(r"^\s*(?:\(?\s*)?" + rx + r"(?:\s|:|$|،)")) for k, lv, rx in HEADING_KEYS]
FN_START = re.compile(r"^\s*(?:\(\s*([0-9٠-٩]{1,3})\s*\)|\[\s*([0-9٠-٩]{1,3})\s*\]|([0-9٠-٩]{1,3})\s*[-–\.\):]|(\*+))\s*")
BODY_MARK = re.compile(r"\(([0-9٠-٩]{1,3})\)|\[([0-9٠-٩]{1,3})\]")
PAGE_NUM_RE = re.compile(r"^\s*[-–—\[\(]?\s*(?:ص\s*)?([0-9٠-٩]{1,5})\s*[-–—\]\)]?\s*$")
TOC_END = re.compile(r"(?:\.{2,}|…|\s)\s*[0-9\u0660-\u0669]{1,4}\s*$")


def is_toc_entry(t):
    """سطر من فهرس الكتاب نفسه: عنوان ينتهي برقم صفحة (مع نقاط أو بدونها)."""
    t = t.strip()
    if TOC_LINE.search(t):
        return True
    return bool(TOC_END.search(t)) and len(t.split()) >= 3


def is_toc_lines(texts):
    texts = [t for t in texts if t.strip()]
    if len(texts) < 4:
        return False
    n = sum(1 for t in texts if is_toc_entry(t))
    return n >= max(3, len(texts) * 0.4)


TOC_LINE = re.compile(r"(?:\.{3,}|…{2,}|\s{3,})\s*[0-9٠-٩]{1,4}\s*$|^\s*[0-9٠-٩]{1,4}\s*(?:\.{3,}|…)")


def _norm_header(t):
    return re.sub(r"[0-9٠-٩]+", "#", A.normalize(t)).replace(" ", "")


def heading_kind(text):
    t = A.strip_tashkeel(text)
    for k, lv, rx in _HEAD_RE:
        if rx.match(t):
            return k, lv
    return None, None


def body_size(pages):
    c = Counter()
    for p in pages:
        for l in p["lines"]:
            c[round(l.size * 2) / 2] += max(1, l.n)
    if not c:
        return 12.0
    return c.most_common(1)[0][0]


def _skeleton(t):
    """هيكل نص الترويسة: بدون أرقام ورموز (لمقارنة مرنة تتحمل أخطاء OCR)."""
    return re.sub(r"[^\u0621-\u064A]", "", A.normalize(t))


def find_running(pages):
    """هياكل نصوص الترويسات/التذييلات المتكررة (مطابقة مرنة)."""
    cands = []
    for p in pages:
        H = p["height"]
        ls = p["lines"]
        for l in ls[:2]:
            if l.y1 < H * 0.12:
                cands.append(_skeleton(l.text))
        for l in ls[-2:]:
            if l.y0 > H * 0.88:
                cands.append(_skeleton(l.text))
    cands = [c for c in cands if len(c) >= 3]
    n = len(pages)
    thr = 3 if n >= 6 else max(2, n)  # ترويسات الفصول تتكرر داخل الفصل فقط
    rep = set()
    groups = []
    for c in cands:
        for g in groups:
            if _similar(c, g[0]):
                g.append(c)
                break
        else:
            groups.append([c])
    for g in groups:
        if len(g) >= thr:
            rep.update(g)
    return rep


def _similar(a, b):
    if a == b:
        return True
    if abs(len(a) - len(b)) > max(2, len(a) * 0.2):
        return False
    return SequenceMatcher(None, a, b).ratio() >= 0.82


def _is_running(t, running):
    sk = _skeleton(t)
    if len(sk) < 3:
        return False
    return sk in running or any(_similar(sk, r) for r in running)


def split_footnotes(p, bsize):
    """يعيد (أسطر المتن، أسطر الهامش)."""
    lines, H = p["lines"], p["height"]
    if not lines:
        return [], []
    cut = None
    # 1) خط فاصل في النصف السفلي يليه نص
    rules = [r for r in p.get("rules", []) if r[0] > H * 0.4]
    for ry, rl, rr in sorted(rules, key=lambda r: r[0]):
        below = [l for l in lines if l.y0 >= ry - 1]
        above = [l for l in lines if l.y1 <= ry + 1]
        if below and above:
            cut = ry
            break
    if cut is not None:
        body = [l for l in lines if (l.y0 + l.y1) / 2 < cut]
        notes = [l for l in lines if (l.y0 + l.y1) / 2 >= cut]
        return body, notes
    # 2) كتلة سفلية بخط أصغر تبدأ بعلامة هامش
    i = len(lines)
    while i > 0:
        l = lines[i - 1]
        if l.size <= bsize * 0.9 and (l.y0 + l.y1) / 2 > H * 0.45:
            i -= 1
        else:
            break
    block = lines[i:]
    if block and len(block) < len(lines) and any(FN_START.match(l.text) for l in block[:2]):
        gap_ok = i == 0 or block[0].y0 - lines[i - 1].y1 > -2
        if gap_ok:
            return lines[:i], block
    return lines, []


EMPTY_MARK = re.compile(r"^\s*\(\s*\)\s*")


def parse_footnotes(notes):
    out = []
    for l in notes:
        parts = re.split(r"\s(?=\(\s*\)\s)", l.text)
        for part in parts:
            _add_fn_part(out, part)
    return out


def _add_fn_part(out, text):
    em = EMPTY_MARK.match(text)
    if em and out:
        prev = out[-1]["n"] if isinstance(out[-1]["n"], int) else len(out)
        out.append({"n": prev + 1, "text": text[em.end():].strip(), "guess": True})
        return
    m = FN_START.match(text)
    if m:
        num = next((g for g in m.groups() if g), None)
        n = A.parse_int(num) if num and not num.startswith("*") else (num or "*")
        out.append({"n": n, "text": text[m.end():].strip()})
    elif out:
        out[-1]["text"] += " " + text.strip()
    else:
        out.append({"n": None, "text": text.strip()})


def _margins(lines):
    lefts = sorted(l.x0 for l in lines if l.n > 8)
    rights = sorted(l.x1 for l in lines if l.n > 8)
    left_margin = lefts[len(lefts) // 5] if lefts else min(l.x0 for l in lines)
    right_margin = rights[len(rights) * 4 // 5] if rights else max(l.x1 for l in lines)
    return left_margin, right_margin


def build_paragraphs(lines, W):
    """
    تجميع الأسطر في فقرات. الفاصل بين الفقرات يُقاس نسبةً إلى المسافة المعتادة بين الأسطر في الصفحة
    (وليس إلى ارتفاع السطر؛ لأن الكتب المطبوعة تترك مسافات واسعة بين الأسطر).
    """
    if not lines:
        return []
    left_margin, right_margin = _margins(lines)
    width = max(1.0, right_margin - left_margin)
    gaps = [lines[i].y0 - lines[i - 1].y1 for i in range(1, len(lines))]
    pos = sorted(g for g in gaps if g > -1)
    mg = pos[len(pos) // 2] if pos else 0.0
    hs = sorted(l.y1 - l.y0 for l in lines)
    lh = hs[len(hs) // 2] if hs else 10.0
    para_gap = max(mg * 1.55, mg + lh * 0.45, 2.0)
    paras, cur = [], []
    prev = None
    for l in lines:
        new = False
        if prev is not None:
            gap = l.y0 - prev.y1
            short_prev = prev.x0 - left_margin > width * 0.12
            indented = right_margin - l.x1 > width * 0.045
            centered = abs((l.x0 + l.x1) / 2 - (left_margin + right_margin) / 2) < width * 0.08 and (l.x1 - l.x0) < width * 0.7
            prev_centered = abs((prev.x0 + prev.x1) / 2 - (left_margin + right_margin) / 2) < width * 0.08 and (prev.x1 - prev.x0) < width * 0.7
            if gap > para_gap or short_prev or indented or centered or prev_centered:
                new = True
        if new and cur:
            paras.append(cur)
            cur = []
        cur.append(l)
        prev = l
    if cur:
        paras.append(cur)
    return paras


COMMON_SHORT = set("و في من لا ما او أو اي أي ان إن أن قد لم لن هو هي ثم بل كل عن الى إلى على مع به له ها يا ذا ذو".split())


def plausible_heading(t, first, ocr):
    """يرفض «العناوين» الناتجة عن الزخارف وأخطاء OCR."""
    letters = re.sub(r"[^\u0621-\u064A]", "", A.normalize(t))
    if len(letters) < 3:
        return False
    if re.search(r"(.)\1\1", letters):
        return False
    words = [w for w in A.tokens(t) if not w.isdigit()]
    if not words:
        return False
    avg = sum(len(w) for w in words) / len(words)
    if avg < 2.6:
        return False
    if ocr:
        if first.conf is not None and first.conf < 0.72:
            return False
        if A.arabic_ratio(t) < 0.85:
            return False
        tiny = sum(1 for w in words if len(w) <= 2 and A.normalize(w) not in COMMON_SHORT)
        if tiny / len(words) > 0.25:
            return False
    return True


def analyze_pages(pages, bsize=None, running=None, fill_printed=True):
    """
    pages: [{"lines":[Line], "width","height","rules", ...}]
    يعيد لكل صفحة: text, footnotes, printed, headings[{title, level, kind}]
    """
    if bsize is None:
        bsize = body_size(pages)
    if running is None:
        running = find_running(pages)
    head_sizes = Counter()
    results = []
    for idx, p in enumerate(pages):
        H, W = p["height"], p["width"]
        lines = list(p["lines"])
        printed = None
        keep = []
        for j, l in enumerate(lines):
            at_edge = (l.y1 < H * 0.12 and j < 3) or (l.y0 > H * 0.88 and j >= len(lines) - 3)
            if at_edge:
                m = PAGE_NUM_RE.match(A.normalize(l.text))
                if m:
                    printed = int(m.group(1))
                    continue
                if _is_running(l.text, running):
                    mm = re.search(r"([0-9٠-٩]{1,5})", A.normalize(l.text).replace(" ", ""))
                    nm = re.findall(r"\b([0-9]{1,5})\b", A.normalize(l.text))
                    if nm and printed is None:
                        printed = int(nm[-1] if l.x0 < W / 2 else nm[0])
                    continue
            keep.append(l)
        body, notes = split_footnotes({**p, "lines": keep}, bsize)
        is_toc_page = is_toc_lines([l.text for l in body])
        heads = []
        paras = build_paragraphs(body, W)
        margins = _margins(body) if body else (0, W)
        text_paras = []
        k = 0
        while k < len(paras):
            para = paras[k]
            t = " ".join(l.text for l in para).strip()
            first = para[0]
            kind, lv = heading_kind(t)
            ocr = bool(p.get("ocr"))
            big = first.size >= bsize * (1.2 if ocr else 1.15)
            short = len(t) <= 90 and len(para) <= 3
            lm, rm = margins
            cx = (min(l.x0 for l in para) + max(l.x1 for l in para)) / 2
            centered = abs(cx - (lm + rm) / 2) < (rm - lm) * 0.12 and max(l.x1 for l in para) - min(l.x0 for l in para) < (rm - lm) * 0.8
            is_head = False
            if not is_toc_page and short and not is_toc_entry(t) and plausible_heading(t, first, ocr):
                if kind and (len(t.split()) <= 12 or big or first.bold):
                    is_head = True
                elif big and (centered or not ocr) and len(t) >= 2 and not BODY_MARK.fullmatch(t.strip()):
                    is_head = True
                    head_sizes[round(first.size)] += 1
                elif first.bold and not p.get("ocr") and len(t.split()) <= 8 and len(para) == 1 and first.size >= bsize * 0.98:
                    is_head = True
                    head_sizes[round(first.size)] += 1
            if is_head:
                heads.append({"title": t, "kind": kind, "level": lv, "size": first.size, "pos": len(text_paras)})
                text_paras.append("## " + t)
            else:
                text_paras.append(t)
            k += 1
        results.append({
            "text": "\n".join(text_paras),
            "footnotes": parse_footnotes(notes),
            "printed": printed,
            "headings": heads,
            "is_toc": is_toc_page,
        })
    # مستويات العناوين غير المعرّفة بكلمة مفتاحية: حسب الحجم
    sizes = sorted(head_sizes, reverse=True)
    rank = {s: i for i, s in enumerate(sizes)}
    for r in results:
        for h in r["headings"]:
            if h["level"] is None:
                h["level"] = min(7, 2 + rank.get(round(h["size"]), 3))
                h["kind"] = "عنوان"
    # ترقيم الصفحات المطبوعة المفقودة بالاستقراء
    if fill_printed:
        _fill_printed(results)
    return results, bsize, running


def _fill_printed(results):
    known = [(i, r["printed"]) for i, r in enumerate(results) if r["printed"]]
    if len(known) < 2:
        return
    # استبعد القيم الشاذة
    offs = Counter(p - i for i, p in known)
    off, cnt = offs.most_common(1)[0]
    if cnt < max(2, len(known) * 0.4):
        return
    for i, r in enumerate(results):
        if r["printed"] is None or r["printed"] - i != off:
            if i + off >= 1:
                r["printed"] = i + off
                r["printed_guess"] = True


_ORD_RX = "|".join(sorted(map(re.escape, A.ARABIC_ORDINALS), key=len, reverse=True))
_VOL_TOKEN = r"(?:ج|جـ|الجزء|جزء|المجلد|مجلد|م|vol|v|part|j)"


def _strip_ext(name):
    return re.sub(r"\.(pdf|docx|doc)$", "", name, flags=re.I)


def detect_volume(name, first_pages_text=""):
    """رقم الجزء من اسم الملف أو أول الصفحات."""
    n = A.normalize(_strip_ext(name))
    m = re.search(r"(?:^|[\s_\-\.\(])" + _VOL_TOKEN + r"\s*[\._\-]?\s*([0-9]{1,3})(?:\D|$)", n, re.I)
    if m:
        return int(m.group(1))
    m = re.search(r"(?:الجزء|جزء|المجلد|مجلد)\s+(" + "|".join(sorted(map(A.normalize, A.ARABIC_ORDINALS), key=len, reverse=True)) + r")", n)
    if m:
        return A.parse_int(m.group(1))
    m = re.search(r"[\s_\-\(]([0-9]{1,3})\s*\)?$", n)
    if m:
        return int(m.group(1))
    if first_pages_text:
        m = re.search(r"الجزء\s+(" + "|".join(sorted(map(A.normalize, A.ARABIC_ORDINALS), key=len, reverse=True)) + r"|[0-9]{1,3})", A.normalize(first_pages_text))
        if m:
            return A.parse_int(m.group(1))
    return None


def base_title(name):
    """عنوان الكتاب بدون رقم الجزء — لتجميع أجزاء الكتاب الواحد."""
    t = _strip_ext(name).replace("_", " ")
    t = re.sub(r"(?:^|(?<=[\s\-\.\(]))" + _VOL_TOKEN + r"\s*[\.\-]?\s*[0-9\u0660-\u0669]{1,3}\)?", " ", t, flags=re.I)
    t = re.sub(r"(?:الجزء|جزء|المجلد|مجلد)\s+(?:" + _ORD_RX + ")", " ", t)
    t = re.sub(r"\s[0-9\u0660-\u0669]{1,3}\s*$", " ", t)
    t = re.sub(r"(\s*[-–—]\s*)+$", "", t.strip())
    t = re.sub(r"\s*[-–—]\s*(?=[-–—])", "", t)
    return re.sub(r"\s+", " ", t).strip(" -_.")


def split_title_author(title):
    """«اسم الكتاب - المؤلف» أو «المؤلف - اسم الكتاب»"""
    for sep in (" - ", " – ", " — ", "-"):
        if sep in title:
            a, b = [x.strip() for x in title.split(sep, 1)]
            if a and b:
                if re.search(r"^(?:ابن|أبو|ابو|الإمام|الامام|الشيخ|د\.|الدكتور)", a) and not re.search(r"^(?:ابن|أبو|ابو|الإمام|الامام|الشيخ)", b):
                    return b, a
                return a, b
    return title, ""


SCIENCE_HINTS = [
    ("التفسير وعلوم القرآن", r"تفسير|القرآن|القران|التنزيل|البيان في|أحكام القرآن|علوم القرآن|التجويد|القراءات"),
    ("الحديث وعلومه", r"صحيح|سنن|مسند|الحديث|موطأ|الموطأ|جامع الترمذي|فتح الباري|شرح النووي|مصنف|الرجال|التهذيب|تقريب|الجرح"),
    ("العقيدة", r"عقيدة|العقيدة|التوحيد|الإيمان|الايمان|السنة للخلال|الشريعة"),
    ("الفقه", r"فقه|الفقه|المغني|المجموع|الأم\b|المبسوط|الشرح الكبير|حاشية|الروض|زاد المستقنع|بداية المجتهد|المدونة"),
    ("أصول الفقه", r"أصول الفقه|اصول الفقه|الأصول|الموافقات|المستصفى|الرسالة|قواعد|القواعد|المقاصد"),
    ("اللغة والنحو", r"النحو|نحو|الصرف|لسان العرب|القاموس|المعجم|معجم|البلاغة|الألفية|الالفية|اللغة|الإعراب|الاعراب"),
    ("التاريخ والسير", r"تاريخ|التاريخ|السيرة|سيرة|البداية والنهاية|الطبقات|طبقات|أعلام|اعلام|سير أعلام"),
    ("الأدب", r"ديوان|الأدب|الادب|الشعر|شعر|رواية|قصص|مقامات|الأغاني"),
    ("التزكية والآداب", r"الزهد|الرقائق|إحياء|احياء|مدارج|الآداب|الاداب|الأذكار|الاذكار|تزكية"),
]


def guess_science(title):
    t = A.normalize(title)
    for sci, rx in SCIENCE_HINTS:
        if re.search(A.normalize(rx), t):
            return sci
    return ""
