"""Bounded, opt-in comparison for SEC risk evidence using verified filing scopes."""

import os
from dataclasses import dataclass
from time import perf_counter
from urllib.parse import urlsplit


@dataclass(frozen=True)
class RiskScope:
    ticker: str
    fiscal_year: int
    accession: str
    cik: str


@dataclass(frozen=True)
class RiskObservation:
    category: str
    accession: str
    citation_url: str


@dataclass(frozen=True)
class RiskInventory:
    observations: tuple[RiskObservation, ...]
    taxonomy: str
    labeling_policy: str
    complete: bool = False


def enabled():
    return os.getenv("KPMG_RISK_COMPARISON_ENABLED") == "1"


def compare_risks(scopes, *, filing_verified, retrieve, deadline, theme=None, combined=False):
    """Retrieve two or three verified filings, then compare complete sets or cited samples.

    The supplied retriever must honor the same absolute monotonic deadline and
    must attest completeness only for a supported inventory interface.
    """
    if not enabled():
        return {"status": "disabled"}
    if len(scopes) != (3 if combined else 2) or len(set(scopes)) != len(scopes):
        return {"status": "clarify", "reason": "Specify distinct company/year filings."}
    if not all(filing_verified(scope) for scope in scopes):
        return {"status": "abstain", "reason": "filing_coverage_unverified"}

    inventories = []
    for scope in scopes:
        if perf_counter() >= deadline:
            return {"status": "error", "reason": "deadline"}
        inventory = retrieve(scope, theme=theme, deadline=deadline)
        if perf_counter() >= deadline:
            return {"status": "error", "reason": "deadline"}
        if inventory is None:
            return {"status": "abstain", "reason": "missing_evidence"}
        if not all(_matches_filing(item, scope) for item in inventory.observations):
            return {"status": "abstain", "reason": "invalid_provenance"}
        inventories.append(inventory)

    if not combined:
        return {**_compare_pair(*inventories, theme), "inventories": inventories}
    peer = _compare_pair(inventories[0], inventories[1], theme)
    temporal = _compare_pair(inventories[2], inventories[0], theme)
    return {"status": "answer" if peer["status"] == temporal["status"] == "answer" else "sampled",
            "peer": peer, "temporal": temporal, "inventories": inventories}


def _compare_pair(left, right, theme):
    comparable = bool(left.taxonomy and left.labeling_policy and
                      (left.taxonomy, left.labeling_policy) == (right.taxonomy, right.labeling_policy))
    if not comparable or theme or not (left.complete and right.complete):
        return {"status": "sampled"}

    left_keys = {row.category for row in left.observations}
    right_keys = {row.category for row in right.observations}
    return {"status": "answer", "shared": sorted(left_keys & right_keys),
            "left_only": sorted(left_keys - right_keys), "right_only": sorted(right_keys - left_keys)}


def _matches_filing(item, scope):
    if not scope.cik.isdecimal() or not item.category or item.accession != scope.accession:
        return False
    try:
        url = urlsplit(item.citation_url)
    except ValueError:
        return False
    return (url.scheme == "https" and url.netloc.lower() in {"sec.gov", "www.sec.gov"}
            and url.path.startswith(f"/Archives/edgar/data/{int(scope.cik)}/{scope.accession.replace('-', '')}/"))
