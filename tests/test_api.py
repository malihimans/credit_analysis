import pytest
from fastapi.testclient import TestClient

from app import auth, main
from app.fetcher import Document, DownloadError, ReportError
from tests.test_parser import STATEMENT_PAGES


def _pdf_bytes(pages: list[list[str]]) -> bytes:
    import pymupdf

    pdf = pymupdf.open()
    for lines in pages:
        page = pdf.new_page()
        for i, line in enumerate(lines):
            page.insert_text((40, 60 + i * 16), line, fontsize=9)
    return pdf.tobytes()


@pytest.fixture()
def client(tmp_path, monkeypatch, mongo):
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    auth.create_user(mongo, "tester", "test-pass")
    c = TestClient(main.app)
    assert c.post("/api/auth/login", json={"username": "tester", "password": "test-pass"}).status_code == 200
    return c


def test_spread_publish_and_fetch(client, monkeypatch):
    monkeypatch.setattr(main, "load_document", lambda url: Document(url=url, kind="pdf", pages=STATEMENT_PAGES))
    res = client.post("/api/spread", json={"company_name": "SAS Automotive", "url": "https://example.com/ar.pdf"})
    assert res.status_code == 200, res.text
    dash_id = res.json()["id"]
    assert client.get(f"/dashboard/{dash_id}").status_code == 200
    data = client.get(f"/api/dashboards/{dash_id}").json()
    assert data["items"]["revenue"]["values"]["2025"] == 883960297
    assert [d["id"] for d in client.get("/api/dashboards").json()] == [dash_id]
    csv = client.get(f"/api/dashboards/{dash_id}/csv").text
    assert csv.splitlines()[0].startswith("Line item,Mar-24,Mar-25,Mar-26")
    assert client.delete(f"/api/dashboards/{dash_id}").status_code == 200
    assert client.get(f"/api/dashboards/{dash_id}").status_code == 404


def test_download_failure_is_flagged_for_upload(client, monkeypatch):
    def blocked(url):
        raise DownloadError("Report server refused the download (HTTP 403).")

    monkeypatch.setattr(main, "load_document", blocked)
    res = client.post("/api/spread", json={"company_name": "X", "url": "https://example.com/blocked.pdf"})
    assert res.status_code == 422
    assert res.json()["detail"] == {"code": "download_failed", "message": "Report server refused the download (HTTP 403)."}


def test_spread_errors(client, monkeypatch):
    def unreadable(url):
        raise ReportError("Could not open PDF: broken")

    monkeypatch.setattr(main, "load_document", unreadable)
    res = client.post("/api/spread", json={"company_name": "X", "url": "https://example.com/x.pdf"})
    assert res.json()["detail"]["code"] == "unreadable"
    monkeypatch.setattr(main, "load_document", lambda url: Document(url=url, kind="html", pages=[["Hello world"]]))
    res = client.post("/api/spread", json={"company_name": "X", "url": "https://example.com/"})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "no_data"


def test_upload_pdf_publishes_dashboard(client):
    files = {"file": ("sas-ar-2026.pdf", _pdf_bytes(STATEMENT_PAGES), "application/pdf")}
    res = client.post("/api/spread/upload", data={"company_name": "SAS Automotive", "url": "https://blocked.example.com/ar.pdf"}, files=files)
    assert res.status_code == 200, res.text
    data = client.get(f"/api/dashboards/{res.json()['id']}").json()
    assert data["source_file"] == "sas-ar-2026.pdf"
    assert data["url"] == "https://blocked.example.com/ar.pdf"
    assert data["document_type"] == "pdf"
    assert data["items"]["revenue"]["values"] == {"2026": 720500725, "2025": 883960297, "2024": 155782505}
    assert data["items"]["total_assets"]["values"]["2024"] == 159923499
    listed = client.get("/api/dashboards").json()[0]
    assert listed["source_file"] == "sas-ar-2026.pdf"


def test_upload_html_and_unsafe_url_dropped(client):
    html = (b"<html><body><p>CONSOLIDATED STATEMENTS OF OPERATIONS</p><p>(In millions)</p><table>"
            b"<tr><td>Years ended</td><td>September 28, 2024</td><td>September 30, 2023</td></tr>"
            b"<tr><td>Total net sales</td><td>391,035</td><td>383,285</td></tr>"
            b"<tr><td>Net income</td><td>93,736</td><td>96,995</td></tr>"
            b"<tr><td>Cost of sales</td><td>1</td><td>2</td></tr><tr><td>Gross margin</td><td>3</td><td>4</td></tr>"
            b"<tr><td>Other</td><td>5</td><td>6</td></tr><tr><td>Other 2</td><td>7</td><td>8</td></tr></table></body></html>")
    res = client.post("/api/spread/upload", data={"company_name": "Apple", "url": "javascript:alert(1)"},
                      files={"file": ("../../aapl-10k.htm", html, "text/html")})
    assert res.status_code == 200, res.text
    data = client.get(f"/api/dashboards/{res.json()['id']}").json()
    assert data["url"] == "" and data["source_file"] == "aapl-10k.htm"
    assert data["items"]["revenue"]["values"]["2024"] == 391035e6


def test_upload_rejects_bad_files(client):
    res = client.post("/api/spread/upload", data={"company_name": "X"}, files={"file": ("book.xlsx", b"PK\x03\x04junk", "application/octet-stream")})
    assert res.status_code == 422 and "PDF or HTML" in res.json()["detail"]["message"]
    res = client.post("/api/spread/upload", data={"company_name": "X"}, files={"file": ("empty.pdf", b"", "application/pdf")})
    assert res.status_code == 422 and "empty" in res.json()["detail"]["message"]
    res = client.post("/api/spread/upload", data={"company_name": "X"}, files={"file": ("bad.pdf", b"%PDF-1.4 garbage", "application/pdf")})
    assert res.status_code == 422 and res.json()["detail"]["code"] == "unreadable"
    res = client.post("/api/spread/upload", data={"company_name": ""}, files={"file": ("a.pdf", b"%PDF", "application/pdf")})
    assert res.status_code == 422


def test_bad_ids_are_404(client):
    assert client.get("/api/dashboards/../../etc").status_code == 404
    assert client.get("/dashboard/nothere").status_code == 404
