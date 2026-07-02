# Invoice Intake Agent

An automated invoice processing pipeline built with the **OpenAI Agents SDK**.

Given an inbound email (JSON) and its PDF attachment, the agent:
1. Extracts structured invoice data from the PDF — including fields embedded only in images (e.g. the invoice-number header image / barcode)
2. Generates a **Customer Service** notification: a human-readable summary **and** a structured JSON payload ready for downstream processing (AP, receiving, approvals)

See [DESIGN_NOTES.md](DESIGN_NOTES.md) for the architecture, cost-control choices, and known limitations.

---

## Requirements

| Tool | Version |
|------|---------|
| Python | ≥ 3.11 |
| [uv](https://docs.astral.sh/uv/) | latest |
| OpenAI API key | with access to `gpt-5-mini` and `gpt-5-nano` — the only two models this assignment permits |

---

## Setup

### 1. Clone the repo

```bash
git clone <your-repo-url>
cd invoice-intake-agent
```

### 2. Install dependencies

```bash
uv sync
```

### 3. Configure environment

```bash
cp .env.example .env
```

Edit `.env` and set your API key:

```
OPENAI_API_KEY=sk-...
```

Optional model overrides (defaults shown — both are within the assignment's allowed model list):

```
AGENT_MODEL=gpt-5-nano   # orchestration: decides which tool to call next
VISION_MODEL=gpt-5-mini  # vision OCR + structured extraction
```

### 4. Place input files

The agent expects the PDF to sit **beside** the email JSON file with the filename that appears in the email's `Attachments` array.

```
data/
  input_email.json   ← the email file
  Invoice.pdf        ← the PDF attachment (name must match the email)
```

Sample files are already included in `data/`.

---

## Run

```bash
uv run python main.py --email ./data/input_email.json
```

Optional flags:

```bash
# Write output somewhere other than ./output
uv run python main.py --email ./data/input_email.json --output-dir ./tmp_output

# Run extraction + validation but don't write files — print what would be written
uv run python main.py --email ./data/input_email.json --dry-run
```

### Run the tests

```bash
uv run pytest
```

Validators, email-parsing, and the notification tool are unit-tested without hitting the OpenAI API (the notification tool is a deterministic template, not an LLM call). Only `extract_invoice_data` needs a live API key, so it's exercised via the end-to-end run above rather than in the test suite.

---

## Output

Both files are written to `output/` (or `--output-dir`, created automatically):

| File | Description |
|------|-------------|
| `output/outbound_email.txt` | Human-readable Customer Service notification with labelled sections |
| `output/outbound_email.json` | Structured JSON payload for downstream processing |

The JSON payload shape:

```json
{
  "notification_type": "invoice_intake",
  "generated_for": "customer_service_invoice_intake",
  "source_email": { "subject": "...", "requester_name": "...", "requester_email": "..." },
  "duplicate_warning": "...",
  "validation": { "status": "passed | needs_review", "warnings": ["..."] },
  "source_map": { "invoice_number": "page_1_image_1", "subtotal": "page_4_text", "...": "..." },
  "action_required": [ "..." ],
  "invoice": {
    "vendor_name": "...",
    "invoice_number": "...",
    "invoice_date": "...",
    "due_date": "...",
    "payment_terms": "...",
    "currency": "...",
    "customer_po_number": "...",
    "subtotal": "...",
    "total_tax": "...",
    "total_due": "...",
    "taxes": [ { "jurisdiction": "...", "tax_type": "...", "rate": "...", "tax_amount": "..." } ],
    "line_items": [ { "sku": "...", "description": "...", "qty": 0, "unit_price": 0, "line_total": 0 } ],
    "ship_to_sites": [ { "site_name": "...", "cost_centre": "...", "delivery_window": "..." } ],
    "cost_centres": [ "..." ],
    "notes": [ "..." ]
  }
}
```

`validation` and `source_map` are computed deterministically in Python, not by the LLM — see [DESIGN_NOTES.md](DESIGN_NOTES.md#validation) for what's checked.

---

## Project structure

```
invoice-intake-agent/
├── main.py                    # Entry point: CLI, email parsing, agent definition/run
├── schemas.py                 # Shared field lists + extraction prompt template
├── validators.py              # Deterministic invoice validation (no LLM)
├── tools/
│   ├── pdf_extraction.py      # Tool 1: PDF text + image OCR + structured extraction
│   └── notification.py        # Tool 2: deterministic CS notification template
├── tests/                     # pytest — validators, email parsing, notification tool
├── pyproject.toml             # uv project manifest
├── .env.example                # Environment variable template
├── .gitignore
├── README.md
├── DESIGN_NOTES.md
├── data/                       # Input files (email JSON + PDF)
└── output/                     # Generated at runtime (gitignored)
```

---

## How it works

```
Email JSON
    │
    ▼
main.py  ──parses──►  sender context + PDF path + PO reference (regex)
    │
    ▼
Agent (InvoiceIntakeAgent, model = AGENT_MODEL)
    │
    ├─[tool 1]──► extract_invoice_data(pdf_path)
    │               • PyMuPDF extracts page-marked text (budget-capped, keyword
    │                 fallback for late pages instead of a blind character cutoff)
    │               • PyMuPDF extracts every embedded image
    │               • OpenAI vision (VISION_MODEL, detail=low) OCRs each image
    │               • LLM consolidates text + image data → structured JSON
    │                 + a self-reported source_map, which is then checked
    │                 against the actual page/image text
    │               • Result is cached in-process — NOT re-sent as a tool
    │                 argument, so the agent never has to retype a multi-KB
    │                 JSON blob (expensive and, on a small routing model,
    │                 unreliable)
    │
    └─[tool 2]──► send_cs_notification(original_subject, requester_name, ...)
                    • Reads the cached extraction result
                    • Runs deterministic validation (validators.py)
                    • Builds the human-readable + JSON output from a Python
                      template (no LLM call — zero extra tokens, no risk of
                      the model inventing wording or hardcoding assumptions)
                    • Writes output/outbound_email.txt + .json
```

### Model & cost notes

- Only `gpt-5-mini` and `gpt-5-nano` are used, per the assignment's model constraint.
- `AGENT_MODEL` (default `gpt-5-nano`) only makes routing decisions (call tool 1, check for an error, call tool 2) — a cheap model is sufficient since it never has to reproduce large data.
- `VISION_MODEL` (default `gpt-5-mini`) does the actual vision OCR and structured extraction — the only two calls per invoice, one for images and one for the final consolidated JSON.
- `send_cs_notification` makes **zero** LLM calls — it's a template. Overall the pipeline makes at most 1 (extraction agent turn) + 1 (per embedded image) + 1 (structured extraction) + 1 (notification agent turn) ≈ 4 model calls for a typical single-image invoice.
- `max_turns=4` is set on `Runner.run` so a stuck agent fails fast instead of looping.
- Page text sent to the extraction prompt is capped (`MAX_TEXT_CHARS` in `tools/pdf_extraction.py`) with a keyword-line fallback for pages beyond the cap, instead of either a large blind prompt dump or silently losing late-page data.

---

## Validation

`validators.py` runs deterministic checks over the extracted JSON — no LLM involved:

- Required fields present (vendor, invoice number, dates, currency, totals)
- `sum(line_items.line_total) ≈ subtotal`
- `sum(taxes.tax_amount) ≈ total_tax`
- `subtotal + total_tax ≈ total_due`
- Dates are parseable
- The PDF's `customer_po_number` matches any PO number found in the email subject/body (regex-extracted in `main.py`)

Results land in `validation: {status, warnings}` in the output JSON and in a VALIDATION section of the text email, so a reviewer sees exactly what to double-check instead of trusting the extraction blindly.

---

## Error handling

| Scenario | Behaviour |
|----------|-----------|
| Email file not found | Exits with clear message |
| Email file is not valid JSON | Exits with clear message |
| No PDF attachment in email (content-type checked case-insensitively) | Exits with clear message |
| Multiple PDF attachments | Warns and uses the first |
| PDF file not found alongside email | Exits with path hint |
| PDF cannot be opened by PyMuPDF | `extract_invoice_data` returns an error JSON |
| PDF has no extractable text or images | `extract_invoice_data` returns an error JSON |
| Vision/extraction OpenAI call fails (rate limit, timeout, etc.) | Caught; returns an error JSON instead of crashing |
| Upstream extraction failed | `send_cs_notification` detects the error and **refuses to write output** rather than generating a notification from incomplete data |
| `invoice_json` cache missing/invalid | `send_cs_notification` returns an error JSON instead of crashing |
| Output directory not writable | Returns an error JSON instead of a raw traceback |
| `OPENAI_API_KEY` missing | `RuntimeError` with a `.env` reminder |
| Agent loops without finishing | `max_turns=4` raises `MaxTurnsExceeded`, caught and reported |
