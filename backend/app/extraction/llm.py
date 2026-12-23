"""LLM information extraction with OpenAI GPT-4o Structured Outputs."""

import logging
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import openai
from openai import OpenAI
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_random_exponential,
)

from app.core.config import settings
from app.extraction.grounding import apply_grounding
from app.extraction.normalize import normalize_currency, parse_amount, parse_date, to_float
from app.extraction.prompts import PROMPT_VERSION, SYSTEM_PROMPT, USER_TEMPLATE
from app.extraction.schemas import ExtractedInvoice, LLMExtraction, LLMInvoice
from app.extraction.segmentation import Segment, truncate_for_llm

log = logging.getLogger(__name__)

TRANSIENT_ERRORS = (
    openai.RateLimitError,
    openai.APITimeoutError,
    openai.APIConnectionError,
    openai.InternalServerError,
)


class LLMExtractionError(Exception):
    pass


@lru_cache
def get_client() -> OpenAI:
    return OpenAI(api_key=settings.openai_api_key, timeout=settings.llm_timeout_seconds, max_retries=0)


@retry(
    retry=retry_if_exception_type(TRANSIENT_ERRORS),
    wait=wait_random_exponential(multiplier=1, max=30),
    stop=stop_after_attempt(5),
    reraise=True,
)
def _call_llm(user_content: str) -> tuple[LLMExtraction, dict]:
    resp = get_client().chat.completions.parse(
        model=settings.openai_model,
        temperature=0,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        response_format=LLMExtraction,
    )
    msg = resp.choices[0].message
    if msg.refusal:
        raise LLMExtractionError(f"Model refused: {msg.refusal}")
    if msg.parsed is None:
        raise LLMExtractionError("Model returned no parseable output")
    usage = resp.usage.model_dump() if resp.usage else {}
    return msg.parsed, usage


def _clean_str(v: str | None) -> str | None:
    if v is None:
        return None
    v = " ".join(str(v).split())
    return v or None


def llm_invoice_to_record(inv: LLMInvoice, seg: Segment, usage: dict, truncated: bool) -> ExtractedInvoice:
    d = parse_date(inv.invoice_date) if inv.invoice_date else None
    conf = inv.confidence.model_dump()
    uncertain = list(dict.fromkeys(inv.uncertain_fields))
    if inv.invoice_date and d is None:
        uncertain.append("invoice_date")
        conf["invoice_date"] = 0.0
    items = []
    for li in inv.line_items:
        items.append({
            "description": _clean_str(li.description),
            "quantity": li.quantity,
            "unit_price": to_float(parse_amount(li.unit_price)),
            "amount": to_float(parse_amount(li.amount)),
        })
    # page-level OCR confidence caps field confidence: an uncertain scan can't yield certain values
    ocr_conf = seg.min_confidence
    if ocr_conf is not None and ocr_conf < 0.9:
        conf = {k: round(min(v, ocr_conf + 0.05), 3) for k, v in conf.items()}
    return ExtractedInvoice(
        document_kind=inv.document_kind,
        invoice_number=_clean_str(inv.invoice_number),
        invoice_date=d.isoformat() if d else None,
        supplier_name=_clean_str(inv.supplier_name),
        customer_name=_clean_str(inv.customer_name),
        subtotal=to_float(parse_amount(inv.subtotal)),
        tax=to_float(parse_amount(inv.tax)),
        total=to_float(parse_amount(inv.total)),
        currency=normalize_currency(inv.currency),
        line_items=items,
        field_confidence=conf,
        uncertain_fields=uncertain,
        evidence=inv.evidence,
        method="llm",
        model_name=settings.openai_model,
        source_ref=seg.source_ref,
        page_start=seg.page_start,
        page_end=seg.page_end,
        raw={"llm_output": inv.model_dump(), "usage": usage, "prompt_version": PROMPT_VERSION,
             "input_truncated": truncated},
    )


def extract_segment(seg: Segment, filename: str) -> list[ExtractedInvoice]:
    text, truncated = truncate_for_llm(seg.text)
    method = ", ".join(sorted({p.method for p in seg.pages}))
    q = seg.min_confidence
    quality = f", min OCR confidence {q:.2f}" if q is not None else ""
    user = USER_TEMPLATE.format(filename=filename, source_ref=seg.source_ref, method=method,
                                quality=quality, text=text)
    parsed, usage = _call_llm(user)
    records = [llm_invoice_to_record(inv, seg, usage, truncated) for inv in parsed.invoices]
    for r in records:
        apply_grounding(r, seg.text)
    if not records:
        log.info("No invoice found in %s %s: %s", filename, seg.source_ref, parsed.notes)
    return records


def extract_segments(segments: list[Segment], filename: str, on_done=None) -> list[ExtractedInvoice]:
    """Extract all segments concurrently (bounded), preserving document order.

    A segment whose LLM call fails falls back to the heuristic extractor, so a single bad
    response never fails a 1000-page document.
    """
    from app.extraction.heuristic import heuristic_extract

    def work(seg: Segment) -> list[ExtractedInvoice]:
        try:
            out = extract_segment(seg, filename)
        except Exception as exc:  # after retries
            log.warning("LLM extraction failed for %s (%s): %s — using heuristic fallback",
                        filename, seg.source_ref, exc)
            out = heuristic_extract(seg)
            for r in out:
                r.raw["llm_error"] = str(exc)[:500]
        if on_done:
            on_done()
        return out

    with ThreadPoolExecutor(max_workers=max(1, settings.llm_max_concurrency)) as pool:
        results = list(pool.map(work, segments))
    return [r for rs in results for r in rs]
