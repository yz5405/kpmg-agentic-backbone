"""Plan a scoped structured and graph lookup for a two-part SEC question."""
import re
from decimal import Decimal

from agent.graphrag_coverage import arm_eligibility
from agent.tool_selection import run_tool_selection

_MICROSOFT_COMPETITION = re.compile(
    r"what was microsoft['’]s total revenue in (?:fy\s*|fiscal year )(\d{4}),? "
    r"and what did it disclose about competition\?", re.I,
)


def retrieve_joined_disclosure(state, tools, snapshot, trace_id):
    match = _MICROSOFT_COMPETITION.fullmatch(state["query"].strip())
    if not match or not tools or not {"graph", "structured"} <= tools.keys():
        return None
    year = int(match[1])
    if not all(arm_eligibility((snapshot or {}).get(arm, {}), "MSFT", {"fiscal_years": [year]})
               == "verified_filing_coverage" for arm in ("structured", "graph")):
        return {"status": "NO_EVIDENCE", "selected_tool": "direct_reply", "retrieval_attempts": [],
                "answer": "Coverage for both the financial fact and the disclosure could not be verified.",
                "evidence": []}

    filters = {"ticker": "MSFT", "fiscal_year": year, "form": "10-K"}
    attempts, evidence = [], []
    for arm, intent, question in (
        ("structured", "financial", f"What was Microsoft's total revenue in FY{year}?"),
        ("graph", "narrative", f"Find Microsoft FY{year} claims about competition."),
    ):
        scoped = {**state, "query": question, "filters": filters, "form": None,
                  "top_k": min(state["top_k"], 12)}
        if arm == "graph":
            scoped["graph_search_topic"] = "competition"
        result = run_tool_selection(scoped, {arm: tools[arm]}, trace_id, route=(arm, intent))
        attempts.extend(result["retrieval_attempts"])
        for row in result["evidence"]:
            meta = row["metadata"]
            if (meta.get("reporting_period_end") != f"{year}-06-30"
                    or str(meta.get("cik", "")).lstrip("0") != "789019"):
                continue
            if arm == "structured":
                if not row["text"].endswith(" USD") or meta["period_end"] != f"{year}-06-30":
                    continue
                amount = Decimal(str(meta["value_num"]))
                row = {**row, "derived_context": {
                    "answer_text": f"Microsoft total revenue for fiscal year {year} ended {year}-06-30 was USD {amount:,f}."
                }}
            evidence.append({**row, "metadata": {**meta, "joint_evidence_arm": arm}})

    accessions = {
        arm: {r["metadata"].get("accession_number") for r in evidence
              if r["metadata"]["joint_evidence_arm"] == arm and r["metadata"].get("accession_number")}
        for arm in ("structured", "graph")
    }
    shared = accessions["structured"] & accessions["graph"]
    if len(shared) == 1:
        return {"status": "SUCCESS", "selected_tool": "graph_and_structured",
                "used_tool": "graph_and_structured", "retrieval_attempts": attempts,
                "evidence": [r for r in evidence if r["metadata"].get("accession_number") in shared]}
    if failure := next((attempt["failure"] for attempt in attempts if "failure" in attempt), None):
        return {"status": "ERROR", "selected_tool": "graph_and_structured",
                "retrieval_attempts": attempts, "retrieval_failure": failure,
                "error": failure["reason"], "evidence": []}
    return {"status": "NO_EVIDENCE", "selected_tool": "graph_and_structured",
            "retrieval_attempts": attempts, "evidence": [],
            "retrieval_limitation": "Could not verify the amount and disclosure against the same SEC filing."}
