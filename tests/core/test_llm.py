"""
Model client configuration: tiers, inheritance, effort defaults, fallback and cost accounting.
The client is built with a placeholder key and never sends a request.

@author Cristian Encarnacion
"""
from types import SimpleNamespace

import anthropic
import pytest

from auditor import llm as llm_module
from auditor.llm import (
    DEFAULT_MODELS,
    ENV_API_KEY,
    ENV_EFFORT,
    ENV_MODEL,
    FALLBACK_CHAIN,
    LLM,
    TIER_CODE,
    TIER_FAST,
    TIER_PLAN,
    TIER_STRONG,
    cost_usd,
    parse_json,
)

PLACEHOLDER_KEY = "placeholder-not-a-real-key"


@pytest.fixture()
def clean_env(monkeypatch, tmp_path):
    for name in [*ENV_MODEL.values(), *ENV_EFFORT.values()]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_API_KEY, PLACEHOLDER_KEY + "\r")   # as read from a file with Windows line endings
    monkeypatch.chdir(tmp_path)          # no local .env file is picked up
    return monkeypatch


def test_default_tiers_models_and_efforts(clean_env):
    client = LLM(cache=False)
    assert client.models == {TIER_FAST: DEFAULT_MODELS[TIER_FAST], TIER_STRONG: DEFAULT_MODELS[TIER_STRONG],
                             TIER_PLAN: DEFAULT_MODELS[TIER_FAST], TIER_CODE: DEFAULT_MODELS[TIER_STRONG]}
    assert client.efforts == {TIER_FAST: "medium", TIER_STRONG: "medium", TIER_CODE: "low"}
    assert client._client.api_key == PLACEHOLDER_KEY           # the stray line ending is not sent as part of the key


def test_derived_tiers_follow_their_parent_unless_set(clean_env):
    clean_env.setenv(ENV_MODEL[TIER_STRONG], "claude-opus-5-5")
    clean_env.setenv(ENV_MODEL[TIER_PLAN], "claude-haiku-5-5")
    clean_env.setenv(ENV_MODEL[TIER_FAST], "")                 # empty, as copied from .env.example
    clean_env.setenv(ENV_EFFORT[TIER_CODE], "HIGH")
    clean_env.setenv(ENV_EFFORT[TIER_STRONG], "not-a-level")
    client = LLM(cache=False)
    assert client.models[TIER_CODE] == "claude-opus-5-5"
    assert client.models[TIER_PLAN] == "claude-haiku-5-5"
    assert client.models[TIER_FAST] == DEFAULT_MODELS[TIER_FAST]
    assert client.efforts[TIER_CODE] == "high" and TIER_STRONG not in client.efforts


def test_fallback_moves_every_tier_that_used_the_unavailable_model(clean_env):
    client = LLM(cache=False)
    unavailable = FALLBACK_CHAIN[0]
    assert client._fallback(TIER_STRONG, unavailable) == FALLBACK_CHAIN[1]
    assert client.models[TIER_STRONG] == client.models[TIER_CODE] == FALLBACK_CHAIN[1]
    assert client.models[TIER_FAST] == DEFAULT_MODELS[TIER_FAST]
    assert client._fallback(TIER_STRONG, FALLBACK_CHAIN[-1]) is None


def test_a_missing_key_is_reported_before_any_request(clean_env):
    clean_env.delenv(ENV_API_KEY)
    with pytest.raises(RuntimeError, match=ENV_API_KEY):
        LLM(cache=False)


def test_cost_counts_cache_writes_and_reads_at_their_own_price():
    usage = SimpleNamespace(input_tokens=1_000_000, output_tokens=1_000_000,
                            cache_creation_input_tokens=1_000_000, cache_read_input_tokens=1_000_000)
    price_in, price_out, price_write, price_read = llm_module.PRICES["claude-sonnet-5-5"]
    assert cost_usd("claude-sonnet-5-5", usage) == pytest.approx(price_in + price_out + price_write + price_read)


def test_json_is_recovered_from_fenced_or_chatty_answers():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Here it is: {"a": [1, 2]} hope it helps') == {"a": [1, 2]}
    with pytest.raises(ValueError):
        parse_json("no json here")


def test_a_rejected_account_is_remembered_as_the_reason(clean_env):
    client = LLM(cache=False)
    refusal = anthropic.BadRequestError.__new__(anthropic.BadRequestError)   # built without an HTTP response
    refusal.args = ("Your credit balance is too low to access the Anthropic API.",)

    class Refusing:
        def create(self, **kwargs):
            raise refusal

    client._client = SimpleNamespace(messages=Refusing())
    with pytest.raises(anthropic.BadRequestError):
        client.complete_json("system", "user")
    assert client.unusable_reason.startswith("BadRequestError: Your credit balance is too low")
    assert client.scoped().unusable_reason == client.unusable_reason
