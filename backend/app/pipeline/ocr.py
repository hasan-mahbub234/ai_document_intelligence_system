"""OCR with PaddleOCR (PP-OCRv5 mobile models), with layout-aware line reconstruction.

The engine is loaded lazily once per worker process (model load ~1.5s, ~700 MB RSS).
"""

import logging
import os
import threading
from dataclasses import dataclass

import numpy as np

from app.core.config import settings
from app.pipeline.preprocess import assess_quality, enhance_for_ocr

log = logging.getLogger(__name__)

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

_engine = None
_engine_lock = threading.Lock()
_predict_lock = threading.Lock()  # Paddle predictors are not thread-safe

RETRY_CONFIDENCE = 0.85  # below this, also try the other image variant and keep the better result


@dataclass
class OcrResult:
    text: str
    confidence: float | None
    line_count: int
    quality: dict


def get_engine():
    global _engine
    if _engine is None:
        with _engine_lock:
            if _engine is None:
                from paddleocr import PaddleOCR

                rec_model = "en_PP-OCRv5_mobile_rec" if settings.ocr_lang == "en" else None
                kwargs = dict(
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                    # oneDNN in Paddle 3.3 CPU builds crashes on PP-OCRv5 (ConvertPirAttribute...)
                    enable_mkldnn=False,
                    text_detection_model_name="PP-OCRv5_mobile_det",
                    text_det_limit_side_len=1600,
                    text_det_limit_type="max",
                )
                if rec_model:
                    kwargs["text_recognition_model_name"] = rec_model
                else:
                    kwargs["lang"] = settings.ocr_lang
                log.info("Loading PaddleOCR engine")
                _engine = PaddleOCR(**kwargs)
    return _engine


def _reconstruct_lines(polys, texts, scores) -> tuple[str, float | None, int]:
    """Group detected text boxes into visual rows (reading order), keeping column gaps."""
    boxes = []
    for poly, text, score in zip(polys, texts, scores):
        if not text or not text.strip():
            continue
        p = np.asarray(poly)
        x0, y0 = p[:, 0].min(), p[:, 1].min()
        x1, y1 = p[:, 0].max(), p[:, 1].max()
        boxes.append({"x0": x0, "x1": x1, "yc": (y0 + y1) / 2, "h": max(1.0, y1 - y0),
                      "text": text.strip(), "score": float(score)})
    if not boxes:
        return "", None, 0

    boxes.sort(key=lambda b: (b["yc"], b["x0"]))
    rows: list[list[dict]] = []
    for b in boxes:
        if rows:
            row = rows[-1]
            row_yc = np.mean([r["yc"] for r in row])
            row_h = np.median([r["h"] for r in row])
            if abs(b["yc"] - row_yc) <= 0.55 * max(row_h, b["h"]):
                row.append(b)
                continue
        rows.append([b])

    lines = []
    for row in rows:
        row.sort(key=lambda r: r["x0"])
        char_w = np.median([(r["x1"] - r["x0"]) / max(1, len(r["text"])) for r in row])
        parts = [row[0]["text"]]
        for prev, cur in zip(row, row[1:]):
            gap = cur["x0"] - prev["x1"]
            parts.append("    " if gap > 3 * char_w else " ")  # wide gap = column boundary
            parts.append(cur["text"])
        lines.append("".join(parts))

    total_chars = sum(len(b["text"]) for b in boxes)
    conf = sum(b["score"] * len(b["text"]) for b in boxes) / max(1, total_chars)
    return "\n".join(lines), round(conf, 4), len(lines)


def _run(engine, rgb: np.ndarray) -> tuple[str, float | None, int]:
    with _predict_lock:
        results = engine.predict(rgb)
    texts, scores, polys = [], [], []
    for r in results:
        texts.extend(r["rec_texts"])
        scores.extend(r["rec_scores"])
        polys.extend(r["rec_polys"])
    return _reconstruct_lines(polys, texts, scores)


def ocr_image(rgb: np.ndarray) -> OcrResult:
    """OCR an RGB image. Poor-quality images are enhanced; the better of the variants wins."""
    engine = get_engine()
    quality = assess_quality(rgb)
    enhanced, prep = enhance_for_ocr(rgb, quality)
    quality["preprocessing"] = prep

    text, conf, n = _run(engine, enhanced)
    quality["variant"] = "enhanced"
    if conf is None or conf < RETRY_CONFIDENCE:
        alt_text, alt_conf, alt_n = _run(engine, rgb)
        if alt_conf is not None and (conf is None or alt_conf > conf + 0.01):
            text, conf, n = alt_text, alt_conf, alt_n
            quality["variant"] = "original"
    return OcrResult(text=text, confidence=conf, line_count=n, quality=quality)
