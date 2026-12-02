# -*- coding: utf-8 -*-
"""
الاستيراد الجماعي:
  المرحلة 1: استخراج النص من الملفات بالتوازي (عمليات منفصلة)
  المرحلة 2: OCR للصفحات المصوّرة بالتوازي (Tesseract) أو عبر كرت الشاشة
  المرحلة 3: الهيكلة (عناوين/هوامش/ترقيم) والحفظ والفهرسة
"""
import concurrent.futures as cf
import hashlib
import json
import os
import tempfile
import threading
import time
import traceback
import zipfile

import arabic as A
import structure as S

PDFIUM_LOCK = threading.Lock()
SUPPORTED = (".pdf", ".docx", ".doc")


# ------------------------------------------------------------------ مساعدات الملفات
def scan_paths(paths, recursive=True):
    out = []
    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                for f in sorted(files):
                    if f.lower().endswith(SUPPORTED) and not f.startswith("~$"):
                        out.append(os.path.join(root, f))
                if not recursive:
                    break
        elif os.path.isfile(p) and p.lower().endswith(SUPPORTED) and not os.path.basename(p).startswith("~$"):
            out.append(p)
    return out


def file_key(path):
    h = hashlib.sha1()
    size = os.path.getsize(path)
    h.update(str(size).encode())
    with open(path, "rb") as f:
        h.update(f.read(1 << 20))
        if size > (1 << 20):
            f.seek(max(0, size - 65536))
            h.update(f.read())
    return h.hexdigest()


# ------------------------------------------------------------------ عامل الاستخراج (يعمل في عملية منفصلة)
def extract_file(path, force_ocr=False):
    if path.lower().endswith(".docx"):
        try:
            import docxtext
            r = docxtext.extract(path)
            r["docx"] = True
            return r
        except zipfile.BadZipFile:
            return {"error": "ملف Word تالف أو ليس بصيغة docx"}
        except Exception as e:
            return {"error": "تعذر قراءة ملف Word: " + str(e), "trace": traceback.format_exc()}
    import pdftext as P
    try:
        pdf = P.open_pdf(path)
    except Exception as e:
        msg = str(e)
        if "password" in msg.lower() or "Incorrect" in msg:
            return {"error": "الملف محمي بكلمة مرور"}
        return {"error": "تعذر فتح الملف: " + msg}
    try:
        n = len(pdf)
        pages = []
        first_text = []
        for i in range(n):
            page = pdf[i]
            try:
                d = P.extract_page(page)
            except Exception as e:
                W, H = page.get_size()
                d = {"lines": [], "width": W, "height": H, "rules": [], "needs_ocr": True, "reason": "خطأ في الاستخراج", "n_letters": 0, "image_ratio": 1}
            if force_ocr:
                d["needs_ocr"], d["reason"] = True, "إعادة OCR"
            if d["n_letters"] == 0 and not d["needs_ocr"] and d.get("image_ratio", 0) > 0.05:
                d["needs_ocr"], d["reason"] = True, "صفحة مصوّرة"
            d["lines"] = [l.to_dict() for l in d["lines"]]
            pages.append(d)
            if i < 6:
                first_text.append(" ".join(l["text"] for l in d["lines"][:15]))
            page.close()
        toc = P.pdf_toc(pdf)
        meta = P.pdf_meta(pdf)
        return {"pages": pages, "toc": toc, "meta": meta, "n": n, "first_text": " ".join(first_text)}
    except Exception as e:
        return {"error": "خطأ أثناء الاستخراج: " + str(e), "trace": traceback.format_exc()}
    finally:
        try:
            pdf.close()
        except Exception:
            pass


# ------------------------------------------------------------------ المدير
class Importer:
    def __init__(self, db, log=print):
        self.db = db
        self.log = log
        self.thread = None
        self.cancel = threading.Event()
        self.gpu = None
        self.state = self._fresh_state()
        self.lock = threading.Lock()

    def _fresh_state(self):
        return {"running": False, "phase": "", "files_total": 0, "files_done": 0, "ocr_total": 0, "ocr_done": 0,
                "pages_done": 0, "current": "", "errors": [], "started": None, "engine": "", "log": []}

    def _log(self, msg):
        self.state["log"] = (self.state["log"] + [time.strftime("%H:%M:%S ") + msg])[-80:]
        self.log(msg)

    def settings(self):
        g = self.db.get_setting
        return {"engine": g("ocr_engine", "auto"), "dpi": int(g("ocr_dpi", 300)), "threads": int(g("ocr_threads", max(2, (os.cpu_count() or 4) - 2))),
                "workers": int(g("workers", max(1, min(6, (os.cpu_count() or 2) // 2)))), "lang": g("ocr_lang", "ara"),
                "use_outline": bool(g("use_outline", True)), "deskew": bool(g("deskew", True))}

    # -------------------------------------------------------------- إضافة ملفات
    def add(self, paths, recursive=True, meta=None):
        files = scan_paths(paths, recursive)
        added, skipped, books = 0, 0, {}
        for path in files:
            try:
                key = file_key(path)
            except Exception:
                skipped += 1
                continue
            ex = self.db.file_by_key(key)
            if ex:
                if not os.path.exists(ex["path"]) and ex["path"] != path:
                    self.db.x("UPDATE files SET path=? WHERE id=?", (path, ex["id"]))
                skipped += 1
                continue
            name = os.path.basename(path)
            vol = S.detect_volume(name)
            btitle = S.base_title(name)
            title, author = S.split_title_author(btitle)
            if meta and meta.get("author"):
                author = meta["author"]
            gkey = (os.path.dirname(path), A.normalize(btitle))
            bid = books.get(gkey)
            if not bid:
                ex_b = self.db.find_book_by_title(title, author)
                if ex_b:
                    bid = ex_b["id"]
                else:
                    bid = self.db.add_book(title=title, author=author, science=(meta or {}).get("science") or S.guess_science(title),
                                           topic=(meta or {}).get("topic", ""), tags="", status="pending")
                books[gkey] = bid
            self.db.add_file(bid, path, vol or 1, key)
            added += 1
        # ترقيم الأجزاء داخل كل كتاب إن لم تُكتشف
        for bid in set(books.values()):
            fs = self.db.q("SELECT id, name, volume FROM files WHERE book_id=? ORDER BY name", (bid,))
            if len(fs) > 1 and len({f["volume"] for f in fs}) < len(fs):
                for i, f in enumerate(fs, 1):
                    self.db.x("UPDATE files SET volume=? WHERE id=?", (i, f["id"]), commit=False)
                self.db.con.commit()
        return {"found": len(files), "added": added, "skipped": skipped, "books": len(set(books.values()))}

    def requeue_book(self, bid, force_ocr=False):
        self.db.x("UPDATE files SET status='pending', opts=? WHERE book_id=?", (json.dumps({"force_ocr": force_ocr}), bid))
        self.db.x("UPDATE books SET status='pending' WHERE id=?", (bid,))

    # -------------------------------------------------------------- التشغيل
    def start(self):
        if self.thread and self.thread.is_alive():
            return False
        self.cancel.clear()
        self.state = self._fresh_state()
        self.state["running"] = True
        self.state["started"] = time.time()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.cancel.set()

    def status(self):
        s = dict(self.state)
        s["pending"] = (self.db.one("SELECT COUNT(*) c FROM files WHERE status='pending'") or {}).get("c", 0)
        if s["started"]:
            s["elapsed"] = time.time() - s["started"]
        return s

    def _engine(self, st):
        import ocr as O
        e = st["engine"]
        if e == "auto":
            e = "gpu" if O.gpu_engine_path() else "tesseract"
        if e == "gpu":
            try:
                if not self.gpu:
                    self.gpu = O.GpuEngine(log=self._log)
                if not self.gpu.ready:
                    self._log("تحميل محرك كرت الشاشة… (قد يستغرق دقائق في أول مرة)")
                    info = self.gpu.start()
                    self._log("محرك كرت الشاشة جاهز ✓ " + str(info.get("device", "")))
                return "gpu"
            except Exception as ex:
                self._log(f"تعذر تشغيل محرك كرت الشاشة ({ex}) — سيُستخدم Tesseract")
                self.gpu = None
        if not O.tesseract_available():
            return None
        return "tesseract"

    def _run(self):
        st = self.settings()
        files = self.db.q("SELECT * FROM files WHERE status='pending' ORDER BY book_id, volume, id")
        self.state["files_total"] = len(files)
        if not files:
            self.state["running"] = False
            return
        self._log(f"بدء معالجة {len(files)} ملف")
        files = self._convert_docs(files)
        if self.cancel.is_set():
            self.state["running"] = False
            return
        workers = max(1, st["workers"])
        try:
            ex = cf.ProcessPoolExecutor(max_workers=workers)
            use_proc = True
        except Exception:
            ex = cf.ThreadPoolExecutor(max_workers=1)
            use_proc = False
        ocr_pool = cf.ThreadPoolExecutor(max_workers=max(1, st["threads"]))
        try:
            it = iter(files)
            inflight = {}

            def submit_next():
                f = next(it, None)
                if f is None:
                    return False
                opts = json.loads(f.get("opts") or "{}")
                fut = ex.submit(extract_file, f.get("_src") or f["path"], bool(opts.get("force_ocr")))
                inflight[fut] = f
                return True

            for _ in range(workers * 2):
                if not submit_next():
                    break
            while inflight and not self.cancel.is_set():
                done, _ = cf.wait(list(inflight), timeout=0.5, return_when=cf.FIRST_COMPLETED)
                for fut in done:
                    f = inflight.pop(fut)
                    submit_next()
                    try:
                        res = fut.result()
                    except Exception as e:
                        res = {"error": "تعطل عامل الاستخراج: " + str(e)}
                        if use_proc:
                            self._log("تعذر استخدام العمليات المتوازية — التحويل إلى المعالجة المتتالية")
                    self._process_result(f, res, st, ocr_pool)
                    self.state["files_done"] += 1
        except Exception as e:
            self._log("خطأ عام: " + str(e))
            self.state["errors"].append({"file": "", "error": traceback.format_exc()[-800:]})
        finally:
            ex.shutdown(wait=False, cancel_futures=True)
            ocr_pool.shutdown(wait=False, cancel_futures=True)
            self.state["running"] = False
            self.state["phase"] = "انتهى" if not self.cancel.is_set() else "أوقف"
            self._log("انتهت المعالجة" if not self.cancel.is_set() else "تم الإيقاف")

    def _convert_docs(self, files):
        """تحويل ملفات .doc القديمة إلى docx دفعة واحدة قبل المعالجة."""
        docs = [f for f in files if f["path"].lower().endswith(".doc")]
        if not docs:
            return files
        import docconv
        cd = docconv.cache_dir(os.path.dirname(self.db.path))
        self.state["phase"] = f"تحويل {len(docs)} ملف Word قديم (.doc) إلى docx"
        self._log(self.state["phase"] + " — عبر Microsoft Word في الخلفية")
        failed = set()
        for i in range(0, len(docs), 25):
            if self.cancel.is_set():
                break
            chunk = docs[i:i + 25]
            pairs = [(f["path"], os.path.join(cd, f["fkey"] + ".docx")) for f in chunk]
            self.state["current"] = f"{i + 1}–{i + len(chunk)} من {len(docs)}"
            res = docconv.convert(pairs, log=self._log)
            for f, (src, dst) in zip(chunk, pairs):
                err = res.get(dst)
                if os.path.isfile(dst) and not err:
                    f["_src"] = dst
                else:
                    msg = err or "تعذر تحويل الملف"
                    self.db.x("UPDATE files SET status='error', error=? WHERE id=?", (msg, f["id"]))
                    self.db.refresh_book_stats(f["book_id"])
                    self.state["errors"].append({"file": f["name"], "error": msg})
                    self._log(f"✗ {f['name']}: {msg}")
                    failed.add(f["id"])
        self.state["files_done"] += len(failed)
        return [f for f in files if f["id"] not in failed]

    def _process_result(self, f, res, st, ocr_pool):
        name = f["name"]
        self.state["current"] = name
        if res.get("error"):
            self.db.x("UPDATE files SET status='error', error=? WHERE id=?", (res["error"], f["id"]))
            self.db.refresh_book_stats(f["book_id"])
            self.state["errors"].append({"file": name, "error": res["error"]})
            self._log(f"✗ {name}: {res['error']}")
            return
        if res.get("docx"):
            results = res["results"]
            n = len(results)
            try:
                self.db.store_file_pages(f, results, ["docx"] * n, [None] * n, [False] * n, res["toc"], res.get("bsize"), set())
            except Exception as e:
                self.db.x("UPDATE files SET status='error', error=? WHERE id=?", (str(e), f["id"]))
                self.state["errors"].append({"file": name, "error": str(e)})
                return
            if f["volume"] in (None, 1):
                vol = S.detect_volume(name, res.get("first_text", ""))
                if vol and vol != f["volume"]:
                    for t in ("files", "pages", "toc"):
                        self.db.x(f"UPDATE {t} SET volume=? WHERE {'id' if t == 'files' else 'file_id'}=?", (vol, f["id"]))
            self.state["pages_done"] += n
            self._log(f"✓ {name}: {n} صفحة (Word{'، بصفحات Word الأصلية' if res.get('paged_by_word') else '، صفحات تقريبية'})")
            return
        from pdftext import Line
        pages = res["pages"]
        for p in pages:
            p["lines"] = [Line.from_dict(d) for d in p["lines"]]
        methods = ["text"] * len(pages)
        confs = [None] * len(pages)
        need = [i for i, p in enumerate(pages) if p["needs_ocr"]]
        needs_flag = [False] * len(pages)
        if need:
            engine = self._engine(st)
            self.state["engine"] = engine or "لا يوجد"
            if engine is None:
                self._log(f"⚠ {name}: {len(need)} صفحة تحتاج OCR لكن محرك OCR غير متوفر")
                for i in need:
                    needs_flag[i] = True
            else:
                self.state["phase"] = f"OCR ({'كرت الشاشة' if engine == 'gpu' else 'Tesseract'})"
                self.state["ocr_total"] += len(need)
                self._log(f"OCR لـ {len(need)} صفحة من «{name}»")
                results = self._ocr_pages(f["path"], need, engine, st, ocr_pool)
                for i, (lines, rules, err) in results.items():
                    if err:
                        needs_flag[i] = True
                        pages[i]["reason"] = "فشل OCR: " + err
                        continue
                    pages[i]["lines"] = lines
                    pages[i]["rules"] = rules
                    pages[i]["ocr"] = True
                    methods[i] = "gpu" if engine == "gpu" else "ocr"
                    cs = [l.conf for l in lines if l.conf is not None]
                    confs[i] = round(sum(cs) / len(cs), 3) if cs else None
        if self.cancel.is_set():
            return
        self.state["phase"] = "الهيكلة والفهرسة"
        t_idx = [i for i, m in enumerate(methods) if m == "text"]
        o_idx = [i for i, m in enumerate(methods) if m != "text"]
        text_pages = [pages[i] for i in t_idx]
        ocr_pages = [pages[i] for i in o_idx]
        # حجم الخط الأساسي والترويسات يُحسبان لكل نوع (نصي/مصوّر) على حدة
        results = [None] * len(pages)
        for idxs in (t_idx, o_idx):
            if not idxs:
                continue
            r, bsize, running = S.analyze_pages([pages[i] for i in idxs], fill_printed=False)
            for k, i in enumerate(idxs):
                results[i] = r[k]
        S._fill_printed(results)
        for i, r in enumerate(results):
            r["reason"] = pages[i].get("reason", "") if needs_flag[i] or methods[i] != "text" else ""
        toc = []
        if st["use_outline"] and len(res.get("toc") or []) >= 3:
            for t in res["toc"]:
                kind, lv = S.heading_kind(t["title"])
                toc.append({"title": t["title"], "level": t["level"] + 1, "kind": kind or "عنوان", "page": t["page"], "source": "pdf"})
        else:
            for i, r in enumerate(results):
                for h in r["headings"]:
                    toc.append({"title": h["title"], "level": h["level"], "kind": h["kind"], "page": i, "source": "auto"})
        try:
            bs = S.body_size(text_pages or ocr_pages)
            self.db.store_file_pages(f, results, methods, confs, needs_flag, toc, bs, S.find_running(text_pages or ocr_pages))
        except Exception as e:
            self.db.x("UPDATE files SET status='error', error=? WHERE id=?", (str(e), f["id"]))
            self.state["errors"].append({"file": name, "error": str(e)})
            self._log(f"✗ {name}: {e}")
            return
        # بيانات من أول الصفحات
        if f["volume"] in (None, 1):
            vol = S.detect_volume(name, res.get("first_text", ""))
            if vol and vol != f["volume"]:
                self.db.x("UPDATE files SET volume=? WHERE id=?", (vol, f["id"]))
                self.db.x("UPDATE pages SET volume=? WHERE file_id=?", (vol, f["id"]))
                self.db.x("UPDATE toc SET volume=? WHERE file_id=?", (vol, f["id"]))
        self.state["pages_done"] += len(pages)
        self._log(f"✓ {name}: {len(pages)} صفحة" + (f" (OCR: {len(need)})" if need else ""))

    def _ocr_pages(self, path, idxs, engine, st, pool):
        import pdftext as P
        import ocr as O
        out = {}
        dpi = st["dpi"]
        with PDFIUM_LOCK:
            pdf = P.open_pdf(path)
        tmpdir = tempfile.mkdtemp(prefix="maktaba_")

        def render(i):
            with PDFIUM_LOCK:
                page = pdf[i]
                img = P.render_page(page, dpi=dpi, gray=True)
                page.close()
            return img

        def job(i):
            if self.cancel.is_set():
                return i, ([], [], "أوقف")
            try:
                img = render(i)
                g = O.preprocess(img, deskew=st["deskew"])
                rules = O.detect_rules(g, dpi)
                if engine == "gpu":
                    fp = os.path.join(tmpdir, f"p{i}.png")
                    g.save(fp)
                    try:
                        lines = self.gpu.ocr(fp, dpi)
                    finally:
                        try:
                            os.remove(fp)
                        except Exception:
                            pass
                else:
                    lines = O.tesseract_ocr(g, dpi, lang=st["lang"])
                return i, (lines, rules, None)
            except Exception as e:
                return i, ([], [], str(e))
            finally:
                self.state["ocr_done"] += 1

        try:
            if engine == "gpu":
                for i in idxs:
                    k, v = job(i)
                    out[k] = v
            else:
                for k, v in pool.map(job, idxs):
                    out[k] = v
        finally:
            with PDFIUM_LOCK:
                pdf.close()
            try:
                os.rmdir(tmpdir)
            except Exception:
                pass
        return out

    # -------------------------------------------------------------- OCR لصفحة واحدة من القارئ
    def ocr_one(self, page_id, engine=None):
        import pdftext as P
        import ocr as O
        p = self.db.one("SELECT * FROM pages WHERE id=?", (page_id,))
        f = self.db.one("SELECT * FROM files WHERE id=?", (p["file_id"],))
        st = self.settings()
        if engine:
            st["engine"] = engine
        eng = self._engine(st)
        if not eng:
            raise RuntimeError("لا يوجد محرك OCR")
        with PDFIUM_LOCK:
            pdf = P.open_pdf(f["path"])
            page = pdf[p["pidx"]]
            W, H = page.get_size()
            img = P.render_page(page, dpi=st["dpi"], gray=True)
            page.close()
            pdf.close()
        g = O.preprocess(img, deskew=st["deskew"])
        if eng == "gpu":
            fp = os.path.join(tempfile.gettempdir(), f"maktaba_{page_id}.png")
            g.save(fp)
            lines = self.gpu.ocr(fp, st["dpi"])
            os.remove(fp)
        else:
            lines = O.tesseract_ocr(g, st["dpi"], lang=st["lang"])
        rules = O.detect_rules(g, st["dpi"])
        res, _, _ = S.analyze_pages([{"lines": lines, "width": W, "height": H, "rules": rules, "ocr": True}],
                                    bsize=S.body_size([{"lines": lines}]), running=set(json.loads(f.get("running") or "[]")), fill_printed=False)
        r = res[0]
        cs = [l.conf for l in lines if l.conf is not None]
        self.db.update_page(page_id, text=r["text"], footnotes=r["footnotes"], method="gpu" if eng == "gpu" else "ocr",
                            conf=round(sum(cs) / len(cs), 3) if cs else None)
        self.db.x("UPDATE pages SET needs_ocr=0 WHERE id=?", (page_id,))
        return {"text": r["text"], "footnotes": r["footnotes"], "engine": eng}
