"""Evaluate the full pipeline on the labeled dataset and report measured metrics.

    uv run python -m evaluation.run_eval [--no-llm] [--limit N]

* Uses a dedicated database (docintel_eval, or EVAL_DATABASE_URL) which is reset on every run.
* Runs the real pipeline in-process: magic-byte validation (as the upload API does), PyMuPDF,
  PaddleOCR, pandas/openpyxl, LLM structured extraction (LangChain), validation rules and embeddings.
* Writes evaluation/results/eval_results.json and docs/EVALUATION.md (numbers are generated,
  never hand-edited).
"""

import argparse
import json
import os
import platform
import statistics
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from app.core import config as cfg

parser = argparse.ArgumentParser()
parser.add_argument("--no-llm", action="store_true", help="disable the LLM (heuristic extractor only)")
parser.add_argument("--limit", type=int, default=None)
parser.add_argument("--tag", default=None, help="suffix for output files")
args = parser.parse_args()

_base = cfg.get_settings()
os.environ["DATABASE_URL"] = os.environ.get("EVAL_DATABASE_URL") or _base.database_url.rsplit("/", 1)[0] + "/docintel_eval"
os.environ["STORAGE_DIR"] = str(Path(__file__).parent / ".eval_storage")
if args.no_llm:
    os.environ["LLM_ENABLED"] = "false"
    os.environ["EMBEDDINGS_ENABLED"] = "false"
cfg.get_settings.cache_clear()
cfg.settings = cfg.get_settings()
settings = cfg.settings
assert "docintel_eval" in settings.database_url or os.environ.get("EVAL_DATABASE_URL"), "refusing to run on a non-eval DB"

import hashlib  # noqa: E402
import shutil  # noqa: E402

from sqlalchemy import select, text  # noqa: E402

from app.db.session import sync_engine, sync_session  # noqa: E402
from app.extraction.normalize import normalize_invoice_number, normalize_name  # noqa: E402
from app.models import Base, Document, DocumentStatus, Invoice, ProcessingEvent, User  # noqa: E402
from app.pipeline.filetypes import UnsupportedFileError, detect_file_type  # noqa: E402
from app.services import processing  # noqa: E402

HERE = Path(__file__).parent
DATASET = HERE / "dataset"
RESULTS = HERE / "results"
DOCS = HERE.parent.parent / "docs"
FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total", "currency"]
PLANTED_TO_CODES = {
    "total_mismatch": {"TOTAL_MISMATCH"},
    "line_items_mismatch": {"LINE_ITEMS_SUBTOTAL_MISMATCH"},
    "missing_invoice_number": {"MISSING_FIELD"},
    "duplicate_invoice": {"DUPLICATE_INVOICE", "POSSIBLE_DUPLICATE"},
}


def reset_db() -> None:
    with sync_engine.begin() as conn:
        Base.metadata.drop_all(conn)
        for e in ("user_role", "document_status", "file_type", "issue_severity", "invoice_status"):
            conn.execute(text(f"DROP TYPE IF EXISTS {e} CASCADE"))
        Base.metadata.create_all(conn)
    shutil.rmtree(settings.storage_dir, ignore_errors=True)
    (settings.storage_dir / "uploads").mkdir(parents=True, exist_ok=True)


def field_equal(field: str, pred, gold) -> bool:
    if gold is None:
        return pred in (None, "", [])
    if pred is None:
        return False
    if field in ("subtotal", "tax", "total"):
        return abs(Decimal(str(pred)) - Decimal(str(gold))) <= Decimal("0.01")
    if field == "invoice_date":
        return str(pred) == str(gold)
    if field == "invoice_number":
        return normalize_invoice_number(pred) == normalize_invoice_number(gold)
    if field in ("supplier_name", "customer_name"):
        return normalize_name(pred) == normalize_name(gold)
    return str(pred).strip().upper() == str(gold).strip().upper()


def match_invoices(preds: list[Invoice], golds: list[dict]) -> list[tuple[dict, Invoice | None]]:
    """Greedy matching: invoice number first, then total amount."""
    remaining = list(preds)
    pairs = []
    for g in golds:
        hit = None
        gn = normalize_invoice_number(g["invoice_number"])
        if gn:
            hit = next((p for p in remaining if p.invoice_number_norm == gn), None)
        if hit is None:
            hit = next((p for p in remaining if p.total is not None
                        and abs(Decimal(p.total) - Decimal(str(g["total"]))) <= Decimal("0.01")), None)
        if hit is not None:
            remaining.remove(hit)
        pairs.append((g, hit))
    return pairs


def line_item_scores(pred_items: list[dict], gold_items: list[dict]) -> tuple[bool, float]:
    count_ok = len(pred_items) == len(gold_items)
    gold_amounts = [round(float(li["amount"]), 2) for li in gold_items]
    pred_amounts = [round(float(li["amount"]), 2) for li in pred_items if li.get("amount") is not None]
    if not gold_amounts and not pred_amounts:
        return count_ok, 1.0
    tp, pool = 0, list(pred_amounts)
    for a in gold_amounts:
        for i, b in enumerate(pool):
            if abs(a - b) <= 0.01:
                tp += 1
                pool.pop(i)
                break
    p = tp / len(pred_amounts) if pred_amounts else 0.0
    r = tp / len(gold_amounts) if gold_amounts else 0.0
    return count_ok, (2 * p * r / (p + r) if p + r else 0.0)


def pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:.1f}%"


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def main() -> None:
    labels = json.loads((DATASET / "labels.json").read_text())
    if args.limit:
        labels = labels[: args.limit]
    reset_db()
    with sync_session() as s:
        user = User(email="eval@example.com", hashed_password="x")
        s.add(user)
        s.flush()
        user_id = user.id

    print(f"Evaluating {len(labels)} files — LLM {'on (' + settings.llm_label + ')' if settings.llm_available else 'off'}")
    # warm up OCR so model loading isn't attributed to the first document
    t0 = time.perf_counter()
    from app.pipeline.ocr import get_engine

    get_engine()
    ocr_load_s = time.perf_counter() - t0

    per_file = []
    wall0 = time.perf_counter()
    for i, lab in enumerate(labels, 1):
        path = DATASET / "files" / lab["file"]
        rec = {"file": lab["file"], "category": lab["category"], "expect": lab["expect"]}
        try:
            det = detect_file_type(path, lab["file"])
        except UnsupportedFileError as exc:
            rec.update(outcome="rejected", reason=str(exc), seconds=0.0)
            per_file.append(rec)
            print(f"[{i:2}/{len(labels)}] {lab['file']:<42} rejected at upload: {exc}")
            continue
        target = settings.storage_dir / "uploads" / f"{i:03d}{path.suffix}"
        shutil.copy(path, target)
        with sync_session() as s:
            doc = Document(owner_id=user_id, original_filename=lab["file"], stored_path=str(target),
                           file_type=det.file_type, mime_type=det.mime_type, size_bytes=target.stat().st_size,
                           sha256=hashlib.sha256(target.read_bytes()).hexdigest())
            s.add(doc)
            s.flush()
            doc_id = doc.id
        t = time.perf_counter()
        status = processing.run_inline(doc_id)
        secs = time.perf_counter() - t
        with sync_session() as s:
            d = s.get(Document, doc_id)
            invoices = list(d.invoices)
            stage_ms = defaultdict(int)
            for e in s.scalars(select(ProcessingEvent).where(ProcessingEvent.document_id == doc_id,
                                                             ProcessingEvent.status == "completed")):
                if e.duration_ms and e.stage in ("parse", "ocr", "extract", "validate", "index"):
                    stage_ms[e.stage] += e.duration_ms
            pages = list(d.pages)
            ocr_conf = [p.ocr_confidence for p in pages if p.ocr_confidence is not None]
            inv_data = []
            for inv in invoices:
                inv_data.append({
                    "obj": inv, "issues": sorted({x.code for x in inv.issues}),
                    "needs_review": inv.needs_review, "method": inv.extraction_method,
                })
            rec.update(outcome=status.value, error=d.error_message, seconds=round(secs, 3),
                       pages=d.page_count, stage_ms=dict(stage_ms),
                       ocr_mean_conf=round(statistics.mean(ocr_conf), 4) if ocr_conf else None,
                       extraction_methods=sorted({x["method"] for x in inv_data}))
            # ---- accuracy vs labels
            golds = lab["invoices"]
            pairs = match_invoices(invoices, golds)
            fields = []
            for g, p in pairs:
                row = {"gold_invoice_number": g["invoice_number"], "matched": p is not None, "fields": {}}
                for f in FIELDS:
                    row["fields"][f] = bool(p is not None and field_equal(f, getattr(p, f), g[f]))
                    if p is not None and not row["fields"][f]:
                        row.setdefault("errors", {})[f] = {"pred": str(getattr(p, f)), "gold": g[f]}
                if p is not None:
                    cnt_ok, f1 = line_item_scores(p.line_items or [], g["line_items"])
                    row["line_items_count_ok"], row["line_items_f1"] = cnt_ok, round(f1, 4)
                    pi = next(x for x in inv_data if x["obj"] is p)
                    row["issues"], row["needs_review"] = pi["issues"], pi["needs_review"]
                    row["planted_errors"] = g.get("planted_errors", [])
                    row["null_fields_gold"] = [f for f in FIELDS if g[f] is None]
                    row["hallucinated"] = [f for f in row["null_fields_gold"] if getattr(p, f) not in (None, "")]
                fields.append(row)
            rec["invoices_expected"] = len(golds)
            rec["invoices_predicted"] = len(invoices)
            rec["invoices_matched"] = sum(1 for _, p in pairs if p is not None)
            rec["comparisons"] = fields
        per_file.append(rec)
        acc = [all(r["fields"].values()) for r in rec["comparisons"] if r["matched"]]
        print(f"[{i:2}/{len(labels)}] {lab['file']:<42} {rec['outcome']:<13} {secs:6.1f}s  "
              f"invoices {rec['invoices_matched']}/{rec['invoices_expected']} (pred {rec['invoices_predicted']})"
              f"  all-fields-correct {sum(acc)}/{len(acc)}")
    wall = time.perf_counter() - wall0
    report = summarize(per_file, wall, ocr_load_s)
    RESULTS.mkdir(exist_ok=True)
    tag = f"_{args.tag}" if args.tag else ("_no_llm" if args.no_llm else "")
    (RESULTS / f"eval_results{tag}.json").write_text(json.dumps({"summary": report, "files": per_file}, indent=2, default=str))
    md = render_markdown(report, per_file)
    (RESULTS / f"EVALUATION{tag}.md").write_text(md)
    if not tag:
        DOCS.mkdir(exist_ok=True)
        (DOCS / "EVALUATION.md").write_text(md)
    print(json.dumps(report["headline"], indent=2))


def summarize(per_file: list[dict], wall: float, ocr_load_s: float) -> dict:
    valid = [r for r in per_file if r["expect"] == "success"]
    invalid = [r for r in per_file if r["expect"] != "success"]
    ok = [r for r in valid if r["outcome"] in ("completed", "needs_review")]
    field_hits = {f: [0, 0] for f in FIELDS}
    all_correct = [0, 0]
    li_count, li_f1 = [], []
    expected_inv = sum(r.get("invoices_expected", 0) for r in valid)
    matched_inv = sum(r.get("invoices_matched", 0) for r in valid)
    predicted_inv = sum(r.get("invoices_predicted", 0) for r in valid)
    null_total, null_ok = 0, 0
    planted, detected = 0, 0
    clean_inv, clean_flagged = 0, 0
    by_cat = defaultdict(lambda: {"files": 0, "ok": 0, "inv_exp": 0, "inv_match": 0, "fields": [0, 0], "all": [0, 0], "secs": []})
    for r in valid:
        c = by_cat[r["category"]]
        c["files"] += 1
        c["ok"] += r["outcome"] in ("completed", "needs_review")
        c["inv_exp"] += r.get("invoices_expected", 0)
        c["inv_match"] += r.get("invoices_matched", 0)
        c["secs"].append(r["seconds"])
        for row in r.get("comparisons", []):
            # unmatched gold invoices count as wrong on every field
            for f in FIELDS:
                field_hits[f][1] += 1
                c["fields"][1] += 1
                if row["fields"].get(f):
                    field_hits[f][0] += 1
                    c["fields"][0] += 1
            good = row["matched"] and all(row["fields"].values())
            all_correct[1] += 1
            all_correct[0] += good
            c["all"][1] += 1
            c["all"][0] += good
            if row["matched"]:
                li_count.append(row["line_items_count_ok"])
                li_f1.append(row["line_items_f1"])
                null_total += len(row["null_fields_gold"])
                null_ok += len(row["null_fields_gold"]) - len(row["hallucinated"])
                if row["planted_errors"]:
                    for e in row["planted_errors"]:
                        planted += 1
                        detected += bool(PLANTED_TO_CODES[e] & set(row["issues"]))
                else:
                    clean_inv += 1
                    clean_flagged += row["needs_review"]
    # files with invoice errors planted at file level (e.g. duplicates) are counted above via rows
    invalid_handled = sum(
        1 for r in invalid
        if (r["expect"] == "rejected" and r["outcome"] == "rejected")
        or (r["expect"] == "failure" and r["outcome"] in ("failed", "rejected"))
        or (r["expect"] == "failure_or_partial" and r["outcome"] in ("failed", "rejected", "completed", "needs_review"))
    )
    times = [r["seconds"] for r in ok]
    total_pages = sum(r.get("pages") or 0 for r in ok)
    stage_tot = defaultdict(int)
    for r in ok:
        for k, v in (r.get("stage_ms") or {}).items():
            stage_tot[k] += v
    field_acc = {f: v[0] / v[1] if v[1] else None for f, v in field_hits.items()}
    micro = sum(v[0] for v in field_hits.values()) / max(1, sum(v[1] for v in field_hits.values()))
    headline = {
        "documents_evaluated": len(per_file),
        "valid_documents": len(valid),
        "invalid_documents": len(invalid),
        "document_success_rate": len(ok) / len(valid) if valid else None,
        "document_failure_rate": 1 - len(ok) / len(valid) if valid else None,
        "invalid_documents_correctly_handled": invalid_handled / len(invalid) if invalid else None,
        "invoice_detection_recall": matched_inv / expected_inv if expected_inv else None,
        "invoice_detection_precision": matched_inv / predicted_inv if predicted_inv else None,
        "field_accuracy_micro": micro,
        "invoice_all_fields_correct": all_correct[0] / all_correct[1] if all_correct[1] else None,
        "line_item_count_accuracy": sum(li_count) / len(li_count) if li_count else None,
        "line_item_amount_f1": statistics.mean(li_f1) if li_f1 else None,
        "no_invention_rate": null_ok / null_total if null_total else None,
        "planted_error_detection_rate": detected / planted if planted else None,
        "clean_invoices_flagged_for_review": clean_flagged / clean_inv if clean_inv else None,
        "mean_seconds_per_document": statistics.mean(times) if times else None,
        "p50_seconds_per_document": percentile(times, 0.5),
        "p95_seconds_per_document": percentile(times, 0.95),
        "seconds_per_page": (sum(times) / total_pages) if total_pages else None,
        "total_wall_seconds": wall,
        "ocr_model_load_seconds": ocr_load_s,
    }
    return {
        "headline": headline,
        "field_accuracy": field_acc,
        "stage_ms_total": dict(stage_tot),
        "by_category": {k: {**{kk: vv for kk, vv in v.items() if kk != "secs"},
                            "mean_seconds": statistics.mean(v["secs"]) if v["secs"] else None}
                        for k, v in sorted(by_cat.items())},
        "environment": {
            "date": datetime.now(UTC).isoformat(timespec="seconds"),
            "llm": settings.llm_label if settings.llm_available else "disabled (heuristic)",
            "embeddings": settings.embedding_label if settings.embeddings_available else "disabled",
            "ocr": "PaddleOCR 3 (PP-OCRv5 mobile det + en rec), CPU",
            "python": sys.version.split()[0],
            "machine": f"{platform.machine()} · {os.cpu_count()} CPU threads · {platform.system()}",
            "mode": "in-process pipeline, one document at a time",
        },
        "counts": {"planted_errors": planted, "planted_detected": detected, "clean_invoices": clean_inv,
                   "expected_invoices": expected_inv, "matched_invoices": matched_inv,
                   "predicted_invoices": predicted_inv, "null_gold_fields": null_total},
    }


def render_markdown(rep: dict, files: list[dict]) -> str:
    h, env = rep["headline"], rep["environment"]
    L = []
    L.append("# Evaluation report\n")
    L.append(f"_Generated by `evaluation/run_eval.py` on {env['date']} — all numbers below are measured, not estimated._\n")
    L.append("## Setup\n")
    L.append(f"- **Dataset:** {h['documents_evaluated']} files ({h['valid_documents']} valid, {h['invalid_documents']} corrupted/invalid), "
             f"{rep['counts']['expected_invoices']} labelled invoices — built by `evaluation/build_dataset.py` (synthetic, seed 2024): "
             "digital PDFs in 3 layouts and 5 currencies, multi-invoice PDFs, scanned PDFs with light/medium/heavy degradation, "
             "PNG/JPG/TIFF photos incl. low-resolution and multi-page TIFF, XLSX registers (multi-sheet), form-style XLSX, legacy XLS, "
             "CSV (US and EU/semicolon/latin-1), planted arithmetic errors, a cross-document duplicate and 6 corrupted/invalid files.")
    L.append(f"- **Extraction:** {env['llm']} · **Embeddings:** {env['embeddings']} · **OCR:** {env['ocr']}")
    L.append(f"- **Machine:** {env['machine']} · Python {env['python']} · {env['mode']}\n")
    L.append("## Headline metrics\n")
    L.append("| Metric | Value |\n|---|---|")
    rows = [
        ("Document success rate (valid files processed without failure)", pct(h["document_success_rate"])),
        ("Document failure rate", pct(h["document_failure_rate"])),
        ("Corrupted/invalid files correctly rejected or failed", pct(h["invalid_documents_correctly_handled"])),
        ("Invoice detection recall (labelled invoices found)", pct(h["invoice_detection_recall"])),
        ("Invoice detection precision (extracted records that are real)", pct(h["invoice_detection_precision"])),
        ("**Field-level extraction accuracy (micro, 8 header fields)**", f"**{pct(h['field_accuracy_micro'])}**"),
        ("Invoices with all 8 fields exactly correct", pct(h["invoice_all_fields_correct"])),
        ("Line-item count accuracy", pct(h["line_item_count_accuracy"])),
        ("Line-item amount F1", pct(h["line_item_amount_f1"])),
        ("No-invention rate (absent fields returned as null)", pct(h["no_invention_rate"])),
        ("Planted validation errors detected", pct(h["planted_error_detection_rate"])),
        ("Clean invoices flagged for review (lower is better)", pct(h["clean_invoices_flagged_for_review"])),
        ("Mean processing time per document", f"{h['mean_seconds_per_document']:.2f} s" if h["mean_seconds_per_document"] else "—"),
        ("p50 / p95 processing time per document", f"{h['p50_seconds_per_document']:.2f} s / {h['p95_seconds_per_document']:.2f} s" if h["p50_seconds_per_document"] else "—"),
        ("Processing time per page", f"{h['seconds_per_page']:.2f} s" if h["seconds_per_page"] else "—"),
        ("Total wall time (sequential)", f"{h['total_wall_seconds']:.0f} s"),
    ]
    L += [f"| {a} | {b} |" for a, b in rows]
    L.append("\n## Field accuracy\n")
    L.append("| Field | Accuracy |\n|---|---|")
    L += [f"| `{f}` | {pct(v)} |" for f, v in rep["field_accuracy"].items()]
    L.append("\n## By document category\n")
    L.append("| Category | Files | Processed | Invoices found | Field accuracy | All-fields-correct | Mean time |\n|---|---|---|---|---|---|---|")
    for k, v in rep["by_category"].items():
        fa = v["fields"][0] / v["fields"][1] if v["fields"][1] else None
        ac = v["all"][0] / v["all"][1] if v["all"][1] else None
        L.append(f"| {k} | {v['files']} | {v['ok']}/{v['files']} | {v['inv_match']}/{v['inv_exp']} | {pct(fa)} | {pct(ac)} | "
                 f"{v['mean_seconds']:.2f} s |")
    st = rep["stage_ms_total"]
    if st:
        tot = sum(st.values()) or 1
        L.append("\n## Where the time goes (all successful documents)\n")
        L.append("| Stage | Total | Share |\n|---|---|---|")
        for k in ("parse", "ocr", "extract", "validate", "index"):
            if k in st:
                L.append(f"| {k} | {st[k] / 1000:.1f} s | {st[k] / tot:.0%} |")
        L.append("\n`parse` includes OCR for images (single pass); `ocr` is OCR of scanned PDF pages; "
                 "`extract` is dominated by LLM latency (and free-tier rate-limit waits); `index` is embedding generation.")
    L.append("\n## Errors observed\n")
    errs = []
    for r in files:
        for row in r.get("comparisons", []):
            if not row["matched"]:
                errs.append(f"- `{r['file']}`: invoice `{row['gold_invoice_number']}` not extracted")
            for f, e in (row.get("errors") or {}).items():
                errs.append(f"- `{r['file']}` · `{f}`: predicted `{e['pred']}`, expected `{e['gold']}`")
        if r["expect"] == "success" and r["outcome"] not in ("completed", "needs_review"):
            errs.append(f"- `{r['file']}`: processing {r['outcome']} — {r.get('error') or r.get('reason')}")
    L += errs or ["None."]
    L.append("\n## Invalid-file handling\n")
    L.append("| File | Expected | Outcome | Message |\n|---|---|---|---|")
    for r in files:
        if r["expect"] != "success":
            msg = (r.get("error") or r.get("reason") or "").replace("|", "/")[:110]
            L.append(f"| `{r['file']}` | {r['expect']} | {r['outcome']} | {msg} |")
    L.append("\n## Per-file results\n")
    L.append("| File | Outcome | Time | Pages | Invoices (matched/expected/predicted) | Method | OCR conf |\n|---|---|---|---|---|---|---|")
    for r in files:
        if r["expect"] == "success":
            L.append(f"| `{r['file']}` | {r['outcome']} | {r['seconds']:.2f} s | {r.get('pages')} | "
                     f"{r.get('invoices_matched')}/{r.get('invoices_expected')}/{r.get('invoices_predicted')} | "
                     f"{', '.join(r.get('extraction_methods') or [])} | {r.get('ocr_mean_conf') or '—'} |")
    L.append("\n## Method & caveats\n")
    L.append("- Ground truth comes from the generator, so labels are exact. Matching of predicted to labelled invoices is by "
             "normalized invoice number, falling back to total amount; an unmatched labelled invoice counts as wrong on every field.")
    L.append("- Field comparison: amounts within 0.01, dates exact (ISO), invoice numbers after removing separators/case, "
             "names after lower-casing and stripping legal suffixes (Ltd, Inc, GmbH...), currency exact ISO code.")
    L.append("- \"No-invention rate\" = share of fields that are absent in the document (e.g. customer on a receipt, "
             "invoice number on the planted-missing invoice) that the system correctly returned as null.")
    L.append("- The dataset is synthetic (generated layouts + simulated scan degradation). Real-world documents are more varied "
             "(handwriting, stamps, complex tables), so expect lower accuracy on them; the harness can be pointed at a real "
             "labelled set by replacing `dataset/labels.json`.")
    L.append("- Timings are single-process and sequential on a laptop CPU (no GPU). In deployment, throughput scales "
             "horizontally with Celery workers (and the `ocr` queue can get dedicated workers).")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
