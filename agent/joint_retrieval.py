"""Coverage-scoped RAG retrieval for the joint integration."""

import os
import re
from itertools import product
from time import perf_counter

from agent.graphrag_coverage import arm_eligibility
from agent.joint_evidence import financial_inputs, is_quarter_cloud_drivers, quarter_cloud_evidence, scope_annual_evidence
from agent.tool_selection import _has_sec_provenance, describe_retrieval_error, is_subsidiary_lookup, needs_fiscal_year, run_tool_selection, select_tool
from agent.query_parser import KNOWN_TICKERS, explicit_period_end, fiscal_scopes, understand_query
from agent.calculator import calculate
from agent.graphrag_usecases import run_usecases
from agent.joined_disclosure import retrieve_joined_disclosure
from agent.risk_sample import sample_risk_comparison
from agent.tools.rag_tool import _to_evidence
from agent.tools.ownership import enabled as ownership_enabled, ownership_request, retrieve_ownership

_POSSESSIVE = re.compile(r"\b([A-Z][\w-]+)[’']s\b")
_LATEST_QUARTER = re.compile(r"\b(?:latest|last|most recent)\s+(?:fiscal\s+)?quarter\b", re.I)
_YOY = re.compile(r"\b(year over year|year-over-year|yoy|by what percentage)\b", re.I)
_DIFFERENCE = re.compile(r"\b(?:difference between|revenue difference|how much (?:more|less|higher|lower))\b", re.I)
_PLAIN_COMPARISON = re.compile(r"^\s*compare\b|\b(?:versus|vs\.?)\s", re.I)
_PAUSED_GRAPH_TICKERS = {"CAH", "INTC"}
_GRAPH_FILING_ABSENT = {"AMZN"}  # Confirmed for the current Neo4j graph only.
_EXHIBIT = re.compile(r"\bexhibit\s+21\b", re.I)


_POSITION = re.compile(
    r"\b(?:cash and cash equivalents|total assets|total liabilities|shareholders['’]? equity|"
    r"outstanding (?:debt|shares)|carrying (?:amount|value)|ownership stake)\b", re.I,
)
_OWNERSHIP_OR_ACCOUNTING = re.compile(r"\b(?:own|ownership|stake|account for|accounted for|equity method)\b", re.I)
_CUTOFF = re.compile(
    r"\b(?:latest|most recent|last available|available|published|filed|known|before|through|since|until|"
    r"timeline|history|compare|between|versus|changed|evolved)\b", re.I,
)
_AS_OF = re.compile(r"\bas of\s+", re.I)


def _position_period_end(question):
    if _CUTOFF.search(question) or len(_AS_OF.findall(question)) != 1:
        return None
    investment_position = re.search(r"\binvestments?\b", question, re.I) and _OWNERSHIP_OR_ACCOUNTING.search(question)
    if _POSITION.search(question) or investment_position:
        return explicit_period_end(_AS_OF.sub("ended ", question, count=1))
    return None


def coverage_plan(state):
    from rag.coverage import check_coverage, default_index, extract_request

    question = state["query"]
    request = extract_request(question)
    rule_companies = request.pop("companies") or []
    years, quarters = fiscal_scopes(question)
    if years:
        request["fiscal_years"] = list(dict.fromkeys([*(request.get("fiscal_years") or []), *years]))
    if quarters:
        request["fiscal_periods"] = list(dict.fromkeys([*(request.get("fiscal_periods") or []), *quarters]))
    if not request.get("period_ends") and (end := explicit_period_end(question) or _position_period_end(question)):
        request["period_ends"] = [end]
    parsed = state["filters"].get("ticker") or []
    parsed = [parsed] if isinstance(parsed, str) else list(parsed)
    # Keep the Agent's company ordering and supplement a dropped or misspelled mention.
    companies = list(dict.fromkeys([*parsed, *rule_companies]))
    if not companies:
        companies = [state["company"]] if state.get("company") else _POSSESSIVE.findall(question)
    latest = not any(request.values()) and bool(_LATEST_QUARTER.search(question))
    if latest:
        request["forms"] = ["10-Q"]
    coverage = check_coverage(companies=companies, **request)
    filters = {}
    subqueries = []
    if coverage["status"] in {"all_hit", "partial"}:
        hits = {}
        for target in coverage["targets"]:
            if target["status"] == "hit":
                hits.setdefault(target["ticker"], set()).update(target["accessions"])
        if latest:
            index = default_index()
            for ticker, accessions in hits.items():
                filing = max(
                    (f for f in index.by_ticker[ticker] if f.accession in accessions),
                    key=lambda f: (f.period_end is not None, f.period_end, f.accession),
                )
                hits[ticker] = {filing.accession}
        filters = {"ticker": list(hits), "accession_number": sorted(set().union(*hits.values()))}
        subqueries = [{
            "query": question, "label": f"ticker={ticker}",
            "filters": {"ticker": ticker, "accession_number": sorted(accessions)},
        } for ticker, accessions in hits.items()]
    return {
        "status": coverage["status"], "targets": coverage["targets"],
        "entities": coverage["entities"], "message": coverage["message"],
        "companies": companies, "periods": request, "filters": filters,
    }, subqueries


def _graph_filters(state, precheck):
    periods = precheck["periods"]
    tickers = list(dict.fromkeys(e["ticker"] for e in precheck["entities"] if e.get("ticker")))
    if precheck["status"] in {"none", "unresolved"} or not tickers:
        parsed = state["filters"].get("ticker")
        tickers = [parsed] if isinstance(parsed, str) else (parsed or [])
        if not tickers and (ticker := understand_query(state["query"])["ticker"]):
            tickers = [ticker]
    filters = {"ticker": tickers[0] if len(tickers) == 1 else tickers} if tickers else {}
    for source, destination in (
        ("fiscal_years", "fiscal_year"), ("fiscal_periods", "fiscal_period"),
        ("forms", "form"), ("period_ends", "reporting_period_end"),
    ):
        values = periods.get(source) or []
        if values:
            filters[destination] = values[0] if len(values) == 1 else values
    return filters


def run_joint_retrieval(state, trace_id, graph_enabled, tools=None, *, legacy_arm=None, graph_corpus=None, coverage_snapshot=None):
    result = _retrieve(state, trace_id, graph_enabled, tools, legacy_arm, graph_corpus, coverage_snapshot)
    if result["status"] != "SUCCESS":
        return result

    trace = result["joint_trace"]
    periods = trace.get("precheck", {}).get("periods", {})
    dimensions = {
        field: periods[key] for key, field in (
            ("fiscal_years", "fiscal_year"), ("fiscal_periods", "fiscal_period"),
            ("period_ends", "reporting_period_end"),
        ) if len(periods.get(key) or []) > 1
    }
    if not dimensions:
        return result

    tickers = list(dict.fromkeys(
        entity["ticker"] for entity in trace["precheck"]["entities"] if entity.get("ticker")
    ))
    if len(tickers) > 1:
        dimensions = {"ticker": tickers, **dimensions}
    derived_fields = {"fiscal_year": "evidence_fiscal_year", "reporting_period_end": "period_end"}
    covered = set()
    for row in result["evidence"]:
        metadata = row["metadata"]
        context = row.get("derived_context", {})
        covered.add(tuple(context.get(derived_fields.get(field), metadata.get(field)) for field in dimensions))
    missing = [dict(zip(dimensions, scope)) for scope in product(*dimensions.values()) if scope not in covered]
    if missing:
        trace["missing_periods"] = missing
        periods_text = "; ".join(
            " ".join(f"FY{value}" if key == "fiscal_year" else str(value) for key, value in scope.items())
            for scope in missing
        )
        notice = f"No verified evidence was found for the requested reporting periods: {periods_text}."
        result["retrieval_limitation"] = " ".join(filter(None, [result.get("retrieval_limitation"), notice]))
    return result


def _retrieve(state, trace_id, graph_enabled, tools, legacy_arm, graph_corpus, coverage_snapshot):
    started = perf_counter()
    result = {
        "status": "NO_EVIDENCE", "evidence": [], "retrieval_attempts": [],
        "joint_trace": {"retrieval_called": False, "n_subqueries": 0, "latency_ms": {},
                        "returned_count": 0, "accepted_count": 0, "candidate_citations": []},
    }
    trace = result["joint_trace"]
    primary_attempt = None
    try:
        graph_snapshot = (coverage_snapshot or {}).get("graph")
        if graph_enabled and ownership_enabled() and (scope := ownership_request(state["query"])):
            reader = (tools or {}).get("ownership")
            ownership = retrieve_ownership(*scope, graph_snapshot, trace_id, state["top_k"], reader=reader)
            attempts = ownership["retrieval_attempts"]
            trace.update(retrieval_called=bool(attempts), backend_attempts=attempts,
                         returned_count=attempts[0].get("returned_count", 0) if attempts else 0,
                         accepted_count=len(ownership["evidence"]))
            return {**result, **ownership}
        if graph_enabled and (aggregate := run_usecases(state["query"], trace_id)) is not None:
            return {**result, **aggregate}
        if graph_enabled and (sample := sample_risk_comparison(
            state, (tools or {}).get("graph"), graph_snapshot, trace_id,
        )):
            trace.update(retrieval_called=bool(sample["retrieval_attempts"]),
                         accepted_count=len(sample["evidence"]))
            return {**result, **sample}
        precheck, subqueries = coverage_plan(state)
        trace["precheck"] = precheck
        trace["latency_ms"]["precheck"] = round((perf_counter() - started) * 1000, 2)
        result["filters"] = precheck["filters"]
        graph_filters = _graph_filters(state, precheck)
        graph_state = {**state, "filters": graph_filters, "form": None, "logs": state.get("logs", [])}
        primary, intent = select_tool(
            state["query"], None if state["question_type"] == "relationship" else state["question_type"], graph_filters,
        )
        if (os.getenv("KPMG_CAPABILITY_ROUTING_ENABLED") == "1" and graph_enabled
                and primary == "vector" and intent == "narrative"
                and re.match(r"^\s*what (?:specific )?(?:risks?|commitments?) did .+? disclose (?:about|regarding)\b", state["query"], re.I)
                and graph_snapshot and arm_eligibility(graph_snapshot, graph_filters.get("ticker"),
                                                       precheck["periods"]) == "verified_filing_coverage"):
            primary = "graph"
        available_graph_tool = (tools or {}).get("graph")
        tickers = graph_filters.get("ticker") or []
        tickers = {tickers} if isinstance(tickers, str) else set(tickers)
        # An operator-provided arm snapshot can supersede the old Amazon
        # exclusion for unscoped questions. Aggregate years and forms in
        # describe_corpus cannot prove an exact filing-period combination.
        amazon_available = (
            tickers == {"AMZN"} and not any(precheck["periods"].values())
            and graph_corpus and not graph_corpus.get("unavailable")
            and graph_corpus.get("corpus_version")
            and any(filer.get("ticker") == "AMZN" and filer.get("cik") == "0001018724"
                    and filer.get("filings", 0) > 0 for filer in graph_corpus.get("filers", []))
        )
        if tickers & _PAUSED_GRAPH_TICKERS:
            trace["graph_coverage_status"] = "paused"
            tools = None
        elif tickers & _GRAPH_FILING_ABSENT and not amazon_available:
            trace["graph_coverage_status"] = "no_filing_coverage"
            tools = {name: tool for name, tool in (tools or {}).items() if name != "graph"}
        elif amazon_available:
            trace["graph_coverage_status"] = "verified_filing_coverage"
            trace["graph_corpus_version"] = graph_corpus["corpus_version"]
        elif tickers and tickers <= KNOWN_TICKERS:
            trace["graph_coverage_status"] = "allowlist_only"
        if coverage_snapshot is not None and graph_enabled and precheck["status"] in {"none", "unresolved"}:
            candidate = graph_filters.get("ticker")
            coverage = {}
            for arm, snapshot in coverage_snapshot.items():
                expected_cik = "0001018724" if candidate == "AMZN" else None
                coverage[arm] = {
                    "status": arm_eligibility(snapshot, candidate, precheck["periods"], expected_cik),
                    **{key: snapshot.get(key) for key in ("loaded_at", "source", "corpus_version")},
                }
            trace["arm_coverage"] = coverage
            if not tickers & _PAUSED_GRAPH_TICKERS:
                tools = {name: tool for name, tool in (tools or {}).items()
                         if name not in coverage or coverage[name]["status"] == "verified_filing_coverage"}
                # The live Graph snapshot supersedes the historical exclusion.
                if (graph_tool := available_graph_tool) and coverage.get("graph", {}).get("status") == "verified_filing_coverage":
                    tools["graph"] = graph_tool
                if "graph" in coverage:
                    trace["graph_coverage_status"] = coverage["graph"]["status"]
        if graph_enabled and (joined := retrieve_joined_disclosure(graph_state, tools, coverage_snapshot, trace_id)):
            attempts = joined["retrieval_attempts"]
            trace.update(retrieval_called=bool(attempts), backend_attempts=attempts,
                         returned_count=sum(a.get("returned_count", 0) for a in attempts),
                         accepted_count=len(joined["evidence"]))
            return {**result, **joined}
        if needs_fiscal_year(graph_filters):
            return {**result, "selected_tool": "clarification",
                    "answer": "Which fiscal year should I use for that quarter?"}
        if intent == "unsupported_relationship":
            return {**result, "retrieval_limitation": "Graph Search supports claim lookup, not relationship traversal."}
        if (precheck["status"] in {"none", "unresolved"} and graph_enabled and tools
                and isinstance(ticker := graph_filters.get("ticker"), str) and ticker in KNOWN_TICKERS
                and intent != "unsupported_calculation" and not _EXHIBIT.search(state["query"])
                and not _YOY.search(state["query"])):
            backend = "structured" if intent == "financial" and "structured" in tools else "graph"
            if backend in tools:
                if backend == "graph" and coverage_snapshot is not None:
                    # For explicit single-topic claim lookups, keep the user
                    # question intact and avoid sending issuer/boilerplate
                    # words into the upstream OR-based full-text search.
                    topic = re.search(
                        r"\b(?:claims?|disclosures?)\b.*?\b(?:about|mentioning|on)\s+([a-z][a-z-]+)\s*[?.]?$",
                        state["query"], re.I,
                    )
                    if topic:
                        graph_state["graph_search_topic"] = topic[1].lower()
                        trace["graph_search_topic"] = graph_state["graph_search_topic"]
                alternate = run_tool_selection(
                    graph_state, {backend: tools[backend]}, trace_id, route=(backend, intent),
                )
                attempt = alternate["retrieval_attempts"][0]
                trace.update(retrieval_called=True, backend_attempts=[attempt],
                             returned_count=attempt.get("returned_count", 0),
                             accepted_count=attempt.get("accepted_count", 0))
                if alternate["status"] == "ERROR":
                    trace["graph_route_outcome"] = alternate["retrieval_failure"]["type"]
                if alternate["status"] == "NO_EVIDENCE":
                    trace["graph_route_outcome"] = "clarify" if attempt["outcome"] == "clarify" else "no_matching_evidence"
                    alternate["answer"] = (
                        "Please clarify which entity or filing you mean."
                        if attempt["outcome"] == "clarify"
                        else precheck["message"] + " GraphRAG found no verified evidence for the request."
                    )
                return {**result, **alternate}
        periods = precheck["periods"]
        rag_first_lookup = (
            primary == "structured" and intent == "financial" and precheck["status"] == "all_hit"
            and len(subqueries) == 1 and len(periods.get("fiscal_years") or []) == 1
            and (periods.get("forms") == ["10-K"] or periods.get("fiscal_periods") == ["FY"])
            and state["question_type"] != "structured_lookup"
            and not re.search(r"\b(?:structured|duckdb|xbrl)\b", state["query"], re.I)
            and not _YOY.search(state["query"])
        )
        if (tools and not rag_first_lookup and precheck["status"] != "partial" and primary in {"graph", "structured"} and primary in tools and graph_filters.get("ticker")
                and not _EXHIBIT.search(state["query"]) and not _YOY.search(state["query"])
                and not is_quarter_cloud_drivers(state["query"])):
            primary_attempt = run_tool_selection(
                graph_state, {primary: tools[primary]}, trace_id, route=(primary, intent),
            )
            attempt = primary_attempt["retrieval_attempts"][0]
            trace["backend_attempts"] = primary_attempt["retrieval_attempts"]
            trace["returned_count"] = attempt.get("returned_count", 0)
            trace["accepted_count"] = attempt.get("accepted_count", 0)
            if (primary_attempt["status"] == "SUCCESS" or not subqueries or is_subsidiary_lookup(state["query"])
                    or attempt.get("failure", {}).get("type") in {"invalid_request", "unsupported_filter"}):
                return {**result, **primary_attempt}
        if precheck["status"] in {"none", "unresolved"}:
            runtime_coverage = trace.get("arm_coverage")
            if runtime_coverage:
                states = {arm["status"] for arm in runtime_coverage.values()}
                if trace.get("graph_coverage_status") == "paused":
                    outcome, notice = "paused", "GraphRAG is paused for this company."
                elif "period_unverified" in states or "coverage_unverified" in states:
                    outcome, notice = "period_unverified", "GraphRAG could not verify coverage for the requested period."
                elif states & {"coverage_unavailable", "coverage_stale"}:
                    outcome = "coverage_stale" if "coverage_stale" in states else "coverage_unavailable"
                    notice = "Current GraphRAG coverage could not be confirmed."
                elif states == {"no_filing_coverage"}:
                    outcome, notice = "no_filing_coverage", "No GraphRAG arm reports coverage for this request."
                else:
                    outcome, notice = "no_eligible_backend", "No eligible GraphRAG retrieval route was available."
                trace["graph_route_outcome"] = outcome
                return {**result, "selected_tool": "direct_reply", "answer": precheck["message"] + " " + notice}
            if graph_enabled and trace.get("graph_coverage_status") == "no_filing_coverage":
                trace["graph_route_outcome"] = "no_filing_coverage"
                return {**result, "selected_tool": "direct_reply",
                        "answer": precheck["message"] + " The current graph does not contain filings for this company."}
            return {**result, "answer": precheck["message"], "selected_tool": "direct_reply"}
        if precheck["status"] == "no_target":
            _, intent = select_tool(state["query"], state["question_type"], {})
            if intent == "unsupported_calculation":
                return {
                    **result, "selected_tool": "direct_reply",
                    "answer": "There is insufficient evidence for a verified cross-company calculation.",
                }
            return {**result, "answer": "Which company should I look up?", "selected_tool": "clarification"}
        if _EXHIBIT.search(state["query"]):
            return {
                **result, "selected_tool": "graph" if graph_enabled else None,
                "retrieval_limitation": "The frozen RAG index excludes exhibits and Graph Search does not count Exhibit 21 subsidiaries.",
            }
        result["selected_tool"] = "vector"
        trace["retrieval_called"] = True
        started = perf_counter()
        if len(subqueries) == 1 and len(precheck["filters"]["accession_number"]) == 1:
            from rag.retrieve import retrieve_with_status

            envelope = retrieve_with_status(
                state["query"], filters=subqueries[0]["filters"], top_k=state["top_k"], trace_id=trace_id,
            )
            envelope = {**envelope, "subqueries": subqueries, "skipped": []}
        else:
            from rag.retrieve import retrieve_multi

            envelope = retrieve_multi(
                state["query"], filters=precheck["filters"], subqueries=subqueries, top_k=state["top_k"],
                trace_id=trace_id,
            )
        trace["latency_ms"]["retrieval"] = round((perf_counter() - started) * 1000, 2)
        trace["n_subqueries"] = len(envelope["subqueries"]) + len(envelope["skipped"])
        trace["subqueries"] = envelope["subqueries"] + envelope["skipped"]
        started = perf_counter()
        rows = [_to_evidence(row) for row in envelope["results"]]
        scoped = {(sq["filters"]["ticker"], a) for sq in subqueries for a in sq["filters"]["accession_number"]}
        accepted = [
            scoped_row for row in rows if _has_sec_provenance(row)
            and (row["metadata"]["ticker"], row["metadata"].get("accession_number")) in scoped
            and row["metadata"].get("chunk_id") and row.get("text", "").strip()
            and (scoped_row := scope_annual_evidence(row, state["query"], precheck["periods"])) is not None
        ]
        trace["returned_count"] = len(rows)
        trace["candidate_citations"] = [
            {k: row["metadata"].get(k) for k in ("ticker", "accession_number", "chunk_id")}
            for row in rows
        ]
        # A relationship label can describe an ordinary SEC disclosure, such as
        # the segment that includes a product. Only explicit traversal wording
        # should suppress otherwise eligible RAG evidence.
        question_type = state["question_type"]
        _, intent = select_tool(
            state["query"], None if question_type == "relationship" else question_type, precheck["filters"],
        )
        query = state["query"]
        difference = len(subqueries) > 1 and _DIFFERENCE.search(query)
        yoy = _YOY.search(query)
        plain_comparison = (len(subqueries) > 1 and _PLAIN_COMPARISON.search(query)
                            and not re.search(r"\b(?:calculate|compute|sum|difference|combined|rank|highest|lowest|growth rate|percentage change)\b", query, re.I))
        periods = precheck["periods"].get("period_ends") or []
        latest_revenue_comparison = (plain_comparison and _LATEST_QUARTER.search(query)
                                     and re.search(r"\brevenue\b", query, re.I))
        if difference or latest_revenue_comparison or yoy or (intent == "unsupported_calculation" and not plain_comparison):
            operation = "difference" if not yoy and (difference or latest_revenue_comparison) else None
            # A growth phrase does not establish the metric, issuer scope, duration,
            # or computation requested. Keep the retrieved evidence without calculating.
            if yoy and accepted:
                result["answer_mode"] = "evidence_only"
            if not yoy:
                accepted = financial_inputs(accepted, state["query"], periods)
            computed = None
            if operation and precheck["status"] == "all_hit":
                computed = calculate(accepted, operation, precheck["filters"]["ticker"])
            if computed:
                trace.update(calculation_status="completed", accepted_count=len(accepted))
                return {**result, **computed, "status": "SUCCESS", "used_tool": "vector",
                        "calculation_status": "completed", "evidence": accepted,
                        "evidence_status": envelope["evidence_status"]}
            result["calculation_status"] = "blocked"
            result["calculation_reason"] = "unsupported_calculation"
            result["retrieval_limitation"] = "A deterministic calculator is required for this question."
        elif intent == "unsupported_relationship":
            accepted = []
            result["retrieval_limitation"] = "A supported graph operation is required for this question."
        elif is_quarter_cloud_drivers(state["query"]):
            accepted = quarter_cloud_evidence(accepted, periods)
        trace["calculation_status"] = result.get("calculation_status", "not_required")
        trace["calculation_reason"] = result.get("calculation_reason")
        fallback = None
        if (rag_first_lookup and tools and "structured" in tools
                and envelope["evidence_status"] in {"weak", "empty"}
                and (coverage_snapshot is None or arm_eligibility(
                    coverage_snapshot.get("structured", {"available": False}),
                    graph_filters["ticker"], precheck["periods"],
                ) == "verified_filing_coverage")):
            fallback = "structured"
        elif (tools and legacy_arm in tools and not rag_first_lookup and intent in {"financial", "narrative"}
                and envelope["evidence_status"] in {"weak", "empty"}):
            fallback = legacy_arm
        elif (tools and "graph" in tools and intent == "narrative"
                and graph_filters.get("ticker")
                and re.search(r"\b(?:competiti\w*|disclosure\w*|risk\w*)\b", state["query"], re.I)
                and (not accepted or envelope["evidence_status"] in {"weak", "empty"})):
            fallback = "graph"
        if fallback and coverage_snapshot is not None:
            arm = coverage_snapshot.get(fallback)
            if arm is not None and (not arm.get("available", True) or arm.get("stale") or arm.get("unavailable")):
                trace["fallback_coverage_status"] = "coverage_stale" if arm.get("stale") else "coverage_unavailable"
                fallback = None
        if (fallback and not primary_attempt
                and not is_quarter_cloud_drivers(state["query"])
                and precheck["status"] != "partial" and not result.get("calculation_status")):
            alternate = run_tool_selection(graph_state, {fallback: tools[fallback]}, trace_id, route=(fallback, intent))
            vector_attempt = {"tool": "vector", "outcome": "accepted" if accepted else "insufficient_evidence",
                              "returned_count": len(rows), "accepted_count": len(accepted),
                              "evidence_status": envelope["evidence_status"],
                              "latency_ms": trace["latency_ms"]["retrieval"]}
            alternate["retrieval_attempts"].insert(0, vector_attempt)
            trace["backend_attempts"] = alternate["retrieval_attempts"]
            if accepted and not alternate["evidence"]:
                alternate.update(evidence=accepted, status="SUCCESS", used_tool="vector",
                                 evidence_status=envelope["evidence_status"], error=None)
            trace["accepted_count"] = len(alternate["evidence"])
            return {**result, **alternate, "selected_tool": "vector", "should_try_graphrag": True,
                    "weak_reasons": envelope["weak_reasons"]}
        trace["accepted_count"] = len(accepted)
        trace["latency_ms"]["evidence_validation"] = round((perf_counter() - started) * 1000, 2)
        return {
            **result, "selected_tool": primary_attempt["selected_tool"] if primary_attempt else "vector",
            "retrieval_failure": primary_attempt.get("retrieval_failure") if primary_attempt else None,
            "should_try_graphrag": bool(primary_attempt), "evidence": accepted, "evidence_status": envelope["evidence_status"],
            "weak_reasons": envelope["weak_reasons"], "used_tool": "vector",
            "status": "SUCCESS" if accepted else "ERROR" if primary_attempt and primary_attempt["status"] == "ERROR" else "NO_EVIDENCE",
            "error": primary_attempt.get("error") if primary_attempt and not accepted else None,
            "retrieval_attempts": (primary_attempt["retrieval_attempts"] if primary_attempt else []) + [{
                "tool": "vector", "outcome": "accepted" if accepted else "insufficient_evidence",
                "returned_count": len(rows), "accepted_count": len(accepted),
                "latency_ms": trace["latency_ms"]["retrieval"], "evidence_status": envelope["evidence_status"],
            }],
        }
    except Exception as exc:
        failure = describe_retrieval_error(exc)
        return {**result, "status": "ERROR", "error": failure["reason"], "retrieval_failure": failure}
