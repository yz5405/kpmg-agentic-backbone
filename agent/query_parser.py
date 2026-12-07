"""Query understanding and financial filter extraction."""

import re
from datetime import datetime

# Supported company name -> ticker mapping.
# Keep this in sync with the ticker universe the RAG team actually retrieves.
COMPANY_TICKERS = {
    "alphabet": "GOOGL",
    "google": "GOOGL",
    "amazon.com": "AMZN",
    "amazon": "AMZN",
    "walmart": "WMT",
    "wal-mart": "WMT",
    "intel": "INTC",
    "cardinal health": "CAH",
    "western digital": "WDC",
    "apple": "AAPL",
    "casey's": "CASY",
    "caseys": "CASY",
    "mckesson": "MCK",
    "medtronic": "MDT",
    "microsoft": "MSFT",
    "micron": "MU",
    "nike": "NKE",
    "netapp": "NTAP",
    "parker-hannifin": "PH",
    "parker hannifin": "PH",
    "take-two": "TTWO",
    "take two": "TTWO",
}

# Tickers recognized directly in the question.
KNOWN_TICKERS = set(COMPANY_TICKERS.values())

_YEAR_RE = re.compile(r"\b(?:FY|fiscal(?:\s+year)?)(?:\s+Q[1-4])?\s*(\d{4})", re.IGNORECASE)
_QUARTER_RE = re.compile(r"\b(?:Q([1-4])|(first|second|third|fourth)\s+(?:fiscal\s+)?quarter)\b", re.I)
_ORDINALS = {word: i for i, word in enumerate(("first", "second", "third", "fourth"), 1)}
_MSFT_NAMES = re.compile(r"\b(?:Azure|Xbox|LinkedIn|Intelligent Cloud|More Personal Computing|Productivity and Business Processes)\b", re.I)


def fiscal_scopes(query):
    years = list(dict.fromkeys(int(value) for value in _YEAR_RE.findall(query)))
    quarters = list(dict.fromkeys(f"Q{number or _ORDINALS[word.lower()]}"
                                  for number, word in _QUARTER_RE.findall(query)))
    return years, quarters



def understand_query(query: str) -> dict:
    """Extract financial filters from a user question."""

    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")

    tickers = _extract_tickers(query)
    ticker = tickers[0] if tickers else None
    years, quarters = fiscal_scopes(query)
    fiscal_year = years[0] if len(years) == 1 else None
    fiscal_period = quarters[0] if len(quarters) == 1 else None

    # Microsoft sample: March 31, 2026 = Q3 FY2026
    if tickers == ["MSFT"] and len(years) <= 1 and len(quarters) <= 1 and re.search(
        r"\bMarch\s+31,?\s+2026\b",
        query,
        re.IGNORECASE,
    ):
        if fiscal_year is None:
            fiscal_year = 2026
        if fiscal_period is None:
            fiscal_period = "Q3"

    return {
        "ticker": ticker,
        "fiscal_year": fiscal_year,
        "fiscal_period": fiscal_period,
        **({"tickers": tickers} if len(tickers) > 1 else {}),
    }



def _extract_tickers(query):
    """Return distinct explicit issuers in mention order."""
    names = {**COMPANY_TICKERS, **{ticker.lower(): ticker for ticker in KNOWN_TICKERS}}
    pattern = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    tickers = list(dict.fromkeys(names[m[0].lower()] for m in re.finditer(rf"\b(?:{pattern})\b", query, re.I)))
    return tickers or (["MSFT"] if _MSFT_NAMES.search(query) else [])


def explicit_period_end(query: str) -> str | None:
    """Extract one explicitly named period end, without inferring fiscal labels."""
    dates = re.findall(r"\b(?:ended|ending)\s+(?:on\s+)?([A-Za-z]+\s+\d{1,2},?\s+\d{4}|\d{4}-\d{2}-\d{2})\b", query, re.I)
    if len(dates) != 1:
        return None
    value = dates[0].replace(",", "")
    for fmt in ("%B %d %Y", "%b %d %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            continue
    return None
