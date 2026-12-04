# -*- coding: utf-8 -*-
"""
مكتبة الباحث — Maktaba
برنامج لاستيراد الكتب العربية (PDF) واستخراج نصوصها وفهرستها والبحث فيها وتحقيقها وتصديرها.
"""
import base64
import functools
import io
import json
import os
import subprocess
import sys
import threading
import time
import traceback

APP_NAME = "مكتبة الباحث"
APP_VERSION = "1.5.0"


def resource_path(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def data_dir():
    d = os.environ.get("MAKTABA_DATA") or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Maktaba")
    os.makedirs(d, exist_ok=True)
    return d


LOG_FILE = None


def log(msg):
    try:
        with open(LOG_FILE or os.path.join(data_dir(), "debug.log"), "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg) + "\n")
    except Exception:
        pass


def safe(fn):
    """كل دالة تستدعيها الواجهة: تُرجع {"__error": ...} بدل أن تفشل بصمت."""
    @functools.wraps(fn)
    def w(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:
            log(traceback.format_exc())
            return {"__error": str(e) or e.__class__.__name__}
    return w


def _first(res):
    if not res:
        return None
    if isinstance(res, (list, tuple)):
        return res[0] if res else None
    return str(res)


def _dialog_const(name):
    import webview
    fd = getattr(webview, "FileDialog", None)
    return getattr(fd, name) if fd is not None else getattr(webview, name + "_DIALOG")


class Api:
    def __init__(self, dev=False):
        from db import DB
        from jobs import Importer
        self._dev = dev
        self._window = None
        self._db = DB(os.path.join(data_dir(), "library.db"))
        self._imp = Importer(self._db, log=log)
        self._pdf_cache = {}
        self._last_dir = None

    # ============================================================ عام
    @safe
    def info(self):
        import ocr as O
        exe, td = O.tesseract_paths()
        langs = []
        if td and os.path.isdir(td):
            langs = sorted(f[:-12] for f in os.listdir(td) if f.endswith(".traineddata"))
        st = self._db.one("SELECT COUNT(*) books, IFNULL(SUM(pages),0) pages, IFNULL(SUM(ocr_pages),0) ocr, IFNULL(SUM(reviewed),0) rev FROM books")
        return {"version": APP_VERSION, "data_dir": data_dir(), "tesseract": bool(exe), "tess_langs": langs,
                "gpu": bool(O.gpu_engine_path()), "gpu_path": O.gpu_engine_path(), "stats": st, "cpu": os.cpu_count()}

    @safe
    def get_settings(self):
        g = self._db.get_setting
        if not g("font_v2"):  # الانتقال مرة واحدة إلى خط Noto Naskh Arabic
            for k, v in (("reader_font", "Noto Naskh Arabic"), ("export_font", "Noto Naskh Arabic"), ("reader_size", 22), ("reader_lh", 2)):
                self._db.set_setting(k, v)
            self._db.set_setting("font_v2", True)
        return {"ocr_engine": g("ocr_engine", "auto"), "ocr_dpi": g("ocr_dpi", 300), "ocr_threads": g("ocr_threads", max(2, (os.cpu_count() or 4) - 2)),
                "workers": g("workers", max(1, min(6, (os.cpu_count() or 2) // 2))), "ocr_lang": g("ocr_lang", "ara"), "deskew": g("deskew", True),
                "use_outline": g("use_outline", True), "export_font": g("export_font", "Noto Naskh Arabic"), "export_size": g("export_size", 15),
                "reader_font": g("reader_font", "Noto Naskh Arabic"), "reader_size": g("reader_size", 22),
                "reader_theme": g("reader_theme", "light"), "reader_lh": g("reader_lh", 2),
                "lib_view": g("lib_view", "covers"), "recent": g("recent", []) or [], "marks": g("marks", {}) or {}}

    @safe
    def set_settings(self, d):
        for k, v in (d or {}).items():
            self._db.set_setting(k, v)
        return True

    # ============================================================ نوافذ الملفات
    def _dlg(self, kind, **kw):
        if self._dev:
            return None
        for opts in (dict(kw, directory=self._last_dir or os.path.expanduser("~")), kw):
            try:
                return self._window.create_file_dialog(_dialog_const(kind), **opts)
            except Exception as e:
                log("dialog: " + repr(e))
        return None

    @safe
    def pick_files(self):
        res = self._dlg("OPEN", allow_multiple=True, file_types=("كتب PDF و Word (*.pdf;*.docx;*.doc)", "ملفات PDF (*.pdf)", "ملفات Word (*.docx;*.doc)", "كل الملفات (*.*)"))
        paths = list(res) if isinstance(res, (list, tuple)) else ([res] if res else [])
        if paths:
            self._last_dir = os.path.dirname(paths[0])
        return paths

    @safe
    def pick_folder(self):
        res = _first(self._dlg("FOLDER"))
        if res:
            self._last_dir = res
        return res

    def _ask_save(self, name, kind):
        types = {"docx": ("مستند Word (*.docx)",), "txt": ("ملف نصي (*.txt)",), "json": ("ملف JSON (*.json)",),
                 "pdf": ("ملف PDF (*.pdf)",), "db": ("نسخة احتياطية (*.db)",)}.get(kind, ("كل الملفات (*.*)",))
        if self._dev:
            out = os.environ.get("MAKTABA_DEV_OUT", "/tmp")
            return os.path.join(out, name)
        path = _first(self._dlg("SAVE", save_filename=name, file_types=types))
        if path and not os.path.splitext(path)[1]:
            path += "." + kind
        if path:
            self._last_dir = os.path.dirname(path)
        return path

    @safe
    def show_in_folder(self, path):
        if sys.platform == "win32":
            if os.path.exists(path):
                subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
            else:
                os.startfile(os.path.dirname(path))
        return True

    @safe
    def open_file(self, path):
        if sys.platform == "win32":
            os.startfile(path)
        return True

    # ============================================================ الاستيراد
    @safe
    def import_paths(self, paths, recursive=True, meta=None, start=True):
        r = self._imp.add(paths or [], recursive, meta)
        if start and r["added"]:
            self._imp.start()
        return r

    @safe
    def import_status(self):
        return self._imp.status()

    @safe
    def import_start(self):
        return self._imp.start()

    @safe
    def import_stop(self):
        self._imp.stop()
        return True

    # ============================================================ الكتب
    @safe
    def books(self, f=None):
        f = f or {}
        where, args = [], []
        if f.get("q"):
            import arabic as A
            where.append("(title LIKE ? OR author LIKE ? OR tags LIKE ? OR topic LIKE ?)")
            args += ["%" + f["q"] + "%"] * 4
        for k in ("science", "author", "topic"):
            if f.get(k) is not None and f.get(k) != "__all":
                where.append(f"IFNULL({k},'')=?"); args.append(f[k])
        if f.get("status"):
            if f["status"] == "unreviewed":
                where.append("reviewed < pages")
            elif f["status"] == "ocr":
                where.append("ocr_pages > 0")
            else:
                where.append("status=?"); args.append(f["status"])
        w = ("WHERE " + " AND ".join(where)) if where else ""
        order = {"title": "title", "author": "author, title", "recent": "created DESC", "pages": "pages DESC"}.get(f.get("sort"), "created DESC")
        total = self._db.one(f"SELECT COUNT(*) c FROM books {w}", tuple(args))["c"]
        rows = self._db.q(f"SELECT b.*, (SELECT COUNT(*) FROM files WHERE book_id=b.id) files, (SELECT COUNT(DISTINCT volume) FROM files WHERE book_id=b.id) vols, "
                          f"(SELECT COUNT(*) FROM files WHERE book_id=b.id AND status='error') errors FROM books b {w} ORDER BY {order} LIMIT ? OFFSET ?",
                          tuple(args) + (int(f.get("limit", 60)), int(f.get("offset", 0))))
        return {"total": total, "books": rows}

    @safe
    def facets(self):
        out = {}
        for k in ("science", "author", "topic"):
            out[k] = self._db.q(f"SELECT IFNULL({k},'') v, COUNT(*) c FROM books GROUP BY IFNULL({k},'') ORDER BY c DESC, v LIMIT 400")
        out["status"] = self._db.q("SELECT status v, COUNT(*) c FROM books GROUP BY status")
        return out

    @safe
    def book(self, bid):
        b = self._db.one("SELECT * FROM books WHERE id=?", (bid,))
        if not b:
            return None
        b["files"] = self._db.q("SELECT id, name, path, volume, pages, status, error FROM files WHERE book_id=? ORDER BY volume, id", (bid,))
        b["volumes"] = self._db.q("SELECT volume, COUNT(*) pages, SUM(reviewed) reviewed, SUM(method!='text') ocr, MIN(printed) pmin, MAX(printed) pmax FROM pages WHERE book_id=? GROUP BY volume ORDER BY volume", (bid,))
        b["needs_ocr"] = (self._db.one("SELECT COUNT(*) c FROM pages WHERE book_id=? AND needs_ocr=1", (bid,)) or {}).get("c", 0)
        for fl in b["files"]:
            fl["exists"] = os.path.exists(fl["path"])
        return b

    @safe
    def update_book(self, bid, fields):
        self._db.update_book(bid, **fields)
        return self._db.one("SELECT * FROM books WHERE id=?", (bid,))

    @safe
    def bulk_update(self, ids, fields):
        for i in ids:
            self._db.update_book(int(i), **{k: v for k, v in fields.items() if v not in (None, "")})
        return len(ids)

    @safe
    def delete_books(self, ids):
        for i in ids:
            self._db.delete_book(int(i))
        return True

    @safe
    def reprocess_book(self, bid, force_ocr=False):
        self._imp.requeue_book(bid, force_ocr)
        self._imp.start()
        return True

    @safe
    def relink_file(self, file_id):
        res = self._dlg("OPEN", file_types=("كتب PDF و Word (*.pdf;*.docx;*.doc)",))
        p = _first(res)
        if p:
            self._db.x("UPDATE files SET path=? WHERE id=?", (p, file_id))
        return p

    # ============================================================ القارئ والتحقيق
    def _page_obj(self, p):
        import search as SR
        b = self._db.one("SELECT id, title, author FROM books WHERE id=?", (p["book_id"],))
        multi = (self._db.one("SELECT COUNT(DISTINCT volume) c FROM files WHERE book_id=?", (p["book_id"],)) or {"c": 1})["c"] > 1
        p = dict(p)
        p["footnotes"] = json.loads(p["footnotes"] or "[]")
        p["cite"] = SR.citation(b, p, multi)
        p["path"] = SR.heading_path(self._db, p["book_id"], p["volume"], p["pidx"])
        p["vol_pages"] = (self._db.one("SELECT COUNT(*) c FROM pages WHERE book_id=? AND volume=?", (p["book_id"], p["volume"])) or {}).get("c", 0)
        p["book_title"] = b["title"]
        p["multi"] = multi
        return p

    @safe
    def page(self, bid, volume=None, pidx=0):
        if volume is None:
            r = self._db.one("SELECT MIN(volume) v FROM pages WHERE book_id=?", (bid,))
            volume = r["v"] if r else 1
        pidx = max(0, int(pidx))
        p = self._db.one("SELECT * FROM pages WHERE book_id=? AND volume=? AND pidx=?", (bid, volume, pidx))
        if not p:
            p = self._db.one("SELECT * FROM pages WHERE book_id=? AND volume=? ORDER BY pidx DESC LIMIT 1", (bid, volume))
        if not p:
            return None
        return self._page_obj(p)

    @safe
    def page_by_id(self, pid):
        p = self._db.one("SELECT * FROM pages WHERE id=?", (pid,))
        return self._page_obj(p) if p else None

    @safe
    def goto_printed(self, bid, volume, printed):
        p = self._db.one("SELECT * FROM pages WHERE book_id=? AND volume=? AND printed=? ORDER BY printed_guess LIMIT 1", (bid, volume, int(printed)))
        return self._page_obj(p) if p else None

    @safe
    def next_unreviewed(self, bid, volume, pidx):
        p = self._db.one("SELECT * FROM pages WHERE book_id=? AND reviewed=0 AND (volume>? OR (volume=? AND pidx>?)) ORDER BY volume, pidx LIMIT 1", (bid, volume, volume, pidx))
        if not p:
            p = self._db.one("SELECT * FROM pages WHERE book_id=? AND reviewed=0 ORDER BY (method='text'), conf, volume, pidx LIMIT 1", (bid,))
        return self._page_obj(p) if p else None

    @safe
    def page_image(self, pid, dpi=110):
        import pdftext as P
        from jobs import PDFIUM_LOCK
        p = self._db.one("SELECT file_id, pidx FROM pages WHERE id=?", (pid,))
        f = self._db.one("SELECT path FROM files WHERE id=?", (p["file_id"],))
        if f["path"].lower().endswith((".docx", ".doc")):
            return {"__error": "هذه الصفحة من ملف Word — النص المعروض هو نص الملف الأصلي نفسه"}
        if not os.path.exists(f["path"]):
            return {"__error": "الملف الأصلي غير موجود في مكانه: " + f["path"]}
        with PDFIUM_LOCK:
            pdf = self._pdf_cache.get(f["path"])
            if pdf is None:
                if len(self._pdf_cache) > 4:
                    k, old = self._pdf_cache.popitem()
                    try:
                        old.close()
                    except Exception:
                        pass
                pdf = P.open_pdf(f["path"])
                self._pdf_cache[f["path"]] = pdf
            page = pdf[p["pidx"]]
            img = P.render_page(page, dpi=int(dpi))
            page.close()
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=85)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

    @safe
    def save_page(self, pid, text=None, footnotes=None, reviewed=None, printed=None):
        self._db.update_page(pid, text=text, footnotes=footnotes, method="edit" if (text is not None or footnotes is not None) else None,
                             reviewed=reviewed, printed=printed)
        return self.page_by_id(pid)

    @safe
    def set_reviewed(self, pid, val=True):
        self._db.update_page(pid, reviewed=bool(val))
        return True

    @safe
    def ocr_page(self, pid, engine=None):
        p = self._db.one("SELECT method FROM pages WHERE id=?", (pid,))
        if p and p["method"] == "docx":
            return {"__error": "صفحات ملفات Word لا تحتاج OCR"}
        self._imp.ocr_one(pid, engine)
        return self.page_by_id(pid)

    @safe
    def toc(self, bid):
        return self._db.q("SELECT id, volume, pidx, level, kind, title, source FROM toc WHERE book_id=? ORDER BY volume, pidx, ord", (bid,))

    @safe
    def toc_update(self, tid, level=None, title=None):
        if level is not None:
            self._db.x("UPDATE toc SET level=? WHERE id=?", (int(level), tid))
        if title is not None:
            self._db.x("UPDATE toc SET title=? WHERE id=?", (title, tid))
        return True

    @safe
    def toc_delete(self, tid):
        self._db.x("DELETE FROM toc WHERE id=?", (tid,))
        return True

    @safe
    def toc_add(self, pid, title, level=3):
        import structure as S
        p = self._db.one("SELECT * FROM pages WHERE id=?", (pid,))
        kind, lv = S.heading_kind(title)
        self._db.x("INSERT INTO toc(book_id,file_id,volume,pidx,level,kind,title,source,ord) VALUES(?,?,?,?,?,?,?,?,?)",
                   (p["book_id"], p["file_id"], p["volume"], p["pidx"], int(level if level is not None else (lv or 3)), kind or "عنوان", title, "user", 20000))
        return True

    # ============================================================ البحث
    @safe
    def search(self, params):
        import search as SR
        t0 = time.time()
        p = params or {}
        r = SR.search(self._db, p.get("q", ""), p.get("mode", "all"), p.get("scope", "both"), p.get("exclude", ""),
                      p.get("filters") or {}, int(p.get("limit", 50)), int(p.get("offset", 0)), int(p.get("near", 10)))
        r["ms"] = int((time.time() - t0) * 1000)
        return r

    @safe
    def export_search(self, params, kind):
        import search as SR, exporter as E
        p = dict(params or {})
        r = SR.search(self._db, p.get("q", ""), p.get("mode", "all"), p.get("scope", "both"), p.get("exclude", ""), p.get("filters") or {}, 5000, 0)
        path = self._ask_save("نتائج البحث - " + p.get("q", "")[:30] + "." + kind, kind)
        if not path:
            return None
        return E.export_results(r["results"], path, kind, p.get("q", ""))

    # ============================================================ التصدير
    @safe
    def export_book(self, bid, kind, opts=None):
        import exporter as E
        b = self._db.one("SELECT title, author FROM books WHERE id=?", (bid,))
        name = (b["title"] + (" - " + b["author"] if b.get("author") else "")).replace("/", "_").replace("\\", "_")[:120]
        path = self._ask_save(name + "." + kind, kind)
        if not path:
            return None
        fn = {"txt": E.export_txt, "json": E.export_json, "docx": E.export_docx, "pdf": E.export_pdf}[kind]
        return fn(self._db, bid, path, opts or {})

    @safe
    def backup_db(self):
        path = self._ask_save("مكتبة الباحث - نسخة احتياطية " + time.strftime("%Y-%m-%d") + ".db", "db")
        if not path:
            return None
        import sqlite3
        dst = sqlite3.connect(path)
        with self._db.lock:
            self._db.con.backup(dst)
        dst.close()
        return path


# ================================================================ وضع التطوير (متصفح)
def run_dev(port=8765):
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    api = Api(dev=True)
    html_path = resource_path("index.html")

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = open(html_path, "rb").read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            name = self.path.split("/api/")[-1]
            n = int(self.headers.get("Content-Length", 0))
            args = json.loads(self.rfile.read(n) or b"[]")
            fn = getattr(api, name, None)
            res = fn(*args) if fn and not name.startswith("_") else {"__error": "unknown " + name}
            out = json.dumps(res, ensure_ascii=False, default=str).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(out)

    print(f"dev server on http://127.0.0.1:{port}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()


def selftest(out_path):
    """فحص سريع بعد البناء: يتأكد أن كل المكتبات مضمّنة وتعمل."""
    lines = []
    def ok(name, fn):
        try:
            r = fn()
            lines.append(f"OK   {name}: {r}")
        except Exception as e:
            lines.append(f"FAIL {name}: {e!r}")
    import importlib
    for m in ("arabic", "pdftext", "docxtext", "docconv", "structure", "ocr", "db", "jobs", "search", "exporter", "webview", "pypdfium2", "pytesseract", "cv2", "docx", "reportlab", "PIL", "numpy"):
        ok("import " + m, lambda m=m: getattr(importlib.import_module(m), "__name__"))
    import ocr as O
    ok("tesseract path", lambda: O.tesseract_paths())
    def tess():
        from PIL import Image, ImageDraw
        img = Image.new("L", (600, 120), 255)
        ImageDraw.Draw(img).text((20, 40), "Hello World 2026", fill=0)
        img = img.resize((1800, 360))
        import pytesseract
        exe, td = O.tesseract_paths()
        pytesseract.pytesseract.tesseract_cmd = exe
        cfg = ""
        if td:
            os.environ["TESSDATA_PREFIX"] = td
        langs = pytesseract.get_languages(config=cfg)
        return f"langs={langs} text={pytesseract.image_to_string(img, lang='eng', config=cfg).strip()!r}"
    ok("tesseract run", tess)
    def pdf():
        import pypdfium2 as pdfium
        d = pdfium.PdfDocument.new()
        d.new_page(200, 200)
        import pdftext as P
        r = P.extract_page(d[0])
        return f"pages={len(d)} needs_ocr={r['needs_ocr']}"
    ok("pdfium", pdf)
    ok("db", lambda: __import__("db").DB(os.path.join(data_dir(), "selftest.db")).q("SELECT 1 x"))
    ok("fonts for pdf", lambda: __import__("exporter")._font_files())
    def noto():
        p = resource_path(os.path.join("fonts", "NotoNaskhArabic-Regular.ttf"))
        if not os.path.isfile(p) or os.path.getsize(p) < 50000:
            raise RuntimeError("خط Noto Naskh Arabic غير مضمّن: " + p)
        return f"{os.path.getsize(p)} bytes"
    ok("bundled Noto Naskh font", noto)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))



def free_port():
    """منفذ محلي فارغ لهذا البرنامج وحده — حتى لا يعرض برنامج آخر مفتوح واجهته داخل نافذتنا."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port

def main():
    if "--selftest" in sys.argv:
        selftest(sys.argv[sys.argv.index("--selftest") + 1])
        return
    if "--dev" in sys.argv:
        run_dev(int(sys.argv[sys.argv.index("--dev") + 1]) if len(sys.argv) > sys.argv.index("--dev") + 1 else 8765)
        return
    import webview
    api = Api()
    window = webview.create_window(APP_NAME, url=resource_path("index.html"), js_api=api, width=1440, height=900,
                                   min_size=(1100, 680), maximized=True, background_color="#FFFFFF", text_select=True)
    api._window = window
    try:
        webview.settings["ALLOW_DOWNLOADS"] = True
    except Exception:
        pass
    webview.start(gui="edgechromium", private_mode=False, http_port=free_port(), storage_path=os.path.join(data_dir(), "webview"))


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    if sys.stdout is None or sys.stderr is None:
        try:
            _f = open(os.path.join(data_dir(), "debug.log"), "a", encoding="utf-8", buffering=1)
        except Exception:
            _f = open(os.devnull, "w")
        sys.stdout = sys.stdout or _f
        sys.stderr = sys.stderr or _f
    main()
