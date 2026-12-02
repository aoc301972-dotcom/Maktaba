# -*- coding: utf-8 -*-
"""
تحويل ملفات Word القديمة (.doc) إلى docx:
  1) عبر Microsoft Word المثبّت (أدق نتيجة: يحفظ الهوامش والأنماط وفواصل الصفحات) — نسخة واحدة مخفية لكل دفعة
  2) أو عبر LibreOffice إن وُجد
الملف الأصلي لا يُعدَّل؛ النسخة المحوّلة تُحفظ في مجلد البرنامج.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0

PS_SCRIPT = r"""
$ErrorActionPreference = 'Continue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$pairs = Get-Content -Raw -Encoding UTF8 $args[0] | ConvertFrom-Json
try {
  $w = New-Object -ComObject Word.Application
} catch {
  Write-Output "NOWORD|$($_.Exception.Message)"
  exit 2
}
$w.Visible = $false
$w.DisplayAlerts = 0
try { $w.AutomationSecurity = 3 } catch {}
foreach ($p in $pairs) {
  try {
    $d = $w.Documents.Open($p.src, $false, $true, $false, "xx-no-password-xx", "xx-no-password-xx")
    $d.SaveAs2([ref]$p.dst, [ref]16)
    $d.Close([ref]0)
    Write-Output "OK|$($p.dst)"
  } catch {
    Write-Output "ERR|$($p.dst)|$($_.Exception.Message)"
  }
}
$w.Quit()
"""


def cache_dir(base):
    d = os.path.join(base, "converted")
    os.makedirs(d, exist_ok=True)
    return d


def find_soffice():
    cands = [shutil.which("soffice"), shutil.which("libreoffice"),
             r"C:\Program Files\LibreOffice\program\soffice.exe", r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return None


def _via_word(pairs, log):
    if sys.platform != "win32":
        return {}, "Word غير متاح على هذا النظام"
    tmp = tempfile.mkdtemp(prefix="maktaba_doc_")
    lst = os.path.join(tmp, "list.json")
    ps1 = os.path.join(tmp, "convert.ps1")
    with open(lst, "w", encoding="utf-8") as f:
        json.dump([{"src": s, "dst": d} for s, d in pairs], f, ensure_ascii=False)
    with open(ps1, "w", encoding="utf-8-sig") as f:
        f.write(PS_SCRIPT)
    out, err = {}, None
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", ps1, lst],
                              capture_output=True, timeout=60 + 90 * len(pairs), creationflags=NO_WINDOW)
        text = proc.stdout.decode("utf-8", "ignore")
        for line in text.splitlines():
            parts = line.strip().split("|")
            if parts[0] == "NOWORD":
                err = "Microsoft Word غير مثبت"
            elif parts[0] == "OK" and len(parts) >= 2:
                out[parts[1]] = None
            elif parts[0] == "ERR" and len(parts) >= 2:
                out[parts[1]] = parts[2] if len(parts) > 2 else "خطأ غير معروف"
    except subprocess.TimeoutExpired:
        err = "انتهت مهلة التحويل عبر Word"
    except Exception as e:
        err = str(e)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return out, err


def _via_soffice(pairs, log):
    exe = find_soffice()
    if not exe:
        return {}, "LibreOffice غير مثبت"
    out = {}
    for src, dst in pairs:
        tmp = tempfile.mkdtemp(prefix="maktaba_lo_")
        try:
            # نسخة باسم بسيط لتجنب مشكلات الأسماء العربية في سطر الأوامر
            simple = os.path.join(tmp, "in.doc")
            shutil.copyfile(src, simple)
            subprocess.run([exe, "--headless", "--norestore", "--convert-to", "docx:MS Word 2007 XML", "--outdir", tmp, simple],
                           capture_output=True, timeout=180, creationflags=NO_WINDOW)
            res = os.path.join(tmp, "in.docx")
            if os.path.isfile(res):
                shutil.move(res, dst)
                out[dst] = None
            else:
                out[dst] = "فشل التحويل عبر LibreOffice"
        except Exception as e:
            out[dst] = str(e)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return out, None


def convert(pairs, log=print):
    """
    pairs: [(src.doc, dst.docx)]
    يعيد {dst: None عند النجاح أو رسالة الخطأ}
    """
    pairs = [(s, d) for s, d in pairs if not (os.path.isfile(d) and os.path.getsize(d) > 0)]
    if not pairs:
        return {}
    res, err = _via_word(pairs, log)
    ok = {d for d, e in res.items() if e is None and os.path.isfile(d)}
    remaining = [(s, d) for s, d in pairs if d not in ok]
    if remaining:
        if err:
            log(f"تحويل .doc عبر Word غير ممكن ({err}) — تجربة LibreOffice")
        res2, err2 = _via_soffice(remaining, log)
        res.update(res2)
        if err2:
            for s, d in remaining:
                if res.get(d) is not None or d not in res:
                    res[d] = "لا يمكن قراءة ملفات .doc: ثبّت Microsoft Word أو LibreOffice، أو احفظ الملف بصيغة docx"
    return res
