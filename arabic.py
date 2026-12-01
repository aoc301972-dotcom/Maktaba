# -*- coding: utf-8 -*-
"""
معالجة النص العربي:
  - تطبيع للبحث (حذف التشكيل والتطويل وتوحيد الهمزات...)
  - تحويل أشكال العرض (Presentation Forms) إلى حروف أساسية
  - اكتشاف النص المعكوس بصرياً وتصحيح ترتيبه
  - استخراج الجذور (خوارزمية مبسطة مستوحاة من ISRI)
  - تشكيل الحروف وترتيبها بصرياً لكتابتها في ملفات PDF
"""
import re
import unicodedata
from functools import lru_cache

TASHKEEL_RE = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")
TATWEEL = "ـ"
BIDI_MARKS = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069\u061c]")
AR_LETTER_RE = re.compile(r"[ء-يٱ-ۓﭐ-﷿ﹰ-ﻼ]")
WORD_RE = re.compile(r"[ء-يٱ-ۓA-Za-z0-9٠-٩]+")
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
TO_AR_DIGITS = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")

# ------------------------------------------------------------------ التطبيع
def strip_tashkeel(s):
    return TASHKEEL_RE.sub("", s).replace(TATWEEL, "")


def fix_forms(s):
    """تحويل أشكال العرض العربية (ﺍﻟﻜﺘﺎﺏ) إلى حروف أساسية (الكتاب)."""
    if not s:
        return s
    s = BIDI_MARKS.sub("", s)
    if re.search(r"[ﭐ-﷿ﹰ-﻿]", s):
        out = []
        for ch in s:
            o = ord(ch)
            if 0xFB50 <= o <= 0xFDFF or 0xFE70 <= o <= 0xFEFF:
                n = unicodedata.normalize("NFKC", ch)
                out.append(n if n.strip() or ch == "﻿" else ch)
            else:
                out.append(ch)
        s = "".join(out).replace("﻿", "")
    return s


_NORM_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي", "ـ": None})


def normalize(s, keep_hamza=False):
    """تطبيع النص للفهرسة والبحث."""
    s = fix_forms(s or "")
    s = strip_tashkeel(s)
    if not keep_hamza:
        s = s.translate(_NORM_MAP)
    s = s.translate(AR_DIGITS)
    return s


def tokens(s):
    return WORD_RE.findall(s)


def arabic_ratio(s):
    letters = [c for c in s if c.isalpha()]
    if not letters:
        return 0.0
    return sum(1 for c in letters if AR_LETTER_RE.match(c)) / len(letters)


def garbage_ratio(s):
    """نسبة الرموز الغريبة (خطوط بلا ToUnicode، رموز خاصة) — مؤشر على حاجة الصفحة إلى OCR."""
    s = s.strip()
    if not s:
        return 1.0
    bad = 0
    for c in s:
        o = ord(c)
        if c.isspace():
            continue
        if 0xE000 <= o <= 0xF8FF or o == 0xFFFD or (o < 32) or (0x80 <= o <= 0x9F):
            bad += 1
        elif unicodedata.category(c) in ("Co", "Cn", "Cs"):
            bad += 1
    letters = sum(1 for c in s if not c.isspace())
    return bad / max(1, letters)


# ------------------------------------------------------------------ أشكال العرض
def _build_forms():
    forms = {}        # base -> {"isolated":ch, "final":..., "initial":..., "medial":...}
    kinds = {}        # presentation char -> kind
    lam_alef = {}     # alef base -> {"isolated":..., "final":...}
    for o in range(0xFE70, 0xFEFD):
        ch = chr(o)
        try:
            name = unicodedata.name(ch)
        except ValueError:
            continue
        base = unicodedata.normalize("NFKC", ch)
        kind = None
        for k in ("ISOLATED", "FINAL", "INITIAL", "MEDIAL"):
            if k + " FORM" in name:
                kind = k.lower()
        if not kind:
            continue
        kinds[ch] = kind
        if "LIGATURE LAM WITH ALEF" in name:
            alef = base[1] if len(base) == 2 else base
            lam_alef.setdefault(alef, {})[kind] = ch
        elif len(base) == 1:
            forms.setdefault(base, {})[kind] = ch
    return forms, kinds, lam_alef


FORMS, FORM_KIND, LAM_ALEF = _build_forms()


def visual_reversed_score(raw):
    """
    يقدّر هل النص (قبل تحويل أشكال العرض) مكتوب بترتيب بصري معكوس.
    في الترتيب المنطقي تبدأ الكلمة بشكل ابتدائي/منفصل وتنتهي بشكل نهائي/منفصل.
    يعيد قيمة موجبة إذا كان معكوساً، وسالبة إذا كان سليماً.
    """
    score = 0
    for w in re.findall(r"[ﹰ-ﻼ]{2,}", raw):
        a, b = FORM_KIND.get(w[0]), FORM_KIND.get(w[-1])
        if a == "final" or b == "initial":
            score += 1
        if a == "initial" or b == "final":
            score -= 1
    return score


_LTR_RUN = re.compile(r"[A-Za-z0-9٠-٩۰-۹][A-Za-z0-9٠-٩۰-۹.,:/%\-+]*[A-Za-z0-9٠-٩۰-۹]|[A-Za-z0-9٠-٩۰-۹]")
MIRROR = str.maketrans("()[]{}<>«»", ")(][}{><»«")


def visual_to_logical(s):
    """تحويل سطر مكتوب بترتيب بصري (من اليسار لليمين) إلى ترتيب منطقي عربي."""
    rev = s[::-1].translate(MIRROR)
    return _LTR_RUN.sub(lambda m: m.group(0)[::-1], rev)


# ------------------------------------------------------------------ التشكيل لملفات PDF
_TRANSPARENT = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭ]")


def _joins_next(ch):
    f = FORMS.get(ch)
    return bool(f and ("initial" in f or "medial" in f))


def _joins_prev(ch):
    f = FORMS.get(ch)
    return bool(f and ("final" in f or "medial" in f))


def shape(text):
    """تحويل نص عربي منطقي إلى أشكال العرض الموصولة (دون عكس الاتجاه)."""
    chars = list(text)
    n = len(chars)
    out = []
    i = 0

    def prev_letter(idx):
        j = idx - 1
        while j >= 0 and _TRANSPARENT.match(chars[j]):
            j -= 1
        return chars[j] if j >= 0 else None

    def next_letter(idx):
        j = idx + 1
        while j < n and _TRANSPARENT.match(chars[j]):
            j += 1
        return (chars[j], j) if j < n else (None, None)

    while i < n:
        ch = chars[i]
        if ch not in FORMS:
            out.append(ch)
            i += 1
            continue
        p = prev_letter(i)
        connect_prev = p is not None and _joins_next(p) and _joins_prev(ch)
        nx, nj = next_letter(i)
        # لام ألف
        if ch == "ل" and nx in LAM_ALEF:
            lig = LAM_ALEF[nx]
            out.append(lig.get("final" if connect_prev else "isolated", ch + nx))
            out.extend(chars[i + 1:nj])  # التشكيل بينهما
            i = nj + 1
            continue
        connect_next = nx is not None and _joins_next(ch) and _joins_prev(nx)
        f = FORMS[ch]
        if connect_prev and connect_next:
            out.append(f.get("medial", f.get("final", ch)))
        elif connect_prev:
            out.append(f.get("final", ch))
        elif connect_next:
            out.append(f.get("initial", ch))
        else:
            out.append(f.get("isolated", ch))
        i += 1
    return "".join(out)


def visual_line(text):
    """سطر منطقي (عربي غالباً) → سلسلة بصرية جاهزة للرسم من اليسار لليمين."""
    shaped = shape(text)
    if arabic_ratio(text) < 0.3 and not AR_LETTER_RE.search(text):
        return text
    # اعكس الكل ثم أعد ترتيب المقاطع اللاتينية/الرقمية
    rev = shaped[::-1].translate(MIRROR)
    rev = _LTR_RUN.sub(lambda m: m.group(0)[::-1], rev)
    # التشكيل يأتي بعد الحرف منطقياً؛ بعد العكس يصبح قبله — أعده بعده
    rev = re.sub(r"([ؐ-ًؚ-ٰٟ]+)(.)", r"\2\1", rev)
    return rev


# ------------------------------------------------------------------ الجذور
PREFIX3 = ("كال", "بال", "ولل", "وال", "فال", "فلل", "وبال", "وكال", "فبال")
PREFIX2 = ("ال", "لل")
PREFIX1 = ("و", "ف", "ب", "ك", "ل", "س")
SUFFIX3 = ("تمل", "همل", "تان", "تين", "كمل", "يات", "تها", "تهم", "اتك", "هما", "كما")
SUFFIX2 = ("ون", "ات", "ان", "ين", "تن", "كم", "هن", "نا", "يا", "ها", "تم", "كن", "ني", "وا", "ما", "هم", "ية", "يه")
SUFFIX1 = ("ة", "ه", "ي", "ك", "ت", "ا", "ن")

# قوالب الأوزان: ف ع ل مواضع حروف الجذر، وغيرها حروف زائدة ثابتة
PATTERNS = {
    4: ["مفعل", "فاعل", "فعال", "فعيل", "فعول", "افعل", "تفعل", "يفعل", "نفعل", "فعلي"],
    5: ["مفعول", "مفعال", "مفعيل", "افتعل", "انفعل", "تفاعل", "تفعيل", "فعالة", "فعيلة", "فعولة", "مفاعل", "مفعلة", "افعال", "فواعل",
        "فعائل", "فعلان", "تفعلة", "مفتعل", "منفعل", "متفعل", "يفتعل", "يتفعل", "فعلاء", "فاعلة", "مفاعلة"[:5], "تفعال", "فعالى"],
    6: ["استفعل", "مستفعل", "افتعال", "انفعال", "تفاعيل", "مفاعيل", "متفاعل", "مفاعلة", "يستفعل", "تفعيلة", "افعلال", "مفتعلة", "منفعلة", "متفعلة", "فعلانة"],
    7: ["استفعال", "مستفعلة", "مستفعلون"[:7], "تفعيلات", "مفاعيلة"],
}


def _match_pattern(w):
    for p in PATTERNS.get(len(w), []):
        root = []
        ok = True
        for pc, wc in zip(p, w):
            if pc in "فعل":
                root.append(wc)
            elif pc != wc:
                ok = False
                break
        if ok and len(root) == 3:
            return "".join(root)
    return None


@lru_cache(maxsize=200000)
def root(word):
    """جذر تقريبي للكلمة (ثلاثي غالباً). يعيد الكلمة المطبّعة إن تعذّر."""
    w = normalize(word, keep_hamza=False)
    w = re.sub(r"[^ء-ي]", "", w)
    if len(w) <= 3:
        return w
    for p in PREFIX3:
        if w.startswith(p) and len(w) - len(p) >= 3:
            w = w[len(p):]
            break
    else:
        for p in PREFIX2:
            if w.startswith(p) and len(w) - len(p) >= 3:
                w = w[len(p):]
                break
    if len(w) >= 4 and w[0] in ("و", "ف") and w[1] != w[0]:
        cand = w[1:]
        if _match_pattern(cand) or len(cand) == 3:
            w = cand
    for group, minlen in ((SUFFIX3, 6), (SUFFIX2, 5), (SUFFIX1, 4)):
        for s in group:
            if w.endswith(s) and len(w) >= minlen:
                w = w[: -len(s)]
                break
    if len(w) <= 3:
        return w
    r = _match_pattern(w)
    if r:
        return r
    # محاولة حذف بادئة حرف واحد ثم المطابقة
    if w[0] in "يتنام" and len(w) >= 4:
        r = _match_pattern(w[1:]) if len(w) > 4 else w[1:]
        if r and len(r) == 3:
            return r
    if len(w) == 4:
        # حذف حرف علة زائد في الوسط
        for i in (1, 2):
            if w[i] in "اوي":
                return w[:i] + w[i + 1:]
    return w


_MULTI = ("وبال", "وكال", "فبال", "فكال", "ولل", "فلل", "وال", "فال", "بال", "كال", "لل", "ال")
_SINGLE = ("و", "ف", "ب", "ك", "ل")


def _clean(word):
    return re.sub(r"[^\u0621-\u064A0-9A-Za-z]", "", normalize(word))


@lru_cache(maxsize=300000)
def light_stem(word):
    """حذف السوابق الواضحة فقط (ال، لل، وال، بال…) — يُستخدم لكلمات البحث."""
    w = _clean(word)
    for p in _MULTI:
        if w.startswith(p) and len(w) - len(p) >= 2:
            return w[len(p):]
    return w


@lru_cache(maxsize=300000)
def stem_forms(word):
    """صيغ الكلمة للفهرسة: دون السوابق الواضحة، ودون حرف العطف/الجر المحتمل (و ف ب ك ل)."""
    w = _clean(word)
    a = light_stem(w)
    forms = [a]
    if a == w and len(w) >= 4 and w[0] in _SINGLE:
        b = light_stem(w[1:]) if w[1:].startswith("ال") else w[1:]
        if b != a:
            forms.append(b)
    return tuple(forms)


def stems_of(text):
    out = []
    for t in tokens(text):
        out.extend(stem_forms(t))
    return out


def roots_of(text):
    return [root(t) for t in tokens(text) if AR_LETTER_RE.match(t[0])]


def to_arabic_digits(s):
    return str(s).translate(TO_AR_DIGITS)


ARABIC_ORDINALS = {
    "الأول": 1, "الاول": 1, "الثاني": 2, "الثالث": 3, "الرابع": 4, "الخامس": 5, "السادس": 6, "السابع": 7, "الثامن": 8,
    "التاسع": 9, "العاشر": 10, "الحادي عشر": 11, "الثاني عشر": 12, "الثالث عشر": 13, "الرابع عشر": 14, "الخامس عشر": 15,
    "السادس عشر": 16, "السابع عشر": 17, "الثامن عشر": 18, "التاسع عشر": 19, "العشرون": 20, "الأولى": 1, "الاولى": 1,
    "الثانية": 2, "الثالثة": 3, "الرابعة": 4, "الخامسة": 5, "السادسة": 6, "السابعة": 7, "الثامنة": 8, "التاسعة": 9, "العاشرة": 10,
}


def parse_int(s):
    s = normalize(str(s or "")).strip()
    m = re.search(r"\d+", s)
    if m:
        return int(m.group(0))
    for k in sorted(ARABIC_ORDINALS, key=len, reverse=True):
        if normalize(k) in s:
            return ARABIC_ORDINALS[k]
    return None
