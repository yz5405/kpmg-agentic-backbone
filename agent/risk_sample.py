"""Run two filing-scoped claim searches for an explicit risk comparison."""

import re
from time import perf_counter

from agent.query_parser import COMPANY_TICKERS, KNOWN_TICKERS
from agent.risk_comparison import RiskInventory, RiskObservation, RiskScope, compare_risks, enabled
from agent.tool_selection import request_deadline, run_tool_selection

_REQUEST = re.compile(
    r"compare (?P<topic>[a-z][a-z -]{1,49}) disclosures for "
    r"(?P<left>[\w .&'-]+?) in FY(?P<first>\d{4}) (?:and|versus) "
    r"(?P<right>[\w .&'-]+?) in FY(?P<second>\d{4})[?.]?", re.I,
)


def sample_risk_comparison(state, graph, snapshot, trace_id):
    """Return scoped samples without deriving category absence from ranked search."""
    if not enabled() or not (match := _REQUEST.fullmatch(state["query"].strip())):
        return None

    from rag.coverage import default_index

    tool = "graph_risk_comparison"
    base = {"selected_tool": tool, "status": "NO_EVIDENCE", "evidence": [], "retrieval_attempts": []}
    scopes = []
    snapshot = snapshot or {}
    for issuer, year in ((match["left"], match["first"]), (match["right"], match["second"])):
        ticker = COMPANY_TICKERS.get(issuer.lower(), issuer.upper())
        filers = [f for f in snapshot.get("filers", []) if f.get("ticker") == ticker and f.get("cik")]
        if (ticker not in KNOWN_TICKERS or ticker in {"CAH", "INTC"} or not graph
                or not snapshot.get("available") or snapshot.get("stale") or len(filers) != 1):
            return {**base, "retrieval_limitation": "Graph filing coverage is unavailable for one comparison side."}
        accessions = {filing.accession for filing in default_index().by_ticker.get(ticker, ())
                      if filing.form == "10-K" and filing.fiscal_year == int(year)}
        if len(accessions) != 1:
            return {**base, "retrieval_limitation": "Could not resolve exactly one annual filing per side."}
        scopes.append(RiskScope(ticker, int(year), accessions.pop(), str(filers[0]["cik"])))

    attempts, evidence = [], []
    topic = match["topic"].lower()

    def retrieve(scope, *, theme, deadline):
        query = f"Find claims about {theme}."
        scoped = {**state, "query": query, "graph_search_topic": theme, "form": None,
                  "filters": {"ticker": scope.ticker, "fiscal_year": scope.fiscal_year,
                              "form": "10-K", "accession_number": scope.accession},
                  "top_k": min(state["top_k"], 5)}
        result = run_tool_selection(scoped, {"graph": graph}, trace_id, route=("graph", "narrative"))
        attempts.extend(result["retrieval_attempts"])
        observations = []
        for item in result["evidence"]:
            m = item["metadata"]
            if m.get("accession_number") != scope.accession or not re.search(
                rf"\b{re.escape(theme)}\b", item["text"], re.I
            ):
                continue
            observations.append(RiskObservation(theme, scope.accession, m["source_url"]))
            evidence.append(item)
        return RiskInventory(tuple(observations), "", "", complete=False) if observations else None

    deadline = request_deadline.get() or perf_counter() + 20
    token = request_deadline.set(deadline)
    try:
        result = compare_risks(scopes, filing_verified=lambda scope: scope in scopes,
                               retrieve=retrieve, deadline=deadline, theme=topic)
    finally:
        request_deadline.reset(token)
    base["retrieval_attempts"] = attempts
    if result["status"] != "sampled":
        failure = next((a["failure"] for a in attempts if "failure" in a), None)
        if failure or result["status"] == "error":
            return {**base, "status": "ERROR", "retrieval_failure": failure or {"type": "deadline"}}
        return {**base, "retrieval_limitation": "Could not verify cited topic disclosures for both filings."}
    return {**base, "status": "SUCCESS", "used_tool": tool, "evidence": evidence,
            "retrieval_limitation": "These cited topic samples do not establish category counts, absence or changes in prevalence."}
