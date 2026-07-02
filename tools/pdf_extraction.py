"""
Tool 1 — PDF extraction (text + embedded images) with source provenance.
"""

from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path

import fitz  # PyMuPDF
from agents import function_tool
from openai import OpenAI

from schemas import EXTRACTION_SYSTEM_PROMPT, PROVENANCE_TRACKED_FIELDS

VISION_MODEL = os.getenv("VISION_MODEL", "gpt-5-mini")

# Set by _extract_invoice_data_impl and read by tools/notification.py. The
# extraction result can be several KB of JSON — having the orchestrating
# agent copy that into the next tool call as an argument wastes tokens and,
# with a lightweight routing model (e.g. gpt-5-nano), is unreliable: it can
# garble the JSON while retyping it. Caching it here means the agent only
# has to *read* the result to decide whether to proceed, never retype it.
LAST_RESULT: str | None = None

# Keep the prompt bounded per the assignment's cost constraints. Pages within
# this budget are sent in full (with page markers); any remaining pages are
# scanned for lines containing invoice-relevant keywords rather than dropped
# outright, so a due date or PO on a late page still has a chance to survive.
MAX_TEXT_CHARS = 12000
LATE_PAGE_KEYWORDS = (
    "invoice", "total", "subtotal", "tax", "due", "po", "purchase order",
    "terms", "ship", "deliver", "note", "sku", "qty", "quantity", "amount",
    "currency", "account",
)

_oa_client: OpenAI | None = None


def _client() -> OpenAI:
    global _oa_client
    if _oa_client is None:
        key = os.getenv("OPENAI_API_KEY")
        if not key:
            raise RuntimeError("OPENAI_API_KEY is not set — check your .env file.")
        _oa_client = OpenAI(api_key=key)
    return _oa_client


def _build_page_text(doc) -> tuple[str, dict[int, str]]:
    """Page-marked text, budget-capped with a keyword fallback for late pages.

    Returns (combined_text_for_prompt, {page_number: full_raw_page_text}) —
    the raw per-page text is kept (even for pages the prompt truncates) so
    source_map claims can be checked against what a page actually contains.
    """
    page_texts = [page.get_text() for page in doc]
    raw_by_page = {i + 1: text for i, text in enumerate(page_texts)}
    labeled = [f"--- page_{i + 1}_text ---\n{text}" for i, text in enumerate(page_texts)]

    full = "\n\n".join(labeled)
    if len(full) <= MAX_TEXT_CHARS:
        return full, raw_by_page

    kept: list[str] = []
    budget = MAX_TEXT_CHARS
    for i, block in enumerate(labeled):
        if budget <= 0:
            break
        if len(block) <= budget:
            kept.append(block)
            budget -= len(block)
            continue
        # This page doesn't fit in full anymore — pull only keyword-bearing
        # lines out of it instead of silently dropping the whole page.
        relevant_lines = [
            line for line in page_texts[i].splitlines()
            if any(kw in line.lower() for kw in LATE_PAGE_KEYWORDS)
        ]
        if relevant_lines:
            snippet = f"--- page_{i + 1}_text (keyword excerpt, page truncated) ---\n" + "\n".join(relevant_lines)
            kept.append(snippet[:budget])
        budget = 0  # remaining pages get the same keyword-only treatment
    return "\n\n".join(kept), raw_by_page


def _ocr_images(doc) -> list[dict]:
    """Run vision OCR on every embedded image. Returns [{label, text}, ...]."""
    cl = _client()
    results: list[dict] = []

    for page_idx in range(len(doc)):
        for img_num, img_tuple in enumerate(doc[page_idx].get_images(full=True), start=1):
            xref = img_tuple[0]
            label = f"page_{page_idx + 1}_image_{img_num}"
            try:
                raw = doc.extract_image(xref)
                b64 = base64.b64encode(raw["image"]).decode()
                ext = raw.get("ext", "png")

                rsp = cl.chat.completions.create(
                    model=VISION_MODEL,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "text",
                                    "text": (
                                        "This image is embedded in an invoice PDF. "
                                        "Extract every piece of visible text, especially "
                                        "invoice numbers, dates, amounts, and barcode labels. "
                                        "Return the extracted text only, no commentary."
                                    ),
                                },
                                {
                                    "type": "image_url",
                                    "image_url": {
                                        "url": f"data:image/{ext};base64,{b64}",
                                        "detail": "low",
                                    },
                                },
                            ],
                        }
                    ],
                    max_completion_tokens=2000,
                )
                text = (rsp.choices[0].message.content or "").strip()
                results.append({"label": label, "text": text})
            except Exception as exc:
                results.append({"label": label, "text": f"[image extraction error: {exc}]"})

    return results


_NUMBER_RE = re.compile(r"[\d,]+\.\d{1,3}|\d+")


def _value_appears_in(value, text: str) -> bool:
    """Best-effort check that `value` actually appears in `text`.

    Tries an exact substring match first, then falls back to numeric
    comparison (money/rate fields get reformatted with commas, currency
    symbols, or trailing '%' between the source PDF and the extracted JSON).
    """
    if value is None or not text:
        return False
    value_str = str(value).strip()
    if not value_str:
        return False
    if value_str in text:
        return True

    try:
        target = float(value_str.rstrip("%").replace(",", "").replace("$", ""))
    except ValueError:
        return False
    return any(
        abs(float(tok.replace(",", "")) - target) < 0.01
        for tok in _NUMBER_RE.findall(text)
    )


def _verify_source_map(
    source_map: dict, inv: dict, raw_pages: dict[int, str], image_results: list[dict],
) -> dict:
    """Cross-check the extraction model's self-reported field provenance
    against the actual page/image text, instead of trusting it as-is."""
    image_text_by_label = {img["label"]: img["text"] for img in image_results}
    verified = {}

    for field, label in source_map.items():
        if not isinstance(label, str):
            verified[field] = label
            continue

        value = inv.get(field)
        source_text = None
        if label in image_text_by_label:
            source_text = image_text_by_label[label]
        elif label.startswith("page_") and label.endswith("_text"):
            try:
                page_num = int(label.split("_")[1])
                source_text = raw_pages.get(page_num)
            except (IndexError, ValueError):
                source_text = None

        if source_text is not None and _value_appears_in(value, source_text):
            verified[field] = label
        else:
            verified[field] = f"{label} (unverified — value not confirmed at this source)"

    return verified


def _extract_invoice_data_impl(pdf_path: str) -> str:
    """
    Extract structured invoice data from a PDF file.

    Reads all text pages (page-marked, budget-capped) and OCRs any embedded
    images (e.g. an invoice-number header image / barcode). Returns a JSON
    string with every invoice field plus a source_map for key fields. The
    same JSON string is cached in LAST_RESULT for send_cs_notification to
    read directly, so the agent never has to retype it as a tool argument.
    """
    global LAST_RESULT

    path = Path(pdf_path)
    if not path.exists():
        LAST_RESULT = json.dumps({"error": f"PDF not found: {pdf_path}"})
        return LAST_RESULT

    try:
        doc = fitz.open(str(path))
    except Exception as exc:
        LAST_RESULT = json.dumps({"error": f"Cannot open PDF: {exc}"})
        return LAST_RESULT

    try:
        pages_text, raw_pages = _build_page_text(doc)
        image_results = _ocr_images(doc)
    finally:
        doc.close()

    if not pages_text.strip() and not image_results:
        LAST_RESULT = json.dumps({"error": "No extractable text or images found in the PDF."})
        return LAST_RESULT

    image_section = (
        "\n\n".join(f"--- {img['label']} ---\n{img['text']}" for img in image_results)
        if image_results
        else "(no embedded images found)"
    )
    combined = f"{pages_text}\n\n{image_section}"

    source_labels = sorted({
        *(f"page_{n}_text" for n in _page_numbers(pages_text)),
        *(img["label"] for img in image_results),
    })

    prompt = EXTRACTION_SYSTEM_PROMPT.format(
        provenance_fields=", ".join(PROVENANCE_TRACKED_FIELDS),
        source_labels=", ".join(source_labels) if source_labels else "(none available)",
    )

    try:
        cl = _client()
        extract_rsp = cl.chat.completions.create(
            model=VISION_MODEL,
            messages=[
                {"role": "system", "content": prompt},
                {"role": "user", "content": combined},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=8000,
        )
        raw_content = extract_rsp.choices[0].message.content
    except Exception as exc:
        LAST_RESULT = json.dumps({"error": f"Extraction model call failed: {exc}"})
        return LAST_RESULT

    try:
        data = json.loads(raw_content)
    except json.JSONDecodeError:
        LAST_RESULT = raw_content
        return LAST_RESULT

    if isinstance(data, dict) and isinstance(data.get("source_map"), dict):
        data["source_map"] = _verify_source_map(data["source_map"], data, raw_pages, image_results)

    LAST_RESULT = json.dumps(data)
    return LAST_RESULT


def _page_numbers(pages_text: str) -> list[int]:
    numbers = []
    for line in pages_text.splitlines():
        if line.startswith("--- page_") and "_text" in line:
            try:
                numbers.append(int(line.split("_")[2]))
            except (IndexError, ValueError):
                continue
    return numbers


extract_invoice_data = function_tool(_extract_invoice_data_impl, name_override="extract_invoice_data")
