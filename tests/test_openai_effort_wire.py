"""OpenAI-compatible ``reasoning_effort`` encoding over the real HTTP mock boundary."""

from __future__ import annotations

import json
from typing import Callable, Literal

import httpx
import pytest

from call_attempt_state import CallAttemptState
from config_schema import AgentConfig, ResolvedProviderConnection
from llm_client import LLMClient
from model_effort import EffortIntent, NamedEffort, ToggleEffort
from model_registry import ModelMetadata, ModelRecord, RunModel
from providers._errors import LLMPermanentError

Handler = Callable[[httpx.Request], httpx.Response]
_OFFICIAL = "https://api.openai.com"
_CUSTOM = "https://llm.example.test/proxy"


def _client(
    handler: Handler,
    effort: EffortIntent | None,
    *,
    adapter: Literal["openai", "anthropic", "google"] = "openai",
    endpoint: str = _OFFICIAL,
    upstream: str = "gpt-4.1",
    graph: bool = False,
) -> LLMClient:
    """Build a real pinned client whose only substitute is the HTTP transport."""
    model = ModelRecord(
        f"p/{upstream}", "p", upstream, upstream,
        ModelMetadata(context_tokens=8192, output_tokens=2048, tool_calling=True),
    )
    connection = ResolvedProviderConnection("p", adapter, endpoint, 20, "fake-key")
    factory = LLMClient.for_graph_extraction if graph else LLMClient
    return factory(
        RunModel(model, connection, 1, 1, effort),
        agent_config=AgentConfig(ctx_max_tokens=4096),
        http_transport=httpx.MockTransport(handler),
    )


def _ok(_request: httpx.Request) -> httpx.Response:
    """Return a minimal OpenAI-compatible completion."""
    return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})


def _recorder(captured: list[httpx.Request]) -> Handler:
    """Return a handler that records each request and answers successfully."""
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _ok(request)
    return handler


def _send_text(client: LLMClient, *, json_mode: bool = False) -> CallAttemptState:
    """Send one counted text request and return its attempt state."""
    state = CallAttemptState(2, 0)
    with client.bind_attempt(state):
        client.chat([{"role": "user", "content": "hi"}], json_mode=json_mode)
    return state


@pytest.mark.parametrize("value", ["high", "low", "none", "minimal", "ultra-deep-2"])
@pytest.mark.parametrize("endpoint", [_OFFICIAL, _CUSTOM])
def test_named_effort_is_sent_as_exact_reasoning_effort(value: str, endpoint: str) -> None:
    """The pinned named value reaches official and custom endpoints verbatim."""
    captured: list[httpx.Request] = []
    client = _client(_recorder(captured), NamedEffort(value), endpoint=endpoint)
    state = _send_text(client)

    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == f"{endpoint}/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer fake-key"
    payload = json.loads(request.content)
    assert payload["reasoning_effort"] == value
    assert payload["model"] == "gpt-4.1"
    assert state.outbound_attempts == 1
    client.close()


@pytest.mark.parametrize("effort", [ToggleEffort(True), ToggleEffort(False), "high"])
def test_unsupported_or_malformed_pin_fails_closed_before_counted_send(effort: object) -> None:
    """A toggle or non-intent pin is never dropped or translated; nothing is sent."""
    captured: list[httpx.Request] = []
    client = _client(_recorder(captured), effort)  # type: ignore[arg-type]
    state = CallAttemptState(2, 0)

    with client.bind_attempt(state), pytest.raises(LLMPermanentError, match="effort"):
        client.chat([{"role": "user", "content": "hi"}])

    assert captured == []
    assert state.outbound_attempts == 0
    client.close()


def _legacy_client(handler: Handler) -> LLMClient:
    """Build the pre-effort four-field ``RunModel`` client for byte comparison."""
    model = ModelRecord(
        "p/gpt-4.1", "p", "gpt-4.1", "gpt-4.1",
        ModelMetadata(context_tokens=8192, output_tokens=2048, tool_calling=True),
    )
    connection = ResolvedProviderConnection("p", "openai", _OFFICIAL, 20, "fake-key")
    return LLMClient(
        RunModel(model, connection, 1, 1),
        agent_config=AgentConfig(ctx_max_tokens=4096),
        http_transport=httpx.MockTransport(handler),
    )


@pytest.mark.parametrize("json_mode", [False, True])
def test_default_effort_omits_field_and_is_wire_equivalent(json_mode: bool) -> None:
    """Default effort omits ``reasoning_effort`` and matches the pre-effort bytes."""
    captured: list[httpx.Request] = []
    baseline: list[httpx.Request] = []
    client = _client(_recorder(captured), None)
    legacy = _legacy_client(_recorder(baseline))
    _send_text(client, json_mode=json_mode)
    _send_text(legacy, json_mode=json_mode)

    assert "reasoning_effort" not in json.loads(captured[0].content)
    assert captured[0].content == baseline[0].content
    assert captured[0].url == baseline[0].url
    client.close()
    legacy.close()


def test_json_and_native_modes_carry_effort_and_exact_tool_schemas() -> None:
    """JSON and native requests both carry the pinned effort; tools stay exact."""
    captured: list[httpx.Request] = []
    client = _client(_recorder(captured), NamedEffort("none"), endpoint=_CUSTOM)
    tools = [{
        "type": "function",
        "function": {
            "name": "lookup",
            "x-function-extension": {"retained": True},
            "parameters": {"type": "object", "properties": {"v": {"type": "string", "pattern": "^a$"}}},
        },
    }]
    expected_tools = json.loads(json.dumps(tools))
    _send_text(client, json_mode=True)
    native_state = CallAttemptState(1, 0)
    with client.bind_attempt(native_state):
        client.chat_with_tools([{"role": "user", "content": "n"}], tools)

    json_payload = json.loads(captured[0].content)
    native_payload = json.loads(captured[1].content)
    assert json_payload["reasoning_effort"] == "none"
    assert json_payload["response_format"] == {"type": "json_object"}
    assert native_payload["reasoning_effort"] == "none"
    assert native_payload["tools"] == expected_tools
    assert native_payload["tool_choice"] == "auto"
    assert str(captured[1].url) == f"{_CUSTOM}/v1/chat/completions"
    assert native_state.mode == "native"
    assert native_state.outbound_attempts == 1
    client.close()


def test_provider_rejection_is_sanitized_and_sent_once_with_pinned_effort() -> None:
    """A rejection is sanitized, counted once and never retried with changed effort."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            400,
            json={"error": {"code": "invalid_request_error",
                            "message": "unsupported reasoning_effort secret-detail"}},
        )

    client = _client(handler, NamedEffort("ultra-deep-2"))
    state = CallAttemptState(1, 0)
    with client.bind_attempt(state), pytest.raises(LLMPermanentError) as excinfo:
        client.chat([{"role": "user", "content": "hi"}])

    assert len(captured) == 1
    payload = json.loads(captured[0].content)
    assert payload["reasoning_effort"] == "ultra-deep-2"
    assert payload["model"] == "gpt-4.1"
    assert "secret-detail" not in str(excinfo.value)
    assert state.outbound_attempts == 1
    client.close()


def test_graph_extraction_ignores_user_effort_and_keeps_graph_policy() -> None:
    """Auxiliary graph extraction never carries the user effort."""
    captured: list[httpx.Request] = []
    client = _client(_recorder(captured), NamedEffort("high"), graph=True)
    _send_text(client)

    payload = json.loads(captured[0].content)
    assert "reasoning_effort" not in payload
    assert payload["max_completion_tokens"] == 1024
    client.close()


def _google_reply(request: httpx.Request) -> httpx.Response:
    """Answer Google text or OpenAI-compatible native requests."""
    if request.url.path.endswith(":generateContent"):
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})
    return _ok(request)


@pytest.mark.parametrize("effort", [None, NamedEffort("high"), ToggleEffort(True)])
def test_google_text_and_native_helper_reuse_never_receive_effort(
    effort: EffortIntent | None,
) -> None:
    """Google reuses the OpenAI builder for native tools but never gets effort."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _google_reply(request)

    client = _client(handler, effort, adapter="google",
                     endpoint="https://generativelanguage.googleapis.com", upstream="gemini-x")
    _send_text(client)
    with client.bind_attempt(CallAttemptState(1, 0)):
        client.chat_with_tools(
            [{"role": "user", "content": "n"}],
            [{"type": "function", "function": {"name": "f", "parameters": {"type": "object"}}}],
        )

    assert len(captured) == 2
    assert captured[1].url.path.endswith("/openai/chat/completions")
    for request in captured:
        assert "reasoning_effort" not in json.loads(request.content)
    client.close()


@pytest.mark.parametrize("effort", [None, NamedEffort("high")])
def test_anthropic_request_is_unchanged_by_effort(effort: EffortIntent | None) -> None:
    """Anthropic receives no effort field from this change."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "{}"}]})

    client = _client(handler, effort, adapter="anthropic",
                     endpoint="https://api.anthropic.com", upstream="claude-x")
    _send_text(client)

    payload = json.loads(captured[0].content)
    assert "reasoning_effort" not in payload
    assert set(payload) == {"model", "messages", "max_tokens"}
    client.close()
