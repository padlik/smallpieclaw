"""Cloud Ollama wire gating through the installed SDK and MockTransport."""

from __future__ import annotations

import json
from typing import Callable

import httpx
import pytest

from call_attempt_state import CallAttemptState
from config_schema import AgentConfig, ResolvedProviderConnection
from interfaces import ChatResponse
from llm_client import LLMClient
from model_effort import EffortIntent, NamedEffort, ToggleEffort
from model_registry import ModelMetadata, ModelRecord, RunModel
from providers._errors import LLMPermanentError


def _client(handler) -> LLMClient:
    model = ModelRecord(
        "cloud/model", "cloud", "model", "Cloud model",
        ModelMetadata(context_tokens=8192, output_tokens=2048, tool_calling=True),
    )
    connection = ResolvedProviderConnection(
        "cloud", "ollama", "https://ollama.com", 20, "fake-cloud-key"
    )
    return LLMClient(
        RunModel(model, connection, 1, 1),
        agent_config=AgentConfig(ctx_max_tokens=4096),
        http_transport=httpx.MockTransport(handler),
    )


def _ollama_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "model",
            "created_at": "2026-10-14T00:00:00Z",
            "message": {"role": "assistant", "content": "ok"},
            "done": True,
            "prompt_eval_count": 4,
            "eval_count": 2,
        },
    )


def test_installed_sdk_serializes_exact_pinned_cloud_request_and_counts_once() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _ollama_response()

    client = _client(handler)
    state = CallAttemptState(2, 0)

    with client.bind_attempt(state):
        assert client.chat([{"role": "user", "content": "hello"}]) == "ok"

    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert str(request.url) == "https://ollama.com/api/chat"
    assert request.headers["authorization"] == "Bearer fake-cloud-key"
    payload = json.loads(request.content)
    assert payload["model"] == "model"
    assert payload["stream"] is False
    assert payload["messages"] == [{"role": "user", "content": "hello"}]
    assert "options" not in payload
    assert state.outbound_attempts == 1
    client.close()


def test_native_tool_wire_preserves_full_schema_and_snapshots_caller_tools() -> None:
    captured: list[httpx.Request] = []
    tools = [{
        "type": "function",
        "function": {
            "name": "lookup",
            "description": "lookup café",
            "x-function-extension": {"retained": True},
            "parameters": {
                "type": "object",
                "properties": {
                    "value": {
                        "type": "string",
                        "pattern": "^[a-z]+$",
                        "minimum": 2,
                        "nullable": True,
                        "anyOf": [{"type": "string"}, {"type": "null"}],
                        "$ref": "#/$defs/Value",
                        "x-property-extension": {"retained": True},
                    }
                },
                "required": ["value"],
                "additionalProperties": False,
                "$defs": {"Value": {"type": "string", "enum": ["café", "tea"]}},
            },
        },
        "x-tool-extension": {"retained": True},
    }]
    expected_tools = json.loads(json.dumps(tools, ensure_ascii=False, allow_nan=False))
    messages = [{"role": "user", "content": "find"}]

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        # Mutating the caller's object after finalization must not mutate the body.
        tools[0]["function"]["parameters"]["properties"]["value"]["pattern"] = "changed"
        return _ollama_response()

    client = _client(handler)
    state = CallAttemptState(2, 0)
    with client.bind_attempt(state, definition_revision=17):
        response = client.chat_with_tools(messages, tools)

    assert isinstance(response, ChatResponse)
    assert json.loads(captured[0].content)["tools"] == expected_tools
    assert state.mode == "native"
    assert state.outbound_attempts == 1
    client.close()


def test_large_native_schema_is_sent_unchanged_and_counted_once() -> None:
    captured: list[httpx.Request] = []
    client = _client(lambda request: captured.append(request) or _ollama_response())
    state = CallAttemptState(1, 0)
    tools = [{
        "type": "function",
        "function": {
            "name": "large",
            "parameters": {
                "type": "object",
                "properties": {"value": {"type": "string", "description": "x" * 100_000}},
            },
        },
    }]
    with client.bind_attempt(state):
        client.chat_with_tools([{"role": "user", "content": "call"}], tools)

    assert len(captured) == 1
    assert json.loads(captured[0].content)["tools"] == tools
    assert state.outbound_attempts == 1
    client.close()


def test_empty_native_tools_remain_native_for_send() -> None:
    captured: list[httpx.Request] = []
    client = _client(lambda request: captured.append(request) or _ollama_response())

    state = CallAttemptState(1, 0)
    with client.bind_attempt(state):
        result = client.chat_with_tools([{"role": "user", "content": "hello"}], [])

    assert isinstance(result, ChatResponse)
    assert json.loads(captured[0].content)["tools"] == []
    assert state.mode == "native"
    assert state.outbound_attempts == 1
    client.close()


def test_json_mode_and_empty_native_mode_are_not_inferred_from_tools_truthiness() -> None:
    captured: list[httpx.Request] = []
    client = _client(lambda request: captured.append(request) or _ollama_response())

    json_state = CallAttemptState(1, 0)
    with client.bind_attempt(json_state):
        assert client.chat([{"role": "user", "content": "json"}], json_mode=True) == "ok"
    native_state = CallAttemptState(1, 0)
    with client.bind_attempt(native_state):
        client.chat_with_tools([{"role": "user", "content": "native"}], [])

    assert json_state.mode == "json"
    assert native_state.mode == "native"
    assert json.loads(captured[0].content)["tools"] == []
    assert json.loads(captured[1].content)["tools"] == []
    client.close()


def test_ollama_redirect_is_not_followed() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(307, headers={"Location": "https://attacker.invalid/api/chat"})

    client = _client(handler)
    state = CallAttemptState(1, 0)

    with client.bind_attempt(state), pytest.raises(Exception):
        client.chat([{"role": "user", "content": "hello"}])

    assert len(captured) == 1
    assert str(captured[0].url) == "https://ollama.com/api/chat"
    assert state.outbound_attempts == 1
    client.close()


def test_ollama_custom_or_invalid_origin_is_rejected_before_client_construction() -> None:
    model = ModelRecord("cloud/model", "cloud", "model", "Cloud model")
    connection = ResolvedProviderConnection(
        "cloud", "ollama", "https://attacker.invalid", 20, "fake-cloud-key"
    )

    with pytest.raises(Exception, match="official https://ollama.com"):
        LLMClient(
            RunModel(model, connection, 1, 1),
            agent_config=AgentConfig(),
            http_transport=httpx.MockTransport(lambda request: _ollama_response()),
        )


# --- Task 4.1: admitted effort is injected as the serialized ``think`` field ---


def _effort_client(
    handler: Callable[[httpx.Request], httpx.Response],
    effort: EffortIntent | None,
    *,
    graph: bool = False,
) -> LLMClient:
    """Build a cloud Ollama client pinned with ``effort`` over a mock transport."""
    model = ModelRecord(
        "cloud/model", "cloud", "model", "Cloud model",
        ModelMetadata(context_tokens=8192, output_tokens=2048, tool_calling=True),
    )
    connection = ResolvedProviderConnection(
        "cloud", "ollama", "https://ollama.com", 20, "fake-cloud-key"
    )
    factory = LLMClient.for_graph_extraction if graph else LLMClient
    return factory(
        RunModel(model, connection, 1, 1, effort),
        agent_config=AgentConfig(ctx_max_tokens=4096),
        http_transport=httpx.MockTransport(handler),
    )


def _send_text(client: LLMClient) -> CallAttemptState:
    """Send one counted text-mode request and return its attempt state."""
    state = CallAttemptState(2, 0)
    with client.bind_attempt(state):
        client.chat([{"role": "user", "content": "hello"}])
    return state


@pytest.mark.parametrize("value", ["max", "high", "low", "off", "ultra-deep"])
def test_named_effort_is_sent_as_exact_think_string(value: str) -> None:
    """Named effort reaches the wire as the exact advertised string, uncoerced by SDK literals."""
    captured: list[httpx.Request] = []
    client = _effort_client(lambda r: captured.append(r) or _ollama_response(), NamedEffort(value))
    state = _send_text(client)

    payload = json.loads(captured[0].content)
    assert payload["think"] == value
    assert type(payload["think"]) is str
    assert int(captured[0].headers["content-length"]) == len(captured[0].content)
    assert state.outbound_attempts == 1
    client.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_toggle_effort_is_sent_as_real_bool(enabled: bool) -> None:
    """Toggle effort reaches the wire as a real JSON boolean."""
    captured: list[httpx.Request] = []
    client = _effort_client(lambda r: captured.append(r) or _ollama_response(), ToggleEffort(enabled))
    _send_text(client)

    assert json.loads(captured[0].content)["think"] is enabled
    client.close()


def test_default_effort_omits_think_and_body_is_wire_equivalent() -> None:
    """Default effort omits ``think`` and matches the pre-effort request bytes."""
    captured: list[httpx.Request] = []
    baseline: list[httpx.Request] = []
    client = _effort_client(lambda r: captured.append(r) or _ollama_response(), None)
    legacy = _client(lambda r: baseline.append(r) or _ollama_response())
    _send_text(client)
    _send_text(legacy)

    assert "think" not in json.loads(captured[0].content)
    assert captured[0].content == baseline[0].content
    client.close()
    legacy.close()


def test_json_and_native_modes_carry_effort_and_exact_tool_schemas() -> None:
    """JSON and native modes both carry the effort; native keeps exact caller schemas."""
    captured: list[httpx.Request] = []
    client = _effort_client(lambda r: captured.append(r) or _ollama_response(), NamedEffort("max"))
    tools = [{
        "type": "function",
        "function": {
            "name": "lookup",
            "x-function-extension": {"retained": True},
            "parameters": {"type": "object", "properties": {"v": {"type": "string", "pattern": "^a$"}}},
        },
    }]
    expected_tools = json.loads(json.dumps(tools))
    with client.bind_attempt(CallAttemptState(1, 0)):
        client.chat([{"role": "user", "content": "j"}], json_mode=True)
    native_state = CallAttemptState(1, 0)
    with client.bind_attempt(native_state):
        client.chat_with_tools([{"role": "user", "content": "n"}], tools)

    json_payload = json.loads(captured[0].content)
    native_payload = json.loads(captured[1].content)
    assert json_payload["think"] == "max" and json_payload["format"] == "json"
    assert native_payload["think"] == "max"
    assert native_payload["tools"] == expected_tools
    assert native_state.outbound_attempts == 1
    client.close()


def test_graph_extraction_ignores_user_effort_and_keeps_graph_policy() -> None:
    """Graph extraction uses default effort and its fixed output policy."""
    captured: list[httpx.Request] = []
    client = _effort_client(
        lambda r: captured.append(r) or _ollama_response(), NamedEffort("max"), graph=True
    )
    _send_text(client)

    payload = json.loads(captured[0].content)
    assert "think" not in payload
    assert payload["options"] == {"num_predict": 1024, "temperature": 0.1}
    client.close()


@pytest.mark.parametrize("effort_kind", ["named", "default"])
def test_conflicting_sdk_serialized_think_is_rejected_before_counted_send(
    monkeypatch: pytest.MonkeyPatch, effort_kind: str
) -> None:
    """An SDK-serialized ``think`` that differs from the admitted value is rejected pre-send."""
    effort = NamedEffort("max") if effort_kind == "named" else None
    captured: list[httpx.Request] = []
    client = _effort_client(lambda r: captured.append(r) or _ollama_response(), effort)
    sdk = client._ollama_client
    original_chat = sdk.chat
    # Simulate an SDK path that serializes its own ``think`` value.
    monkeypatch.setattr(sdk, "chat", lambda **kwargs: original_chat(**kwargs, think="low"))
    state = CallAttemptState(1, 0)

    with client.bind_attempt(state), pytest.raises(LLMPermanentError, match="conflicting think"):
        client.chat([{"role": "user", "content": "hello"}])

    assert captured == []
    assert state.outbound_attempts == 0
    client.close()


def test_provider_rejection_of_effort_is_sanitized_and_not_retried_with_changed_effort() -> None:
    """A provider rejection is sanitized and sent exactly once with the admitted effort."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(400, json={"error": "invalid think value secret-detail"})

    client = _effort_client(handler, NamedEffort("ultra-deep"))
    state = CallAttemptState(1, 0)
    with client.bind_attempt(state), pytest.raises(LLMPermanentError) as excinfo:
        client.chat([{"role": "user", "content": "hello"}])

    assert len(captured) == 1
    assert json.loads(captured[0].content)["think"] == "ultra-deep"
    assert "secret-detail" not in str(excinfo.value)
    assert state.outbound_attempts == 1
    client.close()


@pytest.mark.parametrize(
    ("enabled", "serialized"), [(True, 1), (True, 1.0), (False, 0), (False, 0.0)]
)
def test_numeric_sdk_think_does_not_match_toggle_bool(
    monkeypatch: pytest.MonkeyPatch, enabled: bool, serialized: float
) -> None:
    """A serialized number is a conflict even where Python ``bool == int`` holds.

    The installed SDK coerces numeric ``think`` kwargs to bool, so the numeric
    value is written into the SDK-serialized body just before the hook runs.
    """
    captured: list[httpx.Request] = []
    client = _effort_client(lambda r: captured.append(r) or _ollama_response(), ToggleEffort(enabled))
    original_hook = client._handle_ollama_transport_request

    def rewrite_then_hook(request: httpx.Request, inner: httpx.BaseTransport) -> httpx.Response:
        body = json.loads(request.read())
        body["think"] = serialized
        rewritten = httpx.Request(
            request.method, request.url, headers=request.headers, content=json.dumps(body).encode()
        )
        rewritten.headers["content-length"] = str(len(rewritten.content))
        return original_hook(rewritten, inner)

    monkeypatch.setattr(client, "_handle_ollama_transport_request", rewrite_then_hook)
    state = CallAttemptState(1, 0)

    with client.bind_attempt(state), pytest.raises(LLMPermanentError, match="conflicting think"):
        client.chat([{"role": "user", "content": "hello"}])

    assert captured == []
    assert state.outbound_attempts == 0
    client.close()


@pytest.mark.parametrize("malformed", ["high", True, 1, {"value": "high"}])
def test_malformed_pinned_effort_fails_closed_before_counted_send(malformed: object) -> None:
    """A non-typed pinned effort raises a fixed sanitized error instead of omitting ``think``."""
    captured: list[httpx.Request] = []
    # Deliberately bypass the EffortIntent annotation to model a malformed pin.
    client = _effort_client(lambda r: captured.append(r) or _ollama_response(), malformed)  # type: ignore[arg-type]
    state = CallAttemptState(1, 0)

    with client.bind_attempt(state), pytest.raises(LLMPermanentError) as excinfo:
        client.chat([{"role": "user", "content": "hello"}])

    assert str(excinfo.value) == "Cloud Ollama pinned effort is invalid"
    assert repr(malformed) not in str(excinfo.value)
    assert captured == []
    assert state.outbound_attempts == 0
    client.close()


def test_graph_extraction_keeps_default_even_with_malformed_pinned_effort() -> None:
    """Graph extraction ignores user effort entirely, so a malformed pin is not consulted."""
    captured: list[httpx.Request] = []
    client = _effort_client(
        lambda r: captured.append(r) or _ollama_response(), "high", graph=True  # type: ignore[arg-type]
    )
    _send_text(client)

    assert "think" not in json.loads(captured[0].content)
    client.close()
