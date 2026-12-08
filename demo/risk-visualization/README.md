# Full-mode Financial Explorer with live risk visualizations

This frontend release is based on the official Full-mode Agent at `dd86e490e9fa29789f5fb623ee1c1c15f65d9e88`. It uses RAG `68c891320b929a7ffd774dd645f1439cfacad71a`, GraphRAG `2393729c30056454d39bea7ebe4e07bfc43a7186`, and the persisted Full233 index `3abed1490b13`. The pinned Agent runtime includes the original model client, routing, retrieval, and bounded budget ledger. See `runtime-pins.txt` for the tested environment.

## Start the release

Use the approved offline dependency environment with the index, DuckDB, and read-only Neo4j access available. Load the approved Neo4j and OpenAI settings into the process from private local files. Set these additional paths:

- `KPMG_RAG_SOURCE` and `KPMG_GRAPHRAG_SOURCE` for the pinned Git checkouts
- `RAG_CHROMA_DIR` for the persisted Full233 index
- `MSFT_FACT_DB_PATH` for the approved DuckDB store
- `KPMG_FULL_LEDGER_PATH` for the existing rehearsal ledger
- `KPMG_FULL_USAGE_PATH` for an unused usage file in a private directory
- `KPMG_PYTHON` for the approved interpreter, if it differs from `python3`

From the release Agent checkout, run:

```sh
bash demo/risk-visualization/start-full.sh --authorized
```

Open <http://127.0.0.1:8791/health>, wait for HTTP 200, then open <http://127.0.0.1:8791/explorer>. Startup warms the local Full233 index. The launcher enables both original LLM stages with the existing US endpoint, `gpt-5-mini`, and the existing durable budget guard. Submitting a query in Full mode can incur charges. Port 8778 remains the existing fallback.

## Demo and chart scope

The six presets and arbitrary free text use the same live `POST /query` endpoint. The response continues to drive the answer, evidence-only message, abstention, SEC links, and trace ID. Only one complete, trace-matched GraphRAG aggregate with appropriate SEC evidence can open a chart. Starting a new question or changing threads clears its chart. A late result from an older request cannot reopen it.

Use **View risk dashboard** on the McKesson AI risk evolution answer and the Microsoft–Apple FY2025 primary risk comparison. Counts reflect the loaded filings and graph labels. Evidence excerpts are selected samples. A year may have an aggregate count with no selected excerpt. Charts measure disclosed claim or primary theme counts. They do not measure risk severity.

## UI attribution

The chart, dashboard, data table, and evidence presentation adapt the Columbia QMSS × KPMG Practicum Business Use Cases & UI team’s Financial Explorer v4 by the contributors to [Data-Practicum-Business-and-UI](https://github.com/rz2833/Data-Practicum-Business-and-UI), specifically [financial-explorer-source-v4.ipynb at accf330](https://github.com/rz2833/Data-Practicum-Business-and-UI/blob/accf330926d9db675c3fd00629c54fc09059521d/financial-explorer-source-v4.ipynb).

The source package excludes credentials, indexes, databases, ledgers, provider outputs, and live traces.

## Conditional demo release

Use [the demo runbook](demo-runbook.md). Apple FY2024 net sales and McKesson AI risk evolution are mandatory and passed the final live run. Microsoft–Apple peer risk is optional. Its chart remains supported when the API returns a complete result. The peer-risk request failed at the backend during final live acceptance and produced no chart or citations. The unmodified acceptance records, screenshots, and usage stay with the internal handoff.

For setup, copy `release.env.example` to a private location, fill in the paths, and load it with `set -a` enabled. Load the private Neo4j and model configuration separately. Keep the example file free of real paths and secrets.

## Calculator safety revision

The release includes the verified calculator safety change at `9b2906785a6b7ba77b7b39a66de9e1ae8418e339`. The launcher now pins the Agent runtime to that safety revision or a documentation-only descendant. YoY requests on the affected path return verified filing excerpts when available and abstain otherwise. Numerical and citation acceptance rules remain strict.
