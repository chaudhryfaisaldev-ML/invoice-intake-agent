from validators import money_close, validate_invoice_data


def _good_invoice():
    return {
        "vendor_name": "Acme Co",
        "invoice_number": "INV-1",
        "invoice_date": "2026-01-15",
        "due_date": "2026-02-14",
        "currency": "CAD",
        "customer_po_number": "PO-123",
        "subtotal": 100.00,
        "total_tax": 13.00,
        "total_due": 113.00,
        "line_items": [{"line_total": 60.00}, {"line_total": 40.00}],
        "taxes": [{"jurisdiction": "ON", "tax_type": "HST", "rate": 13, "tax_amount": 13.00}],
    }


def test_money_close():
    assert money_close(10.00, 10.001)
    assert money_close("1,000.50", 1000.50)
    assert not money_close(10.00, 10.50)
    assert not money_close(None, 10.00)


def test_valid_invoice_passes():
    result = validate_invoice_data(_good_invoice())
    assert result["status"] == "passed"
    assert result["warnings"] == []


def test_subtotal_mismatch_flagged():
    inv = _good_invoice()
    inv["line_items"] = [{"line_total": 60.00}, {"line_total": 50.00}]  # sums to 110, not 100
    result = validate_invoice_data(inv)
    assert result["status"] == "needs_review"
    assert any("subtotal" in w.lower() for w in result["warnings"])


def test_missing_required_field_flagged():
    inv = _good_invoice()
    del inv["invoice_number"]
    result = validate_invoice_data(inv)
    assert result["status"] == "needs_review"
    assert any("invoice_number" in w for w in result["warnings"])


def test_po_mismatch_flagged():
    inv = _good_invoice()
    result = validate_invoice_data(inv, expected_po="PO-999")
    assert result["status"] == "needs_review"
    assert any("customer_po_number" in w for w in result["warnings"])


def test_po_match_not_flagged():
    inv = _good_invoice()
    result = validate_invoice_data(inv, expected_po="po-123")
    assert not any("customer_po_number" in w for w in result["warnings"])


def test_upstream_extraction_error_short_circuits():
    result = validate_invoice_data({"error": "Cannot open PDF: bad file"})
    assert result["status"] == "needs_review"
    assert "Cannot open PDF" in result["warnings"][0]


def test_unparseable_date_flagged():
    inv = _good_invoice()
    inv["due_date"] = "sometime next month"
    result = validate_invoice_data(inv)
    assert any("due_date" in w for w in result["warnings"])
