"""
Tool 2 — Customer Service notification.

Generates both output files from the extracted invoice data using a
deterministic template (no LLM call) so the wording, sections, and numbers
are exactly what's in the structured data — and so this tool costs zero
tokens to run.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from agents import function_tool

from tools import pdf_extraction
from validators import validate_invoice_data

# Mutated by main.py before the agent runs; keeps --output-dir/--dry-run
# out of the tool's LLM-facing signature.
CONFIG = {
    "output_dir": Path("output"),
    "dry_run": False,
}


def _format_rate(rate) -> str:
    if rate in (None, ""):
        return "rate n/a"
    text = str(rate).strip()
    return text if text.endswith("%") else f"{text}%"


def _money(value, currency: str | None) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value):,.2f} {currency or ''}".strip()
    except (TypeError, ValueError):
        return str(value)


def _line_items_table(line_items: list[dict]) -> str:
    if not line_items:
        return "  (no line items extracted)"
    header = f"  {'SKU':<14}{'Description':<40}{'Qty':>6}{'Unit Price':>14}{'Total':>14}"
    rows = [header, "  " + "-" * (len(header) - 2)]
    for li in line_items:
        desc = str(li.get("description", ""))[:38]
        rows.append(
            f"  {str(li.get('sku', ''))[:13]:<14}{desc:<40}"
            f"{str(li.get('qty', '')):>6}{str(li.get('unit_price', '')):>14}"
            f"{str(li.get('line_total', '')):>14}"
        )
    return "\n".join(rows)


def _tax_breakdown(taxes: list[dict], currency: str | None) -> str:
    if not taxes:
        return "  (no tax breakdown extracted)"
    lines = []
    for t in taxes:
        jurisdiction = t.get("jurisdiction", "Unknown jurisdiction")
        tax_type = t.get("tax_type", "Tax")
        rate = t.get("rate")
        amount = _money(t.get("tax_amount"), currency)
        lines.append(f"  - {jurisdiction}: {tax_type} ({_format_rate(rate)}) = {amount}")
    return "\n".join(lines)


def _delivery_sites(sites: list[dict]) -> str:
    if not sites:
        return "  (no ship-to sites extracted)"
    lines = []
    for s in sites:
        name = s.get("site_name", "Unknown site")
        cc = s.get("cost_centre", "n/a")
        window = s.get("delivery_window", "n/a")
        lines.append(f"  - {name} (cost centre: {cc}) — delivery window: {window}")
    return "\n".join(lines)


def _tax_action_line(taxes: list[dict]) -> str:
    """Dynamic tax instruction derived from extracted data — never hardcode
    a jurisdiction/rate, since the next invoice may be from anywhere."""
    if not taxes:
        return "Verify tax treatment — no tax breakdown was extracted from this invoice."
    parts = []
    for t in taxes:
        jurisdiction = t.get("jurisdiction", "Unknown jurisdiction")
        tax_type = t.get("tax_type", "Tax")
        parts.append(f"{jurisdiction} {tax_type} {_format_rate(t.get('rate'))}")
    return f"Apply taxes as extracted per ship-to jurisdiction: {'; '.join(parts)}"


def _build_action_required(inv: dict, validation: dict) -> list[str]:
    cost_centres = inv.get("cost_centres") or []
    actions = [
        f"Create vendor invoice entry for: {inv.get('vendor_name') or 'UNKNOWN — verify vendor manually'}",
        f"Match to PO: {inv.get('customer_po_number') or 'NOT FOUND — verify PO manually'} "
        f"(terms: {inv.get('payment_terms') or 'NOT EXTRACTED — verify terms manually'})",
        _tax_action_line(inv.get("taxes") or []),
        (
            f"Route for approval — cost centres: {', '.join(cost_centres)}"
            if cost_centres
            else "Route for approval — no cost centres extracted, confirm manually"
        ),
        "Schedule delivery appointments for all sites within stated receiving windows",
    ]
    if validation["status"] == "needs_review":
        actions.append(
            "REVIEW REQUIRED before processing — see VALIDATION section for details"
        )
    return actions


def _human_readable_email(
    inv: dict,
    validation: dict,
    original_subject: str,
    requester_name: str,
    requester_email: str,
    duplicate_warning: str,
    action_required: list[str],
) -> str:
    currency = inv.get("currency")
    now = datetime.now().strftime("%Y-%m-%d %H:%M")

    lines = [
        "TO: Customer Service / Invoice Intake Team",
        f"FROM: Invoice Intake Agent (on behalf of {requester_name} <{requester_email}>)",
        f"SUBJECT: New vendor invoice for processing — {inv.get('vendor_name') or 'Unknown vendor'} "
        f"({inv.get('invoice_number') or 'no invoice number found'})",
        f"DATE: {now}",
        "",
        "SUMMARY",
        (
            f"  New invoice {inv.get('invoice_number') or '(number not found)'} from "
            f"{inv.get('vendor_name') or 'an unidentified vendor'} for "
            f"{_money(inv.get('total_due'), currency)}, referencing original request "
            f"\"{original_subject}\"."
        ),
        "",
        "KEY INVOICE DETAILS",
        f"  Invoice number : {inv.get('invoice_number') or 'NOT FOUND'}",
        f"  Invoice date   : {inv.get('invoice_date') or 'N/A'}",
        f"  Due date       : {inv.get('due_date') or 'N/A'}",
        f"  Payment terms  : {inv.get('payment_terms') or 'N/A'}",
        f"  Customer PO    : {inv.get('customer_po_number') or 'N/A'}",
        f"  Subtotal       : {_money(inv.get('subtotal'), currency)}",
        f"  Total tax      : {_money(inv.get('total_tax'), currency)}",
        f"  Total due      : {_money(inv.get('total_due'), currency)}",
        "",
        "LINE ITEMS",
        _line_items_table(inv.get("line_items") or []),
        "",
        "TAX BREAKDOWN",
        _tax_breakdown(inv.get("taxes") or [], currency),
        "",
        "DELIVERY SITES & WINDOWS",
        _delivery_sites(inv.get("ship_to_sites") or []),
        "",
        "VALIDATION",
        f"  Status: {validation['status']}",
    ]
    if validation["warnings"]:
        lines += [f"  - {w}" for w in validation["warnings"]]
    else:
        lines.append("  No issues found by automated checks.")

    lines += [
        "",
        "ACTION REQUIRED",
    ]
    lines += [f"  {i}. {a}" for i, a in enumerate(action_required, start=1)]

    lines += [
        "",
        "IMPORTANT NOTES",
    ]
    notes = inv.get("notes") or []
    if notes:
        lines += [f"  - {n}" for n in notes]
    lines.append(f"  - Duplicate check: {duplicate_warning}")

    return "\n".join(lines) + "\n"


def _send_cs_notification_impl(
    invoice_json: str,
    original_subject: str,
    requester_name: str,
    requester_email: str,
    duplicate_warning: str,
    email_po_reference: str,
) -> str:
    """
    Generate and save a Customer Service notification for the extracted invoice.

    Writes output/outbound_email.txt (human-readable) and
    output/outbound_email.json (structured payload), after running
    deterministic validation over the invoice data. Refuses to write output
    if invoice_json represents a failed upstream extraction.

    email_po_reference: PO number referenced in the original email body/subject,
    if any (empty string if none) — used to cross-check against the PDF's PO.
    """
    output_dir = CONFIG["output_dir"]

    try:
        inv = json.loads(invoice_json)
    except json.JSONDecodeError:
        return json.dumps(
            {"error": "invoice_json was not valid JSON; refusing to generate a notification."}
        )

    if isinstance(inv, dict) and inv.get("error"):
        return json.dumps(
            {
                "error": "Upstream PDF extraction failed; refusing to generate a customer "
                "notification from incomplete data.",
                "extraction_error": inv["error"],
            }
        )

    validation = validate_invoice_data(inv, expected_po=email_po_reference or None)
    action_required = _build_action_required(inv, validation)

    human_text = _human_readable_email(
        inv, validation, original_subject, requester_name, requester_email,
        duplicate_warning, action_required,
    )

    source_map = inv.get("source_map") or {}
    payload = {
        "notification_type": "invoice_intake",
        "generated_for": "customer_service_invoice_intake",
        "source_email": {
            "subject": original_subject,
            "requester_name": requester_name,
            "requester_email": requester_email,
        },
        "duplicate_warning": duplicate_warning,
        "validation": validation,
        "source_map": source_map,
        "action_required": action_required,
        "invoice": inv,
    }

    if CONFIG["dry_run"]:
        return (
            "DRY RUN — no files written.\n\n"
            f"--- outbound_email.txt would contain ---\n{human_text}\n"
            f"--- outbound_email.json would contain ---\n{json.dumps(payload, indent=2, ensure_ascii=False)}"
        )

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        txt_path = output_dir / "outbound_email.txt"
        json_path = output_dir / "outbound_email.json"
        txt_path.write_text(human_text, encoding="utf-8")
        json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        return json.dumps({"error": f"Failed to write output files: {exc}"})

    return (
        f"CS notification written successfully (validation: {validation['status']}).\n"
        f"  Human-readable : {txt_path.resolve()}\n"
        f"  Structured JSON: {json_path.resolve()}"
    )


def _send_cs_notification_tool(
    original_subject: str,
    requester_name: str,
    requester_email: str,
    duplicate_warning: str,
    email_po_reference: str,
) -> str:
    """
    Generate and save a Customer Service notification for the invoice most
    recently extracted by extract_invoice_data.

    Writes output/outbound_email.txt (human-readable) and
    output/outbound_email.json (structured payload), after running
    deterministic validation over the invoice data. Refuses to write output
    if the upstream extraction failed. Call extract_invoice_data first —
    this tool reads its cached result rather than taking the invoice data
    as an argument, since it can be large.

    email_po_reference: PO number referenced in the original email body/subject,
    if any (empty string if none) — used to cross-check against the PDF's PO.
    """
    if pdf_extraction.LAST_RESULT is None:
        return json.dumps({"error": "No extraction result available — call extract_invoice_data first."})

    return _send_cs_notification_impl(
        invoice_json=pdf_extraction.LAST_RESULT,
        original_subject=original_subject,
        requester_name=requester_name,
        requester_email=requester_email,
        duplicate_warning=duplicate_warning,
        email_po_reference=email_po_reference,
    )


send_cs_notification = function_tool(_send_cs_notification_tool, name_override="send_cs_notification")
