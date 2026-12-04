"""
Metered Anthropic client for the evaluation harness.

Every call the harness makes, including the calls the app itself makes while under
test (query rewrites and answers), goes through MeteredClient. It does five things
the eval-health checklist asks for:

  * a hard dollar cap, computed from each response's own `usage` and `model`
  * jittered backoff on rate limits and overloads, with the attempt count recorded
  * a wall-clock ceiling per call that does not depend on the connection staying quiet
  * an assertion that the model that served the call is the model that was asked for
  * an append-only ledger (spend.jsonl), so cost is derived from recorded tokens

Server-side model fallbacks are deliberately not enabled here. A silently substituted
model would invalidate a comparison, so a refusal is recorded as an outcome instead.
"""
from __future__ import annotations

import concurrent.futures
import json
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

# US dollars per million tokens: (input, output, cache read). Cache writes bill at 1.25x input.
# Source: Anthropic first-party pricing as of 2026-11. Add a row before using another model.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}

RETRYABLE = (anthropic.APIConnectionError, anthropic.APITimeoutError,
             anthropic.RateLimitError, anthropic.InternalServerError)
MAX_ATTEMPTS = 5


class BudgetExceeded(SystemExit):
    """Raised before a call that would start past the cap. SystemExit, so app-level
    `except Exception` fallbacks (the query rewriter has one) cannot swallow it."""


class HarnessError(Exception):
    """A failure of the plumbing, never of the system under test."""

    def __init__(self, failure_class: str, message: str, meta: dict | None = None):
        super().__init__(message)
        self.failure_class = failure_class
        self.meta = meta or {}


def price_of(model: str) -> tuple[float, float, float]:
    for known, price in PRICES.items():
        if model == known or model.startswith(known + "-"):
            return price
    raise HarnessError("config", f"no price for model {model!r}; add it to PRICES in eval/harness/llm.py")


def cost_usd(model: str, usage: dict) -> float:
    p_in, p_out, p_read = price_of(model)
    return (
        usage.get("input_tokens", 0) * p_in
        + usage.get("output_tokens", 0) * p_out
        + usage.get("cache_read_input_tokens", 0) * p_read
        + usage.get("cache_creation_input_tokens", 0) * p_in * 1.25
    ) / 1e6


def usage_dict(response) -> dict:
    u = getattr(response, "usage", None)
    keys = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return {k: int(getattr(u, k, 0) or 0) for k in keys}


def served_model_ok(requested: str, served: str) -> bool:
    """An alias may resolve to a dated snapshot of itself; anything else is a substitution."""
    return served == requested or served.startswith(requested + "-")


@dataclass
class CallRecord:
    stage: str
    model: str
    usage: dict
    cost_usd: float
    latency_s: float
    attempts: int
    stop_reason: str | None


@dataclass
class Ledger:
    """Append-only spend ledger with a hard cap. Safe to share between threads."""
    path: Path
    cap_usd: float
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _total: float | None = None

    def total(self) -> float:
        with self._lock:
            return self._total_locked()

    def _total_locked(self) -> float:
        if self._total is None:
            self._total = 0.0
            if self.path.exists():
                for line in self.path.read_text().splitlines():
                    if line.strip():
                        self._total += json.loads(line)["cost_usd"]
        return self._total

    def check(self) -> None:
        with self._lock:
            spent = self._total_locked()
        if spent >= self.cap_usd:
            raise BudgetExceeded(
                f"spend cap reached: ${spent:.2f} of ${self.cap_usd:.2f}. "
                "Raise it with --budget only after the owner of the API key agrees.")

    def record(self, rec: CallRecord) -> None:
        with self._lock:
            self._total_locked()
            self._total += rec.cost_usd
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps({"ts": round(time.time(), 1), **rec.__dict__}) + "\n")

    def by_stage(self) -> dict:
        out: dict = {}
        if self.path.exists():
            for line in self.path.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    s = out.setdefault(r["stage"], {"calls": 0, "cost_usd": 0.0})
                    s["calls"] += 1
                    s["cost_usd"] += r["cost_usd"]
        return out


class _Messages:
    def __init__(self, owner: "MeteredClient"):
        self._owner = owner

    def create(self, **kw):
        return self._owner._create(**kw)


class MeteredClient:
    """Drop-in for `anthropic.Anthropic` wherever only `.messages.create` is used."""

    def __init__(self, inner, ledger: Ledger, timeout_s: float = 240.0):
        self._inner = inner
        self.ledger = ledger
        self.timeout_s = timeout_s
        self.messages = _Messages(self)
        self._tl = threading.local()
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=64, thread_name_prefix="api")

    # The stage label and the last call's record are per thread, so concurrent cases don't mix.
    def stage(self, name: str) -> "MeteredClient":
        self._tl.stage = name
        self._tl.last = None
        self._tl.error = None
        return self

    @property
    def last(self) -> CallRecord | None:
        return getattr(self._tl, "last", None)

    @property
    def last_error(self) -> HarnessError | None:
        return getattr(self._tl, "error", None)

    def _create(self, **kw):
        stage = getattr(self._tl, "stage", "unlabelled")
        model = kw["model"]
        price_of(model)  # fail before spending if the model has no price row
        attempts = 0
        while True:
            self.ledger.check()
            attempts += 1
            t0 = time.time()
            future = self._pool.submit(self._inner.messages.create, **kw)
            try:
                response = future.result(timeout=self.timeout_s)
            except concurrent.futures.TimeoutError:
                # The ceiling frees this worker; the abandoned request may still finish and bill.
                err = HarnessError("timeout", f"{stage}: no response within {self.timeout_s:.0f}s",
                                   {"attempts": attempts})
                self._tl.error = err
                raise err from None
            except RETRYABLE as exc:
                if attempts >= MAX_ATTEMPTS:
                    err = HarnessError("serving", f"{stage}: {type(exc).__name__} after {attempts} attempts",
                                       {"attempts": attempts})
                    self._tl.error = err
                    raise err from exc
                time.sleep(min(60.0, (2 ** attempts) * (0.5 + random.random())))
                continue
            except anthropic.APIStatusError as exc:
                err = HarnessError("serving", f"{stage}: HTTP {exc.status_code}: {str(exc)[:300]}",
                                   {"attempts": attempts})
                self._tl.error = err
                raise err from exc
            latency = time.time() - t0  # the successful request only; backoff sleeps are excluded
            usage = usage_dict(response)
            try:
                cost = cost_usd(response.model, usage)
            except HarnessError:  # served by a model with no price row: bill at the requested model's rate
                cost = cost_usd(model, usage)
            rec = CallRecord(stage, response.model, usage, cost,
                             round(latency, 3), attempts, getattr(response, "stop_reason", None))
            self.ledger.record(rec)  # billed even if the checks below fail
            self._tl.last = rec
            if not served_model_ok(model, response.model):
                err = HarnessError("served_model_mismatch",
                                   f"{stage}: asked for {model}, served by {response.model}", {"attempts": attempts})
                self._tl.error = err
                raise err
            return response


def text_of(response) -> str:
    return "".join(b.text for b in response.content if getattr(b, "type", "") == "text")


def ask_json(client: MeteredClient, stage: str, model: str, system: str, user: str, schema: dict,
             effort: str | None = "low", max_tokens: int = 4000, thinking: dict | None = None) -> tuple[dict, CallRecord]:
    """One structured-output call. The schema makes the parse deterministic; a clipped or
    refused response is a harness error, never a grade."""
    output_config: dict = {"format": {"type": "json_schema", "schema": schema}}
    if effort:
        output_config["effort"] = effort
    kw: dict = dict(model=model, max_tokens=max_tokens, system=system,
                    messages=[{"role": "user", "content": user}], output_config=output_config)
    if thinking:
        kw["thinking"] = thinking
    response = client.stage(stage).messages.create(**kw)
    rec = client.last
    if response.stop_reason in ("max_tokens", "refusal"):
        raise HarnessError("judge_" + response.stop_reason, f"{stage}: stop_reason={response.stop_reason}")
    try:
        return json.loads(text_of(response)), rec
    except json.JSONDecodeError as exc:
        raise HarnessError("unparseable", f"{stage}: {exc}") from exc


def make_client(ledger: Ledger, api_key: str, timeout_s: float = 240.0) -> MeteredClient:
    import httpx
    inner = anthropic.Anthropic(
        api_key=api_key,
        max_retries=0,  # retries happen above, where they are counted
        http_client=httpx.Client(timeout=httpx.Timeout(timeout_s, connect=15.0)),
    )
    return MeteredClient(inner, ledger, timeout_s)
