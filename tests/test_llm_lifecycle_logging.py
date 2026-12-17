"""LLM request lifecycle records (improve-log-quality D5/D6, task 7.2).

``LLMClient._logged_chat_invocation`` opens LLM_CALL and closes it with exactly
one LLM_END (success) or LLM_FAILED (failure), both sharing ``call_id`` and
carrying ``model``, ``provider`` and ``dur_ms``. Usage and finish reason come
from the per-invocation ``CallStats`` accumulator fed by ``track_usage`` and
``track_finish``; they appear on LLM_END only when reported.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import httpx
import pytest
import structlog

import agent_logging
import llm_client as lc
from model_registry import ModelMetadata
from tests.run_model_fixtures import make_run_model_client


@pytest.fixture(autouse=True)
def _clean_context():
    structlog.contextvars.clear_contextvars()
    yield
    structlog.contextvars.clear_contextvars()


@pytest.fixture
def client():
    def _unused(_request):
        raise AssertionError("the invocation is faked; no request is sent")

    return make_run_model_client(
        "openai",
        httpx.MockTransport(_unused),
        metadata=ModelMetadata(context_tokens=8192, output_tokens=1024),
        upstream_id="pinned-model",
    )


@pytest.fixture
def events(monkeypatch):
    recorded: list[tuple[str, dict, dict]] = []

    def _record(event, _message, **fields):
        recorded.append((str(event), fields, structlog.contextvars.get_contextvars()))

    monkeypatch.setattr(lc.agent_logging, "log_event", _record)
    return recorded


class _FakeStatusError(ValueError):
    """A provider failure exposing an HTTP response status (fake, no network)."""

    def __init__(self, status: int) -> None:
        super().__init__("provider said no")
        self.response = SimpleNamespace(status_code=status)


def _names(events) -> list[str]:
    return [name for name, _fields, _ctx in events]


class TestLLMEnd:
    def test_success_emits_call_then_one_end_sharing_call_id(self, client, events):
        agent_logging.bind_step(2)

        result = client._logged_chat_invocation("text", lambda: "reply")

        assert result == "reply"
        assert _names(events) == ["LLM_CALL", "LLM_END"]
        (_, call_fields, call_ctx), (_, end_fields, end_ctx) = events
        assert re.fullmatch(r"[0-9a-f]{12}", call_ctx["call_id"])
        assert end_ctx["call_id"] == call_ctx["call_id"]
        assert call_ctx["step"] == end_ctx["step"] == 2
        for fields in (call_fields, end_fields):
            assert fields["model"] == "pinned-model"
            assert fields["provider"] == "test-connection"
        assert isinstance(end_fields["dur_ms"], int) and end_fields["dur_ms"] >= 0
        assert "call_id" not in structlog.contextvars.get_contextvars()

    def test_reported_usage_and_finish_reason_are_carried(self, client, events):
        def _invoke():
            client._track_usage(120, 30)
            client._track_finish("stop")
            return "reply"

        client._logged_chat_invocation("text", _invoke)

        end_fields = events[-1][1]
        assert end_fields["tokens_in"] == 120
        assert end_fields["tokens_out"] == 30
        assert end_fields["finish_reason"] == "stop"

    def test_unreported_usage_and_finish_reason_are_omitted(self, client, events):
        client._logged_chat_invocation("text", lambda: "reply")

        end_fields = events[-1][1]
        assert not {"tokens_in", "tokens_out", "finish_reason"} & set(end_fields)

    def test_stats_do_not_leak_between_invocations(self, client, events):
        def _with_usage():
            client._track_usage(5, 6)
            client._track_finish("length")
            return "a"

        client._logged_chat_invocation("text", _with_usage)
        client._logged_chat_invocation("text", lambda: "b")

        assert not {"tokens_in", "finish_reason"} & set(events[-1][1])

    def test_provider_context_exposes_track_finish(self, client):
        context = client._provider_context("json")
        assert context.track_finish == client._track_finish


class TestLLMFailed:
    def test_http_status_failure_is_classified(self, client, events):
        def _invoke():
            raise _FakeStatusError(429)

        with pytest.raises(_FakeStatusError):
            client._logged_chat_invocation("text", _invoke)

        assert _names(events) == ["LLM_CALL", "LLM_FAILED"]
        (_, _call, call_ctx), (_, failed, failed_ctx) = events
        assert failed_ctx["call_id"] == call_ctx["call_id"]
        assert failed["error_type"] == "_FakeStatusError"
        assert failed["http_status"] == 429
        assert failed["model"] == "pinned-model"
        assert failed["provider"] == "test-connection"
        assert isinstance(failed["dur_ms"], int)
        assert "provider said no" not in repr(failed)

    def test_failure_without_status_omits_http_status(self, client, events):
        def _invoke():
            raise httpx.ConnectError("secret detail")

        with pytest.raises(httpx.ConnectError):
            client._logged_chat_invocation("text", _invoke)

        failed = events[-1][1]
        assert failed["error_type"] == "ConnectError"
        assert "http_status" not in failed
        assert failed["err"] == "connection"
        assert _names(events).count("LLM_END") == 0


# ---------------------------------------------------------------------------
# 7.3 — openai (incl. OpenAI-compatible) and ollama adapters report finish/usage
# ---------------------------------------------------------------------------

from interfaces import ProviderContext  # noqa: E402
from model_registry import ModelRecord  # noqa: E402
from providers import anthropic_provider, google_provider, ollama_provider, openai_provider  # noqa: E402

_MODEL = ModelRecord(
    "fake/m", "fake", "m", "m", ModelMetadata(50_000, None, 2048, False, True, None)
)


class _Reports:
    def __init__(self) -> None:
        self.usage: list[tuple[int, int]] = []
        self.finish: list[str] = []

    def context(self, adapter: str, *, send_json=None, ollama_client=None,
                mode: str = "json") -> ProviderContext:
        return ProviderContext(
            model=_MODEL,
            adapter=adapter,
            mode=mode,
            send_json=send_json or (lambda _payload: None),
            track_usage=lambda prompt, completion: self.usage.append((prompt, completion)),
            track_finish=self.finish.append,
            ollama_client=ollama_client,
        )


def _openai_reply(body: dict):
    return lambda _payload: httpx.Response(200, json=body)


class TestOpenAIAdapterReports:
    def test_text_reply_reports_finish_reason_and_usage(self):
        reports = _Reports()
        body = {
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 4},
        }

        text = openai_provider.chat(reports.context("openai", send_json=_openai_reply(body)),
                                    [{"role": "user", "content": "q"}], None)

        assert text == "hi"
        assert reports.usage == [(11, 4)]
        assert reports.finish == ["stop"]

    def test_native_tool_reply_reports_tool_calls_finish(self):
        reports = _Reports()
        body = {
            "choices": [{
                "message": {"tool_calls": [
                    {"id": "t1", "function": {"name": "lookup", "arguments": "{}"}},
                ]},
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        }

        openai_provider.chat(reports.context("openai", send_json=_openai_reply(body)),
                             [{"role": "user", "content": "q"}], None, tools=[])

        assert reports.finish == ["tool_calls"]
        assert reports.usage == [(2, 1)]

    def test_compatible_reply_without_usage_or_finish_reports_nothing(self):
        reports = _Reports()
        body = {"choices": [{"message": {"content": "hi"}}]}

        openai_provider.chat(reports.context("openai", send_json=_openai_reply(body)),
                             [{"role": "user", "content": "q"}], None)

        assert reports.usage == []
        assert reports.finish == []


class _FakeOllamaClient:
    def __init__(self, response) -> None:
        self._response = response

    def chat(self, **_kwargs):
        return self._response


class TestOllamaAdapterReports:
    def test_reply_reports_done_reason_and_usage(self):
        reports = _Reports()
        response = SimpleNamespace(
            prompt_eval_count=21, eval_count=8, done_reason="stop",
            message=SimpleNamespace(content="hi", tool_calls=None, thinking=None),
        )

        text = ollama_provider.chat(
            reports.context("ollama", ollama_client=_FakeOllamaClient(response)),
            [{"role": "user", "content": "q"}], None,
        )

        assert text == "hi"
        assert reports.usage == [(21, 8)]
        assert reports.finish == ["stop"]

    def test_reply_without_done_reason_reports_no_finish(self):
        reports = _Reports()
        response = SimpleNamespace(
            prompt_eval_count=0, eval_count=0, done_reason=None,
            message=SimpleNamespace(content="hi", tool_calls=None, thinking=None),
        )

        ollama_provider.chat(
            reports.context("ollama", ollama_client=_FakeOllamaClient(response)),
            [{"role": "user", "content": "q"}], None,
        )

        assert reports.finish == []
        assert reports.usage == []


# ---------------------------------------------------------------------------
# 7.4 — anthropic and google adapters report finish/usage
# ---------------------------------------------------------------------------

class TestAnthropicAdapterReports:
    def test_reply_reports_stop_reason_and_usage(self):
        reports = _Reports()
        body = {
            "content": [{"type": "text", "text": "hi"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 9, "output_tokens": 3},
        }

        text = anthropic_provider.chat(
            reports.context("anthropic", send_json=_openai_reply(body)),
            [{"role": "user", "content": "q"}], None,
        )

        assert text == "hi"
        assert reports.usage == [(9, 3)]
        assert reports.finish == ["end_turn"]

    def test_reply_without_usage_or_stop_reason_reports_nothing(self):
        reports = _Reports()
        body = {"content": [{"type": "text", "text": "hi"}]}

        anthropic_provider.chat(
            reports.context("anthropic", send_json=_openai_reply(body)),
            [{"role": "user", "content": "q"}], None,
        )

        assert reports.usage == []
        assert reports.finish == []


class TestGoogleAdapterReports:
    def test_text_reply_reports_finish_reason_and_usage(self):
        reports = _Reports()
        body = {
            "candidates": [{"content": {"parts": [{"text": "hi"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 13, "candidatesTokenCount": 5},
        }

        text = google_provider.chat(
            reports.context("google", send_json=_openai_reply(body)),
            [{"role": "user", "content": "q"}], None,
        )

        assert text == "hi"
        assert reports.usage == [(13, 5)]
        assert reports.finish == ["STOP"]

    def test_native_reply_reports_openai_shaped_finish_and_usage(self):
        reports = _Reports()
        body = {
            "choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 6, "completion_tokens": 2},
        }

        google_provider.chat(
            reports.context("google", send_json=_openai_reply(body), mode="native"),
            [{"role": "user", "content": "q"}], None, tools=[],
        )

        assert reports.usage == [(6, 2)]
        assert reports.finish == ["stop"]

    def test_text_reply_without_metadata_reports_nothing(self):
        reports = _Reports()
        body = {"candidates": [{"content": {"parts": [{"text": "hi"}]}}]}

        google_provider.chat(
            reports.context("google", send_json=_openai_reply(body)),
            [{"role": "user", "content": "q"}], None,
        )

        assert reports.usage == []
        assert reports.finish == []
