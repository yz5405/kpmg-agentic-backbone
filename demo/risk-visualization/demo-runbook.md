# Conditional live demo runbook

The mandatory gate covers Apple FY2024 net sales and McKesson AI risk evolution. Both passed one live Full-mode browser attempt on the integrated UI at `33b3046d1c4d9a512a131e6e983cf9c77721fdf4`. The final live run is recorded as **2/3**. The Microsoft–Apple peer-risk attempt returned an aggregate error after 12.54 seconds. Its query-understanding call succeeded and the UI cleared the preceding chart. The failed record remains in the local acceptance package.

## Start and check

Follow [the release setup instructions](README.md) with the existing approved credential sources and rehearsal budget ledger. Launch the candidate on port 8791. Wait for `/health` to return HTTP 200 and open `/explorer`. Keep the existing Full-mode service on port 8778 for fallback. Avoid spending model calls on warm-up. The launcher warms Full233 at startup. Have the SEC links and acceptance screenshots available as reference material.

## Mandatory sequence

1. **Apple FY2024 net sales** · “What was Apple's total net sales in fiscal year 2024?” Click the preset and submit it. Show the validated answer of **$391,035 million** for the year ended September 28, 2024. Open the [FY2024 Apple Form 10-K](https://www.sec.gov/Archives/edgar/data/320193/000032019324000123/aapl-20240928.htm). Expected route is Vector RAG. The browser displays the live trace ID. The chart stays hidden.
2. **McKesson AI risk** · “When did McKesson first list artificial intelligence as a risk, and how has its disclosure evolved over time?” Show the first listing in FY2024, then select **View risk dashboard**. Show **2, 4 and 5 disclosed risk claims** for FY2024–FY2026 and open **View data table**. Explain that the chart counts labeled claims in the loaded filings and does not quantify severity. Open the selected [FY2024](https://www.sec.gov/Archives/edgar/data/927653/000092765324000035/) and [FY2026](https://www.sec.gov/Archives/edgar/data/927653/000092765326000069/) filing links. FY2025 has a returned count and no selected citation in the accepted trace.

## Optional scenario and fallback

**Peer risk** · “Compare primary risk themes for Microsoft and Apple in FY2025.” Use only after the mandatory sequence, if time allows. Successful responses can display shared and issuer-specific themes, with citations for each company. The GraphRAG aggregate has an intermittent failure. If the request fails, continue the presentation. The chart stays hidden when the current response supplies no complete aggregate. The prior retrieval-mode pass does not guarantee live Full-mode availability.

If port 8791 becomes unavailable, move to port 8778 using its existing configuration. State that the fallback UI does not show the new dashboard. Preserve the failed responses and avoid rerunning a failed question to change the acceptance result.

## Calculator safety update

The isolated Full-mode safety gate passed all eight requests. Apple returned the validated net-sales figure and McKesson rendered the live chart with SEC evidence. Five previously misrouted growth questions and one formerly supported YoY calculation returned filing evidence only. The demo now withholds deterministic YoY figures until the requested metric, issuer scope, and reporting periods can be bound to the calculation. The verified two-company difference remains available. The Microsoft–Apple peer-risk preset remains optional because of the previously observed intermittent aggregate failure.

The safety run used `9b2906785a6b7ba77b7b39a66de9e1ae8418e339`. Its 272 offline regression passes and eight targeted browser results measure the safety change. The original evaluation commits and scoring remain the reference for overall accuracy.
