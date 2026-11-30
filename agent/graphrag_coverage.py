"""Process-local, per-arm GraphRAG coverage cache."""

from datetime import datetime, timezone
from time import monotonic


class CoverageCache:
    def __init__(self, ttl_seconds=600, clock=monotonic):
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._entry = None

    def refresh(self, describe=None):
        if describe is None:
            try:
                from graphrag.mcp_server import describe_corpus
                describe = describe_corpus
            except ImportError:
                describe = lambda: {}
        try:
            report = describe()
        except Exception:
            report = {}
        loaded_at = datetime.now(timezone.utc).isoformat()
        snapshot = {}
        for arm in ("graph", "structured"):
            data = report.get(arm) or {}
            available = "filers" in data and not data.get("unavailable")
            snapshot[arm] = {
                "available": available, "loaded_at": loaded_at,
                "corpus_version": data.get("corpus_version"),
                "source": data.get("source"), "filers": data.get("filers", []),
            }
        self._entry = (self.clock() + self.ttl_seconds, snapshot)

    def snapshot(self):
        entry = self._entry
        if entry is None or self.clock() >= entry[0]:
            return {"graph": {"available": False, "stale": True},
                    "structured": {"available": False, "stale": True}}
        return entry[1]


def arm_eligibility(snapshot, ticker, periods, cik=None):
    """Only certify scopes actually identified by the arm's descriptor."""
    if snapshot.get("stale"):
        return "coverage_stale"
    if not snapshot.get("available", True) or snapshot.get("unavailable"):
        return "coverage_unavailable"
    filers = [f for f in snapshot.get("filers", [])
              if f.get("ticker") == ticker and f.get("cik")
              and (not cik or f["cik"] == cik) and f.get("filings", 0) > 0]
    if len(filers) != 1:
        return "no_filing_coverage" if not filers else "coverage_unverified"
    filer = filers[0]
    years = set(periods.get("fiscal_years") or [])
    dates = set(periods.get("period_ends") or [])
    if periods.get("fiscal_periods") or periods.get("forms") or (dates and years):
        return "period_unverified"
    if dates:
        # The endpoints are observed. Other dates inside the range may
        # be gaps, so the range is not a filing-level calendar.
        bounds = filer.get("reporting_period_end") or {}
        if not dates <= {bounds.get("earliest"), bounds.get("latest")}:
            return "period_unverified"
    if years and not years <= set(filer.get("fiscal_years") or []):
        return "no_filing_coverage"
    return "verified_filing_coverage"
