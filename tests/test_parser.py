from app.parser import analyze, extract_periods, normalize_label, parse_number, split_row, match_item
from app.fetcher import html_to_document


def test_parse_number_formats():
    assert parse_number("1,234,567", False) == 1234567
    assert parse_number("(1,234)", False) == -1234
    assert parse_number("−1,875,801.0", False) == -1875801.0
    assert parse_number("1.234.567,5", True) == 1234567.5
    assert parse_number("12.5", False) == 12.5
    assert parse_number("$ 391,035", False) == 391035


def test_split_row_label_and_values():
    assert split_row("Revenue 2 368,691 371,519", False) == ("Revenue", [2, 368691, 371519])
    assert split_row("Cost of sales (275,703) (284,176)", False) == ("Cost of sales", [-275703, -284176])
    assert split_row("Impairment of intangible assets 10 (28,120) –", False)[1] == [10, -28120, 0.0]
    assert split_row("Net sales $ 391,035 $ 383,285", False) == ("Net sales", [391035, 383285])
    # prose with numbers is not a table row
    assert split_row("revenue grew to 1,234 in the year compared", False)[1] == []
    # column unit headers are not values
    assert split_row("Note £000 £000", False)[1] == []


def test_periods():
    assert [p[0] for p in extract_periods("September 28, 2024 September 30, 2023")] == [2024, 2023]
    assert extract_periods("31 March 2024")[0] == (2024, 3, 31)
    assert extract_periods("31.12.2023")[0] == (2023, 12, 31)
    assert extract_periods("FY 2024-25")[0][0] == 2025
    assert extract_periods("Mar-24")[0][:2] == (2024, 3)


def test_label_matching():
    assert normalize_label("(Loss)/profit for the year") == "profit for the year"
    assert normalize_label("Cash and cash equivalents 12/16") == "cash and cash equivalents"
    assert [k for k, _ in match_item(normalize_label("Total net sales"))] == ["revenue"]
    assert [k for k, _ in match_item(normalize_label("Tržby celkom Revenues, total"))] == ["revenue"]
    assert [k for k, _ in match_item(normalize_label("Spolu majetok Total assets"))] == ["total_assets"]
    assert match_item(normalize_label("Other revenues")) == []
    assert match_item(normalize_label("Contract liabilities")) == []
    assert match_item(normalize_label("Total equity and liabilities")) == []


STATEMENT_PAGES = [
    ["SAS AUTOMOTIVE S.R.O.", "Annual Report 2026", "SAS Automotive s.r.o. is incorporated in Slovakia."],
    [
        "Consolidated income statement",
        "for the year ended 31 March 2026",
        "(in EUR) Note 2026 2025 2024",
        "Revenue 3 720,500,725 883,960,297 155,782,505",
        "Cost of sales (675,624,816) (832,191,336) (148,418,603)",
        "Gross profit 44,875,909 51,768,961 7,363,902",
        "Administrative expenses (30,000,000) (35,000,000) (8,000,000)",
        "Operating profit 14,875,909 16,768,961 (636,098)",
        "Profit for the year 5,256,955 6,287,844 (1,875,801)",
    ],
    [
        "Consolidated balance sheet",
        "as at 31 March 2026",
        "2026 2025 2024",
        "Cash and cash equivalents 12,000,000 10,000,000 9,000,000",
        "Total current assets 90,000,000 95,000,000 80,000,000",
        "Total assets 149,207,499 169,680,209 159,923,499",
        "Total current liabilities (60,000,000) (70,000,000) (65,000,000)",
        "Total liabilities (100,000,000) (125,000,000) (121,000,000)",
        "Total equity 49,207,499 44,680,209 38,923,499",
    ],
]


def test_analyze_reference_dashboard_figures():
    res = analyze(STATEMENT_PAGES, "SAS Automotive", "https://example.com/ar.pdf")
    items = res["items"]
    assert [p["label"] for p in res["periods"]] == ["Mar-24", "Mar-25", "Mar-26"]
    assert items["revenue"]["values"] == {"2026": 720500725, "2025": 883960297, "2024": 155782505}
    assert items["gross_profit"]["values"]["2024"] == 7363902
    assert items["net_income"]["values"]["2024"] == -1875801
    assert items["total_assets"]["values"]["2025"] == 169680209
    assert items["total_liabilities"]["values"]["2026"] == 100000000  # sign normalised
    assert items["cost_of_sales"]["values"]["2026"] == 675624816
    meta = res["metadata"]
    assert meta["full_legal_name"] == "SAS AUTOMOTIVE S.R.O."
    assert meta["financial_year_end"] == "31-03-2026"
    assert meta["accounting_type"] == "Consolidated"
    assert meta["jurisdiction"] == "Slovakia"
    assert meta["currency"] == "EUR"


def test_gross_profit_derived_when_missing():
    pages = [STATEMENT_PAGES[1][:5] + STATEMENT_PAGES[1][6:]]
    items = analyze(pages, "X", "u")["items"]
    assert items["gross_profit"]["derived"] is True
    assert items["gross_profit"]["values"]["2026"] == 720500725 - 675624816


def test_html_tables_become_rows():
    html = b"""<html><body><p>CONSOLIDATED STATEMENTS OF OPERATIONS</p><p>(In millions)</p>
    <table><tr><td>Years ended</td><td>September 28, 2024</td><td>September 30, 2023</td></tr>
    <tr><td>Total net sales</td><td>$</td><td>391,035</td><td>$</td><td>383,285</td></tr>
    <tr><td>Net income</td><td>$</td><td>93,736</td><td>$</td><td>96,995</td></tr>
    <tr><td>Other</td><td>(1,234</td><td>)</td><td>5</td></tr>
    <tr><td>Cost of sales</td><td>1</td><td>2</td></tr>
    <tr><td>Gross margin</td><td>10</td><td>11</td></tr></table></body></html>"""
    doc = html_to_document(html, "https://example.com/10k.htm")
    res = analyze(doc.pages, "Apple", doc.url, kind="html")
    assert res["items"]["revenue"]["values"] == {"2024": 391035e6, "2023": 383285e6}
    assert res["items"]["net_income"]["values"]["2023"] == 96995e6
