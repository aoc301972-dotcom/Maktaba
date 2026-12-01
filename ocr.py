# -*- coding: utf-8 -*-
"""
التعرف الضوئي على الحروف (OCR):
  - Tesseract (مضمّن مع البرنامج، يعمل على المعالج، متوازي على عدة أنوية)
  - محرك كرت الشاشة (Surya) كبرنامج منفصل يُستدعى عبر stdin/stdout
النتيجة دائماً أسطر Line بإحداثيات بالنقاط (pt) لتمر على نفس مرحلة الهيكلة.
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

import numpy as np
from PIL import Image, ImageOps

import arabic as A
from pdftext import Line, fix_brackets

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def app_base():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def exe_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------------ Tesseract
def tesseract_paths():
    cands = [os.path.join(app_base(), "tesseract"), os.path.join(exe_dir(), "tesseract"),
             r"C:\Program Files\Tesseract-OCR", r"C:\Program Files (x86)\Tesseract-OCR"]
    for d in cands:
        exe = os.path.join(d, "tesseract.exe")
        if os.path.isfile(exe):
            return exe, os.path.join(d, "tessdata")
    # لينكس/التطوير
    for p in ("/usr/bin/tesseract", "/usr/local/bin/tesseract"):
        if os.path.isfile(p):
            return p, None
    return None, None


def tesseract_available():
    exe, td = tesseract_paths()
    return exe is not None


def preprocess(img, deskew=True):
    """تحسين الصورة: رمادي، تباين، تصحيح الميلان."""
    g = ImageOps.grayscale(img)
    g = ImageOps.autocontrast(g, cutoff=1)
    if deskew:
        try:
            import cv2
            a = np.array(g)
            th = cv2.threshold(a, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
            coords = np.column_stack(np.where(th > 0))
            if len(coords) > 500:
                ang = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))[-1]
                if ang > 45:
                    ang -= 90
                if ang < -45:
                    ang += 90
                if 0.15 < abs(ang) < 8:
                    h, w = a.shape
                    M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
                    a = cv2.warpAffine(a, M, (w, h), flags=cv2.INTER_CUBIC, borderValue=255)
                    g = Image.fromarray(a)
        except Exception:
            pass
    return g


def detect_rules(img, dpi):
    """خطوط أفقية في الصورة (فاصل الهوامش) بالنقاط."""
    try:
        import cv2
        a = np.array(ImageOps.grayscale(img))
        h, w = a.shape
        th = cv2.threshold(a, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
        k = cv2.getStructuringElement(cv2.MORPH_RECT, (max(20, w // 10), 1))
        lines = cv2.morphologyEx(th, cv2.MORPH_OPEN, k)
        cnts = cv2.findContours(lines, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]
        out = []
        s = 72.0 / dpi
        for c in cnts:
            x, y, cw, ch = cv2.boundingRect(c)
            if cw > w * 0.12 and ch < max(8, dpi / 40):
                out.append(((y + ch / 2) * s, x * s, (x + cw) * s))
        return out
    except Exception:
        return []


def tesseract_ocr(img, dpi=300, lang="ara", psm=3):
    import pytesseract
    exe, td = tesseract_paths()
    if not exe:
        raise RuntimeError("محرك Tesseract غير موجود")
    pytesseract.pytesseract.tesseract_cmd = exe
    cfg = f"--oem 1 --psm {psm} -c preserve_interword_spaces=1"
    if td:
        # لا نمرر المسار في الأوامر: pytesseract على ويندوز يُبقي علامات التنصيص داخل المسار
        os.environ["TESSDATA_PREFIX"] = td
    env_backup = os.environ.get("OMP_THREAD_LIMIT")
    os.environ["OMP_THREAD_LIMIT"] = "1"
    try:
        d = pytesseract.image_to_data(img, lang=lang, config=cfg, output_type=pytesseract.Output.DICT)
    finally:
        if env_backup is None:
            os.environ.pop("OMP_THREAD_LIMIT", None)
    groups = {}
    for i in range(len(d["text"])):
        t = (d["text"][i] or "").strip()
        if not t:
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        g = groups.setdefault(key, {"words": [], "x0": 1e9, "y0": 1e9, "x1": 0, "y1": 0, "conf": []})
        x, y, w, h = d["left"][i], d["top"][i], d["width"][i], d["height"][i]
        try:
            wc = float(d["conf"][i])
        except Exception:
            wc = -1
        g["words"].append((x, t, wc))
        g.setdefault("hs", []).append(h)
        g["x0"] = min(g["x0"], x); g["y0"] = min(g["y0"], y); g["x1"] = max(g["x1"], x + w); g["y1"] = max(g["y1"], y + h)
        try:
            c = float(d["conf"][i])
            if c >= 0:
                g["conf"].append(c)
        except Exception:
            pass
    s = 72.0 / dpi
    lines = []
    for g in groups.values():
        words = g["words"]
        rtl = A.arabic_ratio(" ".join(w[1] for w in words)) > 0.4
        words.sort(key=lambda w: -w[0] if rtl else w[0])
        # حذف الكلمات الضعيفة جداً على أطراف السطر (زخارف وبقع)
        while words and 0 <= words[0][2] < 40:
            words.pop(0)
        while words and 0 <= words[-1][2] < 40:
            words.pop()
        if not words:
            continue
        wconf = [w[2] for w in words if w[2] >= 0]
        if wconf and sum(wconf) / len(wconf) < 35 and len(" ".join(w[1] for w in words)) < 25:
            continue
        g["conf"] = wconf or g["conf"]
        text = fix_brackets(A.fix_forms(" ".join(w[1] for w in words)))
        conf = (sum(g["conf"]) / len(g["conf"]) / 100.0) if g["conf"] else None
        lines.append(Line(text, g["x0"] * s, g["x1"] * s, g["y0"] * s, g["y1"] * s, est_size((g["x1"] - g["x0"]) * s, text), False, len(text), conf))
    lines.sort(key=lambda l: (l.y0 + l.y1) / 2)
    return _merge_same_row(lines)


def est_size(width_pt, text):
    """تقدير حجم الخط من متوسط عرض الحرف (أثبت من ارتفاع الكلمات في العربية)."""
    n = len(text.strip())
    if n == 0:
        return 10.0
    return round(width_pt / n * 1.9, 1)


def _merge_same_row(lines):
    """دمج قطع السطر الواحد التي فصلها Tesseract في كتل مختلفة."""
    out = []
    for l in lines:
        if out:
            p = out[-1]
            cy, pcy = (l.y0 + l.y1) / 2, (p.y0 + p.y1) / 2
            if abs(cy - pcy) < min(l.y1 - l.y0, p.y1 - p.y0) * 0.5 and (l.x1 < p.x0 or l.x0 > p.x1):
                right, left = (p, l) if p.x0 > l.x0 else (l, p)
                rtl = A.arabic_ratio(p.text + l.text) > 0.4
                text = (right.text + " " + left.text) if rtl else (left.text + " " + right.text)
                conf = None
                if p.conf is not None and l.conf is not None:
                    conf = (p.conf * p.n + l.conf * l.n) / max(1, p.n + l.n)
                out[-1] = Line(text, min(p.x0, l.x0), max(p.x1, l.x1), min(p.y0, l.y0), max(p.y1, l.y1), max(p.size, l.size), False, p.n + l.n, conf)
                continue
        out.append(l)
    return out


# ------------------------------------------------------------------ محرك كرت الشاشة
def gpu_engine_path():
    cands = [os.path.join(exe_dir(), "ocr_gpu", "MaktabaOCR.exe"),
             os.path.join(os.path.dirname(exe_dir()), "ocr_gpu", "MaktabaOCR.exe"),
             os.path.join(os.environ.get("LOCALAPPDATA", ""), "Maktaba", "ocr_gpu", "MaktabaOCR.exe")]
    for c in cands:
        if os.path.isfile(c):
            return c
    if os.environ.get("MAKTABA_GPU_ENGINE"):
        return os.environ["MAKTABA_GPU_ENGINE"]
    return None


class GpuEngine:
    """يشغّل محرك OCR على كرت الشاشة مرة واحدة ويرسل له الصفحات تباعاً."""

    def __init__(self, log=print):
        self.proc = None
        self.lock = threading.Lock()
        self.log = log
        self.ready = False
        self.info = {}

    def start(self, timeout=900):
        path = gpu_engine_path()
        if not path:
            raise RuntimeError("محرك كرت الشاشة غير مثبت")
        cmd = [path] if path.lower().endswith(".exe") else [sys.executable, path]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     text=True, encoding="utf-8", creationflags=NO_WINDOW, bufsize=1)
        t0 = time.time()
        while time.time() - t0 < timeout:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("توقف محرك كرت الشاشة أثناء التحميل")
            try:
                msg = json.loads(line)
            except Exception:
                continue
            if msg.get("status") == "ready":
                self.ready = True
                self.info = msg
                return msg
            if msg.get("status") == "loading":
                self.log("محرك كرت الشاشة: " + msg.get("msg", "جارٍ التحميل…"))
            if msg.get("error"):
                raise RuntimeError(msg["error"])
        raise RuntimeError("انتهت مهلة تحميل محرك كرت الشاشة")

    def ocr(self, image_path, dpi):
        with self.lock:
            if not self.ready:
                self.start()
            self.proc.stdin.write(json.dumps({"image": image_path}) + "\n")
            self.proc.stdin.flush()
            while True:
                line = self.proc.stdout.readline()
                if not line:
                    self.ready = False
                    raise RuntimeError("توقف محرك كرت الشاشة")
                try:
                    msg = json.loads(line)
                    break
                except Exception:
                    continue
        if msg.get("error"):
            raise RuntimeError(msg["error"])
        s = 72.0 / dpi
        lines = []
        for d in msg.get("lines", []):
            x0, y0, x1, y1 = d["bbox"]
            text = fix_brackets(A.fix_forms(re.sub(r"<[^>]+>", "", d.get("text", "")))).strip()
            if not text:
                continue
            lines.append(Line(text, x0 * s, x1 * s, y0 * s, y1 * s, est_size((x1 - x0) * s, text), False, len(text), d.get("conf")))
        lines.sort(key=lambda l: (l.y0 + l.y1) / 2)
        return _merge_same_row(lines)

    def stop(self):
        try:
            if self.proc:
                self.proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                self.proc.stdin.flush()
                self.proc.wait(5)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.proc = None
        self.ready = False
