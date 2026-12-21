## Context

`/status` (`cmd_status`, `telegram_commands.py:178`) renders one model line, `🤖 LLM: <code>{label}</code>`. The label comes from `_registry_selection_label` (`telegram_commands.py:116`), which reads a single `registry.view()` snapshot.

Current model-line labels (the baseline, unchanged by this change):

| State | Label |
|---|---|
| Registry wired, `selection_status == "active"` with `active_model_id` | `<active_model_id>` (canonical `connection/upstream`) |
| Registry wired, `saved_selection_unavailable`, remembered id | `saved selection unavailable (<remembered_model_id>)` |
| Registry wired, `no_selection` (no active, no remembered id) | `no selection` |
| No registry, `iface.llm_client` present | `<name> / <model>` from `llm_cfg`, left-stripped of `/ ` |
| No registry, no `llm_client` | `N/A` |

The status labels come from `telegram_formatter._SELECTION_STATUS_LABELS` (`:492`).

Registry facts this design relies on (`model_registry.py`):
- `_route(selector)` (`:678`) resolves a selector to an effective `ModelRecord` and its `ProviderConfig` while the lock is held. An uncached active selector gets a minimal identity record. Either kind of record is then enriched from the current public snapshot (`_effective`). Routing does no I/O and resolves no credential.
- `_effective_effort(model, config)` returns the saved intent when it is still one of the current choices, otherwise `None` (default). This is the value `admit_main`/`admit_scheduled` pin.
- `_pin` (`:726`) resolves credentials. That counts as admission, so `/status` must not call it.
- `effort_state(selector)` (`:599`) and `view()` each take the lock separately. Calling them in sequence for one `/status` reply could mix two different selections.
- `ModelMetadata` (`:140`) carries `reasoning`, `tool_calling`, `vision`, `context_tokens`, each `None` when unknown.

Formatting helpers: `_effort_label` (`telegram_formatter.py:921`) turns an intent into the same choice key `/effort` shows (`default` for `None`). No existing formatter writes short token sizes. `/context` uses exact comma grouping (`_fmt_stat` → `f"{n:,}"`).

In-force ADRs that apply: ADR-0034 (the provider catalog owns model metadata and selection), ADR-0040 (the advisory cache is separate from deliberate selection), ADR-0041 (exact selectors are admitted once, without catalog authority), ADR-0052 (advisory models enriched with explicit pinned effort). This design only reads registry state, so it fits all four.

### Component view (lightweight C4-style, Mermaid)

```mermaid
flowchart LR
  op([Operator]) -->|/status| cmd[cmd_status<br/>telegram_commands.py]
  cmd -->|1 call| det[ModelRegistry.active_model_details<br/>new, read-only, one lock]
  det --> route[_route + _effective<br/>cache + public snapshot]
  det --> eff[_effective_effort<br/>effort store, in memory]
  cmd -->|details| fmt[render_status_model_details<br/>telegram_formatter.py]
  cmd -. details is None .-> legacy[_registry_selection_label<br/>/ llm_client fallback]
  det -. never .-> pin[_pin / credentials / refresh / writes]
```

Diagram notes: one container (the agent process), component level. Format and rigor follow earlier designs in this repo (Mermaid, lightweight), which is an assumption. The dashed `never` edge is a constraint. `active_model_details` is the only new registry entry point.

## Goals / Non-Goals

**Goals:**
- Get the active selector, its effective metadata and its effective effort from one coherent read under one registry lock.
- Avoid admission, credential resolution, refresh, network I/O and persistence writes.
- Keep every current model-line label and fallback exactly as it is.

**Non-Goals:**
- Showing the effort or model pinned to a running run.
- Showing saved-vs-effective effort or the choice list (`/effort` covers these).
- Showing negative capabilities or modality lists beyond the three flags.
- Refreshing or hinting at a refresh when metadata is missing.

## Decisions

### D1. Add a minimal read-only registry projection

Add `ModelRegistry.active_model_details() -> ActiveModelDetails | None` and a frozen dataclass:

```python
@dataclass(frozen=True)
class ActiveModelDetails:
    selector: str                    # active canonical id read under the lock
    metadata: ModelMetadata          # effective (provider-reported + public snapshot)
    effective_effort: EffortIntent | None  # None = default
```

Under one `with self._lock:` the method reads `_active_model_id`. If that is `None` it returns `None`. Otherwise it calls `_route(active_id)` and `_effective_effort(model, config)` and returns the projection. A `ModelRegistryError` raised by `_route` (for example, a connection removed from config) returns `None`. That error is not logged, because `/status` is a display path.

Alternatives considered:
- *Reuse `view()` + `effort_state()`:* that is two lock acquisitions, so a selection change in between could pair one model's label with another model's effort. `view()` also has no record for an uncached active selector. Rejected.
- *Reuse `admit_main()` and read the pin:* this resolves credentials (`_pin`). That is admission and violates ADR-0041's one-admission rule. Rejected.
- *Expose `_route` publicly:* this leaks the `ProviderConfig` and the routing internals. Rejected for the smaller projection.

### D2. Make the details read the source of the model line

`cmd_status` calls `active_model_details()` once, when a registry is wired. If the result is not `None`, the model line uses `details.selector` and the two new lines follow. If it is `None`, or no registry is wired, the existing `_registry_selection_label`/`llm_client` path runs unchanged and no new lines appear. The label and the details therefore always come from the same snapshot.

Alternative: keep calling `_registry_selection_label` first and add details afterwards. That can show the label of one selection and the details of another. Rejected.

### D3. Rendering (`render_status_model_details(details) -> str`, `telegram_formatter.py`)

The helper returns two `\n`-joined lines, inserted directly after the `🤖 LLM:` line:

```
   Effort (new runs): <code>{_effort_label(effective_effort)}</code>
   Capabilities: {caps} · Context: {ctx}
```

Every dynamic value is bounded and HTML-escaped the same way existing effort tokens are (`_effort_code`).

Capabilities: a fixed-order mapping. Only flags that are `True` are listed.

| Field | Label |
|---|---|
| `reasoning` | `reasoning` |
| `tool_calling` | `tools` |
| `vision` | `image input` |

| Flag state | `{caps}` |
|---|---|
| At least one `True` | the `True` labels in table order, joined by `, ` (other flags may be `False` or `None`; the list is not exhaustive) |
| None `True`, all three `False` | `none` |
| None `True`, at least one `None` | `unknown` |

Context:

| `context_tokens` | `{ctx}` |
|---|---|
| `int` > 0 | exact comma-grouped count + ` tokens` (`128000` → `128,000 tokens`) |
| `None`, or not a positive int | `unknown` |

Exact counts were chosen over short forms (`128k`) because no existing short formatter keeps exact values, and rounding misleads for sizes like `131072` or `1048576`. This changes the approved sample `Context: 128k` to `Context: 128,000 tokens`, as the caller directed. The sample's intent (a compact context indicator on the same line) is kept. `/context` already uses the same comma-grouped style.

Alternative: a short `k`/`M` form. Rejected: it rounds, and it would add a new formatter with ambiguous rules (1000 or 1024).

### D4. Test seams

- Registry unit tests (`tests/` alongside the existing model-registry tests): `active_model_details` returns `None` without a selection. It returns a cached record's effective metadata, and the public-snapshot-enriched minimal record for an uncached active selector. Effort is the saved encodable override, otherwise `None`. A saved override that is no longer encodable gives `None`. The credential resolver is never called (a resolver mock that raises), and no store write happens. A `_route` failure returns `None`.
- Formatter unit tests: each row of the capability and context tables, effort `default` and a named choice, and HTML escaping.
- `cmd_status` tests (`tests/test_telegram_command_surface.py`, which already exercises `cmd_status`; `tests/test_running_agent_visibility.py` covers the agent-count lines): use a `MagicMock` registry whose `active_model_details` returns a projection. Check that both lines sit directly below the LLM line and that the LLM label equals `details.selector`. With `None` details, check the legacy labels in the baseline table and that no new lines appear. Keep the no-registry `llm_client` and `N/A` cases.

## Risks / Trade-offs

- [Mocks in existing `/status` tests may not set `active_model_details`. A `MagicMock` attribute returns a truthy mock.] → Update those fixtures to set `return_value=None` explicitly, or a real projection. Tests that build a real registry need no change.
- [Public-snapshot metadata may be stale.] → The line is advisory and the cached values are shown as they are. `/models` refresh stays the explicit way to update.
- [Exact counts are longer than `128k`.] → At most about 22 characters. The `/status` message stays far below Telegram's 4096-character limit.
- [The effort line can differ from what a running run uses.] → The label says "new runs", and pins stay run-scoped (ADR-0036).

## Migration Plan

No data, config or persistence changes. Deploy with a normal restart. Roll back by reverting the code; there is no state to undo.

## Open Questions

- None blocking. The three questions in the brief are resolved: rounding by D3 (exact counts), the accessor by D1, and the failure case by D1 (`None` → lines omitted).
- No in-force ADR needs revisiting. The adr step may decide whether D1 (a read-only display projection with no admission) deserves its own ADR or is covered by ADR-0034/0041.
