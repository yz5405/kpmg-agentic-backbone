"""Opt-in, bounded dispatch to GraphRAG's filing-level aggregates."""

import os
import re
from time import perf_counter

from agent.risk_sample import _COMBINED, _ticker
from agent.tool_selection import _has_sec_provenance, describe_retrieval_error, request_deadline
from agent.tools.rag_tool import _to_evidence

_ISSUER = r"([\w .&'’-]+?)"
_PEER = re.compile(rf"Compare primary risk themes for {_ISSUER} and {_ISSUER} in FY(\d{{4}})[?.]?", re.I)
_CHANGE = re.compile(rf"Compare primary risk changes for {_ISSUER} from FY(\d{{4}}) to FY(\d{{4}})[?.]?", re.I)
_REL = re.compile(rf"Show shared external relationships for {_ISSUER} and {_ISSUER} in FY(\d{{4}})[?.]?", re.I)
_MA = re.compile(rf"Show the acquisition and divestiture timeline for {_ISSUER}[?.]?", re.I)

_AI_HISTORY = re.compile(rf"When did {_ISSUER} first list artificial intelligence as a risk, and how has its disclosure evolved over time[?.]?", re.I)
_NAMING_HISTORY = re.compile(rf"When did {_ISSUER} stop naming {_ISSUER} and {_ISSUER} in its annual filings[?.]?", re.I)


def plan(question):
    question = question.strip()
    if m := _COMBINED.fullmatch(question):
        if _ticker(m["temporal"]) != _ticker(m["left"]) or int(m["second"]) >= int(m["first"]):
            return []
        return [("risk_compare", {"tickers": [_ticker(m["left"]), _ticker(m["right"])],
                                  "fiscal_year": int(m["first"]), "mode": "emphasis"}),
                ("risk_change", {"ticker": _ticker(m["left"]),
                                 "fiscal_years": [int(m["second"]), int(m["first"])], "mode": "emphasis"})]
    if m := _PEER.fullmatch(question):
        return [("risk_compare", {"tickers": [_ticker(m[1]), _ticker(m[2])],
                                  "fiscal_year": int(m[3]), "mode": "emphasis"})]
    if m := _CHANGE.fullmatch(question):
        if int(m[2]) >= int(m[3]):
            return []
        return [("risk_change", {"ticker": _ticker(m[1]), "fiscal_years": [int(m[2]), int(m[3])],
                                 "mode": "emphasis"})]
    if m := _REL.fullmatch(question):
        return [("relationships", {"tickers": [_ticker(m[1]), _ticker(m[2])],
                                    "fiscal_year": int(m[3]), "kind": "all"})]
    if m := _AI_HISTORY.fullmatch(question):
        return [("risk_change", {"ticker": _ticker(m[1]), "mode": "coverage",
                                 "themes": ["artificial_intelligence"]})]
    if m := _NAMING_HISTORY.fullmatch(question):
        names = [m[2], m[3]]
        if any(name.casefold() == "google" for name in names):
            names.append("Alphabet")
        return [("relationships", {"tickers": [_ticker(m[1])], "kind": "counterparties",
                                    "names": names})]
    if m := _MA.fullmatch(question):
        return [("ma_timeline", {"tickers": [_ticker(m[1])]})]
    return None


def _call(tool, params, trace_id, deadline):
    from graphrag import backends, graph_backend
    from neo4j import Query, READ_ACCESS

    class BoundedSession:
        def run(self, statement, **params):
            remaining = deadline - perf_counter()
            if remaining <= 0:
                raise TimeoutError("Graph aggregate deadline exceeded")
            return session.run(Query(statement, timeout=min(remaining, 10)), **params)

    driver = graph_backend.connect()
    with driver.session(database=graph_backend._database, default_access_mode=READ_ACCESS) as session:
        return getattr(backends, tool)(**params, trace_id=trace_id, session=BoundedSession())


def _render(envelope):
    tool, summary = envelope["tool"], envelope["summary"]
    if tool == "risk_compare":
        only = "; ".join(f'{ticker}: {", ".join(themes) or "none"}' for ticker, themes in summary["only"].items())
        shared = ", ".join(summary["shared"]) or "none"
        return (f'{len(summary["shared"])} shared primary risk themes: {shared}. '
                f"Primary themes specific to one filer in this comparison: {only}.")
    if tool == "risk_change":
        if envelope["params"].get("themes") == ["artificial_intelligence"]:
            group = next((g for g in envelope["groups"] if g["theme"] == "artificial_intelligence"), None)
            if group:
                counts = ", ".join(f"FY{year}: {count}" for year, count in group["counts"].items())
                return (f'AI was first listed as a risk theme in FY{group["first_listed"]} in the loaded annual filings. '
                        f'Risk-factor counts by fiscal year: {counts}.')
        parts = [f'{label.replace("_", " ").title()}: '
                 + (", ".join(f"{theme} ({value})" for theme, value in summary[label].items()) or "none")
                 for label in ("appeared", "disappeared", "grew", "shrank", "label_only")]
        return "Risk change between the requested filings. " + ". ".join(parts) + "."
    if tool == "relationships":
        if envelope["params"].get("names"):
            ticker = envelope["params"]["tickers"][0]
            stopped = set(summary.get("stopped_naming", {}).get(ticker, []))
            mentions = [f'{g["name"]} (FY{g["companies"][ticker]["last_fy"]})'
                        for g in envelope["groups"] if g["name"] in stopped and ticker in g["companies"]]
            return ("Last named in the loaded annual filings: " + "; ".join(mentions) +
                    ". Filing mentions do not establish when a business relationship ended."
                    if mentions else "No ended naming history was verified in the returned groups.")
        shared = ", ".join(summary["shared"]) or "none in the extracted scope"
        regulators = ", ".join(row[0] for row in summary["regulators_by_specificity"][:5])
        limit = f' Evidence groups returned: {summary["groups_returned"]} of {summary["n_entities"]} entities.'
        return f"Shared disclosed external counterparties: {shared}." + (
            f" Sample regulators by specificity: {regulators}." if regulators else "") + limit
    deals = [f'{item["target"]} (first named in FY{item["first_fy"]}, {", ".join(item["types"])})'
             for items in summary["timeline"].values() for item in items]
    return "Filing-mention timeline: " + ("; ".join(deals) if deals else "No cited deals found.") + "."


def run_usecases(question, trace_id):
    if os.getenv("KPMG_GRAPHRAG_USECASES_ENABLED") != "1" or (steps := plan(question)) is None:
        return None
    base = {"status": "NO_EVIDENCE", "selected_tool": "graph_usecases", "evidence": [],
            "retrieval_attempts": [], "joint_trace": {"usecase_results": [], "retrieval_called": False}}
    if not steps:
        return {**base, "answer": "Please specify two distinct fiscal years for the same issuer."}
    deadline = request_deadline.get() or perf_counter() + 25
    all_evidence = {}
    for tool, params in steps:
        start = perf_counter()
        if not all(re.fullmatch("[A-Z]{1,6}", t) and t not in {"CAH", "INTC"}
                   for t in (params.get("tickers") or [params["ticker"]])):
            return {**base, "answer": "Please specify a supported issuer or ticker."}
        if len(set(params.get("tickers", []))) != len(params.get("tickers", [])):
            return {**base, "answer": "Please specify two different issuers."}
        base["joint_trace"]["retrieval_called"] = True
        try:
            if start >= deadline:
                raise TimeoutError("Graph aggregate deadline exceeded")
            envelope = _call(tool, params, trace_id, deadline)
            if perf_counter() >= deadline:
                raise TimeoutError("Graph aggregate deadline exceeded")
            base["joint_trace"]["usecase_results"].append(envelope)
            base["retrieval_attempts"].append({"tool": tool, "outcome": envelope["status"],
                                               "reason": envelope["reason"], "latency_ms": (perf_counter()-start)*1000})
            if envelope["status"] != "answer" or not envelope["complete"] or envelope["summary"].get("missing_year"):
                return {**base, "answer": "The graph could not verify the full requested scope. "
                                          + str(envelope["reason"] or "Incomplete filing coverage.")}
            if tool == "risk_change" and params.get("fiscal_years") and sorted(envelope["summary"]["years"]) != params["fiscal_years"]:
                return {**base, "answer": "The graph could not verify both requested fiscal years."}
            has_evidence = False
            for group in envelope["groups"]:
                for raw in group["evidence"]:
                    row = _to_evidence(raw)
                    m = row["metadata"]
                    if (not _has_sec_provenance(row) or m.get("retrieval_method") != "neo4j_usecase_aggregate"
                            or m.get("ticker") not in (params.get("tickers") or [params["ticker"]])
                            or m.get("trace_id") != trace_id):
                        return {**base, "answer": "The aggregate evidence could not be verified."}
                    has_evidence = True
                    all_evidence.setdefault((m.get("accession_number"), m.get("claim_id")), row)
            if not has_evidence:
                return {**base, "answer": "The graph returned no cited evidence for one requested aggregate."}
        except Exception as exc:
            failure = describe_retrieval_error(exc)
            base["retrieval_attempts"].append({"tool": tool, "outcome": "failed", "failure": failure})
            return {**base, "status": "ERROR", "retrieval_failure": failure,
                    "answer": "The graph aggregate could not be completed."}
    if not all_evidence:
        return {**base, "answer": "The graph returned no cited evidence for this scope."}

    envelopes = base["joint_trace"]["usecase_results"]
    citations = {}
    for row in all_evidence.values():
        m = row["metadata"]
        citations.setdefault(m["source_url"], m)
    notes = dict.fromkeys(note for envelope in envelopes for note in envelope["notes"])
    return {**base, "status": "SUCCESS", "used_tool": "graph_usecases", "evidence": list(all_evidence.values()),
            "answer": "\n\n".join([*map(_render, envelopes), *notes]),
            "citations": list(citations.values())}
