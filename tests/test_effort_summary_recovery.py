"""Task 6.2: summary, recovery and auxiliary paths keep the effort pin contract.

Green-first characterization of already implemented behavior (tasks 3.2, 4.1):
a real ``ModelRegistry`` with a real ``ModelEffortStore`` and ``ModelsDevCatalog``
admits Main through the real ``main._make_run_client_factory``; a real
``AgentController`` and the real ``react_loop`` drive real ``LLMClient``
requests observed at the ``httpx.MockTransport`` boundary.

* Automatic compaction summarizes on the run's pin (a ``high`` save made after
  admission and before the loop starts is ignored) without a second admission.
* Manual ``/compress`` and ``/resume`` admit the *current* saved effort once and
  close their owned client exactly once.
* Resume retires the durable checkpoint at the main send, replays no completed
  tool and keeps the saved attempt state.
* Graph extraction and embeddings never carry the conversational effort, even
  for the same upstream name and endpoint.

Harness note: the controller's ``react_loop`` call is intercepted by
``_World._real_loop``, which rebuilds a harness ``ReactContext`` from the
controller's pinned client, cancel event, checkpoint store/owner and settings
and patches ``_build_system_prompt``; the real loop then runs on it. Recovery
assertions prove request path sets, counters and file presence, not
byte-for-byte history preservation.

Substituted boundaries only: filesystem (``tmp_path``), credential resolution,
provider discovery (never called), the public models.dev fetch and HTTP.
"""

from __future__ import annotations

import dataclasses
import json
import threading
from contextlib import ExitStack
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator, NoReturn
from unittest.mock import patch

import httpx
import pytest

import main as main_mod
import react_loop
from agent_controller import AgentController
from call_attempt_state import CallAttemptState
from checkpoint_store import CheckpointStore
from config_schema import (
    AgentConfig,
    EmbeddingsConfig,
    ExecutorPaths,
    ProviderConfig,
    ResolvedProviderConnection,
    parse_config,
)
from embedding_client import EmbeddingClient
from graph_memory import build_extraction_llm_call, resolve_graph_startup
from llm_client import LLMClient
from memory_store import ShortTermMemory
from model_effort import ModelEffortStore, NamedEffort
from model_registry import CatalogDocument, ModelMetadata, ModelRecord, ModelRegistry, ProviderState, RunModel
from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_catalog import ModelsDevCatalog
from models_dev_fetch import FetchResult, PreviousSnapshot
from models_dev_schema import PublicCatalog, PublicModelMetadata, PublicProvider, ReasoningControls
from tests.execution_harness import RecordingExecutor, _NullMemory, _NullToolIndex, build_context
from tests.model_stores import ModelStores

AGENT = AgentConfig(max_retries=0, retry_delay=0, compaction_threshold_tokens=300)
BASE_URL = "https://pa.example.test/v1"
UPSTREAM = "up/a"
MODEL_A = ModelRecord(
    f"pa/{UPSTREAM}", "pa", UPSTREAM, "A",
    ModelMetadata(context_tokens=50_000, output_tokens=2048, tool_calling=True),
)
PUBLIC_KEY = "pub"
LOW, HIGH = NamedEffort("low"), NamedEffort("high")
TRACE = "r-0e2f6a11"
FINISH = json.dumps({"action": "finish", "result": "done"})
TOOL_TURN = json.dumps({"action": "file_read", "args": {"path": "/effort-6-2"}})
AUTO_MARK = "Summarize these intermediate agent steps"
MANUAL_MARK = "Summarize this conversation history"
_BIG = "alpha beta " * 400


def _reply(content: str) -> httpx.Response:
    """Return an OpenAI-compatible chat reply carrying *content*."""
    return httpx.Response(200, json={
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    })


def _unavailable(_request: httpx.Request) -> httpx.Response:
    """Return a retryable provider failure."""
    return httpx.Response(503, json={"error": {"message": "unavailable"}})


class _NoDiscovery:
    """Provider discovery must not run in these paths."""

    def fetch(self, connection: object) -> NoReturn:
        """Fail loudly if any path tries to rediscover providers."""
        raise AssertionError("discovery must not run")


def _no_public_fetch(previous: PreviousSnapshot | None) -> FetchResult:
    """Public models.dev fetch boundary: never contacted here."""
    raise AssertionError("public catalog fetch must not run")


def _resolve(config: ProviderConfig) -> ResolvedProviderConnection:
    """Resolve a synthetic credential for the configured connection."""
    return ResolvedProviderConnection(
        provider_id=config.name, adapter=config.type, base_url=config.base_url,
        request_timeout=config.request_timeout, api_key=f"secret-{config.name}",
    )


class _World:
    """Real effort registry, root factory, controller and recorded wire."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stack: ExitStack) -> None:
        """Build the registry with Main A saved at ``low`` and patch only the transport."""
        self.tmp_path = tmp_path
        self.requests: list[dict[str, Any]] = []
        self.kinds: list[str] = []
        self.clients: list[Any] = []
        self.closes: list[int] = []
        self.admits = 0
        self.respond: dict[str, Callable[[httpx.Request], httpx.Response]] = {
            "auto": lambda _r: _reply("compact summary of steps"),
            "manual": lambda _r: _reply("- manual summary"),
            "main": lambda _r: _reply(FINISH),
        }
        self.on_request: Callable[[str], None] | None = None
        self.executor = RecordingExecutor()
        self.attempts: list[CallAttemptState] = []
        self.registry = self._registry(tmp_path)
        world = self

        class _Client(LLMClient):
            """Real client bound to the recording transport; counts closes."""

            def __init__(self, run_model: RunModel, **kwargs: Any) -> None:
                """Inject the mock transport and register for cleanup."""
                if kwargs.get("http_transport") is None:
                    kwargs["http_transport"] = httpx.MockTransport(world._chat)
                super().__init__(run_model, **kwargs)
                self.close_count = 0
                world.clients.append(self)
                stack.callback(lambda c=self: LLMClient.close(c))

            def close(self) -> None:
                """Count, then close normally."""
                self.close_count += 1
                super().close()

        monkeypatch.setattr(main_mod, "LLMClient", _Client)
        real_graph = LLMClient.for_graph_extraction.__func__  # type: ignore[attr-defined]

        def graph_client(cls: type[LLMClient], run_model: RunModel, **kwargs: Any) -> LLMClient:
            """Build the real fixed-policy graph client on the recording transport."""
            return real_graph(_Client, run_model, **kwargs)

        monkeypatch.setattr(LLMClient, "for_graph_extraction", classmethod(graph_client))
        real_admit = self.registry.admit

        def counting_admit(selector: str | None = None) -> RunModel:
            """Count admissions through the real registry."""
            self.admits += 1
            return real_admit(selector)

        monkeypatch.setattr(self.registry, "admit", counting_admit)
        self.embed_requests: list[dict[str, Any]] = []
        self.embedding = self._embedding(stack)
        self.factory = main_mod._make_run_client_factory(self.registry, AGENT, self.embedding)
        self.store = CheckpointStore(str(tmp_path / "ckpt"))
        self.short_term = ShortTermMemory(max_turns=80)

    @staticmethod
    def _registry(tmp_path: Path) -> ModelRegistry:
        """Return a real registry whose public catalog advertises low/high for A."""
        provider = ProviderConfig("pa", "openai", "env:KEY_pa", BASE_URL, 9, models_dev_provider=PUBLIC_KEY)
        stores = ModelStores.at(tmp_path)
        stores.cache.write(CatalogDocument(
            1, 2, (ProviderState("pa", "openai", "2026-09-01T00:00:00Z", "fresh"),), (MODEL_A,),
        ))
        meta = PublicModelMetadata(reasoning=True, reasoning_controls=ReasoningControls(effort_values=("low", "high")))
        public = PublicCatalog(MappingProxyType({PUBLIC_KEY: PublicProvider(
            PUBLIC_KEY, MappingProxyType({UPSTREAM: meta}), None,
        )}))
        cache = ModelsDevCache(tmp_path / "models-dev.json")
        assert cache.write(CachedSnapshot(public, 1.0, None))
        registry = stores.registry(
            {"pa": provider}, _NoDiscovery(), _resolve,
            effort_store=ModelEffortStore(tmp_path / "model-effort.toml"),
            public_catalog=ModelsDevCatalog(cache, fetch=_no_public_fetch),
        )
        registry.select(MODEL_A.id)
        assert registry.set_effort(MODEL_A.id, "low").status == "saved"
        return registry

    def _embedding(self, stack: ExitStack) -> EmbeddingClient:
        """Real embedding client on the same endpoint and upstream name as Main."""

        def embed(request: httpx.Request) -> httpx.Response:
            """Record the embedding body and return a vector."""
            self.embed_requests.append(json.loads(request.content))
            return httpx.Response(200, json={"data": [{"embedding": [0.5, 0.25]}]})

        http_client = httpx.Client(transport=httpx.MockTransport(embed))
        stack.callback(http_client.close)
        return EmbeddingClient(
            EmbeddingsConfig(provider="openai", model=UPSTREAM, api_key="embed-key", base_url=BASE_URL),
            http_client=http_client,
        )

    def _chat(self, request: httpx.Request) -> httpx.Response:
        """Record and classify one chat request, then answer by kind."""
        body = request.content.decode()
        kind = "auto" if AUTO_MARK in body else "manual" if MANUAL_MARK in body else "main"
        self.requests.append(json.loads(body))
        self.kinds.append(kind)
        if self.on_request is not None:
            self.on_request(kind)
        return self.respond[kind](request)

    def efforts(self, kind: str | None = None) -> list[str | None]:
        """``reasoning_effort`` of recorded requests (optionally of one kind)."""
        return [
            body.get("reasoning_effort")
            for body, k in zip(self.requests, self.kinds) if kind is None or k == kind
        ]

    def controller(self, make_agent_controller: Callable[..., AgentController]) -> AgentController:
        """Root controller: no borrowed client, only the real per-run factory."""
        return make_agent_controller(
            agent_cfg=AGENT, llm=None, run_client_factory=self.factory,
            paths=ExecutorPaths(tmp_dir=str(self.tmp_path / "tmp")),
            tool_index=_NullToolIndex(), memory=_NullMemory(),
            checkpoint_store=self.store, short_term=self.short_term,
        )

    def seed_history(self) -> None:
        """Seed enough prior conversation to cross the compaction threshold."""
        for i in range(6):
            self.short_term.add("user" if i % 2 == 0 else "assistant", f"history {i} {_BIG}")

    def _real_loop(self, ctx: Any, goal: str, _progress: Any = None, _images: Any = None,
                   *, initial_state: Any = None, **_kw: Any) -> str:
        """Run the real loop on the controller's pinned client and run state."""
        if initial_state is not None:
            self.attempts.append(initial_state.attempt_state)
        real = build_context(
            ctx.llm, self.executor, trace_id=ctx.trace_id, cancel_event=ctx.cancel_event,
            checkpoint_recovery_eligible=ctx.checkpoint_recovery_eligible,
            max_retries=ctx.max_retries, compaction_threshold_tokens=ctx.compaction_threshold_tokens,
            short_term=self.short_term,
        )
        real.checkpoint_store, real.checkpoint_owner = ctx.checkpoint_store, ctx.checkpoint_owner
        with patch("react_loop._build_system_prompt", return_value=("sys", None)):
            return react_loop.react_loop(real, goal, initial_state=initial_state)

    def run(self, controller: AgentController, **kwargs: Any) -> str:
        """Run the controller with the real loop substituted for its context-bound call."""
        with patch("agent_controller.react_loop", side_effect=self._real_loop):
            return controller.run("effort goal", trace_id=TRACE, checkpoint_recovery_eligible=True, **kwargs)

    def checkpoint(self) -> Path:
        """Path of this test's durable checkpoint."""
        return Path(self.store._checkpoint_dir) / f"{TRACE}.json"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    """Yield one world; every client and transport is closed at teardown."""
    with ExitStack() as stack:
        yield _World(tmp_path, monkeypatch, stack)


# ---------------------------------------------------------------------------
# Automatic compaction reuses the run's pin
# ---------------------------------------------------------------------------

def test_automatic_summary_reuses_low_pin_after_save_made_before_loop_starts(
    world: _World, make_agent_controller: Callable[..., AgentController],
) -> None:
    """``high`` saved right after the ``low`` admission, before the loop builds the summary.

    The root factory is wrapped: it admits through the real factory, then the
    operator saves ``high`` before the binding is returned, so the automatic
    summary prompt is constructed and serialized strictly after the save.
    """
    world.seed_history()
    controller = world.controller(make_agent_controller)
    real_factory = world.factory
    events: list[str] = []

    def admit_then_save_high(event: threading.Event) -> Any:
        """Admit ``low`` via the real factory, then save ``high`` before returning."""
        binding = real_factory(event)
        events.append(f"admitted:{binding.client._run_model.effort.value}")
        assert world.registry.set_effort(MODEL_A.id, "high").status == "saved"
        events.append(f"saved:{world.registry.effort_state(MODEL_A.id).saved.value}")
        return binding

    def record_saved_at_send(kind: str) -> None:
        """Record the durable saved effort observed at each send."""
        events.append(f"{kind}:{world.registry.effort_state(MODEL_A.id).saved.value}")

    controller._run_client_factory = admit_then_save_high
    world.on_request = record_saved_at_send

    assert world.run(controller) == "done"

    assert events[:3] == ["admitted:low", "saved:high", "auto:high"]
    assert world.kinds[0] == "auto" and "main" in world.kinds
    assert set(world.efforts()) == {"low"}
    assert {body["model"] for body in world.requests} == {UPSTREAM}
    assert world.admits == 1
    (client,) = world.clients
    assert client.close_count == 1 and client._run_model.effort == LOW
    assert world.registry.effort_state(MODEL_A.id).saved == HIGH


def test_failed_automatic_summary_keeps_main_attempts_and_checkpoint_then_resume_sends_current_high(
    world: _World, make_agent_controller: Callable[..., AgentController],
) -> None:
    """Zero-retry summary failure, durable checkpoint, then ``/resume`` on the current effort.

    Run 1 (``low``): summary 503 (one send, not counted against main), a tool
    turn, then a retryable main failure saves a format-2 checkpoint. The
    operator saves ``high``. Resume admits once with ``high``, retires the
    checkpoint at the main send, replays no tool and continues the saved
    attempt state; every owned client closes exactly once.
    """
    world.seed_history()
    controller = world.controller(make_agent_controller)
    mains = iter([_reply(TOOL_TURN), _unavailable(None)])  # type: ignore[arg-type]
    world.respond["auto"] = _unavailable
    world.respond["main"] = lambda _r: next(mains)

    first = world.run(controller)

    assert "/resume" in first
    assert world.kinds == ["auto", "main", "main"]  # one summary attempt for the run
    assert world.efforts() == ["low", "low", "low"]
    assert [call.tool for call in world.executor.calls] == ["file_read"]
    saved = json.loads(world.checkpoint().read_text(encoding="utf-8"))
    assert saved["model_id"] == MODEL_A.id and "effort" not in json.dumps(sorted(saved))
    saved_attempt = CallAttemptState.from_dict(saved["attempt_state"])
    assert saved_attempt.outbound_attempts == 1  # the summary never touched main state
    assert "effort" not in saved["attempt_state"]

    assert world.registry.set_effort(MODEL_A.id, "high").status == "saved"
    world.respond["main"] = lambda _r: _reply(FINISH)
    retired_at_send: list[bool] = []

    def observe(kind: str) -> None:
        """Record whether the snapshot is already retired when the main send happens."""
        if kind == "main":
            retired_at_send.append(not world.checkpoint().exists())

    world.on_request = observe
    sent_before = len(world.requests)

    assert world.run(controller, resume_from=TRACE) == "done"

    resumed = world.efforts()[sent_before:]
    assert resumed and set(resumed) == {"high"}
    assert world.kinds[sent_before:][-1] == "main" and retired_at_send == [True]
    assert world.admits == 2
    assert [call.tool for call in world.executor.calls] == ["file_read"]  # no replay
    (attempt,) = world.attempts
    assert attempt.outbound_attempts == 2 and attempt.manual_retries_used == 1
    assert not world.checkpoint().exists()
    assert [c._run_model.effort for c in world.clients] == [LOW, HIGH]
    assert [c.close_count for c in world.clients] == [1, 1]
    owner = world.store.acquire_owner(TRACE)
    assert owner is not None
    owner.release()


def test_cancel_during_automatic_summary_sends_no_main_request_and_closes_pin(
    world: _World, make_agent_controller: Callable[..., AgentController],
) -> None:
    """A cancel while the ``low`` summary is in flight ends the run without a main send."""
    world.seed_history()
    controller = world.controller(make_agent_controller)

    def cancel_on_summary(kind: str) -> None:
        """Operator cancels while the automatic summary is in flight."""
        if kind == "auto":
            controller.cancel()

    world.on_request = cancel_on_summary

    result = world.run(controller)

    assert result == "[Cancelled]"
    assert world.kinds == ["auto"] and world.efforts() == ["low"]
    assert world.admits == 1 and not world.checkpoint().exists()
    (client,) = world.clients
    assert client.close_count == 1


# ---------------------------------------------------------------------------
# Manual /compress admits the current effort once
# ---------------------------------------------------------------------------

def test_manual_compress_admits_current_high_once_after_older_low_run(
    world: _World, make_agent_controller: Callable[..., AgentController],
) -> None:
    """An earlier ``low`` run's client is never borrowed; compress sends ``high`` once."""
    controller = world.controller(make_agent_controller)
    assert world.run(controller) == "done"
    assert world.efforts() == ["low"]
    world.short_term.add("user", "more")
    assert world.registry.set_effort(MODEL_A.id, "high").status == "saved"
    before = len(world.requests)

    message = controller.compress_context()

    assert message.startswith("✅ Context compressed.")
    assert world.kinds[before:] == ["manual"] and world.efforts("manual") == ["high"]
    assert world.admits == 2
    run_client, summary_client = world.clients
    assert run_client.close_count == 1 and summary_client.close_count == 1
    assert summary_client._run_model.effort == HIGH
    (entry,) = world.short_term.get_messages()
    assert entry["content"].startswith("[Compressed context summary]")


def test_manual_compress_failure_leaves_history_and_closes_owned_client_once(
    world: _World, make_agent_controller: Callable[..., AgentController],
) -> None:
    """A provider failure on the ``high`` summary publishes nothing."""
    controller = world.controller(make_agent_controller)
    world.short_term.add("user", "hello")
    world.short_term.add("assistant", "hi")
    history = world.short_term.get_messages()
    assert world.registry.set_effort(MODEL_A.id, "high").status == "saved"
    world.respond["manual"] = _unavailable

    controller.compress_context()

    assert world.efforts() == ["high"] and world.admits == 1
    assert world.short_term.get_messages() == history
    (client,) = world.clients
    assert client.close_count == 1


# ---------------------------------------------------------------------------
# Auxiliary graph extraction and embeddings never inherit effort
# ---------------------------------------------------------------------------

def _graph_route() -> Any:
    """Explicit graph route on the same endpoint and upstream name as Main."""
    parsed = parse_config({
        "telegram": {"bot_token": "123456:ABC-DEF", "allowed_user_ids": [1], "security_mode": "allowlist"},
        "agent": {"compaction_threshold_tokens": 1024},
        "paths": {},
        "providers": {"pa": {"type": "openai", "api_key": "chat-canary", "base_url": BASE_URL}},
        "embeddings": {"provider": "openai", "base_url": BASE_URL, "api_key": "embed-key", "model": UPSTREAM},
        "graph_memory": {
            "enabled": True, "extraction_provider": "openai", "extraction_base_url": BASE_URL,
            "extraction_api_key": "graph-key", "extraction_model": UPSTREAM,
        },
    })
    return resolve_graph_startup(parsed).pin


@pytest.mark.parametrize("choice", ["low", "high"])
def test_graph_and_embedding_wires_ignore_conversational_effort(
    world: _World, choice: str,
) -> None:
    """Same upstream name and endpoint: only the conversational send carries effort."""
    assert world.registry.set_effort(MODEL_A.id, choice).status == "saved"
    binding = world.factory(threading.Event())
    try:
        binding.client.chat([{"role": "user", "content": "main"}])
    finally:
        binding.client.close()
    graph_call = build_extraction_llm_call(_graph_route(), AgentConfig(max_retries=0))
    graph_call("extract")
    world.embedding.embed(f"vector {choice}")

    main_body, graph_body = world.requests
    assert main_body["model"] == graph_body["model"] == UPSTREAM
    assert main_body["reasoning_effort"] == choice
    assert "reasoning_effort" not in graph_body
    assert graph_body.get("temperature") == 0.1
    assert world.embed_requests == [{"model": UPSTREAM, "input": f"vector {choice}"}]
    graph_client = world.clients[-1]
    assert graph_client.close_count == 1 and graph_client._run_model.effort is None
    assert world.admits == 1  # graph and embeddings never admit through the registry


def test_graph_extraction_strips_effort_even_if_its_pin_carried_one(world: _World) -> None:
    """Defense in depth: a graph pin carrying the conversational effort still sends none."""
    pin = dataclasses.replace(_graph_route(), effort=world.registry.admit().effort)
    assert pin.effort == LOW

    build_extraction_llm_call(pin, AgentConfig(max_retries=0))("extract")

    (body,) = world.requests
    assert body["model"] == UPSTREAM and "reasoning_effort" not in body
    assert body.get("temperature") == 0.1
