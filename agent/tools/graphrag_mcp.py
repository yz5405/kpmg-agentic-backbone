"""Agent client for the GraphRAG team's local, read-only MCP server."""

import logging
import os
import sys
from contextlib import contextmanager
from time import perf_counter

import anyio
from anyio.from_thread import start_blocking_portal

from agent.tool_selection import request_deadline

log = logging.getLogger(__name__)
TOOLS = {"graph_search", "structured_search", "graph_neighbours", "describe_corpus", "describe_filters"}
_SERVER_ENV = (
    "PYTHONPATH", "PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE", "PYTHONUTF8",
    "TEMP", "TMP", "SQLITE_TMPDIR", "GRAPHRAG_COMMIT", "MSFT_FACT_DB_PATH",
    "NEO4J_URI", "NEO4J_USERNAME", "NEO4J_USER", "NEO4J_PASSWORD", "NEO4J_DATABASE",
)


class MCPUnavailable(ConnectionError):
    """An MCP session could not complete a call."""


class MCPToolError(RuntimeError):
    """The server declined the call or returned invalid output."""


class GraphRAGMCP:
    def __init__(self, portal, session, filters):
        self.portal = portal
        self.session = session
        self.filters = filters

    @staticmethod
    async def _call(session, name, arguments, timeout):
        from mcp.types import CallToolResult

        started = perf_counter()
        outcome = "transport_error"
        try:
            result = await session.call_tool(name, arguments, read_timeout_seconds=timeout)
            if not isinstance(result, CallToolResult) or result.is_error:
                raise MCPToolError(f"GraphRAG MCP tool returned an error: {name}")
            if not isinstance(result.structured_content, dict):
                raise MCPToolError(f"GraphRAG MCP tool returned invalid structured content: {name}")
            outcome = "ok"
            return result.structured_content
        except MCPToolError:
            outcome = "tool_error"
            raise
        except Exception as exc:
            raise MCPUnavailable(f"GraphRAG MCP call failed: {name}") from exc
        finally:
            log.info("GraphRAG MCP tool=%s trace=%s outcome=%s latency_ms=%.2f",
                     name, arguments.get("trace_id"), outcome, (perf_counter() - started) * 1000)

    def call(self, name, arguments=None, timeout=10):
        if name not in TOOLS:
            raise ValueError("Unsupported GraphRAG MCP tool")
        if (deadline := request_deadline.get()) is not None:
            timeout = min(timeout, deadline - perf_counter())
        if timeout <= 0:
            raise MCPUnavailable("No GraphRAG MCP time remaining")
        try:
            return self.portal.call(self._call, self.session, name, arguments or {}, timeout)
        except RuntimeError as exc:
            if isinstance(exc, MCPToolError):
                raise
            raise MCPUnavailable("GraphRAG MCP session is unavailable") from exc

    def search(self, arm, *, filters, top_k, trace_id, **request):
        from graphrag.contract import (
            FilterNotSupportedError, validate_results, validate_search_decision,
        )

        if set(filters) - set(self.filters.get(arm, {}).get("applied", [])):
            raise FilterNotSupportedError("GraphRAG MCP does not apply all requested filters")
        response = self.call(f"{arm}_search", {
            **request, "filters": filters, "top_k": top_k, "trace_id": trace_id,
        })
        try:
            status, _ = validate_search_decision(response["status"], response["reason"])
            results = response["results"]
            validate_results(results, top_k)
            if (response["arm"] != arm or response["count"] != len(results)
                    or bool(results) != (status == "answer")
                    or not response["request_id"] or not response["graphrag_commit"]
                    or any(row["metadata"]["trace_id"] != trace_id for row in results)):
                raise ValueError("Inconsistent MCP search envelope")
        except (TypeError, KeyError, ValueError) as exc:
            raise MCPToolError("GraphRAG MCP search returned invalid provenance") from exc
        return {**response, "transport": "mcp"}

    def ownership(self, ticker, year, timeout):
        response = self.call("graph_neighbours", {
            "entity": ticker, "relation_types": ["OWNS"], "depth": 1, "as_of": str(year),
        }, timeout=timeout)
        if (not isinstance(response.get("neighbours"), list)
                or not response.get("graphrag_commit")):
            raise MCPToolError("GraphRAG MCP returned invalid ownership data")
        return {**response, "transport": "mcp"}


@contextmanager
def connect(server_script):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {name: os.environ[name] for name in _SERVER_ENV if name in os.environ}
    env["CYPHER_ARM_ENABLED"] = "0"
    params = StdioServerParameters(
        command=sys.executable, args=[server_script], env=env,
    )
    with start_blocking_portal(name="graphrag-mcp") as portal:
        async def serve(*, task_status):
            async with stdio_client(params) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=15) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    if not TOOLS <= {tool.name for tool in listed.tools}:
                        raise MCPUnavailable("GraphRAG MCP server is missing required tools")
                    descriptor = await GraphRAGMCP._call(session, "describe_filters", {}, 15)
                    filters = descriptor.get("filters")
                    if not isinstance(filters, dict):
                        raise MCPToolError("GraphRAG MCP returned invalid filter capabilities")
                    task_status.started(GraphRAGMCP(portal, session, filters))
                    await anyio.sleep_forever()

        try:
            task, client = portal.start_task(serve)
        except Exception as exc:
            raise MCPUnavailable("Could not initialize GraphRAG MCP") from exc
        try:
            yield client
        finally:
            task.cancel()
