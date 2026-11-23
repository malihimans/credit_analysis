"""Download a financial report and turn it into page-wise text lines."""
from __future__ import annotations

import io
import re
import unicodedata
import warnings
from dataclasses import dataclass, field
from urllib.parse import urlparse

import requests

MAX_BYTES = 150 * 1024 * 1024
USER_AGENT = "Mozilla/5.0 (compatible; FinancialSpreading/1.0; admin@financial-spreading.local)"


class ReportError(Exception):
    """Raised when a report cannot be downloaded or read."""


class DownloadError(ReportError):
    """The report URL could not be downloaded (network error, HTTP error, blocked)."""


@dataclass
class Document:
    url: str
    kind: str  # "pdf" or "html"
    pages: list[list[str]]
    title: str = ""
    meta: dict = field(default_factory=dict)


def fetch_report(url: str, timeout: int = 90) -> tuple[bytes, str]:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ReportError("Report URL must be an http(s) link.")
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/pdf,text/html,*/*"},
            timeout=timeout,
            stream=True,
        )
    except requests.RequestException as exc:
        raise DownloadError(f"Could not download report: {exc}") from exc
    if resp.status_code in (401, 403):
        raise DownloadError(
            f"Report server refused the download (HTTP {resp.status_code}). The site blocks automated downloads."
        )
    if resp.status_code >= 400:
        raise DownloadError(f"Report server returned HTTP {resp.status_code}.")
    buf = io.BytesIO()
    try:
        for chunk in resp.iter_content(chunk_size=1 << 16):
            buf.write(chunk)
            if buf.tell() > MAX_BYTES:
                raise ReportError("Report is larger than 150 MB.")
    except requests.RequestException as exc:
        raise DownloadError(f"Download was interrupted: {exc}") from exc
    return buf.getvalue(), resp.headers.get("Content-Type", "")


def load_document(url: str) -> Document:
    data, content_type = fetch_report(url)
    return document_from_bytes(data, url, content_type)


def _looks_like_html(data: bytes) -> bool:
    head = data[:4096].lstrip().lower()
    return head.startswith((b"<!doctype", b"<html", b"<?xml")) or b"<html" in head or b"<body" in head


def document_from_bytes(data: bytes, source: str, content_type: str = "", filename: str = "") -> Document:
    """Build a Document from raw report bytes (downloaded or uploaded)."""
    if not data:
        raise ReportError("The report file is empty.")
    name = filename.lower()
    if data[:1024].lstrip().startswith(b"%PDF") or "pdf" in content_type.lower():
        return pdf_to_document(data, source)
    if filename and not (name.endswith((".htm", ".html", ".xhtml")) or _looks_like_html(data)):
        raise ReportError("Unsupported file type. Upload the report as a PDF or HTML file.")
    return html_to_document(data, source)


# ---------------------------------------------------------------- PDF

_THOUSANDS_GROUP = re.compile(r"^\d{3}(?:[.,]\d+)?\)?$")
_NUMERIC_WORD = re.compile(r"^[(\-−–]?[$€£¥₹]?\d[\d.,]*$")


def pdf_to_document(data: bytes, url: str) -> Document:
    import pymupdf

    try:
        pdf = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:  # pymupdf raises various error types
        raise ReportError(f"Could not open PDF: {exc}") from exc
    pages = [_pdf_page_lines(page) for page in pdf]
    meta = pdf.metadata or {}
    if not any(pages):
        raise ReportError("The PDF has no extractable text (it may be a scanned image).")
    return Document(url=url, kind="pdf", pages=pages, title=meta.get("title") or "", meta=meta)


def _pdf_page_lines(page) -> list[str]:
    words = page.get_text("words")
    if not words:
        return []
    # Group words into visual rows so that a table row (label + values) becomes one line,
    # even when the PDF stores the label and the numbers in separate text blocks.
    words = sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0]))
    rows: list[list[tuple]] = []
    row_y = None
    for w in words:
        yc = (w[1] + w[3]) / 2
        h = max(w[3] - w[1], 1.0)
        if rows and abs(yc - row_y) <= h * 0.45:
            rows[-1].append(w)
        else:
            rows.append([w])
            row_y = yc
    lines = []
    for row in rows:
        row.sort(key=lambda w: w[0])
        parts: list[str] = []
        prev = None
        for w in row:
            text = w[4]
            if prev is not None:
                gap = w[0] - prev[2]
                char_w = (prev[2] - prev[0]) / max(len(prev[4]), 1)
                # "1 234 567" written with spaces as thousands separators: glue the groups
                # back together when they are typeset tightly.
                if (
                    _NUMERIC_WORD.match(parts[-1].split(" ")[-1])
                    and _THOUSANDS_GROUP.match(text)
                    and gap < char_w * 0.9
                ):
                    parts[-1] += text
                    prev = w
                    continue
            parts.append(text)
            prev = w
        line = unicodedata.normalize("NFKC", " ".join(parts)).strip()
        if line:
            lines.append(line)
    return lines


# ---------------------------------------------------------------- HTML

_PAGE_BREAK = "\f"


def _clean_cell(text: str) -> str:
    text = re.sub(r"[\s\u00a0\u202f]+", " ", text).strip()
    return re.sub(r"(?<=\d) (?=\d{3}(?!\d))", "", text)


def html_to_document(data: bytes, url: str) -> Document:
    from bs4 import BeautifulSoup, NavigableString, XMLParsedAsHTMLWarning

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(data, "lxml")
    title = soup.title.get_text(strip=True) if soup.title else ""
    for tag in soup(["script", "style", "noscript", "head"]):
        tag.decompose()
    for tag in soup.find_all(["ix:header"]):
        tag.decompose()
    for tag in soup.find_all(style=re.compile(r"display\s*:\s*none", re.I)):
        tag.decompose()

    for tag in soup.find_all(style=re.compile(r"page-break-(before|after)|break-(before|after)\s*:\s*page", re.I)):
        tag.insert_before(NavigableString(_PAGE_BREAK))
    for tag in soup.find_all("hr"):
        tag.replace_with(NavigableString(_PAGE_BREAK))

    for table in reversed(soup.find_all("table")):
        rows = []
        for tr in table.find_all("tr"):
            cells = [_clean_cell(td.get_text(" ")) for td in tr.find_all(["td", "th"])]
            cells = [c for c in cells if c]
            if cells:
                rows.append(" ".join(cells))
        table.replace_with(NavigableString("\n" + "\n".join(rows) + "\n"))

    for tag in soup.find_all(["p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr"]):
        tag.insert_after(NavigableString("\n"))

    text = soup.get_text("")
    raw_pages = text.split(_PAGE_BREAK)
    pages: list[list[str]] = []
    for raw in raw_pages:
        lines = [re.sub(r"\s+", " ", unicodedata.normalize("NFKC", ln)).strip() for ln in raw.split("\n")]
        lines = [ln for ln in lines if ln]
        if lines:
            pages.append(lines)
    # Documents without page breaks become one huge "page"; chunk them so statement
    # titles stay close to the tables they introduce.
    chunked: list[list[str]] = []
    for lines in pages:
        for i in range(0, len(lines), 120):
            chunked.append(lines[i : i + 120])
    if not chunked:
        raise ReportError("The page contains no readable text.")
    return Document(url=url, kind="html", pages=chunked, title=title)
