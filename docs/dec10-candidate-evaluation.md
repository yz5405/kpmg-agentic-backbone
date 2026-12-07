# December 10 candidate evaluation

The published fallback remains Agent `ebcfa34bb68b2ecf1585f35fa1c1ebcf149c3798`. This candidate uses RAG `68c891320b929a7ffd774dd645f1439cfacad71a`, GraphRAG `2393729c30056454d39bea7ebe4e07bfc43a7186`, and Full233 Chroma `3abed1490b13`. The live graph validation used the official Python backend.

## Runtime

Use an isolated Python environment. Install the dependencies from both pinned backend checkouts using their instructions, plus `requirements-agent.txt` and, for Full mode, `requirements-answer.txt`. The validation used Python 3.14 and Chrome. Obtain the approved Full233 index, DuckDB fact store, read-only TLS-verifying Neo4j configuration, and OpenAI configuration privately.

Run from the candidate checkout. Set the following paths to the approved local copies before starting.

```sh
export PYTHONPATH="$PWD:$KPMG_RAG_SOURCE:$KPMG_GRAPHRAG_SOURCE"
export KPMG_EXPLORER_HTML="$PWD/ui/dec10_financial_explorer.html"
export RAG_BACKEND=chroma KPMG_RAG_BACKEND=real
: "${RAG_CHROMA_DIR:?Set approved Full233 Chroma directory}"
: "${MSFT_FACT_DB_PATH:?Set approved DuckDB file path}"
unset RAG_INDEX_DIR RAG_COVERAGE_MANIFEST
export KPMG_TOOL_SELECTION=auto KPMG_COVERAGE_PRECHECK=1
export KPMG_GRAPHRAG_ENABLED=1 KPMG_GRAPHRAG_BACKEND=python
export KPMG_GRAPHRAG_USECASES_ENABLED=1 KPMG_GRAPH_OWNERSHIP_ENABLED=1
export KPMG_RISK_COMPARISON_ENABLED=1 KPMG_CAPABILITY_ROUTING_ENABLED=0
export CYPHER_ARM_ENABLED=0 LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
export KPMG_QUERY_DEADLINE_SECONDS=25
python -m pytest -q
```

For retrieval mode:

```sh
export KPMG_QUERY_LLM_ENABLED=0 KPMG_ANSWER_ENABLED=0
python -m uvicorn api.main:app --host 127.0.0.1 --port 8769
```

For bounded Full mode, load the authorized key from a private file first and use a fresh usage path outside the repository. Set the prior estimate (including any unresolved reserve) for the test session. Optional diagnostics require a private directory and are separate from the usage journal.

```sh
export OPENAI_BASE_URL=https://us.api.openai.com/v1
export KPMG_QUERY_LLM_MODEL=gpt-5-mini KPMG_ANSWER_MODEL=gpt-5-mini
export KPMG_QUERY_LLM_ENABLED=1 KPMG_ANSWER_ENABLED=1
export KPMG_QUERY_LLM_TIMEOUT=8 KPMG_ANSWER_TIMEOUT=16 KPMG_ANSWER_MAX_ATTEMPTS=1
: "${KPMG_FULL_USAGE_PATH:?Set a fresh local usage journal path}"
: "${KPMG_FULL_PRIOR_USD:?Set prior accounted spend in USD}"
export KPMG_LOCAL_FULL_PORT=8778
python scripts/serve_bounded_full_mode.py
```

Check `GET /health` and open `/explorer`. `POST /query` accepts `{"query":"..."}`. Preserve the six UI preset prompts as written. Record routing, answer mode, trace ID, SEC references, latency, model and usage. The `answer_mode=evidence_only` response has no generated answer. Use its retrieval citations and original excerpts as evidence. Score it as an answer failure and evidence-availability success. A complete graph aggregate can carry sampled citation excerpts.

## Verified results and limitations

- Offline regression **261/261**. The $7,930 million output remains invalid against a citation reporting $7.9 billion. Reporting-period and citation comparisons preserve the scope of each cited fact.
- Latest browser gate: Cloud growth produced **one validated answer and two labeled evidence-only outcomes across three requests**. Evidence was available all three times. Four deterministic graph aggregate presets passed, and Intel safely abstained. No system failures.
- Exploratory free-text generalization on the preceding revision: **4/12 retrieval, 1/12 Full mode**. There was no independently sealed holdout. Preset success does not generalize to arbitrary phrasing, fiscal scope, or answer completeness.
- Module-based MCP schema discovery was checked with the mock server. Live Agent MCP-to-Neo4j and shared deployment have not passed acceptance.
- The fallback presentation requires the included Explorer page. The API adds answer_mode and answer_failure without removing existing fields.
