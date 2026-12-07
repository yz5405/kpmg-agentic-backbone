from concurrent.futures import ThreadPoolExecutor

import pytest

from scripts.rehearsal_budget import BudgetExceeded, RehearsalBudget


def test_success_releases_unused_reserve_and_restart_preserves_actual(tmp_path):
    path = tmp_path / "ledger"
    ledger = RehearsalBudget(path, 40_000_000)
    call = ledger.reserve(40_000_000)
    assert ledger.total() == 80_000_000
    ledger.reconcile(call, 1_000_000)
    reopened = RehearsalBudget(path)
    assert reopened.total() == 41_000_000
    reopened.reserve(59_000_000)
    with pytest.raises(ValueError):
        RehearsalBudget(path, 0)


def test_unknown_failed_and_interrupted_calls_keep_reserves(tmp_path):
    path = tmp_path / "ledger"
    ledger = RehearsalBudget(path, 40_000_000)
    failed = ledger.reserve(20_000_000)
    ledger.reconcile(failed, None)
    ledger.reserve(30_000_000)
    reopened = RehearsalBudget(path)
    assert reopened.total() == 90_000_000
    with pytest.raises(BudgetExceeded):
        reopened.reserve(11_000_000)
    with pytest.raises(ValueError):
        reopened.reconcile(failed, 0)


def test_concurrent_ledgers_use_one_ceiling(tmp_path):
    path = tmp_path / "ledger"
    RehearsalBudget(path, 60_000_000)

    def attempt(_):
        try:
            return RehearsalBudget(path).reserve(11_000_000)
        except BudgetExceeded:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        accepted = [x for x in pool.map(attempt, range(12)) if x]
    assert len(accepted) == len(set(accepted)) == 3
    assert RehearsalBudget(path).total() == 93_000_000
