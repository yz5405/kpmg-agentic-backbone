from unittest.mock import Mock

from fastapi.testclient import TestClient

from agent.graphrag_coverage import CoverageCache, arm_eligibility
from api import main


def test_arm_cache_keeps_discovery_separate_and_expires():
    now = [1.]
    cache = CoverageCache(ttl_seconds=10, clock=lambda: now[0])
    describe = Mock(return_value={
        "graph": {"corpus_version": "g1", "filers": [
            {"ticker": "AMZN", "cik": "0001018724", "filings": 20, "fiscal_years": [2026]}]},
        "structured": {"corpus_version": "s1", "source": "data-api:raw", "filers": []},
    })
    cache.refresh(describe)
    snapshot = cache.snapshot()
    assert snapshot["graph"]["loaded_at"]
    assert snapshot["structured"]["source"] == "data-api:raw"
    assert arm_eligibility(snapshot["graph"], "AMZN", {}) == "verified_filing_coverage"
    assert arm_eligibility(snapshot["structured"], "AMZN", {}) == "no_filing_coverage"
    assert arm_eligibility(snapshot["graph"], "AMZN", {"fiscal_years": [2025]}) == "no_filing_coverage"
    assert arm_eligibility(snapshot["graph"], "AMZN", {"fiscal_years": [2026], "forms": ["10-Q"]}) == "period_unverified"
    assert arm_eligibility(snapshot["graph"], "AMZN", {"fiscal_years": [2026]}) == "verified_filing_coverage"
    describe.assert_called_once()
    now[0] = 12.
    assert arm_eligibility(cache.snapshot()["graph"], "AMZN", {}) == "coverage_stale"
    cache.refresh(lambda: {"graph": {"unavailable": "offline"}})
    assert arm_eligibility(cache.snapshot()["graph"], "AMZN", {}) == "coverage_unavailable"


def test_client_deadline_returns_504_without_waiting_for_worker(monkeypatch):
    from threading import Event

    release = Event()
    monkeypatch.setenv("KPMG_QUERY_DEADLINE_SECONDS", "0.02")
    monkeypatch.setattr(main, "query_agent", lambda request: release.wait(2))
    try:
        response = TestClient(main.app).post("/query", json={"query": "Example"})
        assert response.status_code == 504
    finally:
        release.set()


def test_only_observed_date_boundaries_prove_date_coverage():
    arm = {"available": True, "filers": [{
        "ticker": "AMZN", "cik": "0001018724", "filings": 2,
        "reporting_period_end": {"earliest": "2024-12-31", "latest": "2026-12-31"},
    }]}
    assert arm_eligibility(arm, "AMZN", {"period_ends": ["2024-12-31"]}) == "verified_filing_coverage"
    assert arm_eligibility(arm, "AMZN", {"period_ends": ["2025-12-31"]}) == "period_unverified"


def test_bounded_tool_call_does_not_retry_unavailable_graph():
    from time import perf_counter
    from agent.tool_selection import request_deadline, run_tool_selection

    RetrievalUnavailableError = type("RetrievalUnavailableError", (Exception,), {})
    graph = Mock(side_effect=RetrievalUnavailableError)
    token = request_deadline.set(perf_counter() + 20)
    try:
        result = run_tool_selection({"filters": {"ticker": "AMZN"}, "form": None, "query": "Claims",
                                     "question_type": None, "top_k": 15, "logs": []},
                                    {"graph": graph}, "deadline", route=("graph", "narrative"))
    finally:
        request_deadline.reset(token)
    graph.assert_called_once()
    assert result["retrieval_failure"]["type"] == "backend_unavailable"
    assert result["retrieval_attempts"][0]["retry_count"] == 0


def test_graph_topic_search_rejects_off_topic_claims():
    from agent.tool_selection import run_tool_selection

    metadata = {"ticker": "AMZN", "form": "10-K", "section_id": "s",
                "source_url": "https://www.sec.gov/Archives/edgar/data/1018724/000101872423000004/"}
    graph = Mock(return_value=[
        {"text": "Our CEO previously worked at AWS.", "metadata": metadata},
        {"text": "We face intense competition.", "metadata": metadata},
    ])
    result = run_tool_selection({"filters": {"ticker": "AMZN"}, "form": None,
                                 "query": "What claims did Amazon disclose about competition?",
                                 "question_type": None, "top_k": 15, "logs": [],
                                 "graph_search_topic": "competition"},
                                {"graph": graph}, "topic", route=("graph", "narrative"))
    assert graph.call_args.kwargs["query"] == "competition"
    assert [x["text"] for x in result["evidence"]] == ["We face intense competition."]
