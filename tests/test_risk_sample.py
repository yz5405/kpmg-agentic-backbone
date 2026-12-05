from types import SimpleNamespace
from unittest.mock import Mock

from agent.risk_sample import sample_risk_comparison


QUESTION = "Compare cybersecurity disclosures for Microsoft in FY2024 and Microsoft in FY2025."


def test_sampler_is_opt_in_and_leaves_regular_queries_alone(monkeypatch):
    graph = Mock()
    monkeypatch.delenv("KPMG_RISK_COMPARISON_ENABLED", raising=False)
    assert sample_risk_comparison({"query": QUESTION}, graph, {}, "test") is None
    monkeypatch.setenv("KPMG_RISK_COMPARISON_ENABLED", "1")
    assert sample_risk_comparison({"query": "What was Microsoft's revenue?"}, graph, {}, "test") is None
    graph.assert_not_called()


def test_sampler_passes_exact_filing_scopes_and_never_claims_a_complete_inventory(monkeypatch):
    from rag import coverage

    monkeypatch.setenv("KPMG_RISK_COMPARISON_ENABLED", "1")
    filings = [SimpleNamespace(form="10-K", fiscal_year=year, accession=f"0000000001-{year % 100}-000001")
               for year in (2024, 2025, 2026)]
    monkeypatch.setattr(coverage, "default_index", lambda: SimpleNamespace(by_ticker={"MSFT": filings}))

    def graph(query, filters, top_k, trace_id):
        assert query == "cybersecurity" and top_k == 5 and trace_id == "test"
        accession = filters["accession_number"]
        return [{"text": "We disclose cybersecurity risk.", "metadata": {
            **filters, "section_id": "item-1a",
            "source_url": f"https://www.sec.gov/Archives/edgar/data/1/{accession.replace('-', '')}/report.htm",
        }}]

    call = Mock(side_effect=graph)
    result = sample_risk_comparison(
        {"query": QUESTION, "top_k": 15, "logs": []}, call,
        {"available": True, "filers": [{"ticker": "MSFT", "cik": "1"}]}, "test",
    )
    assert result["status"] == "SUCCESS"
    assert len(result["evidence"]) == 2
    assert [c.kwargs["filters"]["fiscal_year"] for c in call.call_args_list] == [2024, 2025]
    assert "do not establish" in result["retrieval_limitation"]
