"""Durable, process-safe reservation ledger for a local rehearsal."""
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


class BudgetExceeded(RuntimeError):
    pass


class RehearsalBudget:
    LIMIT = 100_000_000  # nanodollars, USD 0.10

    def __init__(self, path, opening=None):
        self.path = Path(path)
        with self._locked() as (file, events):
            if not events:
                if type(opening) is not int or not 0 <= opening <= self.LIMIT:
                    raise ValueError("New ledger requires the prior accounted spend")
                self._append(file, {"opening": opening})
            elif opening is not None and opening != events[0]["opening"]:
                raise ValueError("Opening balance cannot change on restart")

    @contextmanager
    def _locked(self):
        with open(self.path, "a+", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            file.seek(0)
            yield file, [json.loads(line) for line in file]

    @staticmethod
    def _append(file, event):
        file.write(json.dumps(event, separators=(",", ":")) + "\n")
        file.flush()
        os.fsync(file.fileno())

    @staticmethod
    def _balances(events):
        balances = {}
        for event in events[1:]:
            balances[event["id"]] = event.get("actual", event.get("reserved"))
        return balances

    def reserve(self, projected):
        if type(projected) is not int or projected <= 0:
            raise ValueError("Reservation must be a positive integer")
        with self._locked() as (file, events):
            if events[0]["opening"] + sum(self._balances(events).values()) + projected > self.LIMIT:
                raise BudgetExceeded("Rehearsal budget limit reached")
            request_id = uuid4().hex
            self._append(file, {"id": request_id, "reserved": projected})
            return request_id

    def reconcile(self, request_id, actual):
        with self._locked() as (file, events):
            latest = next(event for event in reversed(events[1:]) if event["id"] == request_id)
            if "reserved" not in latest:
                raise ValueError("Reservation already reconciled")
            if actual is None:
                # A failed, interrupted, or unmetered call keeps its maximum.
                actual = latest["reserved"]
            if type(actual) is not int or actual < 0:
                raise ValueError("Invalid provider charge")
            self._append(file, {"id": request_id, "actual": actual})

    def total(self):
        with self._locked() as (_, events):
            return events[0]["opening"] + sum(self._balances(events).values())
