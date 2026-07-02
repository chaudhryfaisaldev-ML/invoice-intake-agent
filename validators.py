"""
Deterministic, LLM-free checks over extracted invoice data.

The extraction model can hallucinate or mis-read numbers; these checks catch
the failure modes that matter most for an invoice (totals that don't add up,
missing required fields, unparseable dates) so a human reviewer knows exactly
what to double-check instead of trusting the JSON blindly.
"""

from __future__ import annotations

from datetime import datetime

from schemas import REQUIRED_INVOICE_FIELDS

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%m/%d/%Y",
    "%d/%m/%Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%d %B %Y",
    "%d %b %Y",
)


def _to_float(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        cleaned = str(value).replace(",", "").replace("$", "").strip()
        return float(cleaned)
    except ValueError:
        return None


def money_close(a, b, tolerance: float = 0.02) -> bool:
    """True if two money-ish values are equal within a cent-scale tolerance."""
    fa, fb = _to_float(a), _to_float(b)
    if fa is None or fb is None:
        return False
    return abs(fa - fb) <= tolerance


def _is_parseable_date(value) -> bool:
    if not value:
        return False
    text = str(value).strip()
    for fmt in _DATE_FORMATS:
        try:
            datetime.strptime(text, fmt)
            return True
        except ValueError:
            continue
    return False


def validate_invoice_data(inv: dict, expected_po: str | None = None) -> dict:
    """
    Run deterministic sanity checks over an extracted invoice dict.

    Returns {"status": "passed" | "needs_review", "warnings": [str, ...]}.
    Never raises — a malformed field produces a warning, not an exception,
    since this runs on LLM output that may not match the expected shape.
    """
    warnings: list[str] = []

    if inv.get("error") or inv.get("parse_error"):
        return {
            "status": "needs_review",
            "warnings": [f"Extraction did not produce usable data: {inv.get('error') or inv.get('parse_error')}"],
        }

    for field in REQUIRED_INVOICE_FIELDS:
        if not inv.get(field):
            warnings.append(f"Missing required field: {field}")

    line_items = inv.get("line_items") or []
    if line_items:
        totals = [_to_float(li.get("line_total")) for li in line_items]
        if any(t is None for t in totals):
            warnings.append("One or more line items have a non-numeric line_total")
        else:
            line_sum = sum(totals)
            subtotal = inv.get("subtotal")
            if subtotal is not None and not money_close(line_sum, subtotal):
                warnings.append(
                    f"Sum of line items ({line_sum:.2f}) does not match subtotal ({subtotal})"
                )

    taxes = inv.get("taxes") or []
    if taxes:
        tax_amounts = [_to_float(t.get("tax_amount")) for t in taxes]
        if any(t is None for t in tax_amounts):
            warnings.append("One or more tax rows have a non-numeric tax_amount")
        else:
            tax_sum = sum(tax_amounts)
            total_tax = inv.get("total_tax")
            if total_tax is not None and not money_close(tax_sum, total_tax):
                warnings.append(
                    f"Sum of tax rows ({tax_sum:.2f}) does not match total_tax ({total_tax})"
                )

    subtotal = _to_float(inv.get("subtotal"))
    total_tax = _to_float(inv.get("total_tax"))
    total_due = _to_float(inv.get("total_due"))
    if subtotal is not None and total_tax is not None and total_due is not None:
        if not money_close(subtotal + total_tax, total_due):
            warnings.append(
                f"subtotal + total_tax ({subtotal + total_tax:.2f}) does not match total_due ({total_due})"
            )

    for date_field in ("invoice_date", "due_date"):
        value = inv.get(date_field)
        if value and not _is_parseable_date(value):
            warnings.append(f"{date_field} value '{value}' is not in a recognised date format")

    if expected_po:
        po = inv.get("customer_po_number")
        if po and str(po).strip().lower() != str(expected_po).strip().lower():
            warnings.append(
                f"customer_po_number from PDF ('{po}') does not match PO referenced in the email ('{expected_po}')"
            )

    return {
        "status": "needs_review" if warnings else "passed",
        "warnings": warnings,
    }
