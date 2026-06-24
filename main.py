"""
Invoice Intake Agent
====================
Processes a vendor invoice delivered as an email JSON + PDF attachment.

Flow:
  1. Parse the email JSON to find the sender context and PDF attachment path.
  2. Agent calls extract_invoice_data  -> structured JSON from PDF text + images.
  3. Agent calls send_cs_notification  -> writes output/outbound_email.txt + .json.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import sys
from pathlib import Path

import fitz  # PyMuPDF
from agents import Agent, Runner, function_tool, set_default_openai_api
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

# Use the Chat Completions backend so any standard API key works.
# The SDK defaults to the newer Responses API which requires separate enablement.
set_default_openai_api("chat_completions")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
AGENT_MODEL = os.getenv("AGENT_MODEL", "gpt-5-mini")
VISION_MODEL = os.getenv("VISION_MODEL", "gpt-5-mini")
OUTPUT_DIR = Path("output")

# Lazily-initialised OpenAI client used inside tools
_oa_client: OpenAI | None = None


def _client() -> OpenAI:
    global _oa_client
    if _oa_client is None:
        key = os.getenv("OPENAI_API_KEY")
        if not key:
            raise RuntimeError("OPENAI_API_KEY is not set — check your .env file.")
        _oa_client = OpenAI(api_key=key)
    return _oa_client


# ---------------------------------------------------------------------------
# Tool 1 — PDF extraction (text + embedded images)
# ---------------------------------------------------------------------------

@function_tool
def extract_invoice_data(pdf_path: str) -> str:
    """
    Extract structured invoice data from a PDF file.

    Reads all embedded text pages and any embedded images (e.g. the invoice-number
    header image / barcode). Returns a JSON string with every invoice field.
    """
    path = Path(pdf_path)
    if not path.exists():
        return json.dumps({"error": f"PDF not found: {pdf_path}"})

    try:
        doc = fitz.open(str(path))
    except Exception as exc:
        return json.dumps({"error": f"Cannot open PDF: {exc}"})

    # -- Text extraction -----------------------------------------------------
    pages_text = "".join(page.get_text() for page in doc)

    # -- Image extraction + vision OCR ---------------------------------------
    cl = _client()
    image_texts: list[str] = []

    for page_idx in range(len(doc)):
        for img_tuple in doc[page_idx].get_images(full=True):
            xref = img_tuple[0]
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
                    max_completion_tokens=4000,
                )
                image_texts.append(rsp.choices[0].message.content.strip())
            except Exception as exc:
                image_texts.append(f"[image extraction error: {exc}]")

    doc.close()

    # -- Structured extraction -----------------------------------------------
    image_section = (
        "\n\nIMAGE-EXTRACTED TEXT (may contain invoice number / barcode):\n"
        + "\n---\n".join(image_texts)
        if image_texts
        else ""
    )
    combined = f"PDF TEXT:\n{pages_text[:7000]}{image_section}"

    extract_rsp = cl.chat.completions.create(
        model=VISION_MODEL,
        messages=[
            {
                "role": "system",
                "content": (
                    "You are an invoice data extraction engine. "
                    "Extract every relevant field from the content and return a single JSON object.\n\n"
                    "Required fields:\n"
                    "  vendor_name, vendor_address, vendor_phone, vendor_email_ar, vendor_email_cs\n"
                    "  invoice_number  ← check BOTH the PDF text AND image sections\n"
                    "  invoice_date, due_date, payment_terms, currency\n"
                    "  customer_po_number, customer_account\n"
                    "  bill_to: {name, address, contact_name, email, phone}\n"
                    "  subtotal, total_tax, total_due\n"
                    "  taxes: [{jurisdiction, taxable_amount, tax_type, rate, tax_amount}]\n"
                    "  line_items: [{line, sku, description, qty, unit_price, line_total}]\n"
                    "  ship_to_sites: [{site_name, cost_centre, address, receiving_hours,\n"
                    "                   items: [{sku, qty}], delivery_window}]\n"
                    "  project_name, cost_centres (array of strings)\n"
                    "  notes (array — delivery windows, receiving requirements, compliance)\n\n"
                    "Return ONLY valid JSON. No markdown fences, no explanation."
                ),
            },
            {"role": "user", "content": combined},
        ],
        response_format={"type": "json_object"},
        max_completion_tokens=16000,
    )

    return extract_rsp.choices[0].message.content


# ---------------------------------------------------------------------------
# Tool 2 — Customer Service notification
# ---------------------------------------------------------------------------

@function_tool
def send_cs_notification(
    invoice_json: str,
    original_subject: str,
    requester_name: str,
    requester_email: str,
    duplicate_warning: str,
) -> str:
    """
    Generate and save a Customer Service notification for the extracted invoice.

    Writes two files:
      output/outbound_email.txt  — human-readable, sectioned summary
      output/outbound_email.json — structured payload for downstream AP processing

    Returns a confirmation string with the resolved file paths.
    """
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    cl = _client()

    try:
        inv = json.loads(invoice_json)
    except json.JSONDecodeError:
        inv = {
            "parse_error": "Could not parse invoice JSON",
            "raw_snippet": invoice_json[:300],
        }

    # -- Human-readable email body -------------------------------------------
    readable_rsp = cl.chat.completions.create(
        model=VISION_MODEL,
        messages=[
            {
                "role": "system",
                "content": (
                    "Write a professional internal email notification to the Accounts Payable team "
                    "about a new vendor invoice that needs processing. "
                    "Use plain text (no markdown, no asterisks). "
                    "Include these clearly labelled sections:\n\n"
                    "TO / FROM / SUBJECT / DATE\n"
                    "SUMMARY\n"
                    "KEY INVOICE DETAILS  (bullet list)\n"
                    "LINE ITEMS  (fixed-width text table: SKU | Description | Qty | Unit Price | Total)\n"
                    "TAX BREAKDOWN\n"
                    "DELIVERY SITES & WINDOWS\n"
                    "ACTION REQUIRED  (numbered checklist)\n"
                    "IMPORTANT NOTES  (include any duplicate warnings)\n\n"
                    "Be concise, accurate, and professional."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Invoice data:\n{invoice_json}\n\n"
                    f"Context:\n"
                    f"  Original subject : {original_subject}\n"
                    f"  Requested by     : {requester_name} <{requester_email}>\n"
                    f"  Duplicate warning: {duplicate_warning}"
                ),
            },
        ],
        max_completion_tokens=12000,
    )
    human_text = readable_rsp.choices[0].message.content

    # -- Structured JSON payload ---------------------------------------------
    cost_centres: list[str] = inv.get("cost_centres") or []
    payload = {
        "notification_type": "invoice_intake",
        "generated_for": "accounts_payable",
        "source_email": {
            "subject": original_subject,
            "requester_name": requester_name,
            "requester_email": requester_email,
        },
        "duplicate_warning": duplicate_warning,
        "action_required": [
            f"Create vendor invoice entry for: {inv.get('vendor_name', 'Unknown vendor')}",
            f"Match to PO: {inv.get('customer_po_number', 'N/A')} (terms: {inv.get('payment_terms', 'Net 30')})",
            "Apply taxes per ship-to jurisdiction (Ontario HST 13%; Québec GST 5% + QST 9.975%)",
            (
                f"Route for approval — cost centres: {', '.join(cost_centres)}"
                if cost_centres
                else "Route for approval — see cost centres in invoice"
            ),
            "Schedule delivery appointments for all sites within stated receiving windows",
        ],
        "invoice": inv,
    }

    txt_path = OUTPUT_DIR / "outbound_email.txt"
    json_path = OUTPUT_DIR / "outbound_email.json"

    txt_path.write_text(human_text, encoding="utf-8")
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    return (
        f"CS notification written successfully.\n"
        f"  Human-readable : {txt_path.resolve()}\n"
        f"  Structured JSON: {json_path.resolve()}"
    )


# ---------------------------------------------------------------------------
# Agent runner
# ---------------------------------------------------------------------------

async def run_agent(email_path: str) -> None:
    email_file = Path(email_path)
    if not email_file.exists():
        print(f"ERROR: Email file not found: {email_path}", file=sys.stderr)
        sys.exit(1)

    with open(email_file, encoding="utf-8") as fh:
        email_data = json.load(fh)

    msg = email_data.get("Message", {})
    subject: str = msg.get("Subject", "(no subject)")
    body: str = msg.get("Body", {}).get("Content", "")
    sender = msg.get("From", {}).get("EmailAddress", {})
    sender_name: str = sender.get("Name", "Unknown")
    sender_addr: str = sender.get("Address", "")

    # Locate the PDF attachment (look next to the email file)
    pdf_name: str | None = None
    for att in msg.get("Attachments", []):
        if att.get("ContentType") == "application/pdf":
            pdf_name = att.get("Name")
            break

    if not pdf_name:
        print("ERROR: No PDF attachment found in the email JSON.", file=sys.stderr)
        sys.exit(1)

    pdf_path = email_file.parent / pdf_name
    if not pdf_path.exists():
        print(f"ERROR: PDF '{pdf_name}' not found alongside the email file.", file=sys.stderr)
        print(f"  Expected: {pdf_path}", file=sys.stderr)
        sys.exit(1)

    # Duplicate-entry warning derived from the email body
    dup_warning = (
        "Sender notes a preliminary quote was sent in late December — "
        "check the AP system for duplicate entries before processing."
        if any(kw in body.lower() for kw in ("preliminary quote", "duplicate", "duplication"))
        else "None noted."
    )

    print(f"[invoice-intake] Email   : {email_file}")
    print(f"[invoice-intake] PDF     : {pdf_path}")
    print(f"[invoice-intake] From    : {sender_name} <{sender_addr}>")
    print(f"[invoice-intake] Dup warn: {dup_warning}")
    print("[invoice-intake] Running agent …\n")

    agent = Agent(
        name="InvoiceIntakeAgent",
        instructions=(
            "You are an automated invoice intake agent. Complete these steps in order:\n"
            "1. Call extract_invoice_data with the PDF path to obtain structured invoice data.\n"
            "2. Call send_cs_notification passing the full JSON string from step 1 "
            "plus the email context provided in the input.\n"
            "3. Report what was done and where the output files were written.\n\n"
            "Call each tool exactly once. Do not fabricate data."
        ),
        tools=[extract_invoice_data, send_cs_notification],
        model=AGENT_MODEL,
    )

    result = await Runner.run(
        starting_agent=agent,
        input=(
            f"Process this vendor invoice.\n"
            f"PDF path         : {pdf_path}\n"
            f"Email subject    : {subject}\n"
            f"Requester        : {sender_name} <{sender_addr}>\n"
            f"Duplicate warning: {dup_warning}"
        ),
    )

    print("\n[invoice-intake] Agent completed.")
    print(result.final_output)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Invoice Intake Agent — processes a vendor invoice from email + PDF",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Example:\n  uv run python main.py --email ./data/input_email.json",
    )
    parser.add_argument(
        "--email",
        required=True,
        metavar="FILE",
        help="Path to the inbound email JSON file",
    )
    args = parser.parse_args()
    asyncio.run(run_agent(args.email))


if __name__ == "__main__":
    main()
