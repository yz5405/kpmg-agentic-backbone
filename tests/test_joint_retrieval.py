import sys
from types import ModuleType
from unittest.mock import Mock

import pytest

from agent.joint_retrieval import run_joint_retrieval


@pytest.fixture
def rag_interfaces(monkeypatch):
    coverage = ModuleType("rag.coverage")
    coverage.extract_request = Mock(return_value={
        "companies": ["Apple"], "period_ends": ["2026-03-31"], "fiscal_periods": None,
    })
    coverage.default_index = Mock()
    coverage.check_coverage = Mock()
    retrieve = ModuleType("rag.retrieve")
    retrieve.retrieve_multi = Mock()
    retrieve.retrieve_with_status = retrieve.retrieve_multi
    monkeypatch.setitem(sys.modules, "rag.coverage", coverage)
    monkeypatch.setitem(sys.modules, "rag.retrieve", retrieve)
    return coverage, retrieve.retrieve_multi


def state(question="Compare Microsoft's and Apple's revenue"):
    return {"query": question, "filters": {"ticker": "MSFT", "fiscal_period": "Q1"},
            "question_type": "comparison", "top_k": 15}


@pytest.mark.parametrize("status", ["none", "unresolved", "no_target"])
def test_short_circuits_without_retrieval(rag_interfaces, status):
    coverage, search = rag_interfaces
    coverage.check_coverage.return_value = {
        "status": status, "targets": [], "entities": [], "message": "Coverage message",
    }
    result = run_joint_retrieval(state(), "short", False)
    assert result["answer"] and not result["joint_trace"]["retrieval_called"]
    search.assert_not_called()


def test_periods_from_rules_and_two_tickers_scoped_by_accession(rag_interfaces):
    coverage, search = rag_interfaces
    coverage.check_coverage.return_value = {
        "status": "all_hit", "entities": [], "message": "ok",
        "targets": [
            {"ticker": "MSFT", "status": "hit", "accessions": ["0001193125-26-191507"]},
            {"ticker": "AAPL", "status": "hit", "accessions": ["0000320193-26-000013"]},
        ],
    }
    search.return_value = {"results": [], "subqueries": [{}, {}], "skipped": [],
                           "evidence_status": "empty", "weak_reasons": []}
    result = run_joint_retrieval(state(), "multi", True)
    assert coverage.check_coverage.call_args.kwargs == {
        "companies": ["MSFT", "Apple"], "period_ends": ["2026-03-31"], "fiscal_periods": None,
    }
    request = search.call_args.kwargs
    assert request["trace_id"] == "multi"
    assert request["filters"]["ticker"] == ["MSFT", "AAPL"]
    assert [item["filters"] for item in request["subqueries"]] == [
        {"ticker": "MSFT", "accession_number": ["0001193125-26-191507"]},
        {"ticker": "AAPL", "accession_number": ["0000320193-26-000013"]},
    ]
    assert result["joint_trace"]["n_subqueries"] == 2


@pytest.mark.parametrize("graph_enabled", [False, True])
def test_narrative_accepts_only_provenance_scoped_evidence(rag_interfaces, graph_enabled):
    coverage, search = rag_interfaces
    accession = "0001193125-26-191507"
    coverage.check_coverage.return_value = {
        "status": "partial", "entities": [], "message": "Apple filing unavailable",
        "targets": [{"ticker": "MSFT", "status": "hit", "accessions": [accession]},
                    {"ticker": "AAPL", "status": "miss", "accessions": []}],
    }
    source = {
        "ticker": "MSFT", "form": "10-Q", "accession_number": accession, "chunk_id": "c1",
        "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526191507/test.htm",
        "metadata": {}, "text": "A segment disclosure in MD&A.",
    }
    search.return_value = {"results": [source, {**source, "ticker": "AAPL"}], "subqueries": [{}],
                           "skipped": [], "evidence_status": "ok", "weak_reasons": []}
    request = {**state("Which Microsoft segment includes LinkedIn?"), "question_type": "relationship"}
    result = run_joint_retrieval(request, "narrative", graph_enabled)
    assert result["status"] == "SUCCESS"
    assert result["joint_trace"]["accepted_count"] == 1
    assert result["filters"]["ticker"] == ["MSFT"]


def test_joint_lexical_graph_attempt_precedes_rag(rag_interfaces):
    coverage, vector = rag_interfaces
    coverage.check_coverage.return_value = {
        "status": "all_hit", "entities": [{"ticker": "MSFT"}], "message": "ok",
        "targets": [{"ticker": "MSFT", "status": "hit", "accessions": ["0001193125-26-191507"]}],
    }
    graph = Mock(return_value=[{"text": "A competition disclosure", "metadata": {
        "ticker": "MSFT", "form": "10-Q", "reporting_period_end": "2026-03-31",
        "accession_number": "0001193125-26-191507", "section_id": "s1",
        "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526191507/msft.htm",
    }}])
    result = run_joint_retrieval(state("Find Microsoft claims about competition"), "graph", True, {"graph": graph})
    assert result["used_tool"] == "graph"
    graph.assert_called_once()
    vector.assert_not_called()


def test_joint_quarter_without_year_clarifies(rag_interfaces):
    coverage, vector = rag_interfaces
    coverage.extract_request.return_value = {"companies": [], "fiscal_periods": ["Q3"], "fiscal_years": None}
    coverage.check_coverage.return_value = {"status": "none", "entities": [{"ticker": "MSFT"}],
                                           "targets": [], "message": "none"}
    graph = Mock()
    result = run_joint_retrieval(state("What was Microsoft revenue in Q3?"), "quarter", True, {"graph": graph})
    assert result["selected_tool"] == "clarification"
    assert "fiscal year" in result["answer"]
    vector.assert_not_called()
    graph.assert_not_called()

@pytest.mark.parametrize("ticker,alias", [
    ("AAPL", "Apple"), ("CASY", "Casey's"), ("MCK", "McKesson"), ("MDT", "Medtronic"),
    ("MSFT", "Microsoft"), ("MU", "Micron"), ("NKE", "Nike"), ("NTAP", "NetApp"),
    ("PH", "Parker Hannifin"), ("TTWO", "Take-Two"), ("GOOGL", "Google"),
    ("AMZN", "Amazon"), ("WMT", "Wal-Mart"), ("INTC", "Intel"),
    ("CAH", "Cardinal Health"), ("WDC", "Western Digital"),
])
@pytest.mark.parametrize("status", ["none", "unresolved"])
def test_contract_graph_fallback(rag_interfaces, ticker, alias, status):
    coverage, vector = rag_interfaces
    coverage.check_coverage.return_value = {
        "status": status, "targets": [], "entities": [], "message": "Unavailable in RAG.",
    }
    graph = Mock(return_value=[])
    request = {**state(f"Describe {alias} risks"), "filters": {}, "question_type": None}
    result = run_joint_retrieval(request, "coverage", True, {"graph": graph})
    if ticker in {"CAH", "INTC", "AMZN"}:
        graph.assert_not_called()
        assert not result["joint_trace"]["retrieval_called"]
        assert result["joint_trace"]["graph_coverage_status"] == (
            "no_filing_coverage" if ticker == "AMZN" else "paused")
        return
    graph.assert_called_once()
    assert result["joint_trace"]["graph_route_outcome"] == "no_matching_evidence"
    assert graph.call_args.kwargs["filters"]["ticker"] == ticker
    assert result["joint_trace"]["retrieval_called"]
    assert result["status"] == "NO_EVIDENCE"
    vector.assert_not_called()


def test_bare_cardinal_does_not_resolve_to_cah():
    from agent.query_parser import understand_query

    assert understand_query("Describe Cardinal risks")["ticker"] is None


def test_contract_calculator():
    from agent.calculator import calculate

    fact = {"metric": "revenue", "scope": "consolidated", "unit": "USD millions",
            "duration_months": 3, "period_end": "2026-03-31", "comparative_period_end": "2025-03-31",
            "as_reported": "82,886", "comparative_as_reported": "70,066"}
    row = {"text": "Revenue | 82,886 | 70,066", "metadata": {
        "ticker": "MSFT", "chunk_id": "example", "verified_financial_input": fact,
    }}
    assert calculate([row], "yoy", ["MSFT"]) is None
    assert calculate([{**row, "text": "wrong"}], "yoy", ["MSFT"]) is None
    apple = {**row, "metadata": {**row["metadata"], "ticker": "AAPL",
                                "verified_financial_input": {**fact, "period_end": "2026-06-27"}}}
    answer = calculate([row, apple], "difference", ["MSFT", "AAPL"])["answer"]
    assert "2026-03-31" in answer and "2026-06-27" in answer
    apple["metadata"]["verified_financial_input"]["unit"] = "USD thousands"
    assert calculate([row, apple], "difference", ["MSFT", "AAPL"]) is None


@pytest.mark.parametrize("filing_year,header,accepted", [
    (2023, "", True),
    (2024, "| | Year ended June 30, 2024 | Year ended June 30, 2023 |", True),
    (2024, "", False),
    (2024, "| | Three months ended June 30, 2024 | Three months ended June 30, 2023 |", False),
])
def test_annual_evidence_requires_explicit_comparative_header(filing_year, header, accepted):
    from agent.joint_evidence import scope_annual_evidence

    row = {"metadata": {"form": "10-K", "fiscal_year": filing_year, "is_table": True,
                        "reporting_period_end": f"{filing_year}-06-30"},
           "text": f"(In millions)\n{header}\n| Total Revenue | $100 | $90 |"}
    scoped = scope_annual_evidence(row, "What was revenue in fiscal year 2023?",
                                  {"forms": ["10-K"], "fiscal_years": [2023]})
    assert (scoped is not None) == accepted
    if scoped:
        assert scoped["text"] == row["text"]
        assert scoped["metadata"]["fiscal_year"] == filing_year
        if filing_year == 2024:
            assert scoped["derived_context"]["period_end"] == "2023-06-30"
            assert scoped["derived_context"]["as_reported"] == "$90"
            assert "$100" not in scoped["derived_context"]["answer_text"]


def test_allowed_graph_backend_failure_is_not_coverage(rag_interfaces):
    coverage, _ = rag_interfaces
    coverage.check_coverage.return_value = {
        "status": "unresolved", "targets": [], "entities": [], "message": "Unavailable in RAG.",
    }
    request = {**state("Describe Alphabet risks"), "filters": {}, "question_type": None}
    graph = Mock(side_effect=ConnectionError)
    result = run_joint_retrieval(request, "unavailable", True, {"graph": graph})
    assert result["joint_trace"]["graph_coverage_status"] == "allowlist_only"
    assert result["joint_trace"]["graph_route_outcome"] == "backend_unavailable"


def test_graph_filters_preserve_multiple_fiscal_years():
    from agent.joint_retrieval import _graph_filters

    filters = _graph_filters(state(), {"status": "all_hit", "entities": [{"ticker": "MSFT"}, {"ticker": "AAPL"}],
                                       "periods": {"fiscal_years": [2024, 2025], "fiscal_periods": ["Q3"]}})
    assert filters == {"ticker": ["MSFT", "AAPL"], "fiscal_year": [2024, 2025], "fiscal_period": "Q3"}


@pytest.mark.parametrize("graph_reply", [
    [], ConnectionError(), {"evidence": [], "decisions": [{
        "status": "abstain", "reason": "missing_fact", "request_id": "no-fact", "results": [],
    }]},
])
def test_failed_graph_fallback_preserves_accepted_vector(rag_interfaces, graph_reply):
    coverage, vector = rag_interfaces
    accession = "0001193125-26-191507"
    coverage.check_coverage.return_value = {
        "status": "all_hit", "targets": [{"ticker": "MSFT", "status": "hit", "accessions": [accession]}],
        "entities": [{"ticker": "MSFT"}], "message": "ok",
    }
    vector.return_value = {"results": [{
        "text": "The filing describes competition risks.", "metadata": {}, "ticker": "MSFT",
        "form": "10-Q", "accession_number": accession, "chunk_id": "c1",
        "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526191507/sec.htm",
    }], "evidence_status": "weak", "weak_reasons": ["sparse"]}
    graph = Mock(side_effect=graph_reply if isinstance(graph_reply, Exception) else None,
                 return_value=graph_reply)
    result = run_joint_retrieval({**state("Explain Microsoft competition risks"), "question_type": None},
                                 "fallback", True, {"graph": graph})
    graph.assert_called_once()
    assert result["status"] == "SUCCESS" and result["used_tool"] == "vector"
    assert result["evidence"][0]["metadata"]["chunk_id"] == "c1"
    assert result["joint_trace"]["accepted_count"] == 1


def test_coverage_enabled_forwards_legacy_graph_arm(monkeypatch):
    from agent import integration

    monkeypatch.setenv("KPMG_RAG_BACKEND", "real")
    monkeypatch.setenv("KPMG_COVERAGE_PRECHECK", "1")
    monkeypatch.setenv("KPMG_GRAPHRAG_ENABLED", "1")
    graph = Mock(return_value=[])
    runner = Mock(return_value={"logs": []})
    monkeypatch.setattr(integration, "run_graph_agent", runner)
    integration.run_integrated_agent("search", graphrag_retriever=graph, fallback_tool="graph", trace_id="test")
    joint = runner.call_args.kwargs["joint_retrieval"]
    joint.keywords["tools"]["graph"](query="search", filters={}, top_k=15, trace_id="test")
    graph.assert_called_once_with(query="search", filters={}, top_k=15)


def test_graph_adapter_splits_years_retains_tickers_and_normalizes_section(monkeypatch):
    from agent.tools.graphrag_tool import _retrieve_evidence

    contract = ModuleType("graphrag.contract")
    contract.FilterNotSupportedError = ValueError
    monkeypatch.setitem(sys.modules, "graphrag.contract", contract)
    search = Mock(return_value=[])
    _retrieve_evidence(search, "disclosures", {"ticker": ["MSFT", "AAPL"],
                       "fiscal_year": [2025, 2026], "fiscal_period": "Q3",
                       "section": "Part I Item 1A"}, 15, "scope")
    requests = [call.kwargs for call in search.call_args_list]
    assert [item["filters"]["fiscal_year"] for item in requests] == [2025, 2026]
    assert all(item["filters"]["ticker"] == ["MSFT", "AAPL"] and
               item["filters"]["fiscal_period"] == "Q3" and
               item["filters"]["section"] == "part-i-item-1a" and
               item["trace_id"] == "scope" for item in requests)


def test_explicit_calendar_date_routes_structured_without_inferred_fiscal_year():
    from agent.query_parser import explicit_period_end
    from agent.tool_selection import select_tool

    query = "What was Apple's revenue for the three months ended March 31, 2026?"
    filters = {"ticker": "AAPL", "reporting_period_end": explicit_period_end(query)}
    assert filters["reporting_period_end"] == "2026-03-31"
    assert select_tool(query, None, filters) == ("structured", "financial")


@pytest.fixture
def joint_api(monkeypatch, rag_interfaces):
    from fastapi.testclient import TestClient
    from api import main

    for key, value in {
        "KPMG_RAG_BACKEND": "real", "KPMG_COVERAGE_PRECHECK": "1",
        "KPMG_GRAPHRAG_ENABLED": "1", "KPMG_TOOL_SELECTION": "legacy",
        "KPMG_ANSWER_ENABLED": "0", "KPMG_QUERY_LLM_ENABLED": "0",
    }.items():
        monkeypatch.setenv(key, value)
    coverage, vector = rag_interfaces
    coverage.extract_request.return_value = {"companies": ["Microsoft"]}
    coverage.check_coverage.return_value = {
        "status": "all_hit", "targets": [
            {"ticker": "MSFT", "status": "hit", "accessions": ["0001193125-26-191507"]},
        ],
        "entities": [{"ticker": "MSFT"}], "message": "ok",
    }
    vector.return_value = {"results": [], "evidence_status": "empty", "weak_reasons": []}
    return main, TestClient(main.app), coverage


@pytest.mark.parametrize("arm", ["graph", "structured"])
def test_joint_api_runs_configured_legacy_fallback(joint_api, monkeypatch, arm):
    main, client, _ = joint_api
    monkeypatch.setenv("KPMG_GRAPHRAG_ARM", arm)
    backend = Mock(return_value=[])
    monkeypatch.setattr(main, f"retrieve_{arm}_evidence", backend)

    response = client.post("/query", json={"query": "Explain Microsoft business strategy", "trace_id": "legacy"})

    assert response.status_code == 200
    backend.assert_called_once()
    assert backend.call_args.kwargs["trace_id"] == "legacy"
    result = response.json()
    assert result["status"] == "NO_EVIDENCE"
    assert [attempt["tool"] for attempt in result["retrieval_attempts"]] == ["vector", arm]


@pytest.mark.parametrize("years, missing", [([2025], [{"fiscal_year": 2024}]), ([2024, 2025], [])])
def test_joint_api_discloses_missing_reporting_periods(joint_api, monkeypatch, years, missing):
    main, client, coverage = joint_api
    monkeypatch.setenv("KPMG_GRAPHRAG_ARM", "graph")
    coverage.extract_request.return_value["fiscal_years"] = [2024, 2025]
    backend = Mock(return_value=[
        {"text": f"Competition disclosure for FY{year}", "metadata": {
            "ticker": "MSFT", "fiscal_year": year, "form": "10-K", "section_id": f"s{year}",
            "accession_number": "0001193125-26-191507",
            "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526191507/sec.htm",
        }}
        for year in years
    ])
    monkeypatch.setattr(main, "retrieve_graph_evidence", backend)

    response = client.post("/query", json={
        "query": "What disclosures about competition did Microsoft publish in FY2024 and FY2025?",
    })

    assert response.status_code == 200
    assert backend.call_args.kwargs["filters"]["fiscal_year"] == [2024, 2025]
    result = response.json()
    assert result["status"] == "SUCCESS"
    assert len(result["evidence"]) == len(years)
    assert result["joint_trace"].get("missing_periods", []) == missing
    if missing:
        assert "FY2024" in result["retrieval_limitation"]
    else:
        assert result["retrieval_limitation"] is None


def test_joint_api_checks_each_company_and_year(joint_api, monkeypatch):
    main, client, coverage = joint_api
    monkeypatch.setenv("KPMG_GRAPHRAG_ARM", "graph")
    coverage.extract_request.return_value = {"companies": ["Microsoft", "Apple"], "fiscal_years": [2024, 2025]}
    coverage.check_coverage.return_value["entities"].append({"ticker": "AAPL"})
    backend = Mock(return_value=[
        {"text": "Competition disclosure", "metadata": {
            "ticker": ticker, "fiscal_year": year, "form": "10-K", "section_id": "risk",
            "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526191507/sec.htm",
        }}
        for ticker, year in [("MSFT", 2024), ("AAPL", 2025)]
    ])
    monkeypatch.setattr(main, "retrieve_graph_evidence", backend)
    response = client.post("/query", json={
        "query": "What disclosures about competition did Microsoft and Apple publish in FY2024 and FY2025?",
    })
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "SUCCESS" and len(result["evidence"]) == 2
    assert result["joint_trace"]["missing_periods"] == [
        {"ticker": "MSFT", "fiscal_year": 2025}, {"ticker": "AAPL", "fiscal_year": 2024},
    ]
    assert "MSFT FY2025; AAPL FY2024" in result["retrieval_limitation"]


@pytest.mark.parametrize("query,expected", [
    ("Compare Microsoft and Apple revenue.", None),
    ("What was the difference between Microsoft and Apple revenue?", "completed"),
])
def test_joint_comparison_only_calculates_explicit_difference(rag_interfaces, query, expected):
    from tests.test_joint_review import META, TABLE

    coverage, vector = rag_interfaces
    records = [
        ("MSFT", "0001193125-26-191507", "789019", TABLE),
        ("AAPL", "0000320193-26-000013", "320193", TABLE.replace("$82,886", "$75,000")),
    ]
    coverage.extract_request.return_value = {"companies": ["Microsoft", "Apple"], "period_ends": ["2026-03-31"]}
    coverage.check_coverage.return_value = {
        "status": "all_hit",
        "targets": [{"ticker": ticker, "status": "hit", "accessions": [accession]} for ticker, accession, _, _ in records],
        "entities": [{"ticker": ticker} for ticker, _, _, _ in records],
        "message": "covered",
    }
    vector.return_value = {
        "results": [{
            "text": table, "form": "10-Q",
            "metadata": {**META, "ticker": ticker, "accession_number": accession, "is_table": True,
                         "chunk_id": ticker, "source_url": f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/filing.htm"},
        } for ticker, accession, cik, table in records],
        "subqueries": [{}, {}], "skipped": [], "evidence_status": "ok", "weak_reasons": [],
    }
    result = run_joint_retrieval(state(query), "compare", False)
    assert result["status"] == "SUCCESS" and len(result["evidence"]) == 2
    assert result.get("calculation_status") == expected
    if expected:
        assert "7,886" in result["answer"] and len(result["citations"]) == 2
    else:
        assert result.get("answer") is None


@pytest.mark.parametrize("cik,years,expected", [
    ("0001018724", None, True),
    ("0001018724", [2026], False),
    ("0000000000", None, False),
])
def test_amazon_exclusion_can_be_overridden_by_arm_snapshot(rag_interfaces, cik, years, expected):
    coverage, _ = rag_interfaces
    coverage.extract_request.return_value = {"companies": ["Amazon"], "fiscal_years": years}
    coverage.check_coverage.return_value = {
        "status": "unresolved", "targets": [], "entities": [], "message": "Unavailable in RAG.",
    }
    graph = Mock(return_value=[])
    request = {**state("What claims did Amazon disclose about competition?"),
               "filters": {"ticker": "AMZN"}, "question_type": None}
    result = run_joint_retrieval(request, "amazon", True, {"graph": graph}, graph_corpus={
        "corpus_version": "test", "filers": [{"ticker": "AMZN", "cik": cik, "filings": 20}],
    })
    assert graph.called == expected
    assert result["joint_trace"]["graph_route_outcome"] == (
        "no_matching_evidence" if expected else "no_filing_coverage"
    )


@pytest.mark.parametrize("ticker,expected", [("AMZN", True), ("INTC", False), ("CAH", False)])
def test_snapshot_routes_only_nonpaused_and_keeps_clarify_candidates_out(rag_interfaces, ticker, expected):
    coverage, _ = rag_interfaces
    coverage.extract_request.return_value = {"companies": [ticker]}
    coverage.check_coverage.return_value = {
        "status": "unresolved", "targets": [], "entities": [], "message": "Unavailable in RAG.",
    }
    graph = Mock(return_value={"evidence": [], "decisions": [{
        "status": "clarify", "reason": "ambiguous", "request_id": "r1", "arm": "graph",
        "graphrag_commit": "g1", "results": [{"text": "candidate"}],
    }]})
    request = {**state(f"What claims did {ticker} disclose about competition?"),
               "filters": {"ticker": ticker}, "question_type": None}
    result = run_joint_retrieval(request, "live", True, {"graph": graph}, coverage_snapshot={
        "graph": {"available": True, "corpus_version": "current", "filers": [
            {"ticker": ticker, "cik": "0001018724", "filings": 1}]},
        "structured": {"available": True, "filers": []},
    })
    assert graph.called == expected
    assert not result["evidence"]
    if expected:
        assert result["joint_trace"]["graph_route_outcome"] == "clarify"
        assert result["retrieval_attempts"][0]["backend_decisions"][0]["reason"] == "ambiguous"
    else:
        assert result["joint_trace"]["graph_coverage_status"] == "paused"


@pytest.mark.parametrize("intent,signal,available,expected", [
    (None, "ok", None, ["vector"]),
    (None, "weak", None, ["vector", "structured"]),
    (None, "empty", False, ["vector"]),
    ("structured_lookup", "ok", None, ["structured", "vector"]),
])
def test_historical_lookup_order(rag_interfaces, intent, signal, available, expected):
    coverage, vector = rag_interfaces
    accession = "0001193125-23-000001"
    coverage.extract_request.return_value = {
        "companies": ["Microsoft"], "fiscal_years": [2023], "forms": ["10-K"], "fiscal_periods": ["FY"],
    }
    coverage.check_coverage.return_value = {
        "status": "all_hit", "targets": [{"status": "hit", "ticker": "MSFT", "accessions": [accession]}],
        "entities": [{"ticker": "MSFT"}], "message": "covered",
    }
    vector.return_value = {"results": [{
        "text": "FY2023 revenue disclosure", "form": "10-K", "ticker": "MSFT", "chunk_id": "chunk",
        "accession_number": accession, "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312523000001/",
        "metadata": {"fiscal_year": 2023},
    }], "evidence_status": signal, "weak_reasons": []}
    snapshot = None if available is None else {"structured": {"available": available}}
    result = run_joint_retrieval({
        **state("What was Microsoft's revenue in fiscal year 2023 Form 10-K?"),
        "filters": {"ticker": "MSFT"}, "question_type": intent,
    }, "history", True, {"structured": Mock(return_value=[])}, coverage_snapshot=snapshot)
    assert [attempt["tool"] for attempt in result["retrieval_attempts"]] == expected
    assert result["used_tool"] == "vector"
    assert result["evidence"][0]["text"] == "FY2023 revenue disclosure"


@pytest.mark.parametrize("graph,expected", [
    ({"available": True, "filers": []}, "no_filing_coverage"),
    ({"available": False}, "coverage_unavailable"),
    ({"stale": True}, "coverage_stale"),
    ({"available": True, "filers": [{"ticker": "WMT", "cik": "0000104169", "filings": 20,
                                     "fiscal_years": [2025]}]}, "period_unverified"),
])
def test_walmart_direct_reply_preserves_coverage_reason(rag_interfaces, graph, expected):
    coverage, vector = rag_interfaces
    coverage.extract_request.return_value = {
        "companies": ["Walmart"], "fiscal_years": [2025], "fiscal_periods": ["FY"],
    }
    coverage.check_coverage.return_value = {
        "status": "unresolved", "targets": [], "entities": [], "message": "Unavailable in RAG.",
    }
    backend = Mock()
    result = run_joint_retrieval({
        **state("What was Walmart's revenue in fiscal year 2025?"),
        "filters": {"ticker": "WMT"}, "question_type": None,
    }, "walmart", True, {"graph": backend, "structured": backend},
       coverage_snapshot={"graph": graph, "structured": {"available": True, "filers": []}})
    assert result["selected_tool"] == "direct_reply"
    assert result["joint_trace"]["graph_route_outcome"] == expected
    backend.assert_not_called()
    vector.assert_not_called()


@pytest.mark.parametrize("arm,reason", [
    ({"available": False}, "coverage_unavailable"), ({"stale": True}, "coverage_stale"),
])
def test_unavailable_or_stale_graph_skips_vector_fallback(rag_interfaces, arm, reason):
    coverage, vector = rag_interfaces
    accession = "0001193125-26-191507"
    coverage.extract_request.return_value = {"companies": ["Microsoft"]}
    coverage.check_coverage.return_value = {
        "status": "all_hit", "targets": [{"ticker": "MSFT", "status": "hit", "accessions": [accession]}],
        "entities": [{"ticker": "MSFT"}], "message": "covered",
    }
    vector.return_value = {"results": [{
        "text": "A competition risk disclosure.", "form": "10-Q", "ticker": "MSFT",
        "accession_number": accession, "chunk_id": "c1", "metadata": {},
        "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526191507/msft.htm",
    }], "evidence_status": "weak", "weak_reasons": []}
    graph = Mock()
    result = run_joint_retrieval({**state("Explain Microsoft competition risks"), "question_type": None},
                                 "unavailable", True, {"graph": graph}, coverage_snapshot={"graph": arm})
    graph.assert_not_called()
    assert result["used_tool"] == "vector"
    assert result["evidence"][0]["metadata"]["chunk_id"] == "c1"
    assert result["joint_trace"]["fallback_coverage_status"] == reason


@pytest.mark.parametrize("flag, stale, question, use_graph", [
    ("1", False, "What specific risks did Microsoft disclose about competition?", True),
    ("0", False, "What specific risks did Microsoft disclose about competition?", False),
    ("1", True, "What specific risks did Microsoft disclose about competition?", False),
    ("1", False, "Explain Microsoft’s major risks in its latest annual report.", False),
])
def test_capability_opt_in_requires_targeted_intent_and_current_coverage(
    monkeypatch, rag_interfaces, flag, stale, question, use_graph,
):
    monkeypatch.setenv("KPMG_CAPABILITY_ROUTING_ENABLED", flag)
    coverage, vector = rag_interfaces
    coverage.extract_request.return_value = {"companies": ["Microsoft"]}
    coverage.check_coverage.return_value = {
        "status": "all_hit", "entities": [{"ticker": "MSFT"}], "message": "ok",
        "targets": [{"ticker": "MSFT", "status": "hit", "accessions": ["0001193125-26-191507"]}],
    }
    vector.return_value = {"results": [], "evidence_status": "ok", "weak_reasons": []}
    graph = Mock(return_value=[])
    snapshot = {"graph": {"stale": stale, "filers": [{"ticker": "MSFT", "cik": "0000789019", "filings": 1}]}}
    result = run_joint_retrieval(
        {**state(question), "filters": {"ticker": "MSFT"}, "question_type": None},
        "scope", True, {"graph": graph}, coverage_snapshot=snapshot,
    )
    assert result["retrieval_attempts"][0]["tool"] == ("graph" if use_graph else "vector")


@pytest.mark.parametrize("question", [
    "How did Microsoft's cloud subscription revenue grow year over year?",
    "Calculate Microsoft's year-over-year revenue growth for the first half.",
])
def test_growth_stays_evidence_only_without_reaching_calculator_or_generation(
    monkeypatch, rag_interfaces, question,
):
    from agent.graph_workflow import run_graph_agent
    from agent.routing import determine_status

    coverage, search = rag_interfaces
    accession = "0001193125-26-191507"
    coverage.extract_request.return_value = {"companies": ["Microsoft"], "period_ends": ["2026-03-31"]}
    coverage.check_coverage.return_value = {
        "status": "all_hit", "entities": [], "message": "ok",
        "targets": [{"ticker": "MSFT", "status": "hit", "accessions": [accession]}],
    }
    source = {"ticker": "MSFT", "form": "10-Q", "accession_number": accession, "chunk_id": "revenue-table",
              "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526191507/test.htm",
              "metadata": {}, "text": "Consolidated revenue | 82,886 | 70,066"}
    search.return_value = {"results": [source], "evidence_status": "ok", "weak_reasons": []}
    calculator = Mock(side_effect=AssertionError("calculator called"))
    generator = Mock(side_effect=AssertionError("generator called"))
    monkeypatch.setattr("agent.joint_retrieval.calculate", calculator)

    result = run_graph_agent(
        query=question, top_k=15, parser=lambda _: {"ticker": "MSFT", "question_type": "comparison"},
        retriever=Mock(), router=determine_status, answer_generator=generator, trace_id="growth",
        joint_retrieval=lambda graph_state: run_joint_retrieval(graph_state, "growth", False),
    )

    assert result["status"] == "SUCCESS"
    assert result["calculation_status"] == "blocked"
    assert result["answer_mode"] == "evidence_only"
    assert not result["answer"]
    assert result["evidence"][0]["text"] == source["text"]
    assert result["evidence"][0]["metadata"]["source_url"] == source["source_url"]
    search.assert_called_once()
    calculator.assert_not_called()
    generator.assert_not_called()
