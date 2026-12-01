# -*- coding: utf-8 -*-
"""
محرك OCR على كرت الشاشة (Surya) — برنامج منفصل (MaktabaOCR.exe).
البروتوكول: سطر JSON في stdin لكل صفحة {"image": path}  ←→  سطر JSON في stdout {"lines":[{text,bbox,conf}]}
أول سطر يُرسل: {"status":"ready","device":...} بعد تحميل النماذج.
"""
import json
import os
import sys
import traceback


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def load_models():
    import torch
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    name = torch.cuda.get_device_name(0) if dev == "cuda" else "CPU"
    send({"status": "loading", "msg": f"تحميل نماذج Surya على {name} (أول مرة تُنزَّل النماذج من الإنترنت ~1.5GB)"})
    try:
        # الإصدارات الحديثة من surya
        from surya.foundation import FoundationPredictor
        from surya.recognition import RecognitionPredictor
        from surya.detection import DetectionPredictor
        found = FoundationPredictor()
        rec = RecognitionPredictor(found)
        det = DetectionPredictor()

        def run(img):
            return rec([img], det_predictor=det)[0]
        api = "new"
    except ImportError:
        from surya.recognition import RecognitionPredictor
        from surya.detection import DetectionPredictor
        rec = RecognitionPredictor()
        det = DetectionPredictor()

        def run(img):
            try:
                return rec([img], [["ar", "en"]], det)[0]
            except TypeError:
                return rec([img], det_predictor=det)[0]
        api = "old"
    return run, dev, name, api


def selftest():
    import torch
    out = [f"torch {torch.__version__} cuda_build={torch.version.cuda} cuda_available={torch.cuda.is_available()}"]
    try:
        import surya
        out.append("surya " + getattr(surya, "__version__", "?"))
        from surya.recognition import RecognitionPredictor  # noqa
        from surya.detection import DetectionPredictor  # noqa
        out.append("surya modules OK")
    except Exception as e:
        out.append("FAIL surya: " + repr(e))
    print("\n".join(out), flush=True)


def main():
    if "--selftest" in sys.argv:
        selftest()
        return
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    try:
        run, dev, name, api = load_models()
    except Exception as e:
        send({"error": "تعذر تحميل Surya: " + str(e), "trace": traceback.format_exc()[-1500:]})
        return
    send({"status": "ready", "device": f"{name} ({dev})", "api": api})
    from PIL import Image
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        if req.get("cmd") == "quit":
            break
        try:
            img = Image.open(req["image"]).convert("RGB")
            res = run(img)
            out = []
            for tl in getattr(res, "text_lines", []) or []:
                bb = list(map(float, getattr(tl, "bbox", [0, 0, 0, 0])))
                out.append({"text": getattr(tl, "text", ""), "bbox": bb, "conf": float(getattr(tl, "confidence", 0) or 0)})
            send({"lines": out})
        except Exception as e:
            send({"error": str(e)})


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    main()
