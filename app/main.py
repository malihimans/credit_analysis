"""FastAPI app: accepts a company + report URL, spreads the financials, publishes dashboards."""
from __future__ import annotations

import csv
import io
import json
import re
import time
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .fetcher import MAX_BYTES, Document, DownloadError, ReportError, document_from_bytes, load_document
from .parser import analyze

BASE = Path(__file__).resolve().parent
STATIC = BASE / "static"
DATA_DIR = BASE.parent / "data" / "dashboards"
DATA_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="Financial Spreading")
app.mount("/static", StaticFiles(directory=STATIC), name="static")

_ID_RE = re.compile(r"^[a-f0-9]{12}$")


class SpreadRequest(BaseModel):
    company_name: str = Field(min_length=1, max_length=200)
    url: str = Field(min_length=8, max_length=2000)


class NoDataError(ReportError):
    """The document was read but contains no recognisable financial statements."""


def build_dashboard(company_name: str, doc: Document, url: str = "", source_file: str = "") -> dict:
    result = analyze(doc.pages, company_name, url or source_file, kind=doc.kind, title=doc.title)
    if not result["items"]:
        raise NoDataError(
            "No financial statement line items (sales, net income, total assets, ...) "
            "could be found in this report."
        )
    return {
        "company_name": company_name,
        "url": url,
        "source_file": source_file,
        "document_type": doc.kind,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        **result,
    }


def _error(exc: ReportError) -> HTTPException:
    if isinstance(exc, DownloadError):
        code = "download_failed"
    elif isinstance(exc, NoDataError):
        code = "no_data"
    else:
        code = "unreadable"
    return HTTPException(422, {"code": code, "message": str(exc)})


def _publish(dashboard: dict) -> dict:
    dashboard_id = uuid.uuid4().hex[:12]
    dashboard["id"] = dashboard_id
    (DATA_DIR / f"{dashboard_id}.json").write_text(json.dumps(dashboard, indent=2))
    return {"id": dashboard_id, "dashboard_url": f"/dashboard/{dashboard_id}"}


def _path(dashboard_id: str) -> Path:
    if not _ID_RE.match(dashboard_id):
        raise HTTPException(404, "Dashboard not found")
    p = DATA_DIR / f"{dashboard_id}.json"
    if not p.exists():
        raise HTTPException(404, "Dashboard not found")
    return p


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/dashboard/{dashboard_id}")
def dashboard_page(dashboard_id: str):
    _path(dashboard_id)
    return FileResponse(STATIC / "dashboard.html")


@app.post("/api/spread")
def spread(req: SpreadRequest):
    url = req.url.strip()
    try:
        dashboard = build_dashboard(req.company_name.strip(), load_document(url), url=url)
    except ReportError as exc:
        raise _error(exc) from exc
    return _publish(dashboard)


@app.post("/api/spread/upload")
def spread_upload(
    company_name: str = Form(min_length=1, max_length=200),
    file: UploadFile = File(),
    url: str = Form(default="", max_length=2000),
):
    """Spread a report file uploaded by the user, e.g. when the URL cannot be downloaded."""
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, {"code": "too_large", "message": "Report is larger than 150 MB."})
    filename = Path(file.filename or "report").name.strip()[:255] or "report"
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        url = ""
    try:
        doc = document_from_bytes(data, url or filename, file.content_type or "", filename=filename)
        dashboard = build_dashboard(company_name.strip(), doc, url=url, source_file=filename)
    except ReportError as exc:
        raise _error(exc) from exc
    return _publish(dashboard)


@app.get("/api/dashboards")
def list_dashboards():
    out = []
    for p in sorted(DATA_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            d = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        out.append({
            "id": d["id"],
            "company_name": d["company_name"],
            "url": d["url"],
            "source_file": d.get("source_file", ""),
            "created_at": d.get("created_at"),
            "periods": [x["label"] for x in d.get("periods", [])],
        })
    return out


@app.get("/api/dashboards/{dashboard_id}")
def get_dashboard(dashboard_id: str):
    return json.loads(_path(dashboard_id).read_text())


@app.delete("/api/dashboards/{dashboard_id}")
def delete_dashboard(dashboard_id: str):
    _path(dashboard_id).unlink()
    return {"deleted": dashboard_id}


@app.get("/api/dashboards/{dashboard_id}/csv")
def export_csv(dashboard_id: str):
    d = json.loads(_path(dashboard_id).read_text())
    periods = d["periods"]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Line item"] + [p["label"] for p in periods] + ["Source page", "Source label"])
    for item in d["items"].values():
        w.writerow(
            [item["name"]]
            + [item["values"].get(str(p["year"]), "") for p in periods]
            + [item["source"].get("page") or "", item["source"].get("label") or ""]
        )
    name = re.sub(r"[^A-Za-z0-9]+", "_", d["company_name"]).strip("_") or "company"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}_spread.csv"'},
    )
