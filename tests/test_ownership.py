from agent.tools import ownership


def test_ownership_intent_is_bounded_to_one_issuer_and_fiscal_year():
    assert ownership.ownership_request("List Microsoft's subsidiaries in FY2026.") == ("MSFT", 2026)
    assert ownership.ownership_request("Find a relationship path connecting Microsoft and Apple subsidiaries.") is None
    assert ownership.ownership_request("List Microsoft's subsidiaries.") is None


def test_ownership_stale_and_paused_coverage_prevent_backend_call(monkeypatch):
    def unexpected(*args):
        raise AssertionError("backend should not be called")

    monkeypatch.setattr(ownership, "_read", unexpected)
    for ticker in ("MSFT", "INTC"):
        result = ownership.retrieve_ownership(ticker, 2026, {"stale": True}, "trace", 15)
        assert result["status"] == "NO_EVIDENCE"
        assert not result["retrieval_attempts"]


def test_ownership_requires_outbound_edge_with_matching_sec_accession(monkeypatch):
    accession = "0001193125-26-323660"
    source = {"accession_number": accession, "reporting_period_end": "2026-06-30",
              "name_as_filed": "Example subsidiary", "extraction_status": "needs_review",
              "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526323660/msft-ex21.htm"}
    edge = {"direction": "out", "relation": "OWNS", "provenance": source}
    row = {"depth": 1, "relation_path": ["OWNS"], "node": {"label": "Subsidiary"}}

    def read(ticker, year, timeout):
        assert (ticker, year) == ("MSFT", 2026)
        assert 0 < timeout <= 10
        return {"entity": {"ticker": ticker, "cik": "0000789019"}, "neighbours": [
            {**row, "via": [{**edge, "direction": "in"}]},
            {**row, "via": [{**edge, "provenance": {**source, "accession_number": "0001193125-25-323660"}}]},
            {**row, "via": [edge]},
        ]}

    monkeypatch.setattr(ownership, "_read", read)
    snapshot = {"filers": [{"ticker": "MSFT", "cik": "0000789019", "filings": 1, "fiscal_years": [2026]}]}
    result = ownership.retrieve_ownership("MSFT", 2026, snapshot, "test", 15)
    assert result["status"] == "SUCCESS"
    assert len(result["evidence"]) == 1
    metadata = result["evidence"][0]["metadata"]
    assert metadata["relationship_provenance"] == source
    assert metadata["trace_id"] == "test"
    assert "partial" in result["retrieval_limitation"]
