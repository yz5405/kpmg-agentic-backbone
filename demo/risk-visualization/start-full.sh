#!/usr/bin/env bash
set -euo pipefail
umask 077
base="$(cd "$(dirname "$0")" && pwd)"
agent="$(cd "$base/../.." && pwd)"
if [[ "${1:-}" != "--authorized" ]]; then
    echo "Pass --authorized only when current project and spending approval applies." >&2
    exit 2
fi

: "${KPMG_RAG_SOURCE:?Set the pinned RAG checkout}"
: "${KPMG_GRAPHRAG_SOURCE:?Set the pinned GraphRAG checkout}"
: "${RAG_CHROMA_DIR:?Set the approved Full233 index path}"
: "${MSFT_FACT_DB_PATH:?Set the approved DuckDB path}"
: "${NEO4J_URI:?Load the approved private Neo4j configuration}"
: "${NEO4J_USERNAME:?Load the approved private Neo4j configuration}"
: "${NEO4J_PASSWORD:?Load the approved private Neo4j configuration}"
: "${NEO4J_DATABASE:?Load the approved private Neo4j configuration}"
: "${KPMG_FULL_LEDGER_PATH:?Set the existing approved rehearsal ledger path}"
: "${KPMG_FULL_USAGE_PATH:?Set an unused private usage log path}"
: "${OPENAI_API_KEY:?Load the approved project credential privately}"
[[ "$NEO4J_URI" =~ ^(neo4j|bolt)\+s:// ]] || { echo "Neo4j must use verified TLS." >&2; exit 2; }
[[ -s "$KPMG_FULL_LEDGER_PATH" && -f "$MSFT_FACT_DB_PATH" ]] || exit 2
git -C "$agent" merge-base --is-ancestor dd86e490e9fa29789f5fb623ee1c1c15f65d9e88 HEAD
git -C "$agent" diff --quiet dd86e490e9fa29789f5fb623ee1c1c15f65d9e88 -- agent api scripts requirements-agent.txt requirements-answer.txt
test "$(git -C "$KPMG_RAG_SOURCE" rev-parse HEAD)" = 68c891320b929a7ffd774dd645f1439cfacad71a
test "$(git -C "$KPMG_GRAPHRAG_SOURCE" rev-parse HEAD)" = 2393729c30056454d39bea7ebe4e07bfc43a7186
python="${KPMG_PYTHON:-python3}"
"$python" -c 'import json,os,pathlib; m=json.loads((pathlib.Path(os.environ["RAG_CHROMA_DIR"])/"meta.json").read_text()); assert m["index_version"]=="3abed1490b13" and m["hnsw_persisted"]'
OPENAI_API_KEY="$("$python" -c 'import os,sys; key=os.environ["OPENAI_API_KEY"].strip(); assert key and all(33 <= ord(c) <= 126 for c in key); sys.stdout.write(key)')"
export OPENAI_API_KEY
export SSL_CERT_FILE="${SSL_CERT_FILE:-$("$python" -c 'import certifi; print(certifi.where())')}"
export PYTHONPATH="$agent:$KPMG_RAG_SOURCE:$KPMG_GRAPHRAG_SOURCE${PYTHONPATH:+:$PYTHONPATH}"
unset KPMG_FULL_PRIOR_USD RAG_INDEX_DIR RAG_COVERAGE_MANIFEST
export KPMG_LOCAL_FULL_PORT=8791 KPMG_EXPLORER_HTML="$base/explorer.html"
export KPMG_FULL_MAX_PAYLOAD=40000 KPMG_FULL_MAX_OUTPUT=2048
export RAG_BACKEND=chroma HF_HUB_OFFLINE=1 KPMG_RAG_BACKEND=real
export KPMG_TOOL_SELECTION=auto KPMG_GRAPHRAG_ENABLED=1 KPMG_COVERAGE_PRECHECK=1 KPMG_GRAPHRAG_BACKEND=python
export KPMG_GRAPHRAG_USECASES_ENABLED=1 KPMG_RISK_COMPARISON_ENABLED=1 KPMG_GRAPH_OWNERSHIP_ENABLED=1
export KPMG_CAPABILITY_ROUTING_ENABLED=0 CYPHER_ARM_ENABLED=0
export OPENAI_BASE_URL=https://us.api.openai.com/v1 KPMG_QUERY_LLM_MODEL=gpt-5-mini KPMG_ANSWER_MODEL=gpt-5-mini
export KPMG_QUERY_DEADLINE_SECONDS=25 KPMG_QUERY_LLM_ENABLED=1 KPMG_ANSWER_ENABLED=1
export KPMG_QUERY_LLM_TIMEOUT=8 KPMG_ANSWER_TIMEOUT=16 KPMG_ANSWER_MAX_ATTEMPTS=1
export LANGSMITH_TRACING=false LANGCHAIN_TRACING_V2=false
cd "$agent"
exec "$python" "$agent/scripts/serve_bounded_full_mode.py"
