"""Task 6.1: every conversational admission pins its saved effort exactly once.

Green-first characterization of already implemented behavior (tasks 3.2, 4.1):
the real ``ModelRegistry`` with a real ``ModelEffortStore`` and a real
``ModelsDevCatalog`` admits each exact configured connection/upstream pair with
its own effective effort; the pin travels through the real production factories
(``main._make_run_client_factory`` for root runs, ``main._make_sub_agent_factory``
for the four ``RuntimeProfile`` paths, plus the real ``BuiltinExecutor`` spawn
shim and ``PlanExecutor`` via the reused profile-matrix world) into real
``SubAgentRunner``/``react_loop``/``LLMClient`` requests observed at the HTTP
mock boundary.

Reused harness: ``tests/test_profile_admission_matrix.py``'s ``_World``
(filesystem/XDG, executor, runtime, HTTP recording). Only its registry is
replaced, once, by an effort-aware ``_Registry`` built from the same stores so
the existing ordinary factory, spawn shim and plan executor admit through it.
Substituted boundaries only: filesystem (``tmp_path``), credential resolution,
provider discovery (refresh fails with ``OSError``), the public models.dev fetch
and HTTP.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Iterator, NoReturn

import httpx
import pytest

import agent_controller
import main as main_mod
from agent_runtime import RuntimeProfile
from config_schema import ProviderConfig
from execution_plan import ExecutionPlan, PlanExecutor, PlanStep
from model_effort import ModelEffortStore, NamedEffort
from model_registry import RunModel
from models_dev_cache import CachedSnapshot, ModelsDevCache
from models_dev_catalog import ModelsDevCatalog
from models_dev_fetch import FetchResult, PreviousSnapshot
from models_dev_schema import PublicCatalog, PublicModelMetadata, PublicProvider, ReasoningControls
from outcome_utils import read_execution
from sub_agent_supervisor import SupervisionOptions
from tests.test_profile_admission_matrix import (  # noqa: F401 - make_world is a reused fixture
    AGENT,
    MODEL_A,
    MODEL_B,
    RESULT,
    TURN,
    URLS,
    _BOUND,
    _Registry,
    _TrackedLLM,
    _World,
    make_world,
)

PUBLIC_KEY = "pub"
LOW, HIGH = NamedEffort("low"), NamedEffort("high")
# pb/up/a shares the public model of pa/up/a but is a distinct exact pair.
SHARED_B = f"{MODEL_B.provider_id}/{MODEL_A.upstream_id}"
ALL_PROFILES = (
    RuntimeProfile.ON_DEMAND_SUBAGENT,
    RuntimeProfile.PLAN_STEP_AGENT,
    RuntimeProfile.DIAGNOSTIC_AGENT,
    RuntimeProfile.SCHEDULED_AGENT,
)
PROFILE_IDS = [profile.name for profile in ALL_PROFILES]
# A harmless real tool turn (missing file) so the run issues a second request.
_TOOL_TURN = json.dumps({"action": "file_read", "args": {"path": "/nonexistent-effort-6-1"}})


def _public(values: tuple[str, ...]) -> PublicCatalog:
    """Return a public catalog advertising named *values* for both upstream ids."""
    meta = PublicModelMetadata(
        reasoning=True, reasoning_controls=ReasoningControls(effort_values=values),
    )
    models = MappingProxyType({MODEL_A.upstream_id: meta, MODEL_B.upstream_id: meta})
    return PublicCatalog(MappingProxyType({PUBLIC_KEY: PublicProvider(PUBLIC_KEY, models, None)}))


class _RefreshFailsDiscovery:
    """Provider discovery boundary: a refresh keeps last-good provider records."""

    def fetch(self, connection: object) -> object:
        """Fail like an unreachable provider (warning-only stale outcome)."""
        raise OSError("provider discovery unavailable in this test")


class _PublicFetch:
    """Public models.dev fetch boundary serving a test-controlled next catalog."""

    def __init__(self) -> None:
        """Start with nothing new to publish."""
        self.next: PublicCatalog | None = None
        self.calls = 0

    def __call__(self, previous: PreviousSnapshot | None) -> FetchResult:
        """Publish ``next`` once when set; otherwise report not-modified."""
        self.calls += 1
        catalog, self.next = self.next, None
        if catalog is None:
            return FetchResult("not_modified", None, None)
        return FetchResult("updated", catalog, None)


class _EffortWorld:
    """The reused profile-matrix world with an effort-aware real registry."""

    def __init__(self, world: _World, tmp_path: Path, *, select: bool) -> None:
        """Replace the world's registry with one carrying effort and public metadata."""
        self.world = world
        self.fetch = _PublicFetch()
        self.refresh_resolutions = 0
        providers = {
            name: ProviderConfig(
                name, "openai", f"env:KEY_{name}", URLS[name], 9, models_dev_provider=PUBLIC_KEY,
            )
            for name in URLS
        }
        cache = ModelsDevCache(tmp_path / "models-dev.json")
        assert cache.write(CachedSnapshot(_public(("low", "high")), 1.0, None))
        self.effort_path = tmp_path / "model-effort.toml"
        registry = _Registry(
            providers, world.stores.cache, _RefreshFailsDiscovery(), world._resolve,
            preference=world.stores.preference, effort_store=ModelEffortStore(self.effort_path),
            public_catalog=ModelsDevCatalog(cache, fetch=self.fetch),
        )
        world.registry = world.factory.registry = registry
        if select:
            registry.select(MODEL_A.id)
        # Deliberate durable intent per exact pair, through the public control.
        for selector, choice in ((MODEL_A.id, "low"), (MODEL_B.id, "high"), (SHARED_B, "high")):
            assert registry.set_effort(selector, choice).status == "saved"
        assert world.factory.runtime is not None
        self.factory = main_mod._make_sub_agent_factory(world.factory.runtime, registry)
        world.document = world.stores.snapshot()

    @property
    def registry(self) -> _Registry:
        """The effort-aware registry every path admits through."""
        return self.world.registry

    def refresh(self, values: tuple[str, ...]) -> None:
        """Publish a public catalog advertising *values* and run the real refresh.

        Credential resolutions performed by the refresh itself are removed from
        ``world.resolved`` into ``refresh_resolved`` so they are never counted
        as run admissions.
        """
        self.fetch.next = _public(values)
        before = len(self.world.resolved)
        report = self.registry.refresh()
        refreshed = self.world.resolved[before:]
        del self.world.resolved[before:]
        self.refresh_resolutions += len(refreshed)
        assert sorted(refreshed) == sorted(URLS)
        assert report.refreshed_provider_ids == ()
        assert sorted(report.stale_provider_ids) == sorted(URLS)
        snapshot = self.registry.public_snapshot()
        assert snapshot is not None and snapshot.catalog == _public(values)


@pytest.fixture
def make_effort_world(
    request: pytest.FixtureRequest, tmp_path: Path,
) -> Iterator[Callable[..., _EffortWorld]]:
    """Build effort worlds on top of the reused, torn-down profile-matrix world."""
    build_world: Callable[..., _World] = request.getfixturevalue("make_world")

    def build(*, select: bool = True) -> _EffortWorld:
        """Return one effort world; *select* makes Main A active."""
        return _EffortWorld(build_world(select=False), tmp_path, select=select)

    yield build


def _payload(request: httpx.Request) -> dict:
    """Decode one recorded chat request body."""
    return json.loads(request.content)


def _efforts(world: _World) -> list[str | None]:
    """The ``reasoning_effort`` of every recorded chat request, in order."""
    return [_payload(request).get("reasoning_effort") for request in world.chat_requests]


def _finish(request: httpx.Request) -> httpx.Response:
    """OpenAI-compatible finish reply."""
    return httpx.Response(200, json={
        "choices": [{"message": {"content": json.dumps({"action": "finish", "result": RESULT})}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2},
    })


def _two_turns(world: _World, during: Callable[[], None]) -> None:
    """Script a two-request run: the first reply asks for a tool and runs *during*."""

    def chat(request: httpx.Request) -> httpx.Response:
        """Record, run the operator changes once on the first request, then answer."""
        world.chat_requests.append(request)
        if len(world.chat_requests) == 1:
            during()
            return httpx.Response(200, json={
                "choices": [{"message": {"content": _TOOL_TURN}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            })
        return _finish(request)

    world._chat = chat  # instance override; clients bind it at construction


def _run_profile(effort: _EffortWorld, profile: RuntimeProfile, model: str | None) -> RunModel:
    """Build one runner through the real main factory, run it, close it; return its pin."""
    runner = effort.factory(model=model, runtime_profile=profile, label=f"effort-{profile.name}")
    try:
        assert runner.run("effort task") == RESULT
        return runner._llm._run_model
    finally:
        runner.close()


# ---------------------------------------------------------------------------
# A. Each profile admits its target pair's saved effort exactly once
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("profile", ALL_PROFILES, ids=PROFILE_IDS)
def test_implicit_selector_inherits_main_a_and_its_saved_effort(
    make_effort_world: Callable[..., _EffortWorld], profile: RuntimeProfile,
) -> None:
    """``model=None`` pins active Main A with A's saved ``low`` on the wire."""
    effort = make_effort_world()

    pin = _run_profile(effort, profile, None)

    assert pin.model.id == MODEL_A.id and pin.effort == LOW
    expected = "admit_scheduled" if profile is RuntimeProfile.SCHEDULED_AGENT else "admit"
    calls = effort.registry.scheduled_calls
    assert calls == (1 if expected == "admit_scheduled" else 0)
    assert effort.registry.admits == ([] if calls else [None])
    assert effort.world.resolved == [MODEL_A.provider_id]
    assert _efforts(effort.world) == ["low"]


@pytest.mark.parametrize("profile", ALL_PROFILES, ids=PROFILE_IDS)
@pytest.mark.parametrize(
    ("selector", "saved"), [(MODEL_B.id, HIGH), (SHARED_B, HIGH)], ids=["pb-own-model", "pb-shared-public"],
)
def test_explicit_b_uses_b_preference_not_active_main_a(
    make_effort_world: Callable[..., _EffortWorld], profile: RuntimeProfile,
    selector: str, saved: NamedEffort,
) -> None:
    """Explicit B (incl. explicit scheduled B) pins B's own intent, never Main A's.

    ``pb/up/a`` shares A's public model entry; intent is keyed by exact pair.
    """
    effort = make_effort_world()

    pin = _run_profile(effort, profile, selector)

    assert pin.model.id == selector and pin.effort == saved
    assert effort.registry.view().active_model_id == MODEL_A.id
    assert effort.world.resolved == [MODEL_B.provider_id]
    (request,) = effort.world.chat_requests
    assert str(request.url) == f"{URLS['pb']}/chat/completions"
    assert _payload(request)["model"] == selector.split("/", 1)[1]
    assert _efforts(effort.world) == [saved.value]


def test_root_run_client_factory_pins_main_effort_once(
    make_effort_world: Callable[..., _EffortWorld], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The root per-run factory admits Main once and its client sends A's effort."""
    effort = make_effort_world()
    world = effort.world
    monkeypatch.setattr(main_mod, "LLMClient", world._make_llm)
    world._chat = _finish_recorder(world)
    factory = main_mod._make_run_client_factory(
        effort.registry, AGENT, world._embedding(threading.Event()),
    )

    binding = factory(threading.Event())
    try:
        binding.client.chat([{"role": "user", "content": "root"}])
    finally:
        binding.client.close()

    assert binding.client._run_model.effort == LOW
    assert effort.registry.admits == [None] and world.resolved == [MODEL_A.provider_id]
    pinned = binding.catalog_view().pinned_model
    assert pinned is not None and pinned.id == MODEL_A.id
    assert _efforts(world) == ["low"]


def _finish_recorder(world: _World) -> Callable[[httpx.Request], httpx.Response]:
    """Return a chat handler that records and finishes every request."""

    def chat(request: httpx.Request) -> httpx.Response:
        """Record, then finish."""
        world.chat_requests.append(request)
        return _finish(request)

    return chat


# ---------------------------------------------------------------------------
# B. Admitted runs keep their pin across operator changes and refresh
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("profile", ALL_PROFILES, ids=PROFILE_IDS)
def test_running_request_keeps_effort_across_save_select_and_refresh(
    make_effort_world: Callable[..., _EffortWorld], profile: RuntimeProfile,
) -> None:
    """Mid-run save, Main switch and a public refresh removing ``low`` change nothing.

    The next admission reflects the then-effective setting; obsolete saved
    intent is preserved verbatim.
    """
    effort = make_effort_world()
    world, registry = effort.world, effort.registry

    def operator_changes() -> None:
        """Run while the first request is in flight."""
        assert registry.set_effort(MODEL_A.id, "high").status == "saved"
        assert registry.set_effort(MODEL_A.id, "low").status == "saved"
        registry.select(MODEL_B.id)
        effort.refresh(("high",))  # ``low`` is no longer advertised

    _two_turns(world, operator_changes)
    pin = _run_profile(effort, profile, None)

    assert pin.model.id == MODEL_A.id and pin.effort == LOW
    assert len(world.chat_requests) == 2, "the run did not issue a second request"
    assert _efforts(world) == ["low", "low"]
    assert {_payload(r)["model"] for r in world.chat_requests} == {MODEL_A.upstream_id}
    assert world.resolved == [MODEL_A.provider_id]
    assert effort.refresh_resolutions == len(URLS)
    # Saved intent survives the disappearing control; the effective pin is default.
    state = registry.effort_state(MODEL_A.id)
    assert (state.saved, state.effective) == (LOW, None)
    assert registry.admit(MODEL_A.id).effort is None
    assert registry.admit().effort == HIGH  # later admission: Main B's saved ``high``


def test_root_client_keeps_effort_after_mid_run_changes(
    make_effort_world: Callable[..., _EffortWorld], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A root binding sends its admitted effort on later requests after changes."""
    effort = make_effort_world()
    world, registry = effort.world, effort.registry
    monkeypatch.setattr(main_mod, "LLMClient", world._make_llm)
    world._chat = _finish_recorder(world)
    factory = main_mod._make_run_client_factory(registry, AGENT, world._embedding(threading.Event()))

    binding = factory(threading.Event())
    try:
        binding.client.chat([{"role": "user", "content": "first"}])
        registry.set_effort(MODEL_A.id, "high")
        effort.refresh(("high",))
        binding.client.chat([{"role": "user", "content": "second"}])
    finally:
        binding.client.close()
    later = factory(threading.Event())
    later.client.close()

    assert _efforts(world) == ["low", "low"]
    assert registry.admits == [None, None]
    assert world.resolved == [MODEL_A.provider_id, MODEL_A.provider_id]
    assert later.client._run_model.effort == HIGH


# ---------------------------------------------------------------------------
# C. Request-mode compatibility keeps the pin and never re-admits
# ---------------------------------------------------------------------------

class _NativeUnsupportedLLM(_TrackedLLM):
    """Real pinned client reporting the local native-unsupported capability gap.

    Mirrors ``LLMClient.chat_with_tools`` for adapters outside the native set:
    it raises ``NotImplementedError`` before any counted send, which is the
    loop's existing native→JSON compatibility signal.
    """

    native_refusals = 0

    def chat_with_tools(self, *args: object, **kwargs: object) -> NoReturn:
        """Refuse locally without sending or counting an attempt."""
        self.native_refusals += 1
        raise NotImplementedError("native tool calling unsupported (test capability gap)")


@pytest.mark.parametrize("profile", ALL_PROFILES, ids=PROFILE_IDS)
def test_native_to_json_compatibility_keeps_pinned_effort_without_readmission(
    make_effort_world: Callable[..., _EffortWorld], monkeypatch: pytest.MonkeyPatch,
    profile: RuntimeProfile,
) -> None:
    """The local JSON conversion sends once, with the same effort, model and pin."""
    effort = make_effort_world()
    world = effort.world
    world._chat = _finish_recorder(world)
    clients: list[_NativeUnsupportedLLM] = []

    def make_llm(run_model: RunModel, **kwargs: Any) -> _NativeUnsupportedLLM:
        """Build the real pinned client variant on the world's mock transport."""
        client = _NativeUnsupportedLLM(
            run_model, http_transport=httpx.MockTransport(world._chat), **kwargs,
        )
        clients.append(client)
        world.chats.append(client)
        return client

    monkeypatch.setattr(agent_controller, "LLMClient", make_llm)

    pin = _run_profile(effort, profile, MODEL_B.id)

    (client,) = clients
    assert client.native_refusals == 1 and pin.effort == HIGH
    (request,) = world.chat_requests
    payload = _payload(request)
    assert payload["reasoning_effort"] == "high" and payload["model"] == MODEL_B.upstream_id
    assert payload["response_format"] == {"type": "json_object"} and "tools" not in payload
    assert world.resolved == [MODEL_B.provider_id]
    assert effort.registry.admits == ([] if profile is RuntimeProfile.SCHEDULED_AGENT else [MODEL_B.id])
    assert effort.registry.scheduled_calls == (1 if profile is RuntimeProfile.SCHEDULED_AGENT else 0)


def test_provider_effort_rejection_is_not_a_mode_change_retry(
    make_effort_world: Callable[..., _EffortWorld],
) -> None:
    """A native request rejected for its effort is sent once; no JSON retry, no re-admission."""
    effort = make_effort_world()
    world = effort.world

    def reject(request: httpx.Request) -> httpx.Response:
        """Reject the effort itself, like a provider that does not support it."""
        world.chat_requests.append(request)
        return httpx.Response(400, json={"error": {
            "code": "invalid_request_error", "message": "unsupported reasoning_effort",
        }})

    world._chat = reject
    runner = effort.factory(model=None, runtime_profile=RuntimeProfile.ON_DEMAND_SUBAGENT)
    try:
        assert runner.run("effort task") != RESULT
    finally:
        runner.close()

    (request,) = world.chat_requests
    payload = _payload(request)
    assert payload["reasoning_effort"] == "low" and "tools" in payload
    assert effort.registry.admits == [None] and world.resolved == [MODEL_A.provider_id]


# ---------------------------------------------------------------------------
# D. Existing spawn shim and PlanExecutor paths
# ---------------------------------------------------------------------------

def test_spawn_shim_explicit_b_pins_b_effort(
    make_effort_world: Callable[..., _EffortWorld],
) -> None:
    """The real executor spawn shim + supervisor run explicit B with ``high``."""
    effort = make_effort_world()
    world = effort.world
    finished = threading.Event()

    spawned = world.executor._exec_spawn_agent(
        {"task": "do work", "model": MODEL_B.id}, caller_depth=0, trace_id=TURN,
        options=SupervisionOptions(finish_cb=lambda _tag: finished.set()),
    )
    assert spawned["success"] is True and read_execution(spawned) == "executed", spawned
    assert finished.wait(_BOUND), "finish_cb never fired"
    assert world.executor._supervisor.drain_owned_children(TURN, cancel=False, timeout=_BOUND) == []

    (pin,) = world.factory.pins
    assert pin.effort == HIGH and effort.registry.admits == [MODEL_B.id]
    assert world.resolved == [MODEL_B.provider_id]
    assert _efforts(world) == ["high"]


def test_plan_executor_step_inherits_main_a_effort(
    make_effort_world: Callable[..., _EffortWorld],
) -> None:
    """The real ``PlanExecutor`` (``model=None``) pins Main A's ``low``."""
    effort = make_effort_world()
    world = effort.world
    plan = ExecutionPlan(description="effort plan", steps=[PlanStep(id="a", tool="shell", args={})])

    result = PlanExecutor(max_concurrent=1).execute(plan, world.parent_ctx())

    assert result["success"] is True, result
    (pin,) = world.factory.pins
    assert pin.effort == LOW and effort.registry.admits == [None]
    assert world.resolved == [MODEL_A.provider_id]
    assert _efforts(world) == ["low"]
