"""Check explicit amounts and percentages against the cited model passages."""

import re
from datetime import datetime
from decimal import Decimal

from agent.query_parser import COMPANY_TICKERS, KNOWN_TICKERS

_REFERENCE = re.compile(r"\[(\d+)\]")
_FISCAL_YEAR = re.compile(r"\b(?:FY|fiscal year)\s*(\d{4})\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?;])\s+(?!\s|\[\d+\])|\n+")
_AMOUNT = re.compile(
    r"(?<![\w.,])(?P<sign>[+-])?\s*(?P<currency>US\$|\$|€|£|USD\b|EUR\b|GBP\b|CAD\b|AUD\b)?\s*"
    r"(?P<after_currency_sign>[+-])?(?P<value>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?![\w,]|\.\d)"
    r"(?:\s*(?P<scale>thousand|million|billion|trillion)s?\b)?"
    r"(?:\s*(?P<unit>%|percent\b|percentage points?\b|basis points?\b|dollars?\b|USD\b|EUR\b|GBP\b|CAD\b|AUD\b))?",
    re.IGNORECASE,
)
_TABLE_SCALE = re.compile(
    r"\((?:(?P<currency>USD|EUR|GBP|CAD|AUD|dollars)\s+)?in\s+"
    r"(?P<scale>thousands|millions|billions|trillions)(?:\s+(?:of\s+)?(?P<suffix>USD|EUR|GBP|CAD|AUD|dollars))?\b",
    re.I,
)
_INLINE_SCALE = re.compile(r"\((?:USD )?(thousands|millions|billions|trillions)\b[^)]*\)\s*:", re.I)
_CURRENCY_SHORTHAND = re.compile(r"((?:US\$|\$|€|£)\s*[+-]?(?:\d[\d,.]*|\.\d+))\s*([KMBT])\b", re.I)
_SHORTHAND_SCALE = {"K": "thousand", "M": "million", "B": "billion", "T": "trillion"}
_SCALES = {"thousand": 1000, "million": 10**6, "billion": 10**9, "trillion": 10**12}
_CURRENCY = {"$": "USD", "US$": "USD", "DOLLAR": "USD", "DOLLARS": "USD", "€": "EUR", "£": "GBP"}
_METRIC = re.compile(
    r"\b(?:(?P<revenue>revenues?|net sales)|(?P<operating_income>operating (?:income|profit|loss))"
    r"|(?P<net_income>net (?:income|profit|loss|earnings))|(?P<gross_profit>gross profit))\b",
    re.I,
)


_REPORT_DATE = re.compile(
    r"\b(?:ended|ending|as of)\s+([A-Za-z]+ \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})\b", re.I,
)


def _report_dates(text):
    dates = set()
    for value in _REPORT_DATE.findall(text):
        format_string = "%Y-%m-%d" if value[0].isdigit() else "%B %d %Y"
        try:
            dates.add(datetime.strptime(value.replace(",", ""), format_string).date().isoformat())
        except ValueError:
            dates.add(value)
    return frozenset(dates)


def _companies(text):
    named = {ticker for name, ticker in COMPANY_TICKERS.items()
             if re.search(rf"\b{re.escape(name)}\b", text, re.I)}
    return named | {ticker for ticker in KNOWN_TICKERS if re.search(rf"\b{ticker}\b", text)}


def _metric_at(metrics, position):
    preceding = [metric.lastgroup for metric in metrics if metric.start() < position]
    return preceding[-1] if preceding else metrics[0].lastgroup if len(metrics) == 1 else None


def _amounts(text, *, evidence=False):
    table_scale = None
    for line in text.splitlines():
        if evidence and (heading := _TABLE_SCALE.search(line)):
            table_scale = heading
        line = _REFERENCE.sub("", line)
        line = _CURRENCY_SHORTHAND.sub(lambda match: f"{match[1]} {_SHORTHAND_SCALE[match[2].upper()]}", line)
        table_row = evidence and "|" in line
        inline_scale = _INLINE_SCALE.search(line) if evidence else None
        for clause in _SENTENCE.split(line):
            metrics = list(_METRIC.finditer(clause))
            for match in _AMOUNT.finditer(clause):
                currency, scale, unit = match.group("currency", "scale", "unit")
                metric = _metric_at(metrics, match.start())
                table_cell = table_row and metric and not (currency or scale or unit) and (
                    clause[:match.start()].rstrip().removesuffix("(").rstrip().endswith("|")
                    and clause[match.end():].lstrip().removeprefix(")").lstrip().startswith("|")
                )
                grouped_answer = not evidence and metric and "," in match["value"]
                if not (currency or scale or unit or (table_scale and table_cell) or grouped_answer):
                    continue
                if not scale and not unit:
                    if table_row and table_scale:
                        scale = table_scale["scale"].lower().rstrip("s")
                        currency = currency or table_scale["currency"] or table_scale["suffix"]
                    elif inline_scale and currency:
                        scale = inline_scale[1].lower().rstrip("s")
                prefix = (currency or "").upper()
                suffix = (unit or "").upper()
                prefix = _CURRENCY.get(prefix, prefix)
                suffix = _CURRENCY.get(suffix, suffix)
                unit = suffix or prefix
                if prefix and suffix and prefix != suffix:
                    if evidence:
                        continue
                    unit = "CONFLICTING_UNITS"
                if unit == "PERCENT":
                    unit = "%"
                elif unit in {"PERCENTAGE POINT", "BASIS POINT"}:
                    unit += "S"
                value = Decimal(match["value"].replace(",", "")) * _SCALES.get((scale or "").lower(), 1)
                if "-" in (match["sign"], match["after_currency_sign"]) or (
                    clause[:match.start()].rstrip().endswith("(") and clause[match.end():].lstrip().startswith(")")
                ):
                    value = -value
                yield metric, unit, value, frozenset(_FISCAL_YEAR.findall(clause))


def supported_answer_amounts(answer, passages, *, require_reporting_period=False):
    """Require an exact numeric match in a citation alongside each explicit figure."""
    by_id = {}
    for passage in passages:
        text = passage["text"]
        metadata = passage.get("metadata", {})
        # A filing label is only a fallback for unambiguous prose. Tables
        # without a verified projection do not bind cells to the filing year.
        year = passage.get("fiscal_year")
        default_year = (frozenset({str(year)}) if year is not None
                        and "|" not in text and not _FISCAL_YEAR.search(text) else frozenset())
        facts = set()
        for line in text.splitlines():
            if "|" in line:
                continue
            for clause in _SENTENCE.split(line):
                amounts = list(_amounts(clause, evidence=True))
                dates = _report_dates(clause)
                for metric, unit, value, years in amounts:
                    bound_dates = dates
                    bound_years = years or default_year
                    if sum(other_metric == metric for other_metric, *_ in amounts) != 1:
                        bound_years = bound_dates = frozenset()
                    facts.add((metric, unit, value, bound_years, bound_dates))
        # Unprojected table cells preserve their original printed scale, but
        # carry no fiscal year without a verified column/header association.
        if "|" in text:
            facts.update((metric, unit, value, frozenset(), frozenset())
                         for metric, unit, value, _ in _amounts(text, evidence=True))
        verified = passage.get("financial_input") or metadata.get("verified_financial_input")
        if verified and verified.get("metric") == "revenue" and verified.get("unit") == "USD millions":
            for amount_key, period_key in (("as_reported", "period_end"),
                                           ("comparative_as_reported", "comparative_period_end")):
                if (amount := verified.get(amount_key)) and (period := verified.get(period_key)):
                    facts.update((metric, unit, value, frozenset(), frozenset({period}))
                                 for metric, unit, value, _ in _amounts(
                                     f"Revenue (USD millions): {amount}", evidence=True))
        by_id[passage["id"]] = (
            facts,
            metadata.get("ticker"),
        )
    checked_amount = False
    for sentence in _SENTENCE.split(answer):
        amounts = set(_amounts(sentence))
        if not amounts:
            continue
        checked_amount = True
        companies = _companies(sentence)
        dates = _report_dates(sentence)
        if require_reporting_period and (not dates or any(not unit for _, unit, _, _ in amounts)):
            return False
        cited = [by_id[int(ref)] for ref in _REFERENCE.findall(sentence)]
        for metric, unit, value, years in amounts:
            if len(years) > 1 or len(dates) > 1 or len(companies) > 1:
                return False
            if not any(
                value == cited_value and (not metric or metric == cited_metric)
                and (not unit or unit == cited_unit)
                and (not years or years == source_years)
                and (not dates or dates == source_dates)
                for source_amounts, ticker in cited
                if not companies or ticker in companies
                for cited_metric, cited_unit, cited_value, source_years, source_dates in source_amounts
            ):
                return False
    return checked_amount or not require_reporting_period
