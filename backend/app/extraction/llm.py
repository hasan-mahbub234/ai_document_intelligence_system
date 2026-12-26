"""LLM information extraction through LangChain (Gemini, Groq or OpenRouter).

The provider chain comes from .env (see app/extraction/providers.py). Each provider is tried
with retries on rate limits / transient errors, then the next provider; if all fail, the
caller falls back to the rule-based heuristic extractor.
"""

import logging
from concurrent.futures import ThreadPoolExecutor

from app.core.config import settings
from app.core.retry import call_with_retry
from app.extraction.grounding import apply_grounding
from app.extraction.normalize import normalize_currency, parse_amount, parse_date, to_float
from app.extraction.prompts import PROMPT_VERSION, SYSTEM_PROMPT, USER_TEMPLATE
from app.extraction.providers import ProviderSpec, provider_chain, structured_extractor
from app.extraction.schemas import SCHEMA_VERSION, ExtractedInvoice, LLMExtraction, LLMInvoice
from app.extraction.segmentation import Segment, truncate_for_llm

log = logging.getLogger(__name__)

BAD_OUTPUT_ATTEMPTS = 2  # a malformed answer is retried once before moving to the next provider


class LLMExtractionError(Exception):
    pass


class LLMOutputError(LLMExtractionError):
    """The model answered, but not with valid structured output."""


def _usage(msg, spec: ProviderSpec) -> dict:
    u = dict(getattr(msg, "usage_metadata", None) or {})
    return {"provider": spec.name, "model": spec.model, "input_tokens": u.get("input_tokens"),
            "output_tokens": u.get("output_tokens"), "total_tokens": u.get("total_tokens")}


def _invoke(spec: ProviderSpec, user_content: str) -> tuple[LLMExtraction, dict]:
    out = structured_extractor(spec).invoke([("system", SYSTEM_PROMPT), ("human", user_content)])
    parsed = out.get("parsed")
    if parsed is None:
        err = out.get("parsing_error")
        raise LLMOutputError(f"{spec.label} returned no valid structured output"
                             + (f": {str(err)[:300]}" if err else ""))
    return parsed, _usage(out.get("raw"), spec)


def _invoke_provider(spec: ProviderSpec, user_content: str) -> tuple[LLMExtraction, dict]:
    for attempt in range(1, BAD_OUTPUT_ATTEMPTS + 1):
        try:
            return call_with_retry(lambda: _invoke(spec, user_content), what=f"LLM {spec.label}")
        except LLMOutputError:
            if attempt >= BAD_OUTPUT_ATTEMPTS:
                raise
            log.warning("%s gave malformed output, retrying once", spec.label)
    raise AssertionError("unreachable")


def _call_llm(user_content: str) -> tuple[LLMExtraction, dict]:
    """Run the extraction prompt on the provider chain; returns (result, usage incl. provider/model)."""
    chain = provider_chain()
    if not chain:
        raise LLMExtractionError("No LLM provider configured (set LLM_PROVIDER and its API key)")
    errors = []
    for i, spec in enumerate(chain):
        try:
            parsed, usage = _invoke_provider(spec, user_content)
            if i:
                usage["fallback_from"] = [c.label for c in chain[:i]]
            return parsed, usage
        except Exception as exc:
            errors.append(f"{spec.label}: {type(exc).__name__}: {str(exc)[:300]}")
            if i + 1 < len(chain):
                log.warning("LLM %s failed (%s); trying %s", spec.label, type(exc).__name__, chain[i + 1].label)
    raise LLMExtractionError(" | ".join(errors))


def _abs(v: float | None) -> float | None:
    return abs(v) if v is not None else None  # discounts are stored positive and subtracted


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
        discount=_abs(to_float(parse_amount(inv.discount))),
        shipping=to_float(parse_amount(inv.shipping)),
        other_charges=to_float(parse_amount(inv.other_charges)),
        total=to_float(parse_amount(inv.total)),
        currency=normalize_currency(inv.currency),
        due_date=(dd.isoformat() if (dd := parse_date(inv.due_date) if inv.due_date else None) else None),
        payment_terms=_clean_str(inv.payment_terms),
        line_items=items,
        field_confidence=conf,
        uncertain_fields=uncertain,
        evidence=inv.evidence,
        method="llm",
        model_name=(f"{usage['provider']}:{usage['model']}" if usage.get("provider") else None),
        source_ref=seg.source_ref,
        page_start=seg.page_start,
        page_end=seg.page_end,
        raw={"llm_output": inv.model_dump(), "usage": usage, "prompt_version": PROMPT_VERSION,
             "schema_version": SCHEMA_VERSION, "input_truncated": truncated,
             **({"forced_split": True} if seg.forced_split else {})},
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
