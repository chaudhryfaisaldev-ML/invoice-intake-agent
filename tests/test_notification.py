import json

from tools.notification import CONFIG, _send_cs_notification_impl


def _invoice_json(**overrides):
    inv = {
        "vendor_name": "Southern Fixtures LLC",
        "invoice_number": "SF-9001",
        "invoice_date": "2026-03-01",
        "due_date": "2026-03-31",
        "payment_terms": "Net 30",
        "currency": "USD",
        "customer_po_number": "PO-778",
        "subtotal": 500.00,
        "total_tax": 41.25,
        "total_due": 541.25,
        "line_items": [{"sku": "A1", "description": "Widget", "qty": 5, "unit_price": 100, "line_total": 500.00}],
        "taxes": [{"jurisdiction": "Texas", "tax_type": "Sales Tax", "rate": 8.25, "tax_amount": 41.25}],
        "ship_to_sites": [{"site_name": "Austin DC", "cost_centre": "TX-001", "delivery_window": "9am-5pm"}],
        "cost_centres": ["TX-001"],
        "notes": ["Fragile — handle with care"],
    }
    inv.update(overrides)
    return json.dumps(inv)


def _run(tmp_path, invoice_json, **kwargs):
    CONFIG["output_dir"] = tmp_path
    CONFIG["dry_run"] = kwargs.pop("dry_run", False)
    return _send_cs_notification_impl(
        invoice_json=invoice_json,
        original_subject=kwargs.pop("original_subject", "Please process invoice"),
        requester_name=kwargs.pop("requester_name", "Jane Requester"),
        requester_email=kwargs.pop("requester_email", "jane@example.com"),
        duplicate_warning=kwargs.pop("duplicate_warning", "None noted."),
        email_po_reference=kwargs.pop("email_po_reference", ""),
    )


def test_writes_output_files_and_targets_customer_service(tmp_path):
    _run(tmp_path, _invoice_json())

    txt = (tmp_path / "outbound_email.txt").read_text(encoding="utf-8")
    payload = json.loads((tmp_path / "outbound_email.json").read_text(encoding="utf-8"))

    assert "TO: Customer Service" in txt
    assert "Accounts Payable" not in txt.split("ACTION REQUIRED")[0]  # no AP-only framing in header/summary
    assert payload["generated_for"] == "customer_service_invoice_intake"


def test_tax_line_is_derived_not_hardcoded(tmp_path):
    _run(tmp_path, _invoice_json())
    txt = (tmp_path / "outbound_email.txt").read_text(encoding="utf-8")

    assert "Texas" in txt
    assert "Ontario" not in txt
    assert "Québec" not in txt


def test_tax_rate_does_not_double_up_percent_sign(tmp_path):
    _run(tmp_path, _invoice_json())
    txt = (tmp_path / "outbound_email.txt").read_text(encoding="utf-8")

    assert "8.25%" in txt
    assert "%%" not in txt


def test_validation_warnings_surface_in_output(tmp_path):
    bad = _invoice_json(subtotal=999.99)  # no longer matches line items / total_due
    _run(tmp_path, bad)
    payload = json.loads((tmp_path / "outbound_email.json").read_text(encoding="utf-8"))

    assert payload["validation"]["status"] == "needs_review"
    assert payload["validation"]["warnings"]


def test_refuses_to_write_on_upstream_extraction_error(tmp_path):
    result = _run(tmp_path, json.dumps({"error": "Cannot open PDF: corrupt file"}))

    assert not (tmp_path / "outbound_email.txt").exists()
    assert not (tmp_path / "outbound_email.json").exists()
    assert "error" in json.loads(result)


def test_dry_run_does_not_write_files(tmp_path):
    result = _run(tmp_path, _invoice_json(), dry_run=True)

    assert not (tmp_path / "outbound_email.txt").exists()
    assert not (tmp_path / "outbound_email.json").exists()
    assert "DRY RUN" in result


def test_malformed_json_returns_error_without_crashing(tmp_path):
    result = _run(tmp_path, "{not valid json")
    assert "error" in json.loads(result)
