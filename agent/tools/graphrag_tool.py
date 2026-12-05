"""Adapt GraphRAG retrieval to Agent evidence."""

import re
from itertools import product

from agent.tools.rag_tool import _to_evidence


def retrieve_structured_evidence(
    query: str,
    filters: dict | None = None,
    top_k: int = 10,
    trace_id: str | None = None,
) -> list[dict]:
    """Call the registered GraphRAG structured backend when fallback runs."""
    from graphrag.backends import structured_search

    return _retrieve_evidence(structured_search, query, filters, top_k, trace_id)


def retrieve_graph_evidence(
    query: str,
    filters: dict | None = None,
    top_k: int = 10,
    trace_id: str | None = None,
) -> list[dict]:
    """Call the registered Neo4j full-text retrieval arm."""
    from graphrag.backends import graph_search

    return _retrieve_evidence(graph_search, query, filters, top_k, trace_id)


def retrieve_graph_response(**request):
    return _retrieve_response("graph", **request)


def retrieve_structured_response(**request):
    return _retrieve_response("structured", **request)


def _retrieve_response(arm, *, mcp=None, python_fallback=False, **request):
    from graphrag import backends, retrieve
    from graphrag.mcp_server import commit
    from agent.tools.graphrag_mcp import MCPUnavailable

    decisions = []

    def search(**scope):
        fallback_reason = None
        if mcp is not None:
            try:
                response = mcp.search(arm, **scope)
            except MCPUnavailable:
                if not python_fallback:
                    raise
                fallback_reason = "mcp_transport_unavailable"
            else:
                decisions.append(response)
                return response["results"] if response["status"] == "answer" else []
        response = retrieve.search(tool=arm, **scope)
        decisions.append({**response, "arm": arm, "graphrag_commit": commit(),
                          "transport": "python", "fallback_reason": fallback_reason})
        return response["results"] if response["status"] == "answer" else []

    evidence = _retrieve_evidence(search, **request)
    return {"evidence": evidence, "decisions": decisions}


def _retrieve_evidence(search, query: str, filters: dict | None, top_k: int, trace_id: str | None) -> list[dict]:
    from graphrag.contract import FilterNotSupportedError

    retrieval_filters = {key: value for key, value in (filters or {}).items() if value is not None}
    if retrieval_filters.keys() - {"ticker", "form", "fiscal_year", "fiscal_period", "reporting_period_end", "section", "accession_number"}:
        raise FilterNotSupportedError("Agent GraphRAG does not support this filter")
    if "section" in retrieval_filters:
        retrieval_filters["section"] = re.sub(r"[\s_-]+", "-", retrieval_filters["section"].strip().lower())
    # Only ticker is documented as list-valued. Preserve all other requested
    # scopes using scalar searches and the same caller trace ID.
    split_keys = [key for key, value in retrieval_filters.items() if key != "ticker" and isinstance(value, list)]
    evidence = []
    for values in product(*(retrieval_filters[key] for key in split_keys)):
        scope = {**retrieval_filters, **dict(zip(split_keys, values))}
        if scope.get("reporting_period_end") and not scope.get("fiscal_year"):
            scope.pop("fiscal_period", None)
        rows = search(query=query, filters=scope, top_k=top_k, trace_id=trace_id)
        for row in rows:
            item = _to_evidence(row)
            for key in split_keys:
                # The backend applies fiscal filters even when its rows omit fiscal labels.
                if key.startswith("fiscal_") and key in scope and item["metadata"].get(key) is None:
                    item["metadata"][key] = scope[key]
            evidence.append(item)
    for item in evidence:
        metadata = item["metadata"]
        if not metadata.get("source_url"):
            citation = _sec_filing_index(metadata)
            if citation is not None:
                metadata["source_url"] = citation
    return evidence


def _sec_filing_index(metadata: dict) -> str | None:
    cik = metadata.get("cik")
    accession = metadata.get("accession_number")
    if not isinstance(cik, str) or not re.fullmatch(r"[0-9]{1,10}", cik) or int(cik) == 0:
        return None
    if not isinstance(accession, str) or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession):
        return None
    directory = accession.replace("-", "")
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{directory}/{accession}-index.htm"
