from time import perf_counter

from agent.risk_comparison import RiskInventory, RiskObservation, RiskScope, compare_risks


SCOPES = (RiskScope("ONE", 2023, "0000000001-23-000001", "1"),
          RiskScope("TWO", 2023, "0000000002-23-000001", "2"))


def inventory(scope, names, *, complete=True, taxonomy="v1"):
    prefix = f"https://www.sec.gov/Archives/edgar/data/{scope.cik}/{scope.accession.replace('-', '')}/"
    return RiskInventory(tuple(RiskObservation(name, scope.accession, prefix + "filing.htm") for name in names),
                         taxonomy, "primary-only", complete)


def test_complete_inventories_are_deduplicated_and_compared(monkeypatch):
    monkeypatch.setenv("KPMG_RISK_COMPARISON_ENABLED", "1")
    deadline = perf_counter() + 5
    calls = []

    def retrieve(scope, *, theme, deadline):
        calls.append((scope, deadline))
        return inventory(scope, ["shared", "shared", scope.ticker])

    result = compare_risks(SCOPES, filing_verified=lambda _: True, retrieve=retrieve, deadline=deadline)
    assert calls == [(scope, deadline) for scope in SCOPES]
    assert (result["shared"], result["left_only"], result["right_only"]) == (["shared"], ["ONE"], ["TWO"])


def test_ranked_samples_never_establish_absence(monkeypatch):
    monkeypatch.setenv("KPMG_RISK_COMPARISON_ENABLED", "1")
    result = compare_risks(SCOPES, filing_verified=lambda _: True, deadline=perf_counter() + 5,
                           retrieve=lambda scope, **_: inventory(scope, [scope.ticker], complete=False))
    assert result["status"] == "sampled"
    assert "left_only" not in result and "right_only" not in result


def test_coverage_and_deadline_prevent_retrieval(monkeypatch):
    monkeypatch.setenv("KPMG_RISK_COMPARISON_ENABLED", "1")

    def unexpected(*args, **kwargs):
        raise AssertionError("retrieval should not run")

    for verified, deadline, reason in [(False, perf_counter() + 5, "filing_coverage_unverified"),
                                        (True, perf_counter() - 1, "deadline")]:
        assert compare_risks(SCOPES, filing_verified=lambda _: verified, retrieve=unexpected,
                             deadline=deadline)["reason"] == reason


def test_wrong_filing_citation_abstains(monkeypatch):
    monkeypatch.setenv("KPMG_RISK_COMPARISON_ENABLED", "1")
    result = compare_risks(SCOPES, filing_verified=lambda _: True, deadline=perf_counter() + 5,
                           retrieve=lambda *_args, **_kwargs: inventory(SCOPES[1], ["theme"]))
    assert result["reason"] == "invalid_provenance"


def test_combined_complete_comparison_reuses_current_inventory(monkeypatch):
    monkeypatch.setenv("KPMG_RISK_COMPARISON_ENABLED", "1")
    previous = RiskScope("ONE", 2022, "0000000001-22-000001", "1")
    scopes = (*SCOPES, previous)
    categories = (["shared", "recent"], ["shared", "peer"], ["shared", "prior"])
    calls = []

    def retrieve(scope, **_):
        calls.append(scope)
        return inventory(scope, categories[scopes.index(scope)])

    result = compare_risks(scopes, filing_verified=lambda _: True, retrieve=retrieve,
                           deadline=perf_counter() + 5, combined=True)
    assert calls == list(scopes)
    assert result["peer"]["left_only"] == ["recent"]
    assert result["temporal"]["left_only"] == ["prior"]
    assert result["temporal"]["right_only"] == ["recent"]
