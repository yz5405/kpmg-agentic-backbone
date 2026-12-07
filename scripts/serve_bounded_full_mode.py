"""Local bounded acceptance launcher. Logs only usage and error identifiers."""
import json, os, sys, threading, time
from pathlib import Path
from decimal import Decimal
from rehearsal_budget import BudgetExceeded, RehearsalBudget
from agent import answer_node

import httpx
import uvicorn
from agent.llm_client import ChatCompletionClient, CompletionError

out = Path(os.environ["KPMG_FULL_USAGE_PATH"]).expanduser().resolve()
lock = threading.Lock()
calls = 0
stopped = False
max_completion_tokens = min(2048, int(os.environ.get("KPMG_FULL_MAX_OUTPUT", "2048")))
max_payload_bytes = min(100_000, int(os.environ.get("KPMG_FULL_MAX_PAYLOAD", "100000")))
prior = os.environ.get("KPMG_FULL_PRIOR_USD")
ledger = RehearsalBudget(
    Path(os.environ["KPMG_FULL_LEDGER_PATH"]).expanduser(),
    int(Decimal(prior) * 1_000_000_000) if prior is not None else None,
)
model = "gpt-5-mini"

# Opt-in local capture for a single controlled browser run. No HTTP headers,
# client configuration, or raw provider exception messages are retained.
capture_dir = os.environ.get("KPMG_FULL_DIAGNOSTICS_DIR")

def capture(name, data):
    if not capture_dir:
        return
    path = Path(capture_dir)
    if not path.is_dir() or path.is_symlink() or path.stat().st_mode & 0o077:
        raise RuntimeError("Diagnostics require a private directory (mode 700)")
    with open(path / name, "x", opener=lambda file, flags: os.open(file, flags, 0o600)) as f:
        json.dump(data, f)

validate_amounts = answer_node.supported_answer_amounts

def capture_validation(answer, passages, **kwargs):
    result = validate_amounts(answer, passages, **kwargs)
    if capture_dir and not result:
        try:
            capture(f"validator-rejection-{time.monotonic_ns()}.json", {"answer": answer, "passages": passages, "options": kwargs})
        except (OSError, RuntimeError) as exc:
            print(f"Validation diagnostic unavailable: {type(exc).__name__}", file=sys.stderr)
    return result

answer_node.supported_answer_amounts = capture_validation

class Meter(httpx.HTTPTransport):
    def handle_request(self, request):
        global calls, stopped
        if str(request.url) != os.environ["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions":
            raise CompletionError("Unexpected endpoint")
        body = json.loads(request.read())
        assert body["model"] == model
        body.update(max_completion_tokens=max_completion_tokens, reasoning_effort="minimal")
        payload = json.dumps(body).encode()
        with lock:
            if stopped or calls >= 20 or len(payload) > max_payload_bytes:
                raise CompletionError("Acceptance limit reached")
            try:
                reservation_id = ledger.reserve(len(payload) * 250 + max_completion_tokens * 2000)
            except BudgetExceeded as exc:
                raise CompletionError(str(exc)) from None
            calls += 1
            number = calls
        req = httpx.Request(request.method, request.url, content=payload, extensions=request.extensions,
                            headers={k:v for k,v in request.headers.items() if k.lower()!="content-length"})
        start = time.monotonic()
        stage = "query_understanding" if "Extract financial query parameters" in body["messages"][0]["content"] else "answer_generation"
        row = {"call":number,"stage":stage,"requested_model":model,"reservation_id":reservation_id}
        actual = None
        try:
            response = super().handle_request(req)
            response.read()
            data = response.json()
            usage = data.get("usage") or {}
            row.update(http_status=response.status_code, model=data.get("model"), request_id=response.headers.get("x-request-id"),
                       error_code=(data.get("error") or {}).get("code"))
            if usage:
                i, o = usage.get("prompt_tokens"), usage.get("completion_tokens")
                cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
                if all(type(n) is int and n >= 0 for n in (i, o, cached)) and cached <= i:
                    actual = (i - cached) * 250 + cached * 25 + o * 2000
                    row.update(input_tokens=i, output_tokens=o, cached_tokens=cached,
                               estimated_usd=actual / 1_000_000_000)
            try:
                if capture_dir and stage == "answer_generation" and response.is_success:
                    capture(f"answer-completion-{reservation_id}.json", {
                        "request_id": row["request_id"],
                        "messages": body["messages"],
                        "output": data["choices"][0]["message"]["content"],
                    })
            except (OSError, RuntimeError, KeyError, IndexError, TypeError) as exc:
                row["capture_error_type"] = type(exc).__name__
            if response.status_code >= 400:
                with lock: stopped = True
            return response
        except Exception as exc:
            with lock: stopped = True
            row["error_type"] = type(exc).__name__
            raise
        finally:
            ledger.reconcile(reservation_id, actual)
            row["latency_ms"] = round(1000*(time.monotonic()-start),2)
            with lock, out.open("a") as f: f.write(json.dumps(row)+"\n")

old = ChatCompletionClient.__init__
def init(self, **kwargs):
    old(self, **{**kwargs, "transport": Meter()})
ChatCompletionClient.__init__ = init
if out.exists():
    sys.exit("Usage journal exists; preserve it before any separately authorized batch.")
uvicorn.run("api.main:app",host="127.0.0.1",port=int(os.environ.get("KPMG_LOCAL_FULL_PORT","8770")),limit_concurrency=5)
