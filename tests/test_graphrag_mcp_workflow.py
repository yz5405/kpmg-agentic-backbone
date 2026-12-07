import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agent.answer_node import AnswerGenerator
from agent.joined_disclosure import retrieve_joined_disclosure
from agent.llm_client import Completion
from agent.tools.graphrag_mcp import MCPToolError, MCPUnavailable
from agent.tools.graphrag_tool import retrieve_structured_response


class TestMCPRouting(unittest.TestCase):
    def setUp(self):
        self.request = {"query": "Medtronic revenue", "filters": {"ticker": "MDT"},
                        "top_k": 1, "trace_id": "mcp-fallback-test"}

    def test_transport_failure_uses_explicit_python_fallback(self):
        mcp = SimpleNamespace(search=lambda **kw: None)

        def failed(*args, **kwargs):
            raise MCPUnavailable("lost MCP session")

        mcp.search = failed
        with patch("graphrag.retrieve.search", return_value={
            "status": "abstain", "reason": "missing_fact", "results": [],
        }) as python:
            result = retrieve_structured_response(mcp=mcp, python_fallback=True, **self.request)
        python.assert_called_once()
        self.assertEqual(result["decisions"][0]["transport"], "python")
        self.assertEqual(result["decisions"][0]["fallback_reason"], "mcp_transport_unavailable")

    def test_mcp_abstention_and_tool_error_do_not_switch_transport(self):
        abstention = {"status": "abstain", "reason": "missing_fact", "results": [], "transport": "mcp"}

        def bad_tool(*args, **kwargs):
            raise MCPToolError("bad tool result")

        with patch("graphrag.retrieve.search") as python:
            mcp = SimpleNamespace(search=lambda *args, **kwargs: abstention)
            result = retrieve_structured_response(mcp=mcp, python_fallback=True, **self.request)
            self.assertEqual(result["decisions"], [abstention])
            mcp.search = bad_tool
            with self.assertRaises(MCPToolError):
                retrieve_structured_response(mcp=mcp, python_fallback=True, **self.request)
        python.assert_not_called()

    def test_joined_path_requires_both_coverage_and_same_sec_filing(self):
        accession = "0001193125-26-323660"
        date = "2026-06-30"
        meta = {"ticker": "MSFT", "cik": "0000789019", "form": "10-K", "fiscal_year": 2026,
                "reporting_period_end": date, "accession_number": accession,
                "source_url": "https://www.sec.gov/Archives/edgar/data/789019/000119312526323660/msft-20260630.htm"}
        structured = {"text": "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax: 331839000000 USD",
                      "metadata": {**meta, "fact_id": "reported-annual-revenue", "dimensions": [],
                                   "concept": "us-gaap:RevenueFromContractWithCustomerExcludingAssessedTax",
                                   "period_start": "2025-07-01", "period_end": date, "value_num": 331839000000}}
        graph = {"text": "Competition is a significant risk in the markets we serve.",
                 "metadata": {**meta, "section_id": "competition-section"}}
        coverage = {"available": True, "filers": [
            {"ticker": "MSFT", "cik": "0000789019", "filings": 1, "fiscal_years": [2026]},
        ]}
        snapshot = {"graph": coverage, "structured": coverage}
        state = {"query": "What was Microsoft's total revenue in FY2026, and what did it disclose about competition?",
                 "filters": {}, "top_k": 5, "logs": []}
        tools = {"structured": lambda **_: {"evidence": [structured]},
                 "graph": lambda **_: {"evidence": [graph]}}
        found = retrieve_joined_disclosure(state, tools, snapshot, "join-trace")
        self.assertEqual(found["status"], "SUCCESS")
        self.assertEqual([r["metadata"]["joint_evidence_arm"] for r in found["evidence"]], ["structured", "graph"])
        self.assertIn("331,839,000,000", found["evidence"][0]["derived_context"]["answer_text"])

        def response(answer, ids):
            return SimpleNamespace(complete=lambda **_: Completion(json.dumps(
                {"answer": answer, "citation_ids": ids, "status": "SUCCESS"}), "offline"))

        revenue = "Microsoft's revenue for fiscal year 2026 ended June 30, 2026 was $331,839 million [1]."
        full = {**state, **found}
        accepted = AnswerGenerator(response(revenue + " Microsoft disclosed competition as a risk [2].", [1, 2]),
                                   model="offline", max_attempts=1)(full)
        rejected = AnswerGenerator(response(revenue, [1]), model="offline", max_attempts=1)(full)
        self.assertEqual(accepted["status"], "SUCCESS")
        self.assertEqual(rejected["status"], "ERROR")
        graph["metadata"]["reporting_period_end"] = "2025-06-30"
        missing = retrieve_joined_disclosure(state, tools, snapshot, "join-trace")
        self.assertEqual(missing["status"], "NO_EVIDENCE")
        self.assertEqual(missing["evidence"], [])
        missing_coverage = retrieve_joined_disclosure(state, tools, {"structured": coverage}, "join-trace")
        self.assertEqual(missing_coverage["status"], "NO_EVIDENCE")
        self.assertEqual(missing_coverage["retrieval_attempts"], [])
