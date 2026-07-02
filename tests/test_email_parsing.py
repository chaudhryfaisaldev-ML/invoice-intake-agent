import json
from pathlib import Path

import pytest

from main import _find_email_po_reference, _find_pdf_attachment, _load_email


def _write_email(tmp_path: Path, message: dict, name: str = "email.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps({"Message": message}), encoding="utf-8")
    return path


def test_load_email_missing_file_exits(tmp_path):
    with pytest.raises(SystemExit):
        _load_email(str(tmp_path / "does_not_exist.json"))


def test_load_email_invalid_json_exits(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(SystemExit):
        _load_email(str(path))


def test_load_email_valid_returns_dict(tmp_path):
    path = _write_email(tmp_path, {"Subject": "Hi"})
    data = _load_email(str(path))
    assert data["Message"]["Subject"] == "Hi"


def test_find_pdf_attachment_missing_attachment_exits(tmp_path):
    email_file = _write_email(tmp_path, {"Attachments": []})
    with pytest.raises(SystemExit):
        _find_pdf_attachment(email_file, {"Attachments": []})


def test_find_pdf_attachment_content_type_case_insensitive(tmp_path):
    (tmp_path / "Invoice.pdf").write_bytes(b"%PDF-1.4")
    email_file = tmp_path / "email.json"
    msg = {"Attachments": [{"ContentType": "APPLICATION/PDF", "Name": "Invoice.pdf"}]}
    result = _find_pdf_attachment(email_file, msg)
    assert result == tmp_path / "Invoice.pdf"


def test_find_pdf_attachment_file_not_on_disk_exits(tmp_path):
    email_file = tmp_path / "email.json"
    msg = {"Attachments": [{"ContentType": "application/pdf", "Name": "Missing.pdf"}]}
    with pytest.raises(SystemExit):
        _find_pdf_attachment(email_file, msg)


def test_find_pdf_attachment_picks_first_of_multiple(tmp_path):
    (tmp_path / "A.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "B.pdf").write_bytes(b"%PDF-1.4")
    email_file = tmp_path / "email.json"
    msg = {
        "Attachments": [
            {"ContentType": "application/pdf", "Name": "A.pdf"},
            {"ContentType": "application/pdf", "Name": "B.pdf"},
        ]
    }
    result = _find_pdf_attachment(email_file, msg)
    assert result == tmp_path / "A.pdf"


def test_find_email_po_reference_from_subject():
    po = _find_email_po_reference("Please process PO MLHG-PO-104772", "")
    assert po == "MLHG-PO-104772"


def test_find_email_po_reference_from_body_when_absent_in_subject():
    po = _find_email_po_reference("Invoice attached", "Match to PO: ABC-9981 please")
    assert po == "ABC-9981"


def test_find_email_po_reference_none_found():
    assert _find_email_po_reference("Invoice attached", "no reference here") == ""
