"""Opt-in one-hop ownership evidence from the official direct GraphRAG API."""

import os
import re
from time import perf_counter
from urllib.parse import urlsplit

from agent.graphrag_coverage import arm_eligibility
from agent.query_parser import COMPANY_TICKERS
from agent.tool_selection import describe_retrieval_error, request_deadline

_OWNERSHIP = re.compile(
    r"(?:list|which are) (?:the )?(?P<issuer>[\w .&-]+?)[’']s subsidiaries "
    r"(?:in|for|as of) (?:FY|fiscal year )(?P<year>\d{4})[?.]?", re.I,
)


def ownership_request(question):
    match = _OWNERSHIP.fullmatch(question.strip())
    if match is None:
        return None
    issuer = match["issuer"]
    ticker = COMPANY_TICKERS.get(issuer.lower(), issuer.upper())
    return ticker, int(match["year"])


def _read(ticker, year, timeout):
    from graphrag import graph_backend
    from graphrag.neighbours import neighbours
    from neo4j import Query, READ_ACCESS

    class ReadSession:
        def run(self, statement, **params):
            return session.run(Query(statement, timeout=timeout), **params)

    driver = graph_backend.connect()
    with driver.session(database=graph_backend._database, default_access_mode=READ_ACCESS) as session:
        return neighbours(ticker, relation_types=["OWNS"], depth=1, as_of=str(year), session=ReadSession())


def retrieve_ownership(ticker, year, snapshot, trace_id, top_k, *, reader=None):
    """Return cited reported relationships, with no inferred edges."""
    tool = "graph_neighbours"
    result = {"selected_tool": tool, "status": "NO_EVIDENCE", "evidence": [],
              "filters": {"ticker": ticker, "fiscal_year": year}, "retrieval_attempts": []}
    coverage = arm_eligibility(snapshot or {}, ticker, {"fiscal_years": [year]}) if snapshot else "coverage_unavailable"
    if ticker in {"CAH", "INTC"} or coverage != "verified_filing_coverage":
        return {**result, "retrieval_limitation": "Ownership coverage could not be verified for the requested issuer and year."}

    started = perf_counter()
    deadline = request_deadline.get()
    timeout = min(10, deadline - started) if deadline is not None else 10
    if timeout <= 0:
        raise TimeoutError("No ownership retrieval time remaining")
    try:
        found = (reader or _read)(ticker, year, timeout)
    except Exception as exc:
        failure = describe_retrieval_error(exc)
        return {**result, "status": "ERROR", "retrieval_failure": failure,
                "retrieval_attempts": [{"tool": tool, "outcome": failure["type"]}]}

    entity = found.get("entity") or {}
    cik = str(entity.get("cik") or "")
    expected_cik = next(row["cik"] for row in snapshot["filers"] if row["ticker"] == ticker)
    if entity.get("ticker") != ticker or not cik.isdecimal() or cik.lstrip("0") != str(expected_cik).lstrip("0"):
        return {**result, "retrieval_limitation": "The graph did not resolve the requested issuer."}
    rows = found.get("neighbours") or []
    evidence = []
    for row in rows:
        node = row.get("node") or {}
        if row.get("depth") != 1 or row.get("relation_path") != ["OWNS"] or node.get("label") != "Subsidiary":
            continue
        for edge in row.get("via", []):
            source = edge.get("provenance") or {}
            url = urlsplit(source.get("source_url") or "")
            accession = source.get("accession_number") or ""
            date = source.get("reporting_period_end") or ""
            name = source.get("name_as_filed")
            if (edge.get("relation") != "OWNS" or edge.get("direction") != "out"
                    or not name or not re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession)
                    or date[:4] != str(year) or url.scheme != "https"
                    or url.netloc.lower() not in {"www.sec.gov", "sec.gov"}
                    or not url.path.startswith(f"/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/")):
                continue
            evidence.append({"text": name, "metadata": {
                "ticker": ticker, "cik": cik, "accession_number": accession,
                "source_url": source["source_url"], "reporting_period_end": date,
                "trace_id": trace_id, "retrieval_method": tool, "section": "Exhibit 21",
                "relation_path": row["relation_path"], "relationship_provenance": source,
            }})
            break
    accepted = evidence[:top_k]
    attempt = {"tool": tool, "outcome": "accepted" if accepted else "missing_fact",
               "returned_count": len(rows), "accepted_count": len(accepted),
               "transport": found.get("transport", "python"),
               "graphrag_commit": found.get("graphrag_commit"),
               "fallback_reason": found.get("fallback_reason"),
               "latency_ms": round((perf_counter() - started) * 1000, 2)}
    result.update(evidence=accepted, retrieval_attempts=[attempt])
    if accepted:
        result.update(status="SUCCESS", used_tool=tool)
    if found.get("truncated") or len(rows) > len(accepted):
        result["retrieval_limitation"] = "The cited results are a partial list of reported subsidiaries."
    return result


def enabled():
    return os.getenv("KPMG_GRAPH_OWNERSHIP_ENABLED") == "1"
