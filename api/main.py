import asyncio
from math import isfinite

import anyio
from contextlib import suppress
import os
import uuid
from contextlib import ExitStack, asynccontextmanager
from functools import partial
from pathlib import Path
from time import perf_counter

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from agent.answer_node import AnswerConfigurationError
from agent.chroma_warmup import warm_chroma
from agent.graphrag_coverage import CoverageCache
from agent.tools.graphrag_mcp import MCPUnavailable, connect
from agent.tools.ownership import _read as read_ownership
from agent.integration import run_integrated_agent
from agent.tools.rag_tool import retrieve_evidence_result
from agent.routing import evaluate_financial_evidence
from agent.query_parser import understand_query
from agent.tool_selection import request_deadline, select_tool
from agent.tools.graphrag_tool import (
    retrieve_graph_evidence, retrieve_structured_evidence, retrieve_graph_response, retrieve_structured_response,
)

@asynccontextmanager
async def lifespan(application):
    with ExitStack() as resources:
        async with app_services(application, resources):
            yield


@asynccontextmanager
async def app_services(application, resources):
    application.state.chroma_warmup = await run_in_threadpool(warm_chroma)
    cache = None
    refresh = None
    backend = os.getenv("KPMG_GRAPHRAG_BACKEND", "python")
    if backend not in {"python", "mcp", "mcp-with-python-fallback"}:
        raise ValueError("Invalid GraphRAG backend")
    mcp = None
    python_fallback = backend == "mcp-with-python-fallback"
    if backend != "python" and os.getenv("KPMG_GRAPHRAG_ENABLED") == "1":
        try:
            mcp = resources.enter_context(connect(os.environ["KPMG_GRAPHRAG_MCP_SCRIPT"]))
        except MCPUnavailable:
            if not python_fallback:
                raise
    application.state.graphrag_backend = backend
    application.state.graphrag_mcp = mcp

    def describe():
        if mcp is not None:
            try:
                return mcp.call("describe_corpus")
            except MCPUnavailable:
                if not python_fallback:
                    raise
        from graphrag.mcp_server import describe_corpus
        return describe_corpus()
    if os.getenv("KPMG_GRAPHRAG_ENABLED") == "1" and os.getenv("KPMG_COVERAGE_PRECHECK") == "1":
        cache = CoverageCache()
        await run_in_threadpool(cache.refresh, describe)

        async def refresh_coverage():
            while True:
                await asyncio.sleep(cache.ttl_seconds / 2)
                await run_in_threadpool(cache.refresh, describe)

        refresh = asyncio.create_task(refresh_coverage())
    application.state.graph_coverage = cache
    try:
        yield
    finally:
        application.state.graph_coverage = None
        if refresh is not None:
            refresh.cancel()
            with suppress(asyncio.CancelledError):
                await refresh


app = FastAPI(
    title="KPMG Agentic Backbone API",
    version="0.2.0",
    lifespan=lifespan,
)


class QueryRequest(BaseModel):
    query: str = Field(min_length=1)
    top_k: int = Field(default=15, ge=1, le=50)
    trace_id: str | None = None

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/explorer", include_in_schema=False)
def financial_explorer():
    configured = os.getenv("KPMG_EXPLORER_HTML")
    if not configured or not Path(configured).is_file():
        raise HTTPException(status_code=404, detail="Financial Explorer is not configured")
    return FileResponse(configured, media_type="text/html")


def _evaluate_legacy_fallback(**inputs):
    query = inputs["query"]
    _, intent = select_tool(query, None, understand_query(query))
    if intent == "narrative":
        return inputs["rag_evidence"] or inputs["graphrag_evidence"]
    if intent == "financial":
        return evaluate_financial_evidence(**inputs)
    return []


@app.post("/query")
async def query(request: QueryRequest):
    configured = os.getenv("KPMG_QUERY_DEADLINE_SECONDS")
    if configured is None:
        return await run_in_threadpool(query_agent, request)
    try:
        seconds = float(configured)
        if not isfinite(seconds) or seconds <= 0:
            raise ValueError
    except ValueError:
        raise HTTPException(status_code=503, detail="Invalid query deadline configuration") from None
    token = request_deadline.set(perf_counter() + seconds)
    try:
        with anyio.fail_after(seconds):
            return await anyio.to_thread.run_sync(query_agent, request, abandon_on_cancel=True)
    except TimeoutError:
        raise HTTPException(status_code=504, detail="Query exceeded the request deadline") from None
    finally:
        request_deadline.reset(token)


def query_agent(request: QueryRequest):
    start = perf_counter()
    trace_id = request.trace_id or str(uuid.uuid4())
    workflow_options = {"trace_id": trace_id}
    default_mode = "legacy" if os.getenv("KPMG_GRAPHRAG_ARM") else "auto"
    if os.getenv("KPMG_GRAPHRAG_ENABLED") == "1" and os.getenv("KPMG_TOOL_SELECTION", default_mode) == "auto":
        workflow_options = {
            "tools": {"vector": retrieve_evidence_result, "structured": retrieve_structured_evidence,
                      "graph": retrieve_graph_evidence},
            "trace_id": trace_id,
        }
    elif os.getenv("KPMG_GRAPHRAG_ENABLED") == "1":
        retrievers = {
            "graph": retrieve_graph_evidence,
            "structured": retrieve_structured_evidence,
        }
        arm = os.getenv("KPMG_GRAPHRAG_ARM", "structured")
        if arm not in retrievers:
            raise HTTPException(status_code=503, detail="Invalid KPMG_GRAPHRAG_ARM configuration")
        workflow_options = {
            "graphrag_retriever": partial(retrievers[arm], trace_id=trace_id),
            "evidence_evaluator": _evaluate_legacy_fallback,
            "trace_id": trace_id,
            "fallback_tool": arm,
        }

    cache = getattr(app.state, "graph_coverage", None)
    if cache is not None:
        workflow_options["coverage_snapshot"] = cache.snapshot()
        if "tools" in workflow_options:
            mcp = getattr(app.state, "graphrag_mcp", None)
            fallback = getattr(app.state, "graphrag_backend", "python") == "mcp-with-python-fallback"
            workflow_options["tools"].update(
                graph=partial(retrieve_graph_response, mcp=mcp, python_fallback=fallback),
                structured=partial(retrieve_structured_response, mcp=mcp, python_fallback=fallback),
            )
            if mcp is not None:
                def read(ticker, year, timeout):
                    try:
                        return mcp.ownership(ticker, year, timeout)
                    except MCPUnavailable:
                        if not fallback:
                            raise
                    return {**read_ownership(ticker, year, timeout),
                            "transport": "python", "fallback_reason": "mcp_transport_unavailable"}

                workflow_options["tools"]["ownership"] = read
    try:
        result = run_integrated_agent(
            query=request.query,
            top_k=request.top_k,
            **workflow_options,
        )
    except AnswerConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None

    citations = result.get("citations") or []
    retrieval_citations = []
    if not citations and result.get("status") == "SUCCESS" and not result.get("answer"):
        for item in result.get("evidence", []):
            metadata = item.get("metadata", {})
            source_url = metadata.get("source_url")
            if source_url:
                provenance = {
                    key: metadata[key]
                    for key in ("section_id", "fact_id", "chunk_id", "accession_number", "section", "section_title", "claim_id", "retrieval_method", "trace_id", "section_id_is_minted", "risk_factor_id")
                    if metadata.get(key) is not None
                }
                retrieval_citations.append({
                    **provenance,
                    "source_url": source_url,
                    "ticker": metadata.get("ticker"),
                    "form": metadata.get("form"),
                    "fiscal_year": metadata.get("fiscal_year"),
                    "fiscal_period": metadata.get("fiscal_period"),
                    "reporting_period_end": metadata.get("reporting_period_end"),
                })

    if result.get("joint_trace") is None:
        citations = citations or retrieval_citations

    return {
        "query": request.query,
        "graphrag_backend": getattr(app.state, "graphrag_backend", "python"),
        "calculation_status": result.get("calculation_status", "not_required"),
        "calculation_reason": result.get("calculation_reason"),
        "chroma_warmup": getattr(app.state, "chroma_warmup", None),
        "retrieval_citations": retrieval_citations,
        "joint_trace": result.get("joint_trace"),
        "query_understanding_ms": result.get("query_understanding_ms"),
        "answer_ms": result.get("answer_ms"),
        "selected_tool": result.get("selected_tool", "vector"),
        "used_tool": result.get("used_tool"),
        "retrieval_attempts": result.get("retrieval_attempts", []),
        "retrieval_failure": result.get("retrieval_failure"),
        "retrieval_limitation": result.get("retrieval_limitation"),
        "fallback_attempts": max(0, len(result.get("retrieval_attempts", [])) - 1),
        "latency_ms": round((perf_counter() - start) * 1000, 2),
    "trace_id": trace_id,
        "status": result.get("status"),
    "evidence_status": result.get("evidence_status"),
    "weak_reasons": result.get("weak_reasons", []),
    "fallback_triggered": result.get("should_try_graphrag", False),
    "fallback_used": bool(len(result.get("retrieval_attempts", [])) > 1
                              and result.get("used_tool") == result["retrieval_attempts"][-1]["tool"]),
        "filters": result.get("filters", {}),
        "form": result.get("form"),
        "answer": result.get("answer"),
        "answer_mode": result.get("answer_mode"),
        "answer_failure": result.get("answer_failure"),
        "query_understanding_mode": result.get("query_understanding_mode"),
        "model": result.get("model"),
        "llm_calls": result.get("llm_calls", 0),
        "token_usage": result.get("token_usage"),
        "evidence": result.get("evidence", []),
    "citations": citations,
        "logs": result.get("logs", []),
        "error": result.get("error")
    }
