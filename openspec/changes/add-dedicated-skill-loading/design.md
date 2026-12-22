## Context

Skills are activated today through `file_read` on a registered `SKILL.md` (`prompt_builder.format_skills`). `builtin_tools/files.py` resolves the realpath, applies `PathPolicy.classify` plus the grant-ledger/confirmation gate (`FileTools._gate`), and rewrites skill-relative paths with `_resolve_skill_paths`, rooted at `Skill.path`. Nothing records which skills are active.

Run mechanics this design depends on (verified in source):

- **One dispatched call per step.** `_action_from_turn` (`react_loop.py:1250`) dispatches only `turn.tool_calls[0]`. `_append_native_tool_result` (`native_turns.py:16`) writes one assistant message carrying that single `tool_calls` entry, followed by its `tool` message. JSON mode appends the raw assistant text, then a plain `user` result (`_result_sink`, `react_loop.py:1549`).
- **Step order** (`_run_single_step`, `react_loop.py:1727`):
  1. Latch/cancel gates.
  2. An optional inactivity `user` message, after which the step returns early.
  3. `_prepare_request` (compaction).
  4. `_request_turn` (send, retries, native→JSON fallback).
  5. `state.messages = turn.linearized_messages` after a JSON turn (`react_loop.py:1833`).
  6. `_dispatch_action`, which appends the result.
- **Normal confirmation lifecycle.**
  - `builtin_executor.execute()` emits TOOL_START. A gated handler returns `_requires_confirmation(...)`. For depth 0 this stages a token in `PendingConfirmations` (capturing the call's log context) and defers TOOL_END. Depth ≥ 1 goes through `_headless_confirm_bridge`. Scheduled runs are denied by `scheduled_approval_denied`.
  - `_dispatch_tool` (`react_loop.py:2548-2568`) then calls `ctx.confirmation.request_confirmation`.
    - On approval, `builtin_executor.confirm(token)` runs the staged operation under the restored log context and closes the span (`builtin_executor.py:755`).
    - On denial, `cancel(token)` produces an `_operator_cancelled` outcome, and the run stops.
  - `_dispatch_action` (`react_loop.py:1607-1640`) then does the bookkeeping: tool count, `_emit_tool_trace`, working memory, the `__TOOL_END__` progress line, `sink(...)` and the doom-loop check.
- **Compaction** (`maybe_compact`/`_partition_compaction`, `context_manager.py:181,312`; ADR-0043) keeps the goal span and the span holding the last two messages. It summarizes a nonempty middle once. `_assemble` republishes retained entries **as the same dict objects** and adds one summary `user` message.
- **Linearization** (`_linearize_native_turns`) builds new dicts 1:1 by position, keeping `role`/`content` only. It is built inside `_request_turn` for JSON mode or for the native fallback after `NotImplementedError`, and after a JSON turn it replaces `state.messages`.
- **Checkpoint writes.** `_handle_llm_error` → `_save_recovery_checkpoint` is the only writer of `state.messages`. It is reached from `_request_turn` and from the `_prepare_request` failure path (`react_loop.py:1811-1821`).

Constraints come from the frozen proposal and brief, plus the in-force ADRs: 0008, 0009/0035/0047, 0026, 0027, 0043, 0049.

## Goals / Non-Goals

**Goals:**
- `skill_load(id)` activates by exact registry name under the same authorization as reading the file. It reads nothing from disk when it reuses, and reuse never weakens policy.
- A harness-owned, run-scoped activation record tied to one inserted result. It never appears on the wire or in a checkpoint.
- Pending placeholders are never sent, summarized or persisted.
- Short reuse only when the whole same-ID activation survives in the exact request being sent. Otherwise the current result carries the full body.
- `file_read` behaviour unchanged. Compaction rules unchanged; no ADR exception.

**Non-Goals:**
- Changing skill discovery, compaction partitioning, linearization or checkpoint format.
- Persisting activation across runs or `/resume`.
- Touching `deduplicate-skill-reads-within-run`.

## Decisions

### D1. Two-phase tool; phase ownership
`skill_load` has a descriptor in `builtin_tools/descriptors.py` and a handler in `builtin_tools/skills.py`, routed by the `builtin_executor.py` facade (ADR-0008). Its argument is `id`, a required string.

- **Phase 1, dispatch (step N), owned by the executor plus `_dispatch_action`.**
  - `execute()` emits TOOL_START as for any built-in.
  - The handler does only an exact `SkillRegistry.get(id)`: no policy check, no gate, no read. An unknown or empty ID returns a normal refused outcome that lists the available IDs and closes the span normally. It creates no record.
  - A known ID returns an outcome with execution disposition `deferred`. The executor stages the call's log context exactly as `PendingConfirmations.stage` does, and it defers TOOL_END, as it already does for `requires_confirmation`.
  - `_dispatch_action` recognizes `deferred`. It sinks the placeholder through the normal sink (so native pairing exists), records a `_PendingLoad`, and sets `action_accepted`. It **skips** the outcome bookkeeping, which runs in phase 2.
- **Phase 2, resolution (step N+1, D5), owned by `react_loop`.**
  - Under the restored log context, the loop calls `builtin_executor.resolve_skill_load(pending, ...)`. This performs either the reuse check (D3) or the full load (D2).
  - A full load whose gate returns `requires_confirmation` is driven through the **same confirmation lifecycle**. The block at `react_loop.py:2548-2568` is extracted into a shared helper (`_await_tool_confirmation`) that `_dispatch_tool` and phase 2 both call. It covers request → `confirm(token)` / `cancel(token)` → operator-cancelled outcome.
  - The outcome bookkeeping block at `react_loop.py:1621-1637` and the doom-loop check are likewise extracted into a helper (`_record_tool_outcome`). Phase 2 calls it once per load, with the real outcome, success flag, disposition and duration measured from phase 1. Instead of appending, it writes the final text into the pending message (D4).
  - TOOL_END/TOOL_FAILED closes the phase-1 span exactly once, carrying the original `call_id`/`step`.

A confirmation therefore appears at the start of step N+1, before that step's model send. Denial and timeout have parity with every other confirmation-capable built-in: the result and run-control signal are exactly those `_dispatch_tool` produces on denial today, and the span closes with the existing cancelled TOOL_END (D6).

*Alternative (rejected, reviewer B-1):* run the gate and read at dispatch, then swap the content later. That reads from disk even when the result ends up short, and prompts for confirmation even when no full load is needed.

### D2. Full-load authorization (unchanged policy)
`real = realpath(skill.skill_md_path)`. The load runs `FileTools._gate(real, "read", "skill_load", ...)` with the caller's `caller_depth`, `caller_tag` and `scheduled`, so behaviour matches `file_read`:
- No path policy configured → refused, exactly as `file_read` refuses ("Path policy not configured"); nothing is read.
- PROHIBITED → refused.
- ALLOWED → proceed.
- UNRECOGNISED, non-scheduled → proceed on a covering `skill_load` grant, else `_requires_confirmation`: the depth-0 prompt or the headless bridge at depth ≥ 1.
- UNRECOGNISED, scheduled → denied by `scheduled_approval_denied`; grants are never consulted and nobody is prompted.

The load never widens the authorization `file_read` would apply to the same realpath.
- ALLOWED → proceed.

The body is then read from `real` in full, with no `max_bytes` window, and paths are rewritten with `_expand_skill_paths(body, skill.path)`, rooted at the registry skill directory. A refused, denied or failed load produces the normal error/cancel outcome and creates no activation record.

### D3. Reuse authorization (no weakening, no prompt, no read)
A reuse is answered SHORT only if both hold:
- An intact same-ID activation exists (D4/D5).
- A non-prompting re-check passes: `classify(real, "read")` is ALLOWED, or it is UNRECOGNISED, the run is not scheduled, and `GrantLedger.check("skill_load", dirname(real), scope_owner)` holds. These are the same predicates `_gate` applies before prompting.

Otherwise the load goes through the full D2 path, which may prompt or refuse. Reuse therefore never answers where a fresh load would be refused or would need confirmation, and never re-reads the disk.

### D4. Explicit association, remap and pruning
`_LoopState` gains two in-memory fields. Neither is serialized, because `_save_recovery_checkpoint` builds its dict from named fields only:
- `pending_skill_loads: list[_PendingLoad]`, in dispatch order. Each entry is `(skill_id, call_id, result_ref, log_context, t0)`, where `result_ref` is the result message dict written by the sink.
- `skill_activations: dict[str, _Activation]`, keyed by skill ID. Each entry is `(call_id, result_ref, expected_content)`.

A FULL result is `"[skill <id> activated · <call_id>]\n\n" + body`, where `call_id` is the native ID or a generated `sk_<hex>` in JSON mode. The header makes every activation text unique, so no `file_read` output can stand in for it. Matching is by `result_ref` identity plus content verification, never by searching text.

- **Intact:** `result_ref` is an element of the current `state.messages` (identity) and `result_ref["content"] == expected_content`.
- **After compaction publication** (`compacted is not state.messages`):
  - Retained entries are the same objects, so they stay valid.
  - A record whose `result_ref` is absent was summarized and is pruned.
  - The new summary message is never matched.
- **After `state.messages = turn.linearized_messages`:** for each record, `i = index_by_identity(old, result_ref)`. Remap to `new[i]` only if `new[i]["content"] == old[i]["content"]` and `new[i]["role"]` is the converted form of the old role (`tool`→`user`, `user`→`user`). Otherwise drop the record.
- **Any other reassignment** of `state.messages` drops all records. This is fail-closed.
- **Pruning** runs after each of these points. Records that are not intact are removed. A new FULL activation for the same ID replaces the existing entry.

### D5. Pending resolution order (uses the existing kept tail)

```
 step N    phase 1: exact lookup → deferred → placeholder sunk → _PendingLoad
 step N+1  latch/cancel gates (finalize-on-exit, D6)
           inactivity nudge? → step returns; pending stays (still in kept tail)
           ┌ A. pre-compaction, dispatch order:
           │    pending outside ADR-0043 kept tail?          → resolve FULL now (D2)
           │    no intact same-ID activation or D3 fails?    → resolve FULL now (D2)
           │    else keep as short candidate
           ├ B. _prepare_request (unchanged ADR-0043); prune/remap records (D4)
           ├ C. short candidates, dispatch order:
           │    intact in BOTH wire forms (native list and its linearization)
           │    and D3 still passes                          → SHORT text
           │    else                                         → resolve FULL now (D2)
           ├ invariant: pending empty; _request_turn asserts it
           └ D. _request_turn: send / retries / native→JSON fallback
                after JSON turn: remap (D4)
```

- **Kept-tail invariant, no ADR exception.** A placeholder may enter compaction only if its whole span lies inside `_partition_compaction(...).last`. Stage A computes the partition with the existing function. Any pending entry outside it is resolved FULL before compaction, as the fallback. Under today's single-call dispatch, the pending span is the last span, or the last span but one followed by the inactivity message, so it is always inside the tail and the fallback is dormant. Compaction's summary prompt sees only the middle, so it never sees a placeholder.
- **Exact converted request (O1).** The request that goes out is either `state.messages` (native) or `_linearize_native_turns(state.messages)` (JSON mode, or the fallback after `NotImplementedError`). The fallback is decided only inside `_request_turn`. Stage C therefore checks the referenced activation in both forms: by identity in the native list, and by the same index with equal content and the converted role in the linearized list. SHORT requires both. Linearization is 1:1, so both normally agree. A disagreement demotes the entry to FULL.
- **Send-time check.** At the point `_request_turn` chooses its outgoing list, it re-verifies that each SHORT entry's activation is intact in that list. A failure is a programmer error: it raises `AssertionError` and the run fails without a send. The tests pin the 1:1 property that makes this unreachable.
- **Multiple loads.** They are processed in dispatch order. An entry resolved FULL earlier in the same pass is an intact activation, so a later same-ID entry may resolve SHORT against it. Each pending load gets its own phase-2 span and bookkeeping. If a confirmation is denied, the denied entry gets the same outcome as any denied built-in, and every later pending entry in that pass is finalized (D6).
- **Pairing.** Resolution writes only `result_ref["content"]`. Messages are never added or removed, so native pairing, `validate_native_history` and `goal_idx` hold.
- **Retries and fallback** run after resolution, never re-resolve, and resend identical content.

### D6. Pending cleanup on every exit path
One helper, `_finalize_pending_skill_loads(state, text)`, writes a fixed text into every remaining placeholder, creates no records, and clears the pending list. It closes each phase-1 span exactly once with the `call_id`, `step` and run identity captured at dispatch, using the structured-event-logging shapes:
- Operator denial, confirmation timeout, run cancellation and operator stop → cancelled TOOL_END (`cancelled = true`, `exit_code = -1`, `dur_ms` from deferral).
- Non-cancelled incomplete exits (request-preparation failure, LLM error recovery, unexpected termination) → TOOL_FAILED (`dur_ms`, `exit_code`, `error_type`, non-empty `err`). It is called:

1. At the top of `_handle_llm_error`, before `_save_recovery_checkpoint`. This covers both the `_prepare_request` failure path and `_request_turn` failures, so no checkpoint ever contains a placeholder.
2. On every early return from `_run_single_step` before stage D: the MCP-latch return, the cancel return, the `LLMCancelledError` from `_prepare_request`, and cancellation or denial during phase 2.
3. In `_react_loop_owned`'s exit and cleanup path (the `finally`), covering operator stop, step termination and unexpected exceptions, before control returns to the controller that persists short-term history.

The inactivity early return is **not** an exit: pending entries carry over to the next step and remain inside the kept tail.

Fixed texts: cancelled → "skill_load cancelled before completion."; other exits → "skill_load not completed; call skill_load again if still needed."

### D7. Input-budget consequences
Stage A puts every body that does not depend on compaction into history before the estimate, so the estimate is exact for those. Only a stage-C demotion (its activation was summarized in this compaction) adds a body the estimate did not include. ADR-0043 forbids recompacting or rejecting the send in the same step, so the send proceeds. A provider context rejection (`LLMContextOverflowError`, permanent) takes the existing terminal path with no checkpoint, and the next step's compaction sees the true size. This risk is accepted and documented.

### D8. Grant key and confirmation wording
- **Grant key:** `GrantLedger` entries for `skill_load` are `("skill_load", dirname(real))`. They are separate from `file_read` grants and are never cross-matched. Grant choices are the existing ones: at depth 0 the Confirm / Till /reset / Deny buttons record a prompt- or session-lifetime grant for the directory, and sub-agents use the existing headless Approve / Till /reset / Deny flow. `skill_load` joins the grant-capable tool set that offers these buttons. Scheduled runs never receive or consult grants. The shell/secret_get veto is unchanged.
- **Confirmation description:** "Load skill `<id>` from `<dir>`". The scope line has the same shape as the file tools': "📦 Scope: confirmation grants `<dir>` (all files under each) for this prompt; Till /reset grants them for the whole session."
- **Model-facing texts:**
  - SHORT: "Skill `<id>` is already active in this conversation (loaded by call `<call_id>`); its instructions above still apply."
  - Unknown ID: "Unknown skill id `<id>`. Available: `<ids>`."
  - Cancel and not-completed: as in D6.

### D9. Prompt guidance
`format_skills` lists `id — description` and tells the model: "Activate a skill with skill_load(id)." The line telling it to read SKILL.md via `file_read` is removed. `file_read` code is untouched.

### D10. Fresh run, `/resume` and sub-agents
Each `react_loop` creates a new `_LoopState`, and a checkpoint restore rebuilds it from serialized fields only, so no record or pending entry is ever restored. Restored activation text is inert, and the first `skill_load` of an ID in a run resolves FULL. Sub-agents and plan steps own their own `_LoopState` and use the headless confirmation bridge through the shared lifecycle. Tool availability follows each runtime profile's existing built-in filtering.

## Risks / Trade-offs

- [Confirmation moves from step N to the start of step N+1] → It is the same run, before any further model call. Denial stops the run as it does today.
- [Lifecycle spans stay open across a step boundary] → This matches the existing deferred-confirmation behaviour. Finalization (D6) guarantees that every span closes exactly once.
- [A stage-C demotion exceeds threshold or provider capacity] → Accepted per ADR-0043 (D7).
- [Extracting the confirmation and bookkeeping helpers regresses `_dispatch_tool` or `_dispatch_action`] → The refactor preserves behaviour, and the existing confirmation/dispatch tests guard it.
- [A future change dispatches several calls per step] → Ordering (D5), the kept-tail fallback and the send-time assertion keep it safe without changing ADR-0043.

## Migration Plan

Additive. Persisted histories and checkpoints are unchanged in shape. Rollback means removing the descriptor, the handler, the `deferred` disposition, the two `_LoopState` fields and the phase-2 call, and restoring the old `format_skills` line. The extracted helpers can stay.

## User Sign-off — 2026-12-22

1. Recheck authorization on reuse without prompting or rereading the file (D3).
2. Keep `skill_load` grants separate from `file_read` and use the drafted confirmation wording (D8).
3. Use the drafted model-facing responses and `format_skills` line (D6, D8, D9).
4. Use `deferred` only as an internal pending disposition. Log the final outcome when the call closes, using the existing `LogEvent` set.
5. Show confirmation at the start of the next step, before any further model request (D1).
6. Accept that adding a full activation after compaction can exceed the provider's context limit (D7).
