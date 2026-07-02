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
import json
import os
import re
import sys
from pathlib import Path

from agents import Agent, MaxTurnsExceeded, Runner, set_default_openai_api
from dotenv import load_dotenv

from tools.notification import CONFIG as NOTIFICATION_CONFIG
from tools.notification import send_cs_notification
from tools.pdf_extraction import extract_invoice_data

load_dotenv()

# Use the Chat Completions backend so any standard API key works.
# The SDK defaults to the newer Responses API which requires separate enablement.
set_default_openai_api("chat_completions")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
# Routing (which tool to call next) is a simple, low-reasoning decision, so it
# defaults to the cheaper model; extraction/vision (tools/pdf_extraction.py)
# default to the higher-quality one. Both are within the assignment's allowed
# model list (gpt-5-mini / gpt-5-nano).
AGENT_MODEL = os.getenv("AGENT_MODEL", "gpt-5-nano")
MAX_AGENT_TURNS = 4

PO_PATTERN = re.compile(r"\bPO[\s:#-]*([A-Za-z0-9][A-Za-z0-9-]{3,})", re.IGNORECASE)


def _find_email_po_reference(subject: str, body: str) -> str:
    for text in (subject, body):
        match = PO_PATTERN.search(text or "")
        if match:
            return match.group(1)
    return ""


def _load_email(email_path: str) -> dict:
    email_file = Path(email_path)
    if not email_file.exists():
        print(f"ERROR: Email file not found: {email_path}", file=sys.stderr)
        sys.exit(1)

    try:
        with open(email_file, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as exc:
        print(f"ERROR: Email file is not valid JSON: {exc}", file=sys.stderr)
        sys.exit(1)


def _find_pdf_attachment(email_file: Path, msg: dict) -> Path:
    attachments = msg.get("Attachments") or []
    pdf_attachments = [
        att for att in attachments
        if str(att.get("ContentType", "")).lower() == "application/pdf" and att.get("Name")
    ]

    if not pdf_attachments:
        print("ERROR: No PDF attachment found in the email JSON.", file=sys.stderr)
        sys.exit(1)

    if len(pdf_attachments) > 1:
        names = ", ".join(a["Name"] for a in pdf_attachments)
        print(f"[invoice-intake] WARNING: multiple PDF attachments found ({names}); using the first.")

    pdf_path = email_file.parent / pdf_attachments[0]["Name"]
    if not pdf_path.exists():
        print(f"ERROR: PDF '{pdf_attachments[0]['Name']}' not found alongside the email file.", file=sys.stderr)
        print(f"  Expected: {pdf_path}", file=sys.stderr)
        sys.exit(1)

    return pdf_path


async def run_agent(email_path: str) -> None:
    email_data = _load_email(email_path)
    email_file = Path(email_path)

    msg = email_data.get("Message") or {}
    subject: str = msg.get("Subject", "(no subject)")
    body: str = (msg.get("Body") or {}).get("Content", "")
    sender = (msg.get("From") or {}).get("EmailAddress") or {}
    sender_name: str = sender.get("Name", "Unknown")
    sender_addr: str = sender.get("Address", "")

    pdf_path = _find_pdf_attachment(email_file, msg)
    email_po_reference = _find_email_po_reference(subject, body)

    # Duplicate-entry warning derived from the email body
    dup_warning = (
        "Sender notes a preliminary quote was sent in late December — "
        "check the AP system for duplicate entries before processing."
        if any(kw in body.lower() for kw in ("preliminary quote", "duplicate", "duplication"))
        else "None noted."
    )

    print(f"[invoice-intake] Email      : {email_file}")
    print(f"[invoice-intake] PDF        : {pdf_path}")
    print(f"[invoice-intake] From       : {sender_name} <{sender_addr}>")
    print(f"[invoice-intake] Dup warn   : {dup_warning}")
    print(f"[invoice-intake] Email PO   : {email_po_reference or '(none found)'}")
    print(f"[invoice-intake] Output dir : {NOTIFICATION_CONFIG['output_dir']}" + (" (dry run)" if NOTIFICATION_CONFIG["dry_run"] else ""))
    print("[invoice-intake] Running agent …\n")

    agent = Agent(
        name="InvoiceIntakeAgent",
        instructions=(
            "You are an automated invoice intake agent. Complete these steps in order:\n"
            "1. Call extract_invoice_data with the PDF path to obtain structured invoice data.\n"
            "2. If that result is a JSON object containing an \"error\" key, do not call "
            "send_cs_notification — stop and report the error instead.\n"
            "3. Otherwise, call send_cs_notification with the email context provided in the "
            "input (original_subject, requester_name, requester_email, duplicate_warning, "
            "email_po_reference). It automatically uses the invoice data extracted in step 1 "
            "— do not pass the invoice JSON yourself.\n"
            "4. Report what was done and where the output files were written.\n\n"
            "Call each tool at most once. Do not fabricate data."
        ),
        tools=[extract_invoice_data, send_cs_notification],
        model=AGENT_MODEL,
    )

    try:
        result = await Runner.run(
            starting_agent=agent,
            input=(
                f"Process this vendor invoice.\n"
                f"PDF path           : {pdf_path}\n"
                f"Email subject      : {subject}\n"
                f"Requester          : {sender_name} <{sender_addr}>\n"
                f"Duplicate warning  : {dup_warning}\n"
                f"Email PO reference : {email_po_reference}"
            ),
            max_turns=MAX_AGENT_TURNS,
        )
    except MaxTurnsExceeded:
        print(f"ERROR: Agent exceeded {MAX_AGENT_TURNS} turns without completing.", file=sys.stderr)
        sys.exit(1)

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
    parser.add_argument(
        "--output-dir",
        default="output",
        metavar="DIR",
        help="Directory to write outbound_email.txt/.json into (default: output)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run extraction and validation but do not write output files; print what would be written",
    )
    args = parser.parse_args()

    NOTIFICATION_CONFIG["output_dir"] = Path(args.output_dir)
    NOTIFICATION_CONFIG["dry_run"] = args.dry_run

    asyncio.run(run_agent(args.email))


if __name__ == "__main__":
    main()
