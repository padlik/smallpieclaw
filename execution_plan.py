"""
execution_plan.py
-----------------
Core execution planning module for orchestrated multi-agent execution.

Provides data structures, validation, topological scheduling, and a batched
executor that runs each plan step inside an isolated sub-agent. The module is
pure execution logic — it has no UI or Telegram dependencies.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Callable, Generator, Optional

import agent_logging
from error_registry import ErrorTypeRegistry
from agent_runtime import RuntimeProfile
from exceptions import AgentError
from mcp_uncertainty import McpUncertainty
from outcome_utils import (
    MCP_MAY_HAVE_RUN_TEXT,
    fail_outcome,
    is_mcp_uncertain,
    is_runtime_failure_text,
    read_execution,
    strip_execution,
    with_execution,
)
from react_loop import ReactContext, parse_json
from sub_agent_registry import (
    SOURCE_DIAGNOSTIC,
    SOURCE_PLAN_STEP,
    deregister_run,
    register_run,
)

logger = logging.getLogger(__name__)


def _log_plan_failure(
    msg: str, exc: BaseException, *, level: int = logging.ERROR, **fields: Any
) -> None:
    """Record a handled plan failure with ``error_type``/``err`` as fields (design D8)."""
    agent_logging.log_failure(
        __name__, msg, agent_logging.classify_failure(exc), level=level, **fields
    )

_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_\-]+)\}\}")
_STEP_MAX_ITERATIONS = 5
_CANCELLATION_GRACE_SECONDS = 5.0
# How often (seconds) to wake up and re-check cancel_event while waiting for
# running futures.  Smaller = faster parent-cancel response; larger = less
# scheduling overhead.  0.2 s is imperceptible in practice.
_CANCEL_POLL_INTERVAL = 0.2


class PlanValidationError(AgentError):
    """Raised when an execution plan is structurally invalid."""


@dataclass
class PlanStep:
    """A single step in an execution plan.

    Attributes:
        id: Unique step identifier.
        tool: Name of the tool to execute.
        args: Tool arguments; string values may contain ``{{step_id}}``
            placeholders that will be replaced with completed step results.
        depends_on: Step IDs that must complete successfully before this step runs.
        description: Human-readable description of the step.
    """

    id: str
    tool: str
    args: dict
    depends_on: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class ExecutionPlan:
    """A validated, executable plan consisting of dependent steps.

    Attributes:
        description: Human-readable plan description.
        steps: Ordered list of plan steps. The order is arbitrary for execution;
            the executor topologically sorts steps into parallel batches.
        timeout: Maximum total execution time in seconds.
    """

    description: str
    steps: list[PlanStep]
    timeout: int = 300


_GENERATION_CONTROL_KEYS = ("max_tokens", "temperature", "top_p")


def reject_generation_controls(plan_data: dict) -> None:
    """Reject per-call generation controls in a model-supplied plan.

    Checks the plan's top-level keys and each step's top-level keys by key
    presence (any value, including ``None``). Step ``args`` stay opaque and
    are never scanned.

    Raises:
        PlanValidationError: Naming the offending fields and where they sit.
    """
    def _found(container: object) -> list[str]:
        if not isinstance(container, dict):
            return []
        return [key for key in _GENERATION_CONTROL_KEYS if key in container]

    problems: list[str] = []
    top = _found(plan_data)
    if top:
        problems.append("plan: " + ", ".join(top))
    steps = plan_data.get("steps") if isinstance(plan_data, dict) else None
    for index, step in enumerate(steps if isinstance(steps, list) else []):
        names = _found(step)
        if names:
            label = step.get("id", index) if isinstance(step, dict) else index
            problems.append(f"step '{label}': " + ", ".join(names))
    if problems:
        raise PlanValidationError(
            "unsupported per-call generation field(s) ("
            + "; ".join(problems)
            + "). Remove max_tokens, temperature and top_p; "
            "models use their configured settings."
        )


def validate_plan(plan: ExecutionPlan) -> None:
    """Validate an execution plan.

    Checks for duplicate step IDs, missing dependency references, and circular
    dependencies using Kahn's algorithm. Raises :class:`PlanValidationError` on
    any problem.

    Args:
        plan: The plan to validate.

    Raises:
        PlanValidationError: If the plan is structurally invalid.
    """
    if not plan.steps:
        raise PlanValidationError("Plan has no steps.")

    ids = [step.id for step in plan.steps]
    if len(ids) != len(set(ids)):
        seen: set[str] = set()
        for step_id in ids:
            if step_id in seen:
                raise PlanValidationError(f"Duplicate step id: '{step_id}'.")
            seen.add(step_id)

    id_set = set(ids)
    for step in plan.steps:
        for dep in step.depends_on:
            if dep not in id_set:
                raise PlanValidationError(
                    f"Step '{step.id}' depends on unknown step '{dep}'."
                )

    # Kahn's algorithm to detect cycles and ensure sortability.
    in_degree: dict[str, int] = {step.id: 0 for step in plan.steps}
    dependents: dict[str, list[str]] = {step.id: [] for step in plan.steps}
    for step in plan.steps:
        for dep in step.depends_on:
            dependents[dep].append(step.id)
            in_degree[step.id] += 1

    queue = [sid for sid, deg in in_degree.items() if deg == 0]
    processed = 0
    while queue:
        current = queue.pop(0)
        processed += 1
        for dependent in dependents[current]:
            in_degree[dependent] -= 1
            if in_degree[dependent] == 0:
                queue.append(dependent)

    if processed != len(plan.steps):
        raise PlanValidationError("Plan contains a circular dependency.")


def topological_sort(plan: ExecutionPlan) -> list[list[PlanStep]]:
    """Sort a plan into parallel batches using Kahn's algorithm.

    Each batch contains steps whose dependencies have all been satisfied in
    previous batches and can therefore run concurrently.

    Args:
        plan: A validated execution plan.

    Returns:
        A list of batches, where each batch is a list of :class:`PlanStep`
        instances.

    Raises:
        PlanValidationError: If the plan cannot be sorted (e.g., a cycle).
    """
    validate_plan(plan)

    steps_by_id = {step.id: step for step in plan.steps}
    in_degree: dict[str, int] = {step.id: len(step.depends_on) for step in plan.steps}
    dependents: dict[str, list[str]] = {step.id: [] for step in plan.steps}
    for step in plan.steps:
        for dep in step.depends_on:
            dependents[dep].append(step.id)

    batches: list[list[PlanStep]] = []
    current = [sid for sid, deg in in_degree.items() if deg == 0]

    while current:
        batch = [steps_by_id[sid] for sid in current]
        batches.append(batch)
        next_batch: list[str] = []
        for sid in current:
            for dependent in dependents[sid]:
                in_degree[dependent] -= 1
                if in_degree[dependent] == 0:
                    next_batch.append(dependent)
        current = next_batch

    total_sorted = sum(len(batch) for batch in batches)
    if total_sorted != len(plan.steps):
        raise PlanValidationError("Topological sort failed: circular dependency.")

    return batches


def substitute_results(step: PlanStep, results: dict[str, dict]) -> PlanStep:
    """Replace ``{{step_id}}`` placeholders in a step's arguments with results.

    Only placeholders referring to completed steps (present in *results*) are
    substituted. Each completed result is JSON-serialized before insertion.
    Returns a new :class:`PlanStep` without mutating the original.

    Args:
        step: The step whose arguments should be updated.
        results: Mapping from step ID to the completed result dict.

    Returns:
        A new PlanStep with substituted arguments.
    """
    def _substitute(value: object) -> object:
        if isinstance(value, str):
            def _replace(match: re.Match) -> str:
                step_id = match.group(1)
                if step_id in results:
                    return json.dumps(
                        strip_execution(results[step_id]), ensure_ascii=False,
                    )
                return match.group(0)
            return _PLACEHOLDER_RE.sub(_replace, value)
        if isinstance(value, dict):
            return {k: _substitute(v) for k, v in value.items()}
        if isinstance(value, list):
            return [_substitute(v) for v in value]
        return value

    new_args = _substitute(copy.deepcopy(step.args))
    if not isinstance(new_args, dict):
        new_args = {}

    return PlanStep(
        id=step.id,
        tool=step.tool,
        args=new_args,
        depends_on=list(step.depends_on),
        description=step.description,
    )


def _build_step_task(step: PlanStep) -> tuple[str, str]:
    """Build the task prompt and response format for a sub-agent step.

    Args:
        step: The plan step to translate into a sub-agent task.

    Returns:
        A tuple of (task_text, response_format).
    """
    response_format = "json"
    task = (
        f"Execute plan step '{step.id}'"
        f"{f' — {step.description}' if step.description else ''}.\n"
        f"Tool: {step.tool}\n"
        f"Arguments: {json.dumps(step.args, ensure_ascii=False)}\n\n"
        f"Run the tool exactly once with the arguments above, then finish. "
        f"Return ONLY a single valid JSON object with these keys: "
        f"success (bool), output (str), error (str), exit_code (int). "
        f"If the tool fails, also include error_type (str), recoverable (bool), "
        f"and suggestion (str) copied from the tool's failure report when present. "
        f"Do not add prose or markdown fences."
    )
    return task, response_format


def _standardize_sub_agent_result(result: str, response_format: str) -> dict:
    """Convert a sub-agent's final text into a standard outcome dict.

    Args:
        result: The raw text returned by the sub-agent.
        response_format: Expected format ('text', 'json', or 'file').

    Returns:
        A dict with at least ``success``, ``output``, ``error``, and
        ``exit_code`` keys.
    """
    if result == "[Cancelled]":
        return fail_outcome("Sub-agent was cancelled.")

    if is_mcp_uncertain(result):
        # The child's ReAct stopped on latched MCP uncertainty; the marker is
        # the internal type, never the plain text (ADR-0054). The step result
        # is a non-retryable failure carrying the fixed guidance, without tool
        # arguments or credentials.
        return fail_outcome(
            MCP_MAY_HAVE_RUN_TEXT, error_type="mcp_may_have_run", recoverable=False,
        )

    parsed = parse_json(result)
    if isinstance(parsed, dict):
        if "success" in parsed:
            outcome = dict(parsed)
            outcome.setdefault("output", "")
            outcome.setdefault("error", "")
            outcome.setdefault("exit_code", 0 if outcome.get("success") else -1)
            return outcome
    # Explicit structured outcomes are honored above; the reserved plain-string
    # prefix (a runtime terminal failure) comes last. Non-recoverable so the
    # step is neither retried nor diagnosed by replaying the task.
    if is_runtime_failure_text(result):
        return fail_outcome(result, recoverable=False)
    if isinstance(parsed, dict):
        if response_format == "json":
            return {
                "success": True,
                "output": json.dumps(parsed, ensure_ascii=False),
                "error": "",
                "exit_code": 0,
                "result": parsed,
            }

    return {
        "success": True,
        "output": result,
        "error": "",
        "exit_code": 0,
    }


_VETO_PRIORITY = ("cancelled", "deferred", "refused")


def _run_cleanup_stages(
    stages: list[tuple[str, Callable[[], None]]],
    context: str,
    *,
    primary: BaseException | None = None,
) -> None:
    """Attempt every cleanup stage independently, logging each failure.

    *primary* is the exception propagating out of the caller's own operation,
    passed explicitly (never inferred from ambient handler state). A fault
    never skips later stages and never replaces *primary*. A
    cancellation-derived (non-``Exception``) fault with no primary is
    re-raised after all stages ran, so cancellation is not swallowed.
    """
    deferred: BaseException | None = None
    for name, stage in stages:
        try:
            stage()
        except BaseException as exc:  # noqa: BLE001
            _log_plan_failure(
                "Plan cleanup stage failed", exc, stage=name, context=context, exc_info=True
            )
            if deferred is None and not isinstance(exc, Exception):
                deferred = exc
    if deferred is not None and primary is None:
        raise deferred


def _step_disposition(trace_dispositions: list[str]) -> str:
    """Return a step's disposition from its final attempt's local tool traces.

    Every final trace of the attempt counts: cancelled > deferred > refused >
    executed. Unknown or invalid values never erase execution, and an attempt
    with no valid trace earns no credit.
    """
    for disposition in (*_VETO_PRIORITY, "executed"):
        if disposition in trace_dispositions:
            return disposition
    return "unknown"


def _plan_disposition(
    plan: ExecutionPlan, results: dict[str, dict], cancel_event: threading.Event,
) -> str:
    """Derive the plan's execution disposition from locally stamped step results.

    A set cancellation event (parent cancel, timeout or cancelled backoff)
    yields cancelled regardless of earlier execution evidence. Otherwise a
    cancelled, deferred or refused step vetoes the aggregate; otherwise one
    executed step earns credit regardless of plan success. Skipped,
    diagnostic-only and unstamped steps earn nothing.
    """
    if cancel_event.is_set():
        return "cancelled"
    readings = [read_execution(results.get(step.id, {})) for step in plan.steps]
    for veto in _VETO_PRIORITY:
        if veto in readings:
            return veto
    return "executed" if "executed" in readings else "unknown"


def _format_plan_result_message(plan: ExecutionPlan, result: dict) -> str:
    """Build a concise user message summarising a plan execution result."""
    success = result.get("success", False)
    status = "succeeded" if success else "failed"
    lines = [
        f"Execution plan '{plan.description}' {status}.",
        "Step results:",
    ]
    results_by_step = result.get("results", {})
    for step in plan.steps:
        outcome = results_by_step.get(step.id, {})
        icon = "✅" if outcome.get("success") else "❌"
        lines.append(f"  {icon} {step.id}: {step.tool} — {outcome.get('error') or 'done'}")
    for error in result.get("errors", []):
        lines.append(f"  ⚠️ {error}")
    return "\n".join(lines)


def _report_progress(
    msg: str,
    progress_cb: Optional[Callable[[str], None]],
    plan_description: str,
) -> None:
    """Forward a progress message to the optional callback and logger."""
    if progress_cb:
        try:
            progress_cb(msg)
        except Exception as exc:  # noqa: BLE001
            _log_plan_failure("Plan progress callback failed", exc, level=logging.DEBUG)
    logger.debug("Plan '%s': %s", plan_description, msg)


@contextmanager
def _parent_cancel_bridge(
    parent_cancel: Optional[threading.Event],
    cancel_event: threading.Event,
    cancelled_flag: list[bool],
    mcp_uncertainty: Optional[McpUncertainty] = None,
) -> Generator[None, None, None]:
    """Bridge parent-agent cancellation into *cancel_event*.

    While the context is active, a daemon thread watches the parent agent's
    cancellation event and propagates it to *cancel_event*. The mutable one-element
    list *cancelled_flag* is set to ``True`` when the parent is the source of
    cancellation, including when it was already set before entering the context.

    On exit, when the plan is terminating for any reason — a parent cancel or the
    plan timeout, both of which set *cancel_event* — the owning workflow's live
    MCP requests are resolved against their handoff state (unsent requests
    withdrawn, dispatched-unresolved requests latched as may have run) via
    *mcp_uncertainty*, before the executor builds its result. A plan that
    completes without cancelling resolves nothing.

    Args:
        parent_cancel: Parent agent's cancellation event, if any.
        cancel_event: The plan's shared cancellation event.
        cancelled_flag: Mutable ``[False]`` list used to record a parent-origin
            cancellation.
        mcp_uncertainty: The owning workflow's MCP uncertainty handle, if any.
    """
    _bridge_stop = threading.Event()

    def _bridge() -> None:
        while not _bridge_stop.wait(0.1):
            if parent_cancel is not None and parent_cancel.is_set():
                cancel_event.set()
                cancelled_flag[0] = True
                break

    bridge_thread: Optional[threading.Thread] = None
    if parent_cancel is not None:
        # Synchronous check: honour cancellation already set before this context.
        if parent_cancel.is_set():
            cancel_event.set()
            cancelled_flag[0] = True
        bridge_thread = threading.Thread(
            target=_bridge,
            daemon=True,
            name="plan-cancel-bridge",
        )
        bridge_thread.start()

    try:
        yield
    finally:
        _bridge_stop.set()
        if bridge_thread is not None:
            bridge_thread.join(timeout=0.5)
        if mcp_uncertainty is not None and cancel_event.is_set():
            # The plan is terminating (parent cancel or its own timeout):
            # resolve the plan's own live MCP requests — those made under this
            # plan's cancellation signal — against their handoff state before
            # the plan result is built. Requests of other branches of the same
            # turn are never abandoned by this plan's timeout.
            mcp_uncertainty.resolve("plan cancelled", scope_event=cancel_event)


def _attempt_observer(sink: Optional[list[str]]) -> Callable[[Any], None]:
    """Return a trace observer recording only the local disposition of each tool call."""

    def _observe(trace: Any) -> None:
        if sink is not None:
            sink.append(getattr(trace, "execution_disposition", "unknown"))

    return _observe


def _once(fn: Callable[[], None]) -> Callable[[], None]:
    """Return a thread-safe wrapper that invokes *fn* at most once."""
    lock = threading.Lock()
    done = [False]

    def _call() -> None:
        with lock:
            if done[0]:
                return
            done[0] = True
        fn()

    return _call


class PlanWorkTracker:
    """Daemon-owned, thread-safe accounting of plan step and diagnostic work.

    One tracker is shared by every :class:`PlanExecutor` in the daemon. A unit
    is admitted before its future is submitted and released only when the
    worker thread has finished its own cleanup, so work detached by a parent
    timeout or cancellation still counts until it actually ends.
    """

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._active = 0
        self._closed = False

    def try_admit(self) -> bool:
        """Atomically admit one unit of work; return False once closed."""
        with self._cond:
            if self._closed:
                return False
            self._active += 1
            self._cond.notify_all()
            return True

    def release(self) -> None:
        """Mark one admitted unit as fully finished and wake drain waiters."""
        with self._cond:
            self._active -= 1
            if self._active <= 0:
                self._active = 0
                self._cond.notify_all()

    def close_admission(self) -> None:
        """Refuse all later admissions. Idempotent and thread-safe."""
        with self._cond:
            self._closed = True

    def wait_drained(self, timeout: float | None = None) -> bool:
        """Block until no admitted work remains; return False on timeout."""
        with self._cond:
            return self._cond.wait_for(lambda: self._active == 0, timeout=timeout)

    def active_work_count(self) -> int:
        """Return the number of admitted units that have not finished."""
        with self._cond:
            return self._active


def _is_generic_plan_timeout_text(text: object) -> bool:
    """Return whether *text* is one of the plan's generic timeout strings.

    The plan-level timeout line, the incomplete-step classify texts and the
    step-failure lines quoting them all carry ``Plan timeout exceeded`` or
    ``timed out``; the fixed MCP uncertainty guidance carries neither.
    """
    if not isinstance(text, str):
        return False
    return "Plan timeout exceeded" in text or "timed out" in text


def _uncertain_step_outcome() -> dict:
    """Return the fixed may-have-run step outcome (no arguments or credentials)."""
    return fail_outcome(
        MCP_MAY_HAVE_RUN_TEXT, error_type="mcp_may_have_run", recoverable=False,
    )


class PlanExecutor:
    """Execute an :class:`ExecutionPlan` by running each step in a sub-agent.

    Steps are grouped into topologically sorted batches and executed in parallel
    within each batch, up to *max_concurrent* sub-agents at once. The executor
    does not count plan steps against the parent agent's iteration budget.

    Args:
        max_concurrent: Maximum number of sub-agents to run in parallel.
        sub_agent_factory: Optional callable used to create a :class:`SubAgentRunner`
            for each step. If not provided, the executor attempts to use the
            built-in executor available on the :class:`ReactContext`.
        work_tracker: Optional daemon-owned :class:`PlanWorkTracker`. When set,
            each step future is admitted through it and released only after
            the step (including diagnostics) finishes its cleanup; ``None``
            keeps the untracked behaviour.
        mcp_uncertainty: Optional owning workflow's :class:`McpUncertainty`
            handle (ADR-0054). Shared with the plan's step and diagnostic
            sub-agents; gates retries, diagnostics and later steps once
            latched, and is resolved against live MCP requests when the plan
            terminates (timeout or parent cancel).
    """

    def __init__(
        self,
        max_concurrent: int = 6,
        sub_agent_factory: Optional[Callable] = None,
        work_tracker: Optional[PlanWorkTracker] = None,
        mcp_uncertainty: Optional[McpUncertainty] = None,
    ):
        self.max_concurrent = max(1, max_concurrent)
        self._sub_agent_factory = sub_agent_factory
        self._work_tracker = work_tracker
        self._mcp_uncertainty = mcp_uncertainty
        self._error_registry = ErrorTypeRegistry()
        self._active_runners: dict[str, Any] = {}  # step_id -> runner
        self._active_lock = threading.Lock()
        # call_id of the plan tool call, captured in execute() on the plan's
        # thread; step and diagnostic runs record it as parent_call_id.
        self._parent_call_id = ""

    @contextmanager
    def _child_run_context(self, step: PlanStep) -> Generator[None, None, None]:
        """Bind ``parent_call_id``/``plan_step`` for a step or diagnostic run.

        Runs execute on pool threads, so the identity is bound there for the
        run's duration (the child's RUN_BEGIN carries it) and then restored.
        """
        tokens = agent_logging.bind_run_context(
            parent_call_id=self._parent_call_id, plan_step=step.id,
        )
        try:
            yield
        finally:
            agent_logging.reset_run_context(tokens)

    def _uncertainty_latched(self) -> bool:
        """Return whether the owning workflow's MCP uncertainty is latched."""
        return self._mcp_uncertainty is not None and self._mcp_uncertainty.latched

    def _get_factory(self, ctx: ReactContext) -> Optional[Callable]:
        """Return the best available sub-agent factory for this context."""
        if self._sub_agent_factory is not None:
            return self._sub_agent_factory
        builtin = getattr(ctx, "builtin_executor", None)
        if builtin is not None:
            return getattr(builtin, "_sub_agent_factory", None)
        return None

    def _create_runner(
        self,
        step: PlanStep,
        ctx: ReactContext,
        cancel_event: threading.Event,
        factory: Callable,
        attempt_dispositions: Optional[list[str]] = None,
    ) -> tuple[Optional[Any], Optional[dict]]:
        """Create a sub-agent runner for *step*.

        Returns a tuple ``(runner, error_outcome)``. On success *error_outcome* is
        ``None``; on failure *runner* is ``None`` and *error_outcome* is a
        standard failure dict.
        """
        label = f"plan-{step.id}"
        try:
            payload = None
            working = getattr(ctx, "working", None)
            if working is not None:
                payload_text = getattr(working, "to_summary_text", lambda: "")()
                if payload_text:
                    payload = {"parent_working_summary": str(payload_text)[:800]}
            runner = factory(
                model=None,
                context_key=None,
                label=label,
                notify_fn=lambda _msg: None,
                max_iterations=_STEP_MAX_ITERATIONS,
                trace_id=ctx.trace_id,
                cancel_event=cancel_event,
                context_payload=payload,
                prompt_variant="sub-agent",
                runtime_profile=RuntimeProfile.PLAN_STEP_AGENT,
                on_tool_trace=_attempt_observer(attempt_dispositions),
                mcp_uncertainty=self._mcp_uncertainty,
            )
            return runner, None
        except Exception as exc:  # noqa: BLE001
            _log_plan_failure(
                "Failed to create plan step sub-agent", exc, step=step.id, exc_info=True
            )
            error = fail_outcome(f"Failed to create sub-agent: {exc}")
            return None, error

    @staticmethod
    def _execute_runner(runner: Any, task: str, response_format: str) -> dict:
        """Run a prepared sub-agent and standardise its result.

        Args:
            runner: Sub-agent runner instance with a ``run(task)`` method.
            task: The task text to pass to the runner.
            response_format: Expected response format (used to wrap JSON results).

        Returns:
            Standard outcome dict for the step.
        """
        try:
            result_text = runner.run(task)
            return _standardize_sub_agent_result(result_text, response_format)
        except Exception as exc:  # noqa: BLE001
            _log_plan_failure("Plan step sub-agent failed", exc, exc_info=True)
            return fail_outcome(f"Sub-agent execution failed: {exc}")

    def _dependencies_satisfied(self, step: PlanStep, results: dict[str, dict]) -> bool:
        """Return True if all of *step*'s dependencies succeeded."""
        for dep in step.depends_on:
            outcome = results.get(dep)
            if outcome is None or not outcome.get("success", False):
                return False
        return True

    def _remove_active(self, step_id: str) -> None:
        """Remove *step_id* from the active-runner map under the lock."""
        with self._active_lock:
            self._active_runners.pop(step_id, None)

    def _skip_step(self, step: PlanStep, reason: str) -> dict:
        """Return a failure outcome for a skipped step."""
        return fail_outcome(f"Skipped: {reason}")

    def _diagnose_step_failure(
        self,
        step: PlanStep,
        outcome: dict,
        ctx: ReactContext,
        factory: Callable,
        cancel_event: threading.Event,
    ) -> str:
        """Spawn a diagnostic sub-agent to analyse a failed step.

        Returns the diagnostic text, which should be fed back as a user message
        so the parent can re-plan.
        """
        error_type = outcome.get("error_type", "")
        error = outcome.get("error", "")
        tool = step.tool
        task = (
            f"Analyze why plan step '{step.id}' using tool '{tool}' failed with "
            f"error_type '{error_type}': {error}. Suggest an alternative approach."
        )
        tracker = self._work_tracker
        if tracker is None:
            return self._run_diagnostic(step, task, ctx, factory, cancel_event)
        if not tracker.try_admit():
            return "Diagnostic analysis unavailable: daemon is shutting down"
        try:
            return self._run_diagnostic(step, task, ctx, factory, cancel_event)
        finally:
            tracker.release()

    def _run_diagnostic(
        self,
        step: PlanStep,
        task: str,
        ctx: ReactContext,
        factory: Callable,
        cancel_event: threading.Event,
    ) -> str:
        """Build, run and clean up one diagnostic sub-agent for *step*."""
        try:
            runner = factory(
                model=None,
                context_key=None,
                label=f"diagnose-{step.id}",
                notify_fn=lambda _msg: None,
                max_iterations=_STEP_MAX_ITERATIONS,
                trace_id=ctx.trace_id,
                cancel_event=cancel_event,
                runtime_profile=RuntimeProfile.DIAGNOSTIC_AGENT,
                mcp_uncertainty=self._mcp_uncertainty,
            )
        except Exception as exc:  # noqa: BLE001
            _log_plan_failure(
                "Diagnostic sub-agent failed to build", exc, step=step.id, exc_info=True
            )
            return f"Diagnostic analysis unavailable: {exc}"

        # Registration happens only after construction succeeds. run()/close()
        # run under try/finally so a swallowed diagnostic failure never leaves a
        # stale "diagnostic" record in the registry.
        primary: BaseException | None = None
        try:
            try:
                register_run(
                    runner,
                    source=SOURCE_DIAGNOSTIC,
                    label=runner.label,
                    task_preview=task,
                )
                try:
                    with self._child_run_context(step):
                        result = runner.run(task)
                    return str(result)
                except Exception as exc:  # noqa: BLE001
                    _log_plan_failure(
                        "Diagnostic sub-agent failed", exc, step=step.id, exc_info=True
                    )
                    return f"Diagnostic analysis unavailable: {exc}"
            except BaseException as primary_exc:  # noqa: BLE001
                primary = primary_exc
                raise
        finally:
            _run_cleanup_stages(
                [
                    ("deregister", lambda: deregister_run(runner.agent_id)),
                    ("close", runner.close),
                ],
                f"Diagnostic '{step.id}'",
                primary=primary,
            )

    def _execute_step_with_recovery(
        self,
        step: PlanStep,
        ctx: ReactContext,
        factory: Callable,
        cancel_event: threading.Event,
    ) -> dict:
        """Run a single plan step, retrying transient failures and diagnosing others.

        Returns the final outcome dict. The dict includes a ``retry_count`` key
        when retries were attempted.
        """
        error_registry = self._error_registry
        task, response_format = _build_step_task(step)
        retry_count = 0
        last_outcome: dict | None = None

        while True:
            if cancel_event.is_set():
                return self._skip_step(step, "cancelled before execution")
            if self._uncertainty_latched():
                # Latched MCP uncertainty: no retry of any step, regardless of
                # its error_type or recoverable label (ADR-0054).
                return fail_outcome(
                    MCP_MAY_HAVE_RUN_TEXT,
                    error_type="mcp_may_have_run",
                    recoverable=False,
                )
            attempt_dispositions: list[str] = []
            runner, creation_error = self._create_runner(
                step, ctx, cancel_event, factory, attempt_dispositions,
            )
            if runner is None:
                err = creation_error.get("error", "Sub-agent creation failed.") if creation_error else "Sub-agent creation failed."
                return fail_outcome(
                    err,
                    error_type=creation_error.get("error_type", "") if creation_error else "",
                    suggestion=creation_error.get("suggestion", "") if creation_error else "",
                )
            # Re-check after potentially-blocking runner creation. Cancellation
            # may have arrived while the factory was running; discard the runner.
            if cancel_event.is_set():
                _run_cleanup_stages(
                    [("cancel", runner.cancel), ("close", runner.close)],
                    f"Plan step '{step.id}' (cancelled during creation)",
                )
                return self._skip_step(step, "cancelled during runner creation")
            # Make the plan step visible in the global registry with source
            # "plan-step". Registration and deregistration are co-located with
            # the _active_runners add/pop and owned by this step thread so a
            # cancel/timeout leaves no stale record once the thread unwinds.
            try:
                with self._active_lock:
                    self._active_runners[step.id] = runner
                register_run(
                    runner,
                    source=SOURCE_PLAN_STEP,
                    label=runner.label,
                    task_preview=task,
                    result_type=response_format,
                )
            except BaseException as register_exc:
                _run_cleanup_stages(
                    [
                        ("active-removal", partial(self._remove_active, step.id)),
                        ("deregister", lambda: deregister_run(runner.agent_id)),
                        ("close", runner.close),
                    ],
                    f"Plan step '{step.id}'",
                    primary=register_exc,
                )
                raise
            step_primary: BaseException | None = None
            try:
                try:
                    with self._child_run_context(step):
                        outcome = strip_execution(
                            self._execute_runner(runner, task, response_format)
                        )
                    attempt_disposition = _step_disposition(attempt_dispositions)
                    if attempt_disposition != "unknown":
                        outcome = with_execution(outcome, attempt_disposition)  # type: ignore[arg-type]
                except BaseException as step_exc:
                    step_primary = step_exc
                    raise
            finally:
                _run_cleanup_stages(
                    [
                        ("active-removal", partial(self._remove_active, step.id)),
                        ("deregister", lambda: deregister_run(runner.agent_id)),
                        ("close", runner.close),
                    ],
                    f"Plan step '{step.id}'",
                    primary=step_primary,
                )

            if outcome.get("success", False):
                if retry_count > 0:
                    outcome["retry_count"] = retry_count
                return outcome

            last_outcome = outcome
            error_type = outcome.get("error_type", "")
            recoverable = outcome.get("recoverable", False)
            info = error_registry.get(error_type)

            if not recoverable or info is None or retry_count >= info.max_retries:
                break

            retry_count += 1
            backoff = info.backoff_base * (2 ** (retry_count - 1))
            logger.info(
                "Step '%s' failed with recoverable error '%s'; retry %d/%d after %.1fs",
                step.id, error_type, retry_count, info.max_retries, backoff,
            )
            # Cancellable backoff: wake immediately if the plan is cancelled or
            # times out so we do not spawn another runner after cleanup begins.
            if cancel_event.wait(backoff):
                last_outcome["retry_count"] = retry_count
                return last_outcome

        # Retries exhausted or error is not recoverable — run diagnostics only
        # when a known Phase 3 error_type is present. Legacy failures without an
        # error_type skip diagnostics so existing tests that count runner calls
        # remain stable.
        if self._uncertainty_latched():
            # No diagnostic sub-agent and no revised plan after MCP uncertainty,
            # whatever the step's own error_type or recoverability says.
            if last_outcome is not None:
                last_outcome["retry_count"] = retry_count
                return last_outcome
            return fail_outcome(
                MCP_MAY_HAVE_RUN_TEXT,
                error_type="mcp_may_have_run",
                recoverable=False,
            )
        if last_outcome is not None and last_outcome.get("error_type") not in ("", None):
            diagnosis = self._diagnose_step_failure(
                step, last_outcome, ctx, factory, cancel_event,
            )
            last_outcome["diagnosis"] = diagnosis
            last_outcome["retry_count"] = retry_count
        elif last_outcome is not None:
            last_outcome["retry_count"] = retry_count
        return last_outcome or fail_outcome(
            "Step execution failed for an unknown reason."
        )

    def _run_batch(
        self,
        ready_steps: list[PlanStep],
        ctx: ReactContext,
        factory: Callable,
        cancel_event: threading.Event,
        deadline: float,
    ) -> tuple[ThreadPoolExecutor, dict[Future, str]]:
        """Schedule a batch of step threads and return the pool plus futures.

        Args:
            ready_steps: Steps ready for execution in this batch.
            ctx: Parent :class:`ReactContext` for dependency injection.
            factory: Sub-agent factory callable.
            cancel_event: Shared cancellation event.
            deadline: Monotonic deadline for the entire plan.

        Returns:
            A tuple of the thread pool and a mapping from submitted
            :class:`Future` to step ID. The caller is responsible for shutting
            down the pool.
        """
        futures: dict[Future, str] = {}
        pool = ThreadPoolExecutor(
            max_workers=min(self.max_concurrent, len(ready_steps)),
            thread_name_prefix="plan-step",
        )
        for step in ready_steps:
            if cancel_event.is_set() or time.monotonic() >= deadline:
                cancel_event.set()
                break
            tracker = self._work_tracker
            if tracker is None:
                future = pool.submit(
                    self._execute_step_with_recovery,
                    step, ctx, factory, cancel_event,
                )
            elif not tracker.try_admit():
                # Daemon is draining: refuse with the existing skip shape.
                future = Future()
                future.set_result(self._skip_step(step, "daemon is shutting down"))
            else:
                retire = _once(tracker.release)
                try:
                    future = pool.submit(
                        self._tracked_step, retire, step, ctx, factory, cancel_event,
                    )
                except BaseException:
                    retire()  # launch failed: roll back admission
                    raise
                # A queued future cancelled before its worker starts never
                # runs _tracked_step, so retire it from the cancellation.
                future.add_done_callback(
                    lambda f, r=retire: r() if f.cancelled() else None
                )
            futures[future] = step.id
        return pool, futures

    def _tracked_step(
        self,
        retire: Callable[[], None],
        step: PlanStep,
        ctx: ReactContext,
        factory: Callable,
        cancel_event: threading.Event,
    ) -> dict:
        """Run a step (and any diagnostic) and retire its admission afterwards.

        The release happens on the worker thread only after the step's own
        runner and diagnostic cleanup have returned, so parent timeout or
        cancellation never retires the work early.
        """
        try:
            return self._execute_step_with_recovery(step, ctx, factory, cancel_event)
        finally:
            retire()

    def _drain_pending(
        self,
        pending: set[Future],
        cancel_event: threading.Event,
        deadline: float,
        errors: list[str],
        timeout: int,
    ) -> tuple[set[Future], set[Future]]:
        """Poll futures until completion, cancellation, or deadline.

        Args:
            pending: Futures still awaiting results.
            cancel_event: Shared cancellation event.
            deadline: Monotonic deadline for the entire plan.
            errors: Mutable error list; timeout message appended here.
            timeout: Original plan timeout for the error message.

        Returns:
            A tuple ``(done, pending)`` after polling.
        """
        done_futures: set[Future] = set()
        pending_futures: set[Future] = set(pending)
        # Poll with short intervals so parent-cancel (set by the bridge
        # thread) wakes the executor promptly rather than waiting for
        # the full plan deadline to expire.
        while pending_futures and not cancel_event.is_set():
            time_left = deadline - time.monotonic()
            if time_left <= 0:
                cancel_event.set()
                errors.append(f"Plan timeout exceeded ({timeout}s).")
                break
            done_slice, pending_futures = wait(
                pending_futures,
                timeout=min(_CANCEL_POLL_INTERVAL, time_left),
            )
            done_futures |= done_slice
            if pending_futures and self._uncertainty_latched():
                # A step settled as may have run: no further step, retry, or
                # diagnostic is admitted in this workflow. Stop the batch; the
                # caller cooperatively cancels the still-running steps under
                # the existing ownership rules.
                cancel_event.set()
                break
        return done_futures, pending_futures

    def _classify_incomplete(
        self,
        sid: str,
        *,
        cancelled_by_parent: bool,
        completed_in_grace: bool,
    ) -> tuple[dict, str]:
        """Classify a step that did not complete normally.

        Args:
            sid: Step ID being classified.
            cancelled_by_parent: Whether the plan was cancelled by the parent agent.
            completed_in_grace: Whether the step finished during the cancellation
                grace period.

        Returns:
            A tuple ``(outcome_dict, error_line)``.
        """
        if completed_in_grace:
            if cancelled_by_parent:
                return (
                    fail_outcome("Cancelled by parent agent (completed during grace period)."),
                    f"Step '{sid}' cancelled by parent agent.",
                )
            return (
                fail_outcome(
                    "Plan timeout exceeded (completed during cancellation grace period).",
                    error_type="tool_timeout",
                    recoverable=True,
                    suggestion="Retry the plan with a longer timeout.",
                ),
                f"Step '{sid}' timed out (deadline exceeded; completed during grace period).",
            )

        if cancelled_by_parent:
            return (
                fail_outcome(
                    "Cancelled by parent agent; the step may still be running in the background."
                ),
                f"Step '{sid}' cancelled by parent agent "
                f"(may still be running in the background).",
            )
        return (
            fail_outcome(
                "Plan timeout exceeded; cancellation was requested but the step may still be "
                "running in the background.",
                error_type="tool_timeout",
                recoverable=True,
                suggestion="Retry the plan with a longer timeout.",
            ),
            f"Step '{sid}' timed out: cancellation requested "
            f"(may still be running in the background).",
        )

    def _record_step_outcome(
        self,
        sid: str,
        outcome: dict,
        errors: list[str],
        progress: Callable[[str], None],
    ) -> None:
        """Record a completed step outcome and update progress/errors.

        Args:
            sid: Completed step ID.
            outcome: Standard outcome dict from the step runner.
            errors: Mutable error list to append to.
            progress: Progress callback for successful completions.
        """
        diagnosis = outcome.get("diagnosis")
        retry_count = outcome.get("retry_count", 0)
        if diagnosis:
            errors.append(f"Step '{sid}' diagnosis: {diagnosis}")
        if not outcome.get("success", False):
            err_msg = outcome.get("error", "unknown error")
            if retry_count:
                err_msg = f"{err_msg} (retried {retry_count} time(s))"
            errors.append(f"Step '{sid}' failed: {err_msg}")
        else:
            if retry_count:
                progress(f"Step '{sid}' completed successfully after {retry_count} retry(s)")
            else:
                progress(f"Step '{sid}' completed successfully")

    def _build_summary(
        self,
        plan: ExecutionPlan,
        results: dict[str, dict],
        errors: list[str],
        cancel_event: threading.Event,
        start: float,
        cancelled_by_parent: bool,
    ) -> dict:
        """Assemble the final plan result summary.

        Args:
            plan: The executed plan.
            results: Mapping of step ID to outcome dict.
            errors: Collected error strings.
            cancel_event: Shared cancellation event.
            start: Monotonic start timestamp.
            cancelled_by_parent: Whether cancellation originated from the parent agent.

        Returns:
            Dict with ``success``, ``results``, and ``errors`` keys.
        """
        # Mark any remaining unexecuted steps as skipped/cancelled.
        for step in plan.steps:
            if step.id not in results:
                if cancelled_by_parent:
                    results[step.id] = fail_outcome(
                        "Cancelled by parent agent before this step could be executed."
                    )
                    errors.append(
                        f"Step '{step.id}' cancelled: parent agent cancelled before execution."
                    )
                else:
                    results[step.id] = self._skip_step(
                        step, "execution terminated before this step"
                    )

        success = (
            not errors
            and not cancel_event.is_set()
            and all(r.get("success", False) for r in results.values())
            and len(results) == len(plan.steps)
        )
        summary = {
            "success": success,
            "results": results,
            "errors": errors,
            "elapsed_seconds": round(time.monotonic() - start, 1),
        }
        disposition = _plan_disposition(plan, results, cancel_event)
        for sid in list(results):
            results[sid] = strip_execution(results[sid])
        return summary if disposition == "unknown" else with_execution(summary, disposition)  # type: ignore[arg-type]

    def _process_batches(
        self,
        batches: list[list[PlanStep]],
        ctx: ReactContext,
        factory: Callable,
        cancel_event: threading.Event,
        deadline: float,
        progress: Callable[[str], None],
        timeout: int,
        cancelled_by_parent: list[bool],
    ) -> tuple[dict[str, dict], list[str]]:
        """Run topologically sorted batches and collect results/errors.

        Args:
            batches: Parallel batches produced by :func:`topological_sort`.
            ctx: Parent :class:`ReactContext` for dependency injection.
            factory: Sub-agent factory callable.
            cancel_event: Shared plan cancellation event.
            deadline: Monotonic deadline for the entire plan.
            progress: Progress callback.
            timeout: Original plan timeout in seconds (for error messages).
            cancelled_by_parent: Mutable one-element list tracking whether the
                cancellation originated from the parent agent.

        Returns:
            A tuple ``(results, errors)`` after all batches are processed.
        """
        results: dict[str, dict] = {}
        errors: list[str] = []

        for batch_index, batch in enumerate(batches, start=1):
            if cancel_event.is_set():
                break
            if time.monotonic() >= deadline:
                cancel_event.set()
                errors.append(f"Plan timeout exceeded ({timeout}s).")
                break

            # Substitute completed results and skip steps with failed dependencies.
            ready_steps: list[PlanStep] = []
            for step in batch:
                if not self._dependencies_satisfied(step, results):
                    failed_dep = next(
                        dep for dep in step.depends_on
                        if not results.get(dep, {}).get("success", False)
                    )
                    results[step.id] = self._skip_step(
                        step, f"dependency '{failed_dep}' did not succeed"
                    )
                    errors.append(f"Step '{step.id}' skipped: dependency '{failed_dep}' failed.")
                    continue
                ready_steps.append(substitute_results(step, results))

            if not ready_steps:
                continue

            step_ids = ", ".join(s.id for s in ready_steps)
            progress(f"Batch {batch_index}/{len(batches)}: {step_ids}")

            pool, futures = self._run_batch(
                ready_steps, ctx, factory, cancel_event, deadline,
            )
            try:
                done_futures, pending_futures = self._drain_pending(
                    set(futures.keys()), cancel_event, deadline, errors, timeout,
                )

                if pending_futures:
                    cancel_event.set()
                    # Request cooperative cancellation on still-running runners,
                    # then allow a brief grace period to take effect.
                    with self._active_lock:
                        active_snapshot = {
                            sid: runner
                            for sid in list(futures.values())
                            if (runner := self._active_runners.get(sid)) is not None
                        }
                    for sid, runner in active_snapshot.items():
                        if hasattr(runner, "cancel"):
                            try:
                                runner.cancel()
                            except Exception as exc:  # noqa: BLE001
                                _log_plan_failure(
                                    "Plan step runner cancel failed",
                                    exc,
                                    level=logging.WARNING,
                                    step=sid,
                                    phase="grace",
                                )
                    done2, pending_futures = wait(
                        pending_futures, timeout=_CANCELLATION_GRACE_SECONDS,
                    )

                    for future in done2:
                        sid = futures[future]
                        with self._active_lock:
                            self._active_runners.pop(sid, None)
                        outcome, error_line = self._classify_incomplete(
                            sid,
                            cancelled_by_parent=cancelled_by_parent[0],
                            completed_in_grace=True,
                        )
                        results[sid] = outcome
                        errors.append(error_line)

                    for future in pending_futures:
                        sid = futures[future]
                        with self._active_lock:
                            self._active_runners.pop(sid, None)
                        outcome, error_line = self._classify_incomplete(
                            sid,
                            cancelled_by_parent=cancelled_by_parent[0],
                            completed_in_grace=False,
                        )
                        results[sid] = outcome
                        errors.append(error_line)

                for future in done_futures:
                    sid = futures[future]
                    try:
                        outcome = future.result()
                    except Exception as exc:  # noqa: BLE001
                        _log_plan_failure(
                            "Plan step future raised", exc, step=sid, exc_info=True
                        )
                        outcome = fail_outcome(f"Execution error: {exc}")
                    results[sid] = outcome
                    self._record_step_outcome(sid, outcome, errors, progress)
            finally:
                # Cancel any runners that did not complete and shut down the
                # pool without waiting indefinitely. Pending futures that
                # ignore cancellation will be forcibly discarded.
                with self._active_lock:
                    final_active = list(self._active_runners.items())
                for sid, runner in final_active:
                    if hasattr(runner, "cancel"):
                        try:
                            runner.cancel()
                        except Exception as exc:  # noqa: BLE001
                            _log_plan_failure(
                                "Plan step runner cancel failed",
                                exc,
                                level=logging.WARNING,
                                step=sid,
                                phase="final",
                            )
                with self._active_lock:
                    self._active_runners.clear()
                for future in list(futures.keys()):
                    if not future.done():
                        future.cancel()
                pool.shutdown(wait=False, cancel_futures=True)

            if cancel_event.is_set():
                break

        return results, errors

    def execute(
        self,
        plan: ExecutionPlan,
        ctx: ReactContext,
        progress_cb: Optional[Callable[[str], None]] = None,
    ) -> dict:
        """Execute an :class:`ExecutionPlan` and return a result summary.

        Args:
            plan: The plan to execute.
            ctx: Parent :class:`ReactContext` used for dependency injection and
                trace propagation.
            progress_cb: Optional callback invoked with progress messages.

        Returns:
            A dict with keys ``success`` (bool), ``results`` (dict[str, dict]),
            and ``errors`` (list[str]). If the parent context has short-term
            memory, a summary message is also appended to it.
        """
        self._parent_call_id = agent_logging.current_call_id()
        factory = self._get_factory(ctx)
        if factory is None:
            return {
                "success": False,
                "results": {},
                "errors": ["No sub-agent factory available."],
            }

        validate_plan(plan)
        batches = topological_sort(plan)

        cancel_event = threading.Event()
        start = time.monotonic()
        deadline = start + max(0, plan.timeout)

        parent_cancel = getattr(ctx, "cancel_event", None)
        cancelled_by_parent: list[bool] = [False]
        progress = partial(
            _report_progress,
            progress_cb=progress_cb,
            plan_description=plan.description,
        )

        progress(
            f"Starting plan '{plan.description}' "
            f"({len(plan.steps)} steps in {len(batches)} batches)"
        )

        with _parent_cancel_bridge(
            parent_cancel, cancel_event, cancelled_by_parent,
            mcp_uncertainty=self._mcp_uncertainty,
        ):
            results, errors = self._process_batches(
                batches,
                ctx,
                factory,
                cancel_event,
                deadline,
                progress,
                plan.timeout,
                cancelled_by_parent,
            )

        # Sample the parent event synchronously so a cancel that landed inside the
        # bridge's polling interval still reaches the plan event and flag.
        if parent_cancel is not None and parent_cancel.is_set():
            cancel_event.set()
            cancelled_by_parent[0] = True

        if self._uncertainty_latched():
            # Authoritative may-have-run uncertainty outranks the generic
            # timeout text in the plan failure (ADR-0054): replace the plan's
            # generic timeout strings — including the incomplete-step
            # classifications — with the fixed verify-before-retrying
            # guidance, never with tool arguments or credentials.
            errors = [
                MCP_MAY_HAVE_RUN_TEXT if _is_generic_plan_timeout_text(e) else e
                for e in errors
            ]
            results = {
                sid: (
                    _uncertain_step_outcome()
                    if _is_generic_plan_timeout_text(outcome.get("error", ""))
                    and not outcome.get("success", False)
                    else outcome
                )
                for sid, outcome in results.items()
            }

        result = self._build_summary(
            plan, results, errors, cancel_event, start, cancelled_by_parent[0]
        )

        if ctx.short_term is not None:
            try:
                add_fn = getattr(ctx.short_term, "add", None)
                if callable(add_fn):
                    add_fn("user", _format_plan_result_message(plan, result))
            except Exception as exc:  # noqa: BLE001
                _log_plan_failure(
                    "Failed to append plan result to short-term memory",
                    exc,
                    level=logging.WARNING,
                )

        progress(
            f"Plan '{plan.description}' finished: success={result['success']}, "
            f"errors={len(result['errors'])}, elapsed={time.monotonic() - start:.1f}s"
        )

        return result
