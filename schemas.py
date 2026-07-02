"""
Shared constants describing the invoice extraction target shape.

Single source of truth so the extraction prompt, validators, and notification
template all agree on field names.
"""

from __future__ import annotations

REQUIRED_INVOICE_FIELDS = (
    "vendor_name",
    "invoice_number",
    "invoice_date",
    "due_date",
    "currency",
    "subtotal",
    "total_tax",
    "total_due",
)

# Fields we ask the extraction model to tag with a provenance label
# (one of the page/image source labels we hand it) so we can show, e.g.,
# "invoice_number came from page_1_image_1 via vision OCR".
PROVENANCE_TRACKED_FIELDS = (
    "invoice_number",
    "invoice_date",
    "due_date",
    "subtotal",
    "total_tax",
    "total_due",
    "customer_po_number",
)

EXTRACTION_SYSTEM_PROMPT = """You are an invoice data extraction engine. \
Extract every relevant field from the supplied content and return a single JSON object.

Required fields:
  vendor_name, vendor_address, vendor_phone, vendor_email_ar, vendor_email_cs
  invoice_number  <- check every PAGE and IMAGE source; it may only appear in an image
  invoice_date, due_date, payment_terms, currency
  customer_po_number, customer_account
  bill_to: {{name, address, contact_name, email, phone}}
  subtotal, total_tax, total_due
  taxes: [{{jurisdiction, taxable_amount, tax_type, rate, tax_amount}}]
  line_items: [{{line, sku, description, qty, unit_price, line_total}}]
  ship_to_sites: [{{site_name, cost_centre, address, receiving_hours,
                   items: [{{sku, qty}}], delivery_window}}]
  project_name, cost_centres (array of strings)
  notes (array - delivery windows, receiving requirements, compliance)

Also return a top-level "source_map" object. For each of these fields —
{provenance_fields} — set its value to the source label (from the list below)
where you actually found that field. Only use labels from the provided list.

Available source labels:
{source_labels}

Return ONLY valid JSON. No markdown fences, no explanation. If a field is not
present anywhere in the content, use null (do not fabricate a value).
"""
