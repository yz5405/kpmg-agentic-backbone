from agent import graphrag_usecases as usecases
from agent.tool_selection import request_deadline


def test_usecase_plan_is_bounded_and_opt_in(monkeypatch):
    question = "How do Microsoft and Apple's risk profiles compare in FY2025, and how has Microsoft's risk profile changed since FY2024?"
    assert [name for name, _ in usecases.plan(question)] == ["risk_compare", "risk_change"]
    monkeypatch.delenv("KPMG_GRAPHRAG_USECASES_ENABLED", raising=False)
    assert usecases.run_usecases(question, "trace") is None
    assert usecases.plan("What was Apple's revenue?") is None


def test_full_aggregate_envelope_preserved_with_sec_evidence(monkeypatch):
    monkeypatch.setenv("KPMG_GRAPHRAG_USECASES_ENABLED", "1")
    raw = {"ticker": "MSFT", "form": "10-K", "section_id": "abc", "claim_id": "claim",
           "accession_number": "0000950170-25-100235",
           "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000095017025100235/",
           "text": "A risk disclosure.",
           "metadata": {"retrieval_method": "neo4j_usecase_aggregate", "trace_id": "trace"}}
    envelope = {"tool": "risk_compare", "params": {}, "status": "answer", "reason": None,
                "complete": True, "summary": {"shared": ["item"], "only": {"MSFT": ["example"]}},
                "groups": [{"theme": "item", "evidence": [raw]}], "notes": ["Scope note."], "trace_id": "trace"}
    monkeypatch.setattr(usecases, "_call", lambda *a: envelope)
    result = usecases.run_usecases("Compare primary risk themes for Microsoft and Apple in FY2025.", "trace")
    assert result["joint_trace"]["usecase_results"] == [envelope]
    assert result["status"] == "SUCCESS"
    assert "Scope note." in result["answer"]
    assert result["citations"][0]["retrieval_method"] == "neo4j_usecase_aggregate"

    raw["source_url"] = "https://example.com/unverified"
    assert usecases.run_usecases("Compare primary risk themes for Microsoft and Apple in FY2025.", "trace")["status"] == "NO_EVIDENCE"


def test_abstention_and_shared_deadline_are_retained(monkeypatch):
    monkeypatch.setenv("KPMG_GRAPHRAG_USECASES_ENABLED", "1")
    envelope = {"status": "abstain", "reason": "missing_fact", "complete": False, "summary": {"why": "no filing"}}
    monkeypatch.setattr(usecases, "_call", lambda *a: envelope)
    q = "Compare primary risk changes for Microsoft from FY2024 to FY2025."
    result = usecases.run_usecases(q, "trace")
    assert result["status"] == "NO_EVIDENCE" and result["retrieval_attempts"][0]["reason"] == "missing_fact"
    token = request_deadline.set(1)
    try:
        assert usecases.run_usecases(q, "trace")["status"] == "ERROR"
    finally:
        request_deadline.reset(token)
