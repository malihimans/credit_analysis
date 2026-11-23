"""Rule-based extraction of key financial line items from report text.

The parser works on page-wise text lines (one visual table row per line). It finds
period header rows (e.g. "2024 2023" or "December 31, 2024"), splits each row into a
label and trailing numeric values, matches labels against known line-item synonyms and
scores every match, preferring rows found on primary statement pages.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass, field

MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTH_RE = re.compile(_MONTH, re.I)
_Y4 = r"(?:19|20)\d{2}"

PERIOD_RE = re.compile(
    rf"""
    (?P<mdy>{_MONTH}\.?\s+(?P<mdy_d>\d{{1,2}}),?\s+(?P<mdy_y>{_Y4}))
   |(?P<dmy>(?P<dmy_d>\d{{1,2}})(?:st|nd|rd|th)?\.?\s+{_MONTH}\.?,?\s+(?P<dmy_y>{_Y4}))
   |(?P<num>(?<![\d.])(?P<num_d>\d{{1,2}})[./](?P<num_m>\d{{1,2}})[./](?P<num_y>{_Y4}))
   |(?P<iso>(?P<iso_y>{_Y4})-(?P<iso_m>\d{{2}})-(?P<iso_d>\d{{2}}))
   |(?P<fy>\bF\.?Y\.?\s?'?(?P<fy_y>(?:19|20)?\d{{2}})(?:\s?[-/–]\s?(?P<fy_y2>(?:19|20)?\d{{2}}))?\b)
   |(?P<span>(?<![\d,.])(?P<span_y1>{_Y4})\s?[-/–]\s?(?P<span_y2>(?:19|20)?\d{{2}})(?![\d,.]))
   |(?P<my>\b{_MONTH}[-'’\s]\s?(?P<my_y>{_Y4}|\d{{2}})(?![\d,.]))
   |(?P<year>(?<![\d,.])(?P<year_y>{_Y4})(?![\d,.]))
    """,
    re.I | re.X,
)

NUM_RE = re.compile(
    r"(?<![\w.,/])"
    r"(?P<tok>\(?\s?[-−–]?\s?(?:[$€£¥₹]\s?)?"
    r"(?:\d{1,3}(?:[,.'\u00a0\u202f]\d{3})+|\d+)(?:[.,]\d+)?\s?\)?)"
    r"(?![\w%/]|\s?%|[.,]\d)"
    r"|(?<!\S)(?P<dash>[-–—])(?!\S)"
)

CURRENCY_CODES = ["USD", "EUR", "GBP", "INR", "CHF", "JPY", "CNY", "CZK", "PLN", "SEK", "NOK",
                  "DKK", "CAD", "AUD", "HKD", "SGD", "HUF", "RON", "ZAR", "BRL", "KRW"]
CURRENCY_SYMBOLS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR", "¥": "JPY"}

IS_TITLE = re.compile(
    r"statements?\s+of\s+(?:consolidated\s+)?(?:operations|income|comprehensive\s+income|profit\s+(?:or|and)\s+loss|earnings)"
    r"|income\s+statements?|profit\s+(?:and|&)\s+loss\s+(?:account|statement)|statement\s+of\s+profit",
    re.I,
)
BS_TITLE = re.compile(r"balance\s+sheets?|statements?\s+of\s+(?:consolidated\s+)?financial\s+position", re.I)

UNIT_PATTERNS = [
    (1e9, re.compile(r"in\s+billions|billions\s+of|\(\s*(?:[$€£]|usd|eur|gbp)\s?bn?\s*\)", re.I)),
    (1e7, re.compile(r"in\s+crores?|crores?\s+of|₹\s?crores?|rs\.?\s?(?:in\s+)?crores?", re.I)),
    (1e6, re.compile(
        r"in\s+millions|millions\s+of|\(\s*(?:[$€£]|usd|eur|gbp|chf)\s?(?:m|mn|million)\s*\)"
        r"|\b(?:usd|eur|gbp|chf|sek)\s?(?:m|mn|mio|million)\b|(?:[$€£])\s?(?:m|mn)\b|in\s+mio", re.I)),
    (1e5, re.compile(r"in\s+lakhs?|lakhs?\s+of", re.I)),
    (1e3, re.compile(
        r"in\s+thousands|thousands\s+of|[‘'’]\s?000|\b000s\b|\bteur\b|\btusd\b|\btczk\b"
        r"|\(\s*(?:[$€£]|usd|eur|gbp)\s?(?:k|000)\s*\)|\b(?:eur|usd|gbp|chf)\s?(?:thousand|k)\b", re.I)),
]


@dataclass(frozen=True)
class ItemDef:
    key: str
    name: str
    statement: str  # "is" or "bs"
    patterns: tuple[str, ...]


ITEMS: list[ItemDef] = [
    ItemDef("revenue", "Sales", "is", (
        r"total net sales", r"total revenues?", r"total net revenues?", r"net sales", r"net revenues?",
        r"revenues? from operations", r"revenues? from contracts with customers", r"revenues?",
        r"sales revenues?", r"sales", r"turnover", r"total sales", r"operating revenues?",
        r"total operating revenues?", r"sales of goods and services", r"net turnover",
    )),
    ItemDef("cost_of_sales", "Cost of Sales", "is", (
        r"total cost of (?:net )?(?:sales|revenues?)", r"cost of (?:net )?sales", r"cost of (?:net )?revenues?",
        r"cost of goods sold", r"cost of sales and services", r"cost of products sold", r"cost of sales of goods",
        r"costs? of revenues?", r"costs? of sales",
    )),
    ItemDef("gross_profit", "Gross Margin", "is", (
        r"gross profit", r"gross margin", r"total gross (?:profit|margin)",
    )),
    ItemDef("operating_income", "Operating Income", "is", (
        r"operating income", r"operating profit", r"income from operations", r"profit from operations",
        r"total operating income", r"operating result", r"earnings before interest and taxe?s?", r"ebit",
        r"result from operating activities", r"results from operating activities",
    )),
    ItemDef("net_income", "Net Income", "is", (
        r"net income", r"net profit", r"net earnings", r"net loss", r"profit for the (?:financial )?(?:year|period)",
        r"profit after tax(?:ation)?", r"profit after tax(?:ation)? for the (?:year|period)",
        r"net profit for the (?:financial )?(?:year|period)", r"net income for the (?:year|period)",
        r"profit for the (?:year|period) after tax(?:ation)?", r"result for the (?:year|period)",
        r"profit attributable to (?:owners|equity holders|shareholders) of the (?:parent|company)",
        r"net income attributable to [\w .,&'-]{2,60}", r"net profit attributable to [\w .,&'-]{2,60}",
    )),
    ItemDef("total_assets", "Total Assets", "bs", (r"total assets", r"assets total", r"total assets, net")),
    ItemDef("total_liabilities", "Total Liabilities", "bs", (r"total liabilities", r"liabilities")),
    ItemDef("total_equity", "Total Equity", "bs", (
        r"total equity", r"total (?:shareholders|stockholders|share ?holders)'? ?equity",
        r"total equity attributable to (?:owners|equity holders|shareholders) of the (?:parent|company)",
        r"equity attributable to (?:owners|equity holders|shareholders) of the (?:parent|company)",
        r"total (?:shareholders|stockholders)'? ?(?:funds|equity \(deficit\)|deficit)", r"total net assets",
        r"equity", r"shareholders'? equity",
    )),
    ItemDef("current_assets", "Current Assets", "bs", (r"total current assets", r"current assets")),
    ItemDef("current_liabilities", "Current Liabilities", "bs", (r"total current liabilities", r"current liabilities")),
    ItemDef("cash", "Cash & Equivalents", "bs", (
        r"cash and cash equivalents", r"cash and bank balances", r"cash and equivalents", r"cash at bank and in hand",
    )),
]
ITEM_BY_KEY = {d.key: d for d in ITEMS}
_COMPILED = {d.key: [re.compile(rf"^{p}$") for p in d.patterns] for d in ITEMS}

# Short all-caps suffixes (SA, AG, SE, ...) are case-sensitive so that ordinary words such as
# the Slovak "sa" are not read as a legal form.
LEGAL_SUFFIX = (
    r"(?:(?i:Inc\.?|Incorporated|Corporation|Corp\.|Ltd\.?|Limited|PLC|LLC|L\.L\.C\.|L\.P\.|S\.A\.|S\.p\.A\.|"
    r"N\.V\.|B\.V\.|GmbH|KGaA|ASA|A/S|Oyj|s\.r\.o\.|a\.s\.|S\.A\.S\.|Pty\.? Ltd\.?)"
    r"|AG|SE|SA|AB|LP|SAS|Co\.|(?i:Company|Holdings?|Group))"
)
_INFORMAL_SUFFIX = re.compile(r"(?:Company|Holdings?|Group)$", re.I)


@dataclass
class Row:
    page: int
    line: int
    label: str
    norm: str
    values: list[float]
    periods: list[tuple]
    header_found: bool


@dataclass
class Candidate:
    key: str
    row: Row
    values: dict[int, float]
    score: float
    multiplier: float


@dataclass
class ParseContext:
    pages: list[list[str]]
    decimal_comma: bool = False
    page_types: list[set] = field(default_factory=list)
    page_units: list[float | None] = field(default_factory=list)
    page_consolidated: list[bool] = field(default_factory=list)
    doc_units: float = 1.0


# ------------------------------------------------------------------ helpers

def normalize_label(text: str) -> str:
    s = text.lower().replace("’", "'").replace("`", "'").replace("‘", "'")
    s = re.sub(r"\(\s*notes?\s*[\d.,\s]*\)", " ", s)
    s = re.sub(r"\bnotes?\s+\d+(?:\.\d+)*\b", " ", s)
    s = re.sub(r"\((?:loss|losses|deficit)\)\s*/\s*", "", s)
    s = re.sub(r"\s*/\s*\(?(?:loss|losses|deficit)\)?", "", s)
    s = re.sub(r"\s*\((?:loss|losses|deficit)\)", "", s)
    s = re.sub(r"\b(?:profit|income)\s+(?:or|and)\s+loss\b", "profit", s)
    s = re.sub(r"^(?:\(?[ivx]+\)|\(?[a-h]\)|\d+(?:\.\d+)*\.?|[-•*·])\s+", "", s)
    s = re.sub(r"[$€£¥₹*†‡]", " ", s)
    s = re.sub(r"\s*\(\s*\d\s*\)\s*$", "", s)
    s = re.sub(r"(?:\s+\d{1,2}(?:\s?[/,.&-]\s?\d{1,2})*)+$", "", s)
    s = re.sub(r"\s+", " ", s)
    return s.strip(" ,.;:-–—")


def parse_number(tok: str, decimal_comma: bool) -> float | None:
    t = tok.strip()
    neg = t.startswith("(") or bool(re.match(r"^\(?\s?[-−–]", t))
    s = re.sub(r"[^\d.,'\u00a0\u202f]", "", t)
    s = s.replace("'", "").replace("\u00a0", "").replace("\u202f", "")
    if not s or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        other = "." if dec == "," else ","
        s = s.replace(other, "").replace(dec, ".")
    elif "," in s:
        parts = s.split(",")
        if decimal_comma and len(parts) == 2:
            s = s.replace(",", ".")
        elif all(len(p) == 3 for p in parts[1:]):
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".") if len(parts) == 2 else s.replace(",", "")
    elif "." in s:
        parts = s.split(".")
        if len(parts) > 2 or (decimal_comma and len(parts[1]) == 3):
            s = s.replace(".", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


_CCY_WORDS = re.compile(r"\b(?:T|k)?(?:" + "|".join(CURRENCY_CODES) + r")\b|\bRs\.?|\bKč\b", re.I)


def split_row(text: str, decimal_comma: bool) -> tuple[str, list[float]]:
    """Split a table row into (label, values). Values are the trailing run of numbers."""
    clean = re.sub(r"\(\s+", "(", text)
    clean = re.sub(r"\s+\)", ")", clean)
    clean = re.sub(r"\(\s*notes?\s*[\d.,\s]*\)", " ", clean, flags=re.I)
    clean = re.sub(r"\bnotes?\s+\d+(?:\.\d+)*\b", " ", clean, flags=re.I)
    # Column unit headers such as "£000" or "'000" are not values.
    clean = re.sub(r"(?<![\d,.])(?:[$€£¥₹]\s?|[‘'’])000s?(?![\d,.])|\b000s\b", " ", clean)
    matches = list(NUM_RE.finditer(clean))
    start = None
    for i, m in enumerate(matches):
        rest = NUM_RE.sub(" ", clean[m.start():])
        if not re.search(r"[A-Za-z]{2,}", _CCY_WORDS.sub(" ", rest)):
            start = i
            break
    if start is None:
        return clean.strip(), []
    label = clean[: matches[start].start()]
    values: list[float] = []
    for m in matches[start:]:
        if m.group("dash"):
            values.append(0.0)
        else:
            v = parse_number(m.group("tok"), decimal_comma)
            if v is not None:
                values.append(v)
    return label.strip(), values

def extract_periods(text: str) -> list[tuple[int, int | None, int | None]]:
    """Return [(fiscal_year, month, day)] for every period mention in a line."""
    out = []
    for m in PERIOD_RE.finditer(text):
        g = m.groupdict()
        if g["mdy"]:
            out.append((int(g["mdy_y"]), _month_num(g["mdy"]), int(g["mdy_d"])))
        elif g["dmy"]:
            out.append((int(g["dmy_y"]), _month_num(g["dmy"]), int(g["dmy_d"])))
        elif g["num"]:
            mo = int(g["num_m"])
            out.append((int(g["num_y"]), mo if 1 <= mo <= 12 else None, int(g["num_d"])))
        elif g["iso"]:
            out.append((int(g["iso_y"]), int(g["iso_m"]), int(g["iso_d"])))
        elif g["fy"]:
            y = _full_year(g["fy_y2"] or g["fy_y"], g["fy_y"])
            out.append((y, None, None))
        elif g["span"]:
            out.append((_full_year(g["span_y2"], g["span_y1"]), None, None))
        elif g["my"]:
            out.append((_full_year(g["my_y"]), _month_num(g["my"]), None))
        elif g["year"]:
            out.append((int(g["year_y"]), None, None))
    return out


def _month_num(text: str) -> int | None:
    m = _MONTH_RE.search(text)
    return MONTH_ABBR.index(m.group(0)[:3].title()) + 1 if m else None


def _full_year(y: str, ref: str | None = None) -> int:
    y = y.strip()
    if len(y) == 4:
        return int(y)
    century = int(ref[:2]) * 100 if ref and len(ref) == 4 else 2000
    return century + int(y)


def header_periods(text: str) -> list[tuple] | None:
    periods = extract_periods(text)
    if len(periods) < 2 or len({p[0] for p in periods}) < 2:
        return None
    if len(text) > 160:
        return None
    rest = PERIOD_RE.sub(" ", text)
    words = re.findall(r"[A-Za-z]{2,}", rest)
    if len(words) > 16:
        return None
    if re.search(r"\d{1,3}[,.]\d{3}", rest):
        return None
    years = [p[0] for p in periods]
    if max(years) - min(years) > 15 or min(years) < 1990:
        return None
    return periods


# ------------------------------------------------------------------ document analysis

def detect_decimal_comma(pages: list[list[str]]) -> bool:
    text = "\n".join(ln for p in pages for ln in p)
    dots = len(re.findall(r"\b\d{1,3}(?:\.\d{3}){2,}\b", text)) + len(re.findall(r"\b\d{1,3}\.\d{3},\d{1,2}\b", text))
    commas = len(re.findall(r"\b\d{1,3}(?:,\d{3}){2,}\b", text)) + len(re.findall(r"\b\d{1,3},\d{3}\.\d{1,2}\b", text))
    return dots > commas


def detect_units(text: str) -> float | None:
    best = None
    for mult, pat in UNIT_PATTERNS:
        m = pat.search(text)
        if m and (best is None or m.start() < best[1]):
            best = (mult, m.start())
    return best[0] if best else None


def _is_title_line(line: str, pattern: re.Pattern) -> bool:
    # A statement title is a short heading line, not a sentence that mentions the statement.
    return len(line) <= 80 and bool(pattern.search(line)) and not re.search(r"\b(?:see|refer|in the|recognised|included)\b", line, re.I)


def classify_pages(ctx: ParseContext) -> None:
    for lines in ctx.pages:
        head = lines[:25]
        numeric_rows = sum(1 for ln in lines if len(NUM_RE.findall(ln)) >= 2)
        types = set()
        if numeric_rows >= 6:
            if any(_is_title_line(ln, IS_TITLE) for ln in head):
                types.add("is")
            if any(_is_title_line(ln, BS_TITLE) for ln in head):
                types.add("bs")
        ctx.page_types.append(types)
        ctx.page_units.append(detect_units("\n".join(lines[:40])))
        ctx.page_consolidated.append(bool(re.search(r"consolidated|konsolid|group", "\n".join(lines[:8]), re.I)))
    statement_units = [u for u, t in zip(ctx.page_units, ctx.page_types) if t and u]
    all_units = [u for u in ctx.page_units if u]
    pool = statement_units or all_units
    ctx.doc_units = Counter(pool).most_common(1)[0][0] if pool else 1.0


def iter_rows(ctx: ParseContext, fallback_periods: list[tuple] | None):
    for pi, lines in enumerate(ctx.pages):
        current: list[tuple] | None = None
        for li, text in enumerate(lines):
            hp = header_periods(text)
            if hp:
                current = hp
                continue
            label, values = split_row(text, ctx.decimal_comma)
            if not values or not re.search(r"[A-Za-z]", label):
                continue
            if _is_noise_row(label, values):
                continue
            periods = current or fallback_periods
            if not periods:
                continue
            yield Row(pi, li, label, normalize_label(label), values, periods, current is not None)


def _note_like(v: float) -> bool:
    return 0 < v < 100 and float(v * 10).is_integer()


def effective_values(row: Row) -> list[float]:
    """Drop leading note references ("Cost of sales 1, 2 (14,688) (12,866)")."""
    values = list(row.values)
    while len(values) > len(row.periods) and _note_like(values[0]):
        values.pop(0)
    return values


def _is_noise_row(label: str, values: list[float]) -> bool:
    """Page footers, date lines and column headers that happen to end in numbers."""
    if all(float(v).is_integer() and 1990 <= v <= 2100 for v in values):
        return True
    norm = normalize_label(label)
    if norm in ("note", "notes", "") or re.search(r"annual report|^page\b|per share|^as (?:at|of)\b|year ended", norm):
        return True
    return False


def align(row: Row) -> dict[int, float]:
    periods = row.periods
    values = effective_values(row)
    if len(values) > len(periods):
        values = values[-len(periods):]
    out: dict[int, float] = {}
    for (year, _m, _d), v in zip(periods, values):
        out.setdefault(year, v)
    return out


_ENGLISH_HINTS = set(
    "other total net and of from the sale sales gross operating non current deferred accrued income cost costs "
    "interest finance financial segment group company adjusted underlying before after less add attributable "
    "continuing discontinued profit loss revenue revenues share shares equity assets asset liabilities cash year "
    "period for to in on by with per basic diluted tax taxes comprehensive service services product products goods "
    "subscription advertising statutory reported organic including excluding contract lease long short term".split()
)


def _label_variants(s: str):
    yield s
    m = re.match(r"^(.+?),?\s+total$", s)
    if m:
        yield f"total {m.group(1)}"


def _match_exact(text: str) -> list[tuple[str, int]]:
    hits = []
    for d in ITEMS:
        for i, pat in enumerate(_COMPILED[d.key]):
            if any(pat.match(v) for v in _label_variants(text)):
                hits.append((d.key, i))
                break
    return hits


def _foreign_prefix(prefix: str, suffix: str) -> bool:
    if set(re.findall(r"[^\W\d_]+", prefix)) & _ENGLISH_HINTS:
        return False
    # An ASCII-only prefix could be an English qualifier we do not know ("Contract
    # liabilities"), so then the English part must be a multi-word label.
    return bool(re.search(r"[^\x00-\x7f]", prefix)) or " " in suffix


def match_item(norm: str) -> list[tuple[str, int]]:
    hits = _match_exact(norm)
    if hits:
        return hits
    # Bilingual reports print "<local label> <English label> values"; match the English tail
    # only when what precedes it is not English, so "Other revenues" never becomes revenue.
    words = norm.split(" ")
    for i in range(1, len(words)):
        prefix, suffix = " ".join(words[:i]), " ".join(words[i:])
        if _foreign_prefix(prefix, suffix):
            tail_hits = _match_exact(suffix)
            if tail_hits:
                return [(k, p + 2) for k, p in tail_hits]
    return []


def find_fallback_periods(ctx: ParseContext) -> list[tuple] | None:
    counter: Counter = Counter()
    for pi, lines in enumerate(ctx.pages):
        weight = 3 if ctx.page_types[pi] else 1
        for text in lines:
            hp = header_periods(text)
            if hp:
                counter[tuple(p[0] for p in hp)] += weight
    if not counter:
        return None
    years = counter.most_common(1)[0][0]
    return [(y, None, None) for y in years]


def score_candidate(ctx: ParseContext, key: str, prio: int, row: Row, values: dict) -> float:
    d = ITEM_BY_KEY[key]
    score = 0.0
    if d.statement in ctx.page_types[row.page]:
        score += 20
    elif ctx.page_types[row.page]:
        score += 4
    if row.header_found:
        score += 5
    if len(row.values) >= len(row.periods):
        score += 3
    if ctx.page_consolidated[row.page]:
        score += 4
    if len(effective_values(row)) > len(row.periods):
        # Extra columns beyond a note reference mean a breakdown table (segments,
        # underlying vs statutory, ...), not the primary statement line.
        score -= 12
    score += max(0, 6 - prio)
    if all(v == 0 for v in values.values()):
        score -= 30
    if len(values) < 2:
        score -= 2
    return score


# ------------------------------------------------------------------ metadata

def detect_currency(ctx: ParseContext) -> str:
    counts: Counter = Counter()
    for pi, lines in enumerate(ctx.pages):
        w = 4 if ctx.page_types[pi] else 1
        text = "\n".join(lines)
        for code in CURRENCY_CODES:
            n = len(re.findall(rf"\b{code}\b|\bT{code}\b|\bk{code}\b", text))
            if n:
                counts[code] += n * w * 2
        for sym, code in CURRENCY_SYMBOLS.items():
            n = text.count(sym)
            if n:
                counts[code] += n * w
        counts["INR"] += len(re.findall(r"\bRs\.?\s", text)) * w
        counts["CHF"] += len(re.findall(r"\bFr\.\s", text)) * w
    counts = Counter({k: v for k, v in counts.items() if v > 0})
    return counts.most_common(1)[0][0] if counts else ""


def detect_legal_name(pages: list[list[str]], company: str) -> str | None:
    text = "\n".join(ln for p in pages[:40] for ln in p)
    words = [w for w in re.split(r"\s+", company.strip()) if w]
    if not words:
        return None
    core = list(words)
    while len(core) > 1 and re.fullmatch(LEGAL_SUFFIX, core[-1].strip(",")):
        core.pop()
    name_re = r"[\s,]+".join(_accent_insensitive(w) for w in core)
    pat = re.compile(rf"\b(?i:{name_re})(?:[\s,]+{LEGAL_SUFFIX})+(?![\w])")
    found: Counter = Counter()
    for m in pat.finditer(text):
        name = m.group(0).strip(" ,")
        found[name] += 1 if _INFORMAL_SUFFIX.search(name) else 3
    if not found:
        return None
    return found.most_common(1)[0][0]


_ACCENTS = {"a": "aàáâäãå", "e": "eèéêëě", "i": "iìíîï", "o": "oòóôöõø", "u": "uùúûüů", "c": "cçč",
            "n": "nñň", "s": "sš", "z": "zž", "r": "rř", "y": "yý", "d": "dď", "t": "tť", "l": "lľĺ"}


def _accent_insensitive(word: str) -> str:
    import unicodedata

    out = []
    for ch in word:
        base = unicodedata.normalize("NFKD", ch)[0].lower()
        out.append(f"[{_ACCENTS[base]}]" if base in _ACCENTS else re.escape(ch))
    return "".join(out)


def detect_accounting_type(ctx: ParseContext, pages_used: set[int]) -> str:
    if pages_used:
        return "Consolidated" if any(ctx.page_consolidated[p] for p in pages_used) else "Standalone"
    text = "\n".join("\n".join(lines[:25]) for pi, lines in enumerate(ctx.pages) if ctx.page_types[pi])
    if not text:
        text = "\n".join(ln for p in ctx.pages for ln in p)
    cons = len(re.findall(r"consolidated", text, re.I))
    stand = len(re.findall(r"standalone|separate financial|individual financial|parent company", text, re.I))
    if cons == 0 and stand == 0:
        return "Not stated"
    return "Consolidated" if cons >= stand else "Standalone"


def detect_jurisdiction(pages: list[list[str]]) -> str | None:
    lines = [ln for p in pages[:30] for ln in p]
    for i, ln in enumerate(lines):
        if re.search(r"state or other jurisdiction", ln, re.I):
            for prev in reversed(lines[max(0, i - 3): i + 1]):
                before = re.split(r"\(state or other jurisdiction", prev, flags=re.I)[0]
                m = re.match(r"\s*([A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)*)", before)
                if m and not re.search(r"commission|exact name|form", m.group(1), re.I):
                    return m.group(1)
    text = "\n".join(lines)
    pats = [
        r"incorporated (?:and domiciled )?(?:in|under the laws of) (?:the )?(?:State of |Republic of |Kingdom of )?([A-Z][A-Za-z]+(?: (?:and )?[A-Z][A-Za-z]+){0,2})",
        r"registered in ([A-Z][a-z]+(?: and [A-Z][a-z]+)?)",
        r"domiciled in (?:the )?([A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)?)",
        r"\ba ([A-Z][a-z]+) corporation\b",
    ]
    for p in pats:
        m = re.search(p, text)
        if m:
            return m.group(1)
    return None


def detect_source_type(pages: list[list[str]], kind: str) -> str:
    head = "\n".join(ln for p in pages[:5] for ln in p)
    for form in ("10-K", "20-F", "40-F", "10-Q"):
        if re.search(rf"FORM\s+{form}\b", head, re.I):
            return f"SEC Filing ({form})"
    if re.search(r"annual\s+report", head, re.I):
        return "Annual Report"
    if re.search(r"financial\s+statements", head, re.I):
        return "Financial Statements"
    return "Annual Report" if kind == "pdf" else "Web Report"


def fiscal_month_day(ctx: ParseContext, pages_used: set[int]) -> tuple[int | None, int | None]:
    counter: Counter = Counter()
    for pi in pages_used or range(len(ctx.pages)):
        for ln in ctx.pages[pi][:40]:
            for y, mo, d in extract_periods(ln):
                if mo:
                    counter[(mo, d)] += 1
    if not counter:
        text = "\n".join(ln for p in ctx.pages for ln in p)
        for m in re.finditer(r"(?:year|period)s?\s+ended\s+([^\n]{0,30})", text, re.I):
            for y, mo, d in extract_periods(m.group(1)):
                if mo:
                    counter[(mo, d)] += 1
    if not counter:
        return None, None
    with_day = [(k, v) for k, v in counter.items() if k[1]]
    (mo, d), _ = max(with_day or counter.items(), key=lambda kv: kv[1])
    return mo, d


# ------------------------------------------------------------------ main entry

def analyze(pages: list[list[str]], company_name: str, url: str, kind: str = "pdf", title: str = "") -> dict:
    ctx = ParseContext(pages=pages)
    ctx.decimal_comma = detect_decimal_comma(pages)
    classify_pages(ctx)
    fallback = find_fallback_periods(ctx)

    candidates: list[Candidate] = []
    for row in iter_rows(ctx, fallback):
        for key, prio in match_item(row.norm):
            values = align(row)
            if not values:
                continue
            score = score_candidate(ctx, key, prio, row, values)
            mult = ctx.page_units[row.page] or ctx.doc_units
            candidates.append(Candidate(key, row, values, score, mult))
    apply_anchor_bonus(candidates)
    best: dict[str, Candidate] = {}
    for c in candidates:
        cur = best.get(c.key)
        if cur is None or c.score > cur.score:
            best[c.key] = c

    items: dict[str, dict] = {}
    for key, c in best.items():
        items[key] = {
            "key": key,
            "name": ITEM_BY_KEY[key].name,
            "values": {str(y): round(v * c.multiplier, 2) for y, v in c.values.items()},
            "source": {"page": c.row.page + 1, "label": c.row.label, "confidence": confidence(c.score)},
            "derived": False,
        }
    derive_items(items)
    normalise_signs(items)

    years = sorted({int(y) for it in items.values() for y in it["values"]})
    if len(years) > 6:
        years = years[-6:]
        for it in items.values():
            it["values"] = {y: v for y, v in it["values"].items() if int(y) in years}

    pages_used = {c.row.page for c in best.values()}
    month, day = fiscal_month_day(ctx, pages_used)
    periods = [{"year": y, "label": period_label(y, month)} for y in years]
    latest = years[-1] if years else None
    fye = None
    if latest and month:
        last_day = day or _month_end(latest, month)
        fye = f"{last_day:02d}-{month:02d}-{latest}"

    legal = detect_legal_name(pages, company_name)
    rid = "ARF" + str(int(hashlib.sha1(f"{company_name}|{url}".encode()).hexdigest(), 16) % 10000).zfill(4)
    metadata = {
        "full_legal_name": (legal or company_name).upper(),
        "company_name_from_source": legal or title or company_name,
        "rct_id": rid,
        "data_source": detect_source_type(pages, kind),
        "accounting_type": detect_accounting_type(ctx, pages_used),
        "confidential": "FALSE",
        "jurisdiction": detect_jurisdiction(pages) or "Not stated",
        "financial_year_end": fye or "Not stated",
        "currency": detect_currency(ctx),
        "reported_units": unit_name(ctx.doc_units),
        "pages": len(pages),
    }
    statements = {
        "income_statement": statement_rows(ctx, best, "is", fallback),
        "balance_sheet": statement_rows(ctx, best, "bs", fallback),
    }
    return {"metadata": metadata, "periods": periods, "items": items, "statements": statements}


def apply_anchor_bonus(candidates: list[Candidate]) -> None:
    """Favour the page where most items of a statement are found together."""
    for stmt, span in (("is", 1), ("bs", 2)):
        page_best: dict[int, dict[str, float]] = {}
        for c in candidates:
            if ITEM_BY_KEY[c.key].statement != stmt:
                continue
            per = page_best.setdefault(c.row.page, {})
            per[c.key] = max(per.get(c.key, -1e9), c.score)
        if not page_best:
            continue
        # A statement can run over several pages (assets on one, equity on the next), so
        # score windows of pages; ties go to the earliest window (group statements come
        # before parent-company statements).
        totals = {}
        for p in page_best:
            merged: dict[str, float] = {}
            for q in range(p, p + span):
                for k, s in page_best.get(q, {}).items():
                    merged[k] = max(merged.get(k, -1e9), s)
            totals[p] = sum(max(s, 0) for s in merged.values())
        anchor = max(sorted(totals), key=lambda p: totals[p])
        for c in candidates:
            if ITEM_BY_KEY[c.key].statement == stmt and anchor <= c.row.page < anchor + span:
                c.score += 6


def confidence(score: float) -> str:
    if score >= 30:
        return "high"
    if score >= 20:
        return "medium"
    return "low"


def derive_items(items: dict) -> None:
    def vals(k):
        return items.get(k, {}).get("values", {})

    def put(key, values, note):
        if values:
            items[key] = {"key": key, "name": ITEM_BY_KEY[key].name, "values": values,
                          "source": {"page": None, "label": note, "confidence": "derived"}, "derived": True}

    def missing(key):
        return key not in items or items[key]["source"]["confidence"] == "low"

    rev, cos = vals("revenue"), vals("cost_of_sales")
    if missing("gross_profit") and rev and cos:
        put("gross_profit", {y: round(rev[y] - abs(cos[y]), 2) for y in rev if y in cos},
            "Derived: Sales - Cost of Sales")
    ta, te, tl = vals("total_assets"), vals("total_equity"), vals("total_liabilities")
    if missing("total_liabilities") and ta and te:
        put("total_liabilities", {y: round(ta[y] - te[y], 2) for y in ta if y in te},
            "Derived: Total Assets - Total Equity")
    if missing("total_equity") and ta and tl:
        put("total_equity", {y: round(ta[y] - tl[y], 2) for y in ta if y in tl},
            "Derived: Total Assets - Total Liabilities")


def normalise_signs(items: dict) -> None:
    # Costs are often printed in parentheses; the spread shows them as positive amounts.
    if "cost_of_sales" in items:
        items["cost_of_sales"]["values"] = {y: abs(v) for y, v in items["cost_of_sales"]["values"].items()}
    for key in ("revenue", "total_assets", "current_assets", "cash", "total_liabilities", "current_liabilities"):
        if key in items:
            items[key]["values"] = {y: abs(v) for y, v in items[key]["values"].items()}


def statement_rows(ctx: ParseContext, best: dict, stmt: str, fallback) -> list[dict]:
    anchors = [c.row.page for k, c in best.items() if ITEM_BY_KEY[k].statement == stmt]
    if not anchors:
        return []
    pages = sorted(set(anchors))
    rows = []
    for row in iter_rows(ctx, fallback):
        if row.page not in pages:
            continue
        mult = ctx.page_units[row.page] or ctx.doc_units
        vals = {str(y): round(v * mult, 2) for y, v in align(row).items()}
        rows.append({"label": row.label, "page": row.page + 1, "values": vals})
    return rows[:150]


def period_label(year: int, month: int | None) -> str:
    if month:
        return f"{MONTH_ABBR[month - 1]}-{str(year)[2:]}"
    return f"FY{year}"


def _month_end(year: int, month: int) -> int:
    import calendar

    return calendar.monthrange(year, month)[1]


def unit_name(mult: float) -> str:
    return {1e9: "Billions", 1e7: "Crores", 1e6: "Millions", 1e5: "Lakhs", 1e3: "Thousands"}.get(mult, "Units")


def cagr(first: float | None, last: float | None, periods: int) -> float | None:
    if first is None or last is None or periods < 1 or first <= 0 or last <= 0:
        return None
    return (last / first) ** (1 / periods) - 1


def isfinite(v) -> bool:
    return isinstance(v, (int, float)) and math.isfinite(v)
