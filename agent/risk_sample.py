"""Run up to three filing-scoped claim searches for an explicit risk comparison."""

import re
from itertools import product
from time import perf_counter

from agent.query_parser import COMPANY_TICKERS, KNOWN_TICKERS
from agent.risk_comparison import RiskInventory, RiskObservation, RiskScope, compare_risks, enabled
from agent.tool_selection import request_deadline, run_tool_selection

_REQUEST = re.compile(
    r"compare (?P<topic>[a-z][a-z -]{1,49}) disclosures for "
    r"(?P<left>[\w .&'-]+?) in FY(?P<first>\d{4}) (?:and|versus) "
    r"(?P<right>[\w .&'-]+?) in FY(?P<second>\d{4})[?.]?", re.I,
)

_COMBINED = re.compile(
    r"how do (?P<left>[\w .&'-]+?) and (?P<right>[\w .&'-]+?)[’']s risk profiles compare in "
    r"FY(?P<first>\d{4}),? and how has (?P<temporal>[\w .&'-]+?)[’']s risk profile changed "
    r"since FY(?P<second>\d{4})[?.]?", re.I,
)


def _ticker(issuer):
    return COMPANY_TICKERS.get(issuer.lower(), issuer.upper())


def sample_risk_comparison(state, graph, snapshot, trace_id):
    """Return scoped samples without deriving category absence from ranked search."""
    if not enabled():
        return None
    question = state["query"].strip()
    combined = _COMBINED.fullmatch(question)
    match = combined or _REQUEST.fullmatch(question)
    if not match:
        return None

    from rag.coverage import default_index

    tool = "graph_risk_comparison"
    base = {"selected_tool": tool, "status": "NO_EVIDENCE", "evidence": [], "retrieval_attempts": []}
    scopes = []
    snapshot = snapshot or {}
    pairs = [(match["left"], match["first"]), (match["right"], match["second"])]
    if combined:
        if (_ticker(match["temporal"]) != _ticker(match["left"])
                or int(match["second"]) >= int(match["first"])):
            return {**base, "retrieval_limitation": "Specify an earlier fiscal year for the first issuer."}
        pairs = [(match["left"], match["first"]), (match["right"], match["first"]),
                 (match["temporal"], match["second"])]
    for issuer, year in pairs:
        ticker = _ticker(issuer)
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
    topic = None if combined else match["topic"].lower()
    samples = {}

    def retrieve(scope, *, theme, deadline):
        query = f"Find claims about {theme}." if theme else "risk risks uncertainty"
        filters = {"ticker": scope.ticker, "fiscal_year": scope.fiscal_year,
                   "form": "10-K", "accession_number": scope.accession}
        if combined:
            filters["section"] = "part-i-item-1a"
        scoped = {**state, "query": query, "graph_search_topic": theme, "form": None,
                  "filters": filters,
                  "top_k": min(state["top_k"], 5)}
        result = run_tool_selection(scoped, {"graph": graph}, trace_id, route=("graph", "narrative"))
        attempts.extend(result["retrieval_attempts"])
        observations = []
        for item in result["evidence"]:
            m = item["metadata"]
            if m.get("accession_number") != scope.accession or (theme and not re.search(
                rf"\b{re.escape(theme)}\b", item["text"], re.I
            )):
                continue
            observations.append(RiskObservation(theme or "Item 1A risk sample", scope.accession, m["source_url"]))
            samples.setdefault(scope, []).append(item)
            evidence.append(item)
        return RiskInventory(tuple(observations), "", "", complete=False) if observations else None

    deadline = request_deadline.get() or perf_counter() + 20
    token = request_deadline.set(deadline)
    try:
        result = compare_risks(scopes, filing_verified=lambda scope: scope in scopes,
                               retrieve=retrieve, deadline=deadline, theme=topic, combined=bool(combined))
    finally:
        request_deadline.reset(token)
    base["retrieval_attempts"] = attempts
    if result["status"] != "sampled":
        failure = next((a["failure"] for a in attempts if "failure" in a), None)
        if failure or result["status"] == "error":
            return {**base, "status": "ERROR", "retrieval_failure": failure or {"type": "deadline"}}
        return {**base, "retrieval_limitation": "Could not verify cited disclosures for every requested filing."}
    if combined:
        return {**base, "status": "SUCCESS", "used_tool": tool, "evidence": evidence,
                **_combined_answer(scopes, samples)}
    return {**base, "status": "SUCCESS", "used_tool": tool, "evidence": evidence,
            "retrieval_limitation": "These cited topic samples do not establish category counts, absence or changes in prevalence."}

def _combined_answer(scopes, samples):
    peered, peer, prior = scopes

    def label(scope):
        return f"{scope.ticker} FY{scope.fiscal_year}"

    def themes(item):
        return set(item["metadata"].get("risk_themes") or [])

    def overlap(rows):
        current, other, earlier = map(themes, rows)
        peer, temporal = current & other, current & earlier
        return (bool(peer) + bool(temporal), len(peer) + len(temporal))

    # At most five candidates per filing. Prefer excerpts with positively
    # observed shared tags so the comparison is about a comparable topic.
    selected = max(product(*(samples[scope] for scope in scopes)), key=overlap)
    current, other, earlier = map(themes, selected)

    def quote(item):
        words = " ".join(item["text"].split())
        return f'“{words if len(words) <= 350 else words[:350].rsplit(" ", 1)[0] + "…"}”'

    def matched(tags, references):
        if not tags:
            return ""
        text = ", ".join(tag.replace("_", " ") for tag in sorted(tags))
        return f" Both excerpts carry the following graph tags: {text} {references}."

    answer = (
        f"Peer comparison: {label(peered)} discloses {quote(selected[0])} [1]. "
        f"{label(peer)} discloses {quote(selected[1])} [2]."
        f"{matched(current & other, '[1] [2]')}\n\n"
        f"Across years: {label(prior)} discloses {quote(selected[2])} [3]. "
        f"Compare that with the {label(peered)} excerpt above [1]."
        f"{matched(current & earlier, '[1] [3]')} "
        "These are ranked Item 1A samples. They cannot establish changes in prevalence "
        "or show that a theme was added, dropped, or unique to either filer."
    )
    citations = [{**item["metadata"], "evidence_id": index}
                 for index, item in enumerate(selected, 1)]
    return {"answer": answer, "citations": citations}
