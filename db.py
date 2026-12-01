# -*- coding: utf-8 -*-
"""قاعدة بيانات المكتبة (SQLite + فهرس FTS5 للبحث النصي)."""
import json
import os
import sqlite3
import threading
import time

import arabic as A

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS books(
  id INTEGER PRIMARY KEY, title TEXT, author TEXT, author_death TEXT, science TEXT, topic TEXT, tags TEXT,
  muhaqqiq TEXT, publisher TEXT, edition TEXT, notes TEXT, created REAL, updated REAL,
  pages INTEGER DEFAULT 0, ocr_pages INTEGER DEFAULT 0, reviewed INTEGER DEFAULT 0, status TEXT DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS files(
  id INTEGER PRIMARY KEY, book_id INTEGER, path TEXT, name TEXT, volume INTEGER, fkey TEXT, pages INTEGER DEFAULT 0,
  status TEXT DEFAULT 'pending', error TEXT, bsize REAL, running TEXT, added REAL, done REAL, opts TEXT);
CREATE INDEX IF NOT EXISTS files_book ON files(book_id);
CREATE INDEX IF NOT EXISTS files_key ON files(fkey);
CREATE TABLE IF NOT EXISTS pages(
  id INTEGER PRIMARY KEY, book_id INTEGER, file_id INTEGER, volume INTEGER, pidx INTEGER, printed INTEGER, printed_guess INTEGER DEFAULT 0,
  text TEXT, footnotes TEXT, method TEXT, conf REAL, reviewed INTEGER DEFAULT 0, needs_ocr INTEGER DEFAULT 0, reason TEXT, updated REAL);
CREATE UNIQUE INDEX IF NOT EXISTS pages_pos ON pages(file_id, pidx);
CREATE INDEX IF NOT EXISTS pages_book ON pages(book_id, volume, pidx);
CREATE TABLE IF NOT EXISTS toc(
  id INTEGER PRIMARY KEY, book_id INTEGER, file_id INTEGER, volume INTEGER, pidx INTEGER, level INTEGER, kind TEXT, title TEXT, source TEXT, ord INTEGER);
CREATE INDEX IF NOT EXISTS toc_book ON toc(book_id, volume, pidx, ord);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(body, notes, roots, sbody, snotes, tokenize='unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""


class DB:
    def __init__(self, path):
        self.path = path
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        self.con.commit()
        self._migrate()

    def _migrate(self):
        """إضافة فهرس الجذوع (sbody/snotes) لقواعد البيانات القديمة وإعادة فهرسة الصفحات."""
        cols = [d[0] for d in self.con.execute("SELECT * FROM fts LIMIT 0").description]
        if "sbody" in cols:
            return
        self.con.execute("DROP TABLE fts")
        self.con.execute("CREATE VIRTUAL TABLE fts USING fts5(body, notes, roots, sbody, snotes, tokenize='unicode61 remove_diacritics 2')")
        for p in self.con.execute("SELECT id, text, footnotes FROM pages").fetchall():
            self.con.execute("INSERT INTO fts(rowid, body, notes, roots, sbody, snotes) VALUES(?,?,?,?,?,?)",
                             (p[0],) + self._index_fields(p[1], json.loads(p[2] or "[]")))
        self.con.commit()

    # ------------------------------------------------------------ أدوات
    def q(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        with self.lock:
            r = self.con.execute(sql, args).fetchone()
            return dict(r) if r else None

    def x(self, sql, args=(), commit=True):
        with self.lock:
            cur = self.con.execute(sql, args)
            if commit:
                self.con.commit()
            return cur.lastrowid

    def get_setting(self, k, default=None):
        r = self.one("SELECT value FROM settings WHERE key=?", (k,))
        if not r:
            return default
        try:
            return json.loads(r["value"])
        except Exception:
            return r["value"]

    def set_setting(self, k, v):
        self.x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, json.dumps(v, ensure_ascii=False)))

    # ------------------------------------------------------------ الكتب والملفات
    def add_book(self, **kw):
        kw.setdefault("created", time.time())
        kw["updated"] = time.time()
        cols = ",".join(kw)
        return self.x(f"INSERT INTO books({cols}) VALUES({','.join('?' * len(kw))})", tuple(kw.values()))

    def update_book(self, bid, **kw):
        kw = {k: v for k, v in kw.items() if k in ("title", "author", "author_death", "science", "topic", "tags", "muhaqqiq", "publisher", "edition", "notes", "status")}
        if not kw:
            return
        kw["updated"] = time.time()
        self.x(f"UPDATE books SET {','.join(k + '=?' for k in kw)} WHERE id=?", tuple(kw.values()) + (bid,))

    def find_book_by_title(self, title, author=""):
        return self.one("SELECT * FROM books WHERE title=? AND IFNULL(author,'')=?", (title, author or ""))

    def add_file(self, book_id, path, volume, fkey):
        return self.x("INSERT INTO files(book_id,path,name,volume,fkey,added) VALUES(?,?,?,?,?,?)",
                      (book_id, path, os.path.basename(path), volume, fkey, time.time()))

    def file_by_key(self, fkey):
        return self.one("SELECT * FROM files WHERE fkey=?", (fkey,))

    def delete_book(self, bid):
        with self.lock:
            ids = [r[0] for r in self.con.execute("SELECT id FROM pages WHERE book_id=?", (bid,))]
            for i in range(0, len(ids), 500):
                chunk = ids[i:i + 500]
                self.con.execute(f"DELETE FROM fts WHERE rowid IN ({','.join('?' * len(chunk))})", chunk)
            for t in ("pages", "toc", "files"):
                self.con.execute(f"DELETE FROM {t} WHERE book_id=?", (bid,))
            self.con.execute("DELETE FROM books WHERE id=?", (bid,))
            self.con.commit()

    # ------------------------------------------------------------ الصفحات
    @staticmethod
    def _index_fields(text, footnotes):
        raw_notes = " ".join(f.get("text", "") for f in (footnotes or []))
        body = A.normalize((text or "").replace("## ", ""))
        notes = A.normalize(raw_notes)
        roots = " ".join(dict.fromkeys(A.roots_of((text or "") + " " + raw_notes)))
        sbody = " ".join(A.stems_of(text or ""))
        snotes = " ".join(A.stems_of(raw_notes))
        return body, notes, roots, sbody, snotes

    def store_file_pages(self, f, results, methods, confs, needs, toc_entries, bsize, running):
        """حفظ صفحات ملف كامل وفهرستها (معاملة واحدة)."""
        now = time.time()
        with self.lock:
            c = self.con
            old = [r[0] for r in c.execute("SELECT id FROM pages WHERE file_id=?", (f["id"],))]
            for i in range(0, len(old), 500):
                ch = old[i:i + 500]
                c.execute(f"DELETE FROM fts WHERE rowid IN ({','.join('?' * len(ch))})", ch)
            c.execute("DELETE FROM pages WHERE file_id=?", (f["id"],))
            c.execute("DELETE FROM toc WHERE file_id=? AND source!='user'", (f["id"],))
            for i, r in enumerate(results):
                fn = r.get("footnotes") or []
                cur = c.execute(
                    "INSERT INTO pages(book_id,file_id,volume,pidx,printed,printed_guess,text,footnotes,method,conf,needs_ocr,reason,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f["book_id"], f["id"], f["volume"], i, r.get("printed"), 1 if r.get("printed_guess") else 0, r.get("text", ""),
                     json.dumps(fn, ensure_ascii=False), methods[i], confs[i], 1 if needs[i] else 0, r.get("reason", ""), now))
                c.execute("INSERT INTO fts(rowid, body, notes, roots, sbody, snotes) VALUES(?,?,?,?,?,?)",
                          (cur.lastrowid,) + self._index_fields(r.get("text", ""), fn))
            for k, t in enumerate(toc_entries):
                c.execute("INSERT INTO toc(book_id,file_id,volume,pidx,level,kind,title,source,ord) VALUES(?,?,?,?,?,?,?,?,?)",
                          (f["book_id"], f["id"], f["volume"], t["page"], t["level"], t.get("kind"), t["title"], t.get("source", "auto"), k))
            c.execute("UPDATE files SET status='done', pages=?, bsize=?, running=?, done=?, error=NULL WHERE id=?",
                      (len(results), bsize, json.dumps(sorted(running), ensure_ascii=False), now, f["id"]))
            c.commit()
        self.refresh_book_stats(f["book_id"])

    def update_page(self, pid, text=None, footnotes=None, method=None, conf=None, reviewed=None, printed=None):
        p = self.one("SELECT * FROM pages WHERE id=?", (pid,))
        if not p:
            return
        sets, args = [], []
        if text is not None:
            sets.append("text=?"); args.append(text)
        if footnotes is not None:
            sets.append("footnotes=?"); args.append(json.dumps(footnotes, ensure_ascii=False))
        if method is not None:
            sets.append("method=?"); args.append(method)
        if conf is not None or method is not None:
            sets.append("conf=?"); args.append(conf)
        if reviewed is not None:
            sets.append("reviewed=?"); args.append(1 if reviewed else 0)
        if printed is not None:
            sets.append("printed=?"); args.append(printed or None)
            sets.append("printed_guess=0")
        sets.append("updated=?"); args.append(time.time())
        with self.lock:
            self.con.execute(f"UPDATE pages SET {','.join(sets)} WHERE id=?", tuple(args) + (pid,))
            if text is not None or footnotes is not None:
                p2 = dict(self.con.execute("SELECT * FROM pages WHERE id=?", (pid,)).fetchone())
                fn = json.loads(p2["footnotes"] or "[]")
                self.con.execute("DELETE FROM fts WHERE rowid=?", (pid,))
                self.con.execute("INSERT INTO fts(rowid, body, notes, roots, sbody, snotes) VALUES(?,?,?,?,?,?)",
                                 (pid,) + self._index_fields(p2["text"], fn))
                self._sync_page_toc(p2)
            self.con.commit()
        self.refresh_book_stats(p["book_id"])

    def _sync_page_toc(self, p):
        """تحديث عناوين الصفحة في الفهرس بعد التحرير (الأسطر التي تبدأ بـ ##)."""
        import structure as S
        old = {r["title"]: r for r in (dict(x) for x in self.con.execute(
            "SELECT * FROM toc WHERE file_id=? AND pidx=? AND source!='pdf'", (p["file_id"], p["pidx"])))}
        self.con.execute("DELETE FROM toc WHERE file_id=? AND pidx=? AND source!='pdf'", (p["file_id"], p["pidx"]))
        k = 0
        for line in (p["text"] or "").split("\n"):
            if line.startswith("## "):
                t = line[3:].strip()
                kind, lv = S.heading_kind(t)
                if t in old:
                    lv, kind = old[t]["level"], old[t]["kind"]
                self.con.execute("INSERT INTO toc(book_id,file_id,volume,pidx,level,kind,title,source,ord) VALUES(?,?,?,?,?,?,?,?,?)",
                                 (p["book_id"], p["file_id"], p["volume"], p["pidx"], lv if lv is not None else 3, kind or "عنوان", t, "user", 10000 + k))
                k += 1

    def refresh_book_stats(self, bid):
        with self.lock:
            r = self.con.execute("SELECT COUNT(*), SUM(method IN ('ocr','gpu')), SUM(reviewed) FROM pages WHERE book_id=?", (bid,)).fetchone()
            st = self.con.execute("SELECT COUNT(*), SUM(status='done'), SUM(status='error') FROM files WHERE book_id=?", (bid,)).fetchone()
            status = "done" if st[0] and st[1] == st[0] else ("error" if st[2] else "pending")
            self.con.execute("UPDATE books SET pages=?, ocr_pages=?, reviewed=?, status=?, updated=? WHERE id=?",
                             (r[0] or 0, r[1] or 0, r[2] or 0, status, time.time(), bid))
            self.con.commit()

    def close(self):
        try:
            self.con.close()
        except Exception:
            pass
