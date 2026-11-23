# Financial Spreading

A small web app that takes a company name and a link to its financial report (PDF or HTML, e.g. an
annual report or an SEC 10-K), extracts the income statement and balance sheet, and publishes a
dashboard:

- **Company snapshot** (left column): legal name, ID, data source, accounting type, jurisdiction,
  financial year end, currency and reporting units.
- **Sales** and **Gross Margin** bar charts per fiscal period.
- **Financial highlights** table for P&L and balance sheet items, with CAGR. Expand a row (`+`)
  to see YoY growth, % of sales, and the report page and label the value came from.
- **Financial Spreading** tab: every standardised line item with its source and confidence, plus the
  income statement and balance sheet rows as reported.
- CSV export, a units switch (actual / thousands / millions / billions) and a company switcher.

## Run

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000, enter the company name and the report URL, and click
**Spread & publish dashboard**.

If the report cannot be downloaded (for example because the site blocks automated downloads, or the
link is a web page instead of the report), an **Upload report** box appears. Open the link in your
browser, save the PDF or HTML file, and upload it there. You can also upload a file straight away with
the "Already have the report file?" link. Published dashboards are stored as JSON in `data/dashboards/` and
are available at `/dashboard/<id>`.

## How extraction works

1. `app/fetcher.py` downloads the report. PDFs are read with PyMuPDF and words are regrouped into
   visual rows, so each table row becomes `label value value ...`. For HTML, each table row becomes
   one line, and page breaks split the document into pages.
2. `app/parser.py`
   - finds period header rows (`2024 2023`, `December 31, 2024`, `31.12.2023`, `FY 2024-25`, ...),
   - splits rows into a label and trailing values (parentheses mean negative values, `–` means zero,
     and leading note references are dropped),
   - matches labels against synonyms for each line item (Sales, Cost of Sales, Gross Margin,
     Operating Income, Net Income, Total Assets / Liabilities / Equity, Current Assets / Liabilities,
     Cash), including bilingual rows such as `Tržby celkom Revenues, total`,
   - scores each match. Rows on primary statement pages (income statement, balance sheet), on
     consolidated pages, and on the page where most items of that statement appear score higher.
     Breakdown tables with extra columns score lower.
   - scales values by the detected units (`in millions`, `£000`, `TEUR`, crores, ...),
   - derives Gross Margin (Sales minus Cost of Sales) and Total Liabilities or Total Equity
     (Assets minus the other) when the report does not state them.

## API

Failed spreads return HTTP 422 with `{"detail": {"code", "message"}}`. The `code` is one of
`download_failed`, `no_data` or `unreadable`.

| Method | Path | Description |
| --- | --- | --- |
| POST | `/api/spread` | `{"company_name", "url"}`: spread the report and publish a dashboard |
| POST | `/api/spread/upload` | multipart form `company_name`, `file` (PDF/HTML, max 150 MB), optional `url` |
| GET | `/api/dashboards` | list published dashboards |
| GET | `/api/dashboards/{id}` | dashboard JSON |
| GET | `/api/dashboards/{id}/csv` | CSV export |
| DELETE | `/api/dashboards/{id}` | delete a dashboard |

## Tests

```bash
.venv/bin/python -m pytest -q
# try the extractor against any real report (downloads are cached in /tmp/reports):
.venv/bin/python scripts/try_report.py "Tesla" https://ir.tesla.com/_flysystem/s3/sec/000162828025003063/tsla-20241231-gen.pdf
```

## Limitations

- Extraction is rule-based and needs English labels; bilingual reports work if English is one of
  the languages. Scanned (image-only) PDFs have no text layer and are rejected.
- Some sites block automated downloads (HTTP 403). Upload the file instead.
- Check values marked `low` confidence against the source page shown in the Financial Spreading tab.
