"""Validate reported revenue inputs and isolate quarter-only narrative support."""

import logging
import os
import re
from datetime import date, datetime
from decimal import Decimal
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

_AMOUNT = re.compile(r"\$?\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_PERIOD = re.compile(r"\b(three|six|nine|twelve) months ended ([A-Za-z]+ \d{1,2}, \d{4})", re.I)
_PERIOD_HEADING = re.compile(r"(?im)^(Three|Six|Nine|Twelve) Months Ended (.+?)(?: Compared with .+)?$")
_UNITS = re.compile(r"\((?:dollars )?in millions(?:, [^)]+)?\)", re.I)
_APPLE_CONTEXT = re.compile(
    r"disaggregated net sales[^\n]*?for the three- and nine-month periods ended "
    r"([A-Za-z]+ \d{1,2}, \d{4}) and ([A-Za-z]+ \d{1,2}, \d{4}) \(in millions\):\s*\n"
    r"(\| [A-Za-z]+ \d{1,2},)", re.I,
)
_TOTAL_REVENUE_CONCEPTS = (
    "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
    "us-gaap:Revenues",
    "us-gaap:SalesRevenueNet",
)
_QUARTERLY_TOTAL_QUESTION = re.compile(
    r"what was [\w .-]+['’]s (?:total )?revenue "
    r"(?:for the three months ended (\w+ \d{1,2}, \d{4})|in its latest quarter)\?",
    re.I,
)
_DATED_TOTAL_COLUMN = re.compile(r"Quarter Ended (\w+ \d{1,2}, \d{4}) Total", re.I)


def _as_date(text):
    try:
        return datetime.strptime(text, "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def _cells(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _fact_row(lines, label, scope):
    active = False
    for line in lines:
        row = _cells(line)
        if len(row) < 3:
            continue
        if not any(row[1:]):
            active = row[0].lower() == scope
        if row[0].lower() == label and (active or scope is None):
            return row
    return None


def _quarter_cells(row, current, prior, metadata, scope):
    if not row or not current or not prior or current != metadata.get("reporting_period_end"):
        return None
    current_date, prior_date = date.fromisoformat(current), date.fromisoformat(prior)
    if not 350 <= (current_date - prior_date).days <= 380:
        return None
    cells = row[1:3]
    if not all(_AMOUNT.fullmatch(cell) for cell in cells) or not cells[0].startswith("$"):
        return None
    return {"metric": "revenue", "scope": scope, "unit": "USD millions", "duration_months": 3,
            "period_end": current, "comparative_period_end": prior,
            "as_reported": cells[0], "comparative_as_reported": cells[1]}


def _revenue_fact(row, peers, scope="consolidated"):
    m, text = row["metadata"], row["text"]
    if (m.get("ticker") not in {"MSFT", "AAPL"} or m.get("form") != "10-Q"
            or m.get("fiscal_period") not in {"Q1", "Q2", "Q3"}
            or not m.get("fiscal_year") or not m.get("is_table")):
        return None
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        header = _cells(line)
        if len(header) < 3:
            continue
        periods = [_PERIOD.fullmatch(cell) for cell in header[1:3]]
        if all(p and p[1].lower() == "three" for p in periods) and _UNITS.search("\n".join(lines[:index])):
            table = []
            for candidate in lines[index + 1:]:
                if not candidate.lstrip().startswith("|"):
                    break
                table.append(candidate)
            if scope == "intelligent_cloud":
                fact = _fact_row(table, "revenue", "intelligent cloud")
            else:
                fact = _fact_row(table, "total revenue", None) or _fact_row(table, "revenue", "total")
                if not fact and re.search(r"(?im)^SUMMARY RESULTS OF OPERATIONS\s*$", "\n".join(lines[:index])):
                    fact = _fact_row(table, "revenue", None)
            return _quarter_cells(fact, *[_as_date(p[2]) for p in periods], m, scope)
    # Apple's disaggregated revenue table is split from its SEC caption. Require
    # the matching section, rounded unit, exact two quarterly dates and table lead.
    if m["ticker"] == "AAPL" and scope == "consolidated" and m.get("section_id") and not m.get("section_id_is_minted") and len(lines) > 2:
        fact = _fact_row(lines[2:], "total net sales", None)
        for peer in peers:
            pm = peer["metadata"]
            if pm.get("ticker") != "AAPL" or pm.get("section_id_is_minted") or any(
                pm.get(k) != m.get(k) for k in ("accession_number", "section_id", "reporting_period_end")
            ):
                continue
            for match in _APPLE_CONTEXT.finditer(peer["text"]):
                current, prior, lead = match.groups()
                day, year = current.rsplit(" ", 1)
                if lines[0].strip() == lead and _cells(lines[1]) == ["", year, prior, current, prior]:
                    verified = _quarter_cells(fact, _as_date(current), _as_date(prior), m, scope)
                    if verified:
                        return {**verified, "caption_chunk_id": pm["chunk_id"]}
    return None


def financial_inputs(rows, question, period_ends):
    if not re.search(r"\brevenue\b", question, re.I):
        return []
    accepted = []
    for row in rows:
        fact = _revenue_fact(row, rows)
        if fact and (not period_ends or fact["period_end"] in period_ends):
            accepted.append({**row, "metadata": {**row["metadata"], "verified_financial_input": fact}})
    return accepted


def _is_sec_quarter(row, ticker, accession, period_end):
    m = row["metadata"]
    if (m.get("ticker"), m.get("accession_number"), m.get("form"), m.get("reporting_period_end")) != (
        ticker, accession, "10-Q", period_end,
    ):
        return False
    cik = str(m.get("cik", "")).lstrip("0")
    url = urlsplit(m.get("source_url") or "")
    return bool(cik and url.scheme == "https" and url.netloc == "www.sec.gov"
                and url.path.startswith(f"/Archives/edgar/data/{cik}/{accession.replace('-', '')}/"))


def _structured_quarterly_total(row, period_end):
    m = row["metadata"]
    concept = m.get("concept")
    if (concept not in _TOTAL_REVENUE_CONCEPTS or m.get("dimensions") != []
            or m.get("basis") != "as_filed" or m.get("unit_ref") != "usd"
            or not m.get("fact_id") or m.get("period_end") != period_end):
        return None
    raw = re.fullmatch(rf"{re.escape(concept)}: (\d+(?:\.\d+)?) USD", row["text"])
    if not raw or Decimal(raw[1]) != m.get("value_num"):
        return None
    try:
        start = date.fromisoformat(m.get("period_start") or "")
    except ValueError:
        return None
    if 80 <= (date.fromisoformat(period_end) - start).days <= 110:
        return Decimal(raw[1]), f"USD {Decimal(raw[1]):,f}"
    return None


def _dated_total_cells(row, period_end):
    """Find the total revenue cell under an explicit quarterly Total column."""
    lines = row["text"].splitlines()
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        header = _cells(line)
        columns = [
            column for column, cell in enumerate(header)
            if (match := _DATED_TOTAL_COLUMN.fullmatch(cell)) and _as_date(match[1]) == period_end
        ]
        if len(columns) != 1:
            continue
        for candidate in lines[index + 1:]:
            if not candidate.lstrip().startswith("|"):
                break
            cells = _cells(candidate)
            if any(cell.lower().startswith("quarter ended ") for cell in cells):
                break
            if len(cells) == len(header) and cells[0].lower() in {"revenue", "total revenue", "total net sales"}:
                amount = cells[columns[0]]
                if amount.startswith("$") and _AMOUNT.fullmatch(amount):
                    yield amount


def _as_filed_quarter_usd(ticker, accession, period_end):
    """Confirm the scale of an SEC table cell against the same filing's XBRL fact."""
    if not (store := os.getenv("MSFT_FACT_DB_PATH")):
        return None
    import duckdb

    try:
        with duckdb.connect(store, read_only=True) as conn:
            rows = conn.execute("""
                SELECT DISTINCT TRY_CAST(numeric_value AS DECIMAL(38, 6))
                FROM financial_facts_v1
                WHERE ticker = ? AND accession_number = ? AND period_end = ?
                  AND concept_name IN (?, ?, ?) AND dimensions = '[]'
                  AND NOT is_nil AND unit_ref = 'usd' AND period_type = 'duration'
                  AND date_diff('day', TRY_CAST(period_start AS DATE), CAST(period_end AS DATE))
                      BETWEEN 80 AND 110
                LIMIT 2
            """, [ticker, accession, period_end, *_TOTAL_REVENUE_CONCEPTS]).fetchall()
    except duckdb.Error:
        log.warning("Could not corroborate quarterly table scale for %s %s", ticker, accession)
        return None
    return rows[0][0] if len(rows) == 1 else None


def quarterly_answer_evidence(rows, question, precheck):
    """Bind a consolidated revenue amount, quarter, and SEC citation before generation."""
    match = _QUARTERLY_TOTAL_QUESTION.fullmatch(question.strip())
    if not match or precheck.get("status") != "all_hit":
        return {}
    filters = precheck.get("filters") or {}
    tickers = filters.get("ticker") or []
    accessions = filters.get("accession_number") or []
    if len(tickers) != 1 or len(accessions) != 1:
        return {}
    ticker, accession = tickers[0], accessions[0]
    periods = precheck.get("periods") or {}
    if match[1]:
        period_end = _as_date(match[1])
        if not period_end or periods.get("period_ends") != [period_end]:
            return {}
    else:
        if periods.get("forms") != ["10-Q"]:
            return {}
        ends = {
            m.get("reporting_period_end") for row in rows if (m := row["metadata"])
            and m.get("accession_number") == accession and m.get("ticker") == ticker
        }
        if len(ends) != 1 or not next(iter(ends)):
            return {}
        period_end = ends.pop()
        date.fromisoformat(period_end)

    facts, unscaled = {}, {}
    for index, row in enumerate(rows, 1):
        if not _is_sec_quarter(row, ticker, accession, period_end):
            continue
        if fact := _structured_quarterly_total(row, period_end):
            facts[index] = fact
        elif row["metadata"].get("is_table"):
            table_fact = _revenue_fact(row, rows)
            if table_fact and table_fact["period_end"] == period_end:
                amount = table_fact["as_reported"]
                facts[index] = Decimal(amount[1:].replace(",", "")) * 10**6, f"{amount} million"
            elif cells := set(_dated_total_cells(row, period_end)):
                if len(cells) == 1:
                    unscaled[index] = cells.pop()
    if unscaled and not facts:
        exact_usd = _as_filed_quarter_usd(ticker, accession, period_end)
        for index, amount in unscaled.items():
            if Decimal(amount[1:].replace(",", "")) * 10**6 == exact_usd:
                facts[index] = exact_usd, f"{amount} million"
    if len({value for value, _ in facts.values()}) != 1:
        return {}
    return {
        index: f"Total revenue for the three months ended {period_end} was {amount}."
        for index, (_, amount) in facts.items()
    }


def is_quarter_cloud_drivers(question):
    return all(re.search(pattern, question, re.I) for pattern in (
        r"\bintelligent cloud\b", r"\brevenue\b", r"\bquarter\b", r"\b(?:drove|drivers?|why)\b",
    ))


def quarter_cloud_evidence(rows, period_ends):
    """Return only quarter-scoped drivers and projected quarterly amounts."""
    if len(period_ends) != 1:
        return []
    primary, corroborating = [], []
    for row in rows:
        m, text = row["metadata"], row["text"]
        if m.get("ticker") != "MSFT" or m.get("form") != "10-Q" or m.get("reporting_period_end") != period_ends[0]:
            continue
        safe = {key: m[key] for key in (
            "company_name", "ticker", "form", "accession_number", "chunk_id", "section_id", "section", "section_title",
            "source_url", "trace_id", "retrieval_method", "index_version", "reporting_period_end", "fiscal_year", "fiscal_period",
        ) if key in m}
        if m.get("is_table"):
            fact = _revenue_fact(row, rows, "intelligent_cloud")
            if fact:
                corroborating.append({"metadata": {**safe, "answer_evidence_role": "quarter_amount"}, "text": text, "derived_context": {"answer_text":
                    f"Intelligent Cloud revenue (USD millions, three months ended {fact['period_end']}): "
                    f"{fact['as_reported']}; comparative three months ended {fact['comparative_period_end']}: "
                    f"{fact['comparative_as_reported']}.", "financial_input": fact}})
            continue
        if "management" not in (m.get("section_title") or "").lower():
            continue
        segment = re.search(r"(?im)^Intelligent Cloud\s*\n\s*Revenue increased\b.*?(?=\n\s*Operating income|\Z)", text, re.S)
        if not segment or not re.search(r"\bdriven by\b", segment[0], re.I):
            continue
        parent = m.get("parent_text") or ""
        location = parent.find(segment[0])
        if location < 0 or parent.find(segment[0], location + 1) >= 0:
            continue
        headings = list(_PERIOD_HEADING.finditer(parent, 0, location))
        if headings and headings[-1][1].lower() == "three" and _as_date(headings[-1][2]) == period_ends[0]:
            primary.append({
                "metadata": {**safe, "answer_evidence_role": "quarter_driver"},
                "text": text,
                "derived_context": {"answer_text": segment[0].strip(), "period_end": period_ends[0], "duration_months": 3},
            })
    return primary + corroborating if primary else []


# SEC registrant names keyed by the supported ticker, used only when absent.
COMPANY_NAMES = {
    "AAPL": "Apple Inc.", "CASY": "Casey's General Stores, Inc.",
    "MCK": "McKesson Corporation", "MDT": "Medtronic plc",
    "MSFT": "Microsoft Corporation", "MU": "Micron Technology, Inc.",
    "NKE": "NIKE, Inc.", "NTAP": "NetApp, Inc.",
    "PH": "Parker-Hannifin Corporation", "TTWO": "Take-Two Interactive Software, Inc.",
    "GOOGL": "Alphabet Inc.", "AMZN": "Amazon.com, Inc.", "WMT": "Walmart Inc.",
    "INTC": "Intel Corporation", "CAH": "Cardinal Health, Inc.", "WDC": "Western Digital Corporation",
}


def _annual_total_from_current_filing(row, question):
    """Bind a reported total to an explicit year column in its own annual filing."""
    metadata = row["metadata"]
    year = metadata.get("fiscal_year")
    period_end = metadata.get("reporting_period_end")
    if (metadata.get("form") != "10-K" or not metadata.get("is_table")
            or type(year) is not int or not isinstance(period_end, str)
            or not re.search(r"\btotal\s+(?:net sales|revenues?)\b", question, re.I)):
        return row
    try:
        date.fromisoformat(period_end)
    except ValueError:
        return row
    lines = row["text"].splitlines()
    facts = set()
    for index, line in enumerate(lines):
        if not index or not line.lstrip().startswith("|"):
            continue
        # Units must come from the same table's adjacent caption.
        caption = lines[index - 1].strip()
        if not _UNITS.search(caption):
            continue
        header = _cells(line)
        if len(header) < 3 or header[1] != str(year) or header[1:].count(str(year)) != 1:
            continue
        for candidate in lines[index + 1:]:
            if not candidate.lstrip().startswith("|"):
                break
            cells = _cells(candidate)
            if (len(cells) == len(header) and cells[0].lower() in {"total revenue", "total net sales"}
                    and cells[1].startswith("$") and _AMOUNT.fullmatch(cells[1])):
                facts.add((cells[0], cells[1]))
    if len(facts) != 1:
        return row
    label, amount = facts.pop()
    return {**row, "derived_context": {
        "answer_text": f"{label} for fiscal year {year} ended {period_end} were {amount} million.",
        "evidence_fiscal_year": year, "requested_fiscal_year": year,
        "period_end": period_end, "as_reported": amount,
    }}


def scope_annual_evidence(row, question, periods):
    """Keep exact filings and isolate verified annual comparative revenue cells."""
    years = periods.get("fiscal_years")
    if not years or not (periods.get("forms") == ["10-K"] or periods.get("fiscal_periods") == ["FY"]):
        return row
    metadata = row["metadata"]
    filing_year = metadata.get("fiscal_year")
    if filing_year in years:
        return _annual_total_from_current_filing(row, question)
    if (metadata.get("form") != "10-K" or not metadata.get("is_table")
            or not isinstance(filing_year, int) or filing_year - 1 not in years
            or not re.search(r"\brevenue\b", question, re.I)):
        return None
    lines = row["text"].splitlines()
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            continue
        headers = _cells(line)
        if len(headers) < 3 or not _UNITS.search("\n".join(lines[:index])):
            continue
        dates = [re.fullmatch(r"year ended ([A-Za-z]+ \d{1,2}, \d{4})", h, re.I)
                 for h in headers[1:]]
        ends = [_as_date(match[1]) if match else None for match in dates]
        if not ends[0] or ends[0] != metadata.get("reporting_period_end") or not ends[1]:
            continue
        if not 350 <= (date.fromisoformat(ends[0]) - date.fromisoformat(ends[1])).days <= 380:
            continue
        for candidate in lines[index + 1:]:
            if not candidate.lstrip().startswith("|"):
                break
            cells = _cells(candidate)
            if (len(cells) == len(headers) and cells[0].lower() in {"total revenue", "total net sales"}
                    and _AMOUNT.fullmatch(cells[2])):
                year = filing_year - 1
                return {**row, "derived_context": {
                    "answer_text": f"{cells[0]} for the year ended {ends[1]} (millions): {cells[2]}.",
                    "evidence_fiscal_year": year, "requested_fiscal_year": year,
                    "period_end": ends[1], "as_reported": cells[2],
                }}
    return None
