# Invoice Intake Agent

An automated invoice processing pipeline built with the **OpenAI Agents SDK**.

Given an inbound email (JSON) and its PDF attachment, the agent:
1. Extracts structured invoice data from the PDF — including fields embedded only in images (e.g. the invoice-number header image / barcode)
2. Generates a Customer Service notification: a human-readable email summary **and** a structured JSON payload ready for downstream AP processing

---

## Requirements

| Tool | Version |
|------|---------|
| Python | ≥ 3.11 |
| [uv](https://docs.astral.sh/uv/) | latest |
| OpenAI API key | with access to `gpt-5-mini` / `gpt-5-nano` (or the models specified in your `.env`) |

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

Optional model overrides (defaults shown):

```
AGENT_MODEL=gpt-4o-mini
VISION_MODEL=gpt-4o-mini
```

> The assignment specifies `gpt-4o-mini` and `gpt-4o-nano`. Update the env vars
> to match whichever model names your API key supports.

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

---

## Output

Both files are written to `output/` (created automatically):

| File | Description |
|------|-------------|
| `output/outbound_email.txt` | Human-readable CS notification with labelled sections |
| `output/outbound_email.json` | Structured JSON payload for downstream AP processing |

The JSON payload shape:

```json
{
  "notification_type": "invoice_intake",
  "generated_for": "accounts_payable",
  "source_email": { "subject": "...", "requester_name": "...", "requester_email": "..." },
  "duplicate_warning": "...",
  "action_required": [ "..." ],
  "invoice": {
    "vendor_name": "...",
    "invoice_number": "...",
    "invoice_date": "...",
    "due_date": "...",
    "payment_terms": "...",
    "currency": "CAD",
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

---

## Project structure

```
invoice-intake-agent/
├── main.py              # Entry point, agent definition, and both tools
├── pyproject.toml       # uv project manifest
├── .env.example         # Environment variable template
├── .gitignore
├── README.md
├── data/                # Input files (email JSON + PDF)
└── output/              # Generated at runtime (gitignored)
```

---

## How it works

```
Email JSON
    │
    ▼
main.py  ──parses──►  sender context + PDF path
    │
    ▼
Agent (InvoiceIntakeAgent)
    │
    ├─[tool 1]──► extract_invoice_data(pdf_path)
    │               • PyMuPDF extracts all text from every page
    │               • PyMuPDF extracts every embedded image
    │               • OpenAI vision (detail=low) OCRs each image
    │                 → captures invoice number even if only in a barcode image
    │               • LLM consolidates text + image data → structured JSON
    │
    └─[tool 2]──► send_cs_notification(invoice_json, ...)
                    • LLM generates human-readable email with labelled sections
                    • Code builds structured JSON payload
                    • Writes output/outbound_email.txt + output/outbound_email.json
```

### Model notes

- Models: `gpt-5-mini` (agent + vision + extraction) and `gpt-5-nano` available as override
- `gpt-5-mini` is a **reasoning model** — it spends tokens on internal chain-of-thought before producing output. `max_completion_tokens` limits are set high to allow for that overhead. If you switch to a non-reasoning model (e.g. `gpt-4o-mini`), you can lower those limits significantly
- Vision calls use `detail: "low"` — sufficient for invoice barcode/text extraction, lower cost
- Extraction uses `response_format: json_object` — guaranteed valid JSON, no post-processing loops
- Agent SDK configured with `set_default_openai_api("chat_completions")` for maximum key compatibility
- Agent is instructed to call each tool exactly once

---

## Error handling

| Scenario | Behaviour |
|----------|-----------|
| Email file not found | Exits with clear message |
| No PDF attachment in email | Exits with clear message |
| PDF file not found alongside email | Exits with path hint |
| PDF cannot be opened by PyMuPDF | Returns error JSON from tool |
| Image extraction fails for one image | Logs inline; extraction continues |
| Invoice JSON malformed in notification tool | Stores raw snippet, continues |
| `OPENAI_API_KEY` missing | RuntimeError with `.env` reminder |
