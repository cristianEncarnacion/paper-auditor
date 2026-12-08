"""
Claude client with JSON output, prompt caching, model fallback and cost accounting.

The key is read only from the environment (or a local, git-ignored `.env` file):
    ANTHROPIC_API_KEY
Models can be overridden with:
    AUDITOR_MODEL_FAST    extraction / bulk work          (default: Claude Sonnet 5.5)
    AUDITOR_MODEL_STRONG  verdicts, synthesis, analysis   (default: Claude Fable 5.2)
    AUDITOR_EFFORT_FAST / AUDITOR_EFFORT_STRONG   low|medium|high|xhigh|max (default: strong=medium, fast=model default)

Cost/speed design: every call for the same paper shares one large `context` block (the paper
with its span ids). The strong model reads it many times, so there it is sent with `cache_control`
and after the first call it comes from the prompt cache at a fraction of the input price. The
fast model reads it once (claim extraction), so it does not pay to write a cache nobody reads.

Calls are bounded (AUDITOR_MAX_CONCURRENT_CALLS) and a rate-limit answer is waited out for a
while (RATE_LIMIT_WAITS) before the request is given up.

Every other module talks to models ONLY through `LLM.complete_json`, so tests can pass a
`FakeLLM` and never touch the network.

@author Cristian Encarnacion
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Optional, Protocol

from auditor.models import RunStats

logger = logging.getLogger(__name__)

ENV_API_KEY = "ANTHROPIC_API_KEY"
ENV_CACHE_DIR = "AUDITOR_CACHE_DIR"
ENV_MAX_CALLS = "AUDITOR_MAX_CONCURRENT_CALLS"
ENV_FILE = ".env"
DEFAULT_CACHE_DIR = ".auditor_cache"
TIER_FAST = "fast"       # claim extraction, scan transcription
TIER_STRONG = "strong"   # verdicts, gaps, recommendation, figures
TIER_PLAN = "plan"       # decides whether and how a claim can be recomputed (fast model, full effort)
TIER_CODE = "code"       # writes the re-analysis scripts (strong model, low effort)
ENV_MODEL = {TIER_FAST: "AUDITOR_MODEL_FAST", TIER_STRONG: "AUDITOR_MODEL_STRONG",
             TIER_PLAN: "AUDITOR_MODEL_PLAN", TIER_CODE: "AUDITOR_MODEL_CODE"}
ENV_EFFORT = {TIER_FAST: "AUDITOR_EFFORT_FAST", TIER_STRONG: "AUDITOR_EFFORT_STRONG",
              TIER_PLAN: "AUDITOR_EFFORT_PLAN", TIER_CODE: "AUDITOR_EFFORT_CODE"}
DEFAULT_MODELS = {TIER_FAST: "claude-sonnet-5-5", TIER_STRONG: "claude-fable-5-2"}
INHERITS_MODEL = {TIER_PLAN: TIER_FAST, TIER_CODE: TIER_STRONG}   # unless its own variable is set
VALID_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Benchmarked (docs/MODEL_BENCHMARK.md). Judgment: Fable 5.2 at "medium" was faster, cheaper and better
# calibrated than at its default. Scripts: "low" gave the same results as "medium" at about half the
# cost and time. Extraction: Sonnet 5.5 at "medium" took half the time with the same headline claims.
# Planning keeps the model's default effort: at "medium" it declined re-analyses that were feasible.
DEFAULT_EFFORTS = {TIER_FAST: "medium", TIER_STRONG: "medium", TIER_CODE: "low"}
# If the strong model is not available for the key being used, fall back in this order.
FALLBACK_CHAIN = ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"]
SDK_MAX_RETRIES = 4
# Requests in flight at once, over all papers. The default is about what four papers in parallel reach.
DEFAULT_MAX_CALLS = 32
# After the SDK's own retries: seconds to wait before asking again when the key is rate limited or
# the API is overloaded. A slower review is better than a claim left unassessed; past these waits
# the request fails and the stage is reported as not run.
RATE_LIMIT_WAITS = (10.0, 20.0, 40.0)
OVERLOADED_STATUS = 529
EFFORT_REJECTED = re.compile(r"effort|output_config", re.I)
JSON_REPAIR_ATTEMPTS = 1
JSON_REPAIR_SYSTEM = "Fix this into valid JSON. Output only the JSON."
# Thinking models spend part of max_tokens reasoning before the answer: give them room.
MIN_MAX_TOKENS = {TIER_FAST: 8000, TIER_PLAN: 8000, TIER_STRONG: 16000, TIER_CODE: 16000}
MAX_TOKENS_CEILING = 32000
MIN_CACHEABLE_CHARS = 4000

# USD per million tokens: input, output, 5-minute cache write, cache read.
# Source: platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-07).
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-fable-5-2": (8.0, 40.0, 10.0, 0.20),
    "claude-opus-5-5": (4.0, 20.0, 5.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 2.50, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01),
}

ACCOUNT_ERROR = re.compile(r"credit balance|billing|account (?:is )?(?:disabled|suspended)", re.I)
MAX_ERROR_CHARS = 200
_JSON_BLOCK = re.compile(r"\{.*\}|\[.*\]", re.DOTALL)


def _first_line(message: str) -> str:
    return message.strip().splitlines()[0][:MAX_ERROR_CHARS] if message.strip() else ""


class LLMProtocol(Protocol):
    stats: RunStats

    def complete_json(self, system: str, user: str, tier: str = TIER_FAST,
                      images: Optional[list[Path]] = None, max_tokens: int = 4096,
                      context: Optional[str] = None) -> Any: ...


def load_env_file(path: Path = Path(ENV_FILE)) -> None:
    """Minimal .env loader (KEY=VALUE lines). Never overrides variables already set."""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def parse_json(text: str) -> Any:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n|\n```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = _JSON_BLOCK.search(text)
        if not match:
            raise
        return json.loads(match.group(0))


def _add_usage(stats: RunStats, model: str, usage: Any) -> None:
    stats.input_tokens += (getattr(usage, "input_tokens", 0) or 0) + \
        (getattr(usage, "cache_creation_input_tokens", 0) or 0) + \
        (getattr(usage, "cache_read_input_tokens", 0) or 0)
    stats.output_tokens += getattr(usage, "output_tokens", 0) or 0
    stats.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
    stats.cost_usd += cost_usd(model, usage)
    if model not in stats.models:
        stats.models.append(model)


def price_of(model: str) -> Optional[tuple[float, float, float, float]]:
    """Price of a model, also when its id carries a date ("claude-sonnet-5-5-20261101")."""
    if model in PRICES:
        return PRICES[model]
    return next((price for name, price in PRICES.items() if model.startswith(name + "-")), None)


def _max_calls() -> int:
    try:
        return max(1, int(os.getenv(ENV_MAX_CALLS) or DEFAULT_MAX_CALLS))
    except ValueError:
        return DEFAULT_MAX_CALLS


def cost_usd(model: str, usage: Any) -> float:
    price = price_of(model)
    if not price or usage is None:
        return 0.0
    p_in, p_out, p_write, p_read = price
    tokens_in = getattr(usage, "input_tokens", 0) or 0
    tokens_out = getattr(usage, "output_tokens", 0) or 0
    tokens_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    tokens_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    return (tokens_in * p_in + tokens_out * p_out + tokens_write * p_write
            + tokens_read * p_read) / 1_000_000


class LLM:
    """Thread-safe Claude client (claims are processed in parallel)."""

    def __init__(self, models: Optional[dict[str, str]] = None, cache: bool = True):
        load_env_file()
        # a key copied with a line ending (a .env file written on Windows) or with quotes is still the key
        key = (os.getenv(ENV_API_KEY) or "").strip().strip('"').strip("'").strip()
        if not key:
            raise RuntimeError(f"Set {ENV_API_KEY} (environment variable or a local .env file).")
        import anthropic

        self._client = anthropic.Anthropic(api_key=key, max_retries=SDK_MAX_RETRIES)
        self._anthropic = anthropic
        # empty values (e.g. copied from .env.example) mean "use the default"
        self.models = dict(models or {tier: os.getenv(ENV_MODEL[tier]) or default
                                      for tier, default in DEFAULT_MODELS.items()})
        for tier, parent in INHERITS_MODEL.items():
            self.models.setdefault(tier, os.getenv(ENV_MODEL[tier]) or self.models[parent])
        self.efforts = {tier: (os.getenv(var) or DEFAULT_EFFORTS.get(tier, "")).lower()
                        for tier, var in ENV_EFFORT.items()}
        self.efforts = {t: e for t, e in self.efforts.items() if e in VALID_EFFORTS}
        self.stats = RunStats(models=sorted(set(self.models.values())))
        self.unusable_reason: Optional[str] = None   # set when the API rejects the key or the account
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(_max_calls())
        self._cache_dir = Path(os.getenv(ENV_CACHE_DIR) or DEFAULT_CACHE_DIR) if cache else None
        if self._cache_dir:
            self._cache_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _key(*parts: str) -> str:
        h = hashlib.sha256()
        for part in parts:
            h.update(part.encode("utf-8"))
        return h.hexdigest()

    @staticmethod
    def _image_block(path: Path) -> dict:
        data = base64.b64encode(path.read_bytes()).decode("ascii")
        return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}

    def _system_blocks(self, system: str, context: Optional[str], cached: bool = True) -> list[dict]:
        """Context first (identical prefix across calls -> prompt-cache hits), then instructions."""
        blocks: list[dict] = []
        if context:
            block: dict = {"type": "text", "text": context}
            if cached and len(context) >= MIN_CACHEABLE_CHARS:
                block["cache_control"] = {"type": "ephemeral"}
            blocks.append(block)
        blocks.append({"type": "text", "text": system})
        return blocks

    def _fallback(self, tier: str, failed: str) -> Optional[str]:
        if failed not in FALLBACK_CHAIN:
            return None
        nxt = FALLBACK_CHAIN.index(failed) + 1
        if nxt >= len(FALLBACK_CHAIN):
            return None
        with self._lock:
            for name, model in self.models.items():   # every tier that used the unavailable model moves on
                if model == failed or name == tier:
                    self.models[name] = FALLBACK_CHAIN[nxt]
            self.stats.models = sorted(set(self.models.values()))
        logger.warning("Model %s unavailable for this key; falling back to %s", failed, FALLBACK_CHAIN[nxt])
        return FALLBACK_CHAIN[nxt]

    def scoped(self) -> ScopedLLM:
        """A view that shares client and caches but keeps its own RunStats (one per paper)."""
        return ScopedLLM(self)

    def _account(self, model: str, usage: Any, sink: Optional[RunStats] = None) -> None:
        if sink is not None:
            with self._lock:
                _add_usage(sink, model, usage)
        with self._lock:
            self.stats.input_tokens += (getattr(usage, "input_tokens", 0) or 0) + \
                (getattr(usage, "cache_creation_input_tokens", 0) or 0) + \
                (getattr(usage, "cache_read_input_tokens", 0) or 0)
            self.stats.output_tokens += getattr(usage, "output_tokens", 0) or 0
            self.stats.cache_read_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
            self.stats.cost_usd += cost_usd(model, usage)

    def _send(self, tier: str, model: str, budget: int, system_blocks: list[dict], messages: list[dict]) -> Any:
        """One request, with a slot of the concurrency limit. A rate-limit or overload answer that
        outlasts the SDK's retries is waited out; an effort setting the model rejects is dropped."""
        waits = iter(RATE_LIMIT_WAITS)
        with self._slots:
            while True:
                extra = {"output_config": {"effort": self.efforts[tier]}} if tier in self.efforts else {}
                try:
                    return self._client.messages.create(model=model, max_tokens=budget, system=system_blocks,
                                                        messages=messages, **extra)
                except self._anthropic.BadRequestError as exc:
                    if not extra or not EFFORT_REJECTED.search(str(exc)):
                        raise
                    logger.warning("%s does not accept the effort setting; continuing without it", model)
                    self.efforts.pop(tier, None)
                except self._anthropic.APIStatusError as exc:
                    busy = (isinstance(exc, self._anthropic.RateLimitError)
                            or getattr(exc, "status_code", None) == OVERLOADED_STATUS)
                    wait = next(waits, None) if busy else None
                    if wait is None:
                        raise
                    logger.warning("%s: %s; waiting %.0f s before asking again", model, exc.__class__.__name__, wait)
                    time.sleep(wait)

    def _create(self, tier: str, model: str, budget: int, system_blocks: list[dict],
                messages: list[dict], sink: Optional[RunStats] = None) -> tuple[Any, str]:
        for _ in range(len(FALLBACK_CHAIN)):
            try:
                response = self._send(tier, model, budget, system_blocks, messages)
                self._account(model, response.usage, sink)
                return response, model
            except (self._anthropic.NotFoundError, self._anthropic.PermissionDeniedError):
                failed = model
                model = self._fallback(tier, model) or ""
                if not model:   # the whole fallback chain is closed to this key
                    self.unusable_reason = f"no access to {failed} or to any fallback model"
                    raise
            except self._anthropic.APIStatusError as exc:
                if isinstance(exc, self._anthropic.AuthenticationError) or ACCOUNT_ERROR.search(str(exc)):
                    self.unusable_reason = f"{exc.__class__.__name__}: {_first_line(str(exc))}"
                raise
        raise RuntimeError("No available Claude model for this key")

    # --------------------------------------------------------------------- main
    def complete_json(self, system: str, user: str, tier: str = TIER_FAST,
                      images: Optional[list[Path]] = None, max_tokens: int = 4096,
                      context: Optional[str] = None, sink: Optional[RunStats] = None) -> Any:
        images = images or []
        model = self.models[tier]
        key = self._key(model, self.efforts.get(tier, ""), system, context or "", user,
                        *[hashlib.sha256(Path(p).read_bytes()).hexdigest() for p in images])
        cache_file = self._cache_dir / f"{key}.json" if self._cache_dir else None
        if cache_file and cache_file.exists():
            return json.loads(cache_file.read_text(encoding="utf-8"))

        content: list[dict] = [self._image_block(p) for p in images] + [{"type": "text", "text": user}]
        messages = [{"role": "user", "content": content}]
        # only the strong model reads the paper again: a cache written for another model is never read
        system_blocks = self._system_blocks(system + "\nAnswer with JSON only.", context,
                                            cached=model == self.models[TIER_STRONG])

        budget = max(max_tokens, MIN_MAX_TOKENS.get(tier, max_tokens))
        text = ""
        while True:
            response, model = self._create(tier, model, budget, system_blocks, messages, sink)
            text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
            if text.strip() or response.stop_reason != "max_tokens" or budget >= MAX_TOKENS_CEILING:
                break
            budget = min(budget * 2, MAX_TOKENS_CEILING)
            logger.info("Output budget exhausted on %s; retrying with max_tokens=%d", model, budget)
        if not text.strip():
            raise RuntimeError(f"Empty answer from {model} (stop_reason={response.stop_reason})")

        for attempt in range(JSON_REPAIR_ATTEMPTS + 1):
            try:
                result = parse_json(text)
                break
            except (json.JSONDecodeError, ValueError):
                if attempt == JSON_REPAIR_ATTEMPTS:
                    raise
                # through _send, so the repair also waits for a slot and for a rate limit to pass
                repair = self._send(TIER_FAST, self.models[TIER_FAST], MIN_MAX_TOKENS[TIER_FAST],
                                    [{"type": "text", "text": JSON_REPAIR_SYSTEM}],
                                    [{"role": "user", "content": text}])
                self._account(self.models[TIER_FAST], repair.usage, sink)
                text = "".join(b.text for b in repair.content if getattr(b, "type", "") == "text")
        if cache_file:
            # written whole and then renamed: another paper asking the same question never reads half a file
            partial = cache_file.with_name(f"{cache_file.name}.{threading.get_ident()}.tmp")
            partial.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            os.replace(partial, cache_file)
        return result


class ScopedLLM:
    """Per-paper view of an LLM: same client and caches, separate cost accounting."""

    def __init__(self, parent: LLM):
        self._parent = parent
        self.models = parent.models
        self.stats = RunStats()

    @property
    def unusable_reason(self) -> Optional[str]:
        return self._parent.unusable_reason

    def complete_json(self, system: str, user: str, tier: str = TIER_FAST,
                      images: Optional[list[Path]] = None, max_tokens: int = 4096,
                      context: Optional[str] = None) -> Any:
        return self._parent.complete_json(system, user, tier=tier, images=images, max_tokens=max_tokens,
                                          context=context, sink=self.stats)


class FakeLLM:
    """Deterministic stand-in for tests: returns queued responses in order."""

    def __init__(self, responses: Optional[list[Any]] = None):
        self.responses = list(responses or [])
        self.calls: list[dict] = []
        self.stats = RunStats(models=["fake"])
        self._lock = threading.Lock()

    def complete_json(self, system: str, user: str, tier: str = TIER_FAST,
                      images: Optional[list[Path]] = None, max_tokens: int = 4096,
                      context: Optional[str] = None) -> Any:
        with self._lock:
            self.calls.append({"system": system, "user": user, "tier": tier, "context": context})
            return self.responses.pop(0) if self.responses else {}
