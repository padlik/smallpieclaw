## 1. Registry projection (design D1)

- [ ] 1.1 In `tests/test_model_registry.py`, write failing tests for `ModelRegistry.active_model_details()`:
  - returns `None` without an active selection;
  - returns the cached record's effective metadata;
  - for an uncached active selector, returns the public-snapshot-enriched minimal record;
  - effort is the saved encodable override, or `None` when there is no override or it is no longer encodable;
  - returns `None` when `_route` fails (an active id whose connection is unknown);
  - the credential resolver is never called (a mock that raises if called), and no effort or cache store write happens.
- [ ] 1.2 Add the frozen `ActiveModelDetails` dataclass and `active_model_details()` to `model_registry.py` (one lock, `_route` + `_effective_effort`, no `_pin`) with type hints and docstrings. Make 1.1 pass.

## 2. Rendering (design D3)

- [ ] 2.1 In `tests/test_telegram_formatter.py`, write failing tests for `render_status_model_details`:
  - effort `default` and a named choice;
  - each capability case: all true; partial (true/false/unknown → `tools`); all false → `none`; no true flag with some unknown → `unknown`;
  - context `128,000 tokens` and `1,048,576 tokens`; `unknown` for `None`, 0, negative, `True`, and a non-int;
  - HTML escaping of dynamic values.
- [ ] 2.2 Implement `render_status_model_details` in `telegram_formatter.py`, reusing `_effort_label`/`_effort_code`. Make 2.1 pass.

## 3. `/status` wiring (design D2)

- [ ] 3.1 In `tests/test_telegram_command_surface.py`, write failing `cmd_status` tests:
  - with a projection: both lines sit directly below `🤖 LLM:`, and the LLM label equals `details.selector`;
  - with `active_model_details` returning `None`: the unchanged labels `no selection` and `saved selection unavailable (<id>)`, and no new lines;
  - an unroutable active id, using a real registry whose active id names an unconfigured connection: the reply succeeds, the label falls back to the existing `_registry_selection_label` value (the active id), and no new lines appear;
  - no registry: the `llm_client` `<name> / <model>` label and `N/A`, with no new lines.
- [ ] 3.2 Audit existing `/status` fixtures that use a `MagicMock` registry in `tests/test_telegram_command_surface.py` and `tests/test_running_agent_visibility.py`. Set `active_model_details.return_value = None` (or a real projection) explicitly, so a truthy auto-mock never renders the new lines by accident.
- [ ] 3.3 Wire `cmd_status` in `telegram_commands.py`: call `active_model_details()` once when a registry is wired. If the result is non-`None`, use its selector as the label and insert the rendered lines. Otherwise keep the existing `_registry_selection_label`/`llm_client` path. Make 3.1 and 3.2 pass.

## 4. Docs and verification

- [ ] 4.1 Check the `/status` output descriptions in `README.md` (feature list at line 24, command table at line 297) and `cmd_help`. Update the command-table row to mention model effort/capabilities/context for new runs. Leave other docs unchanged unless they enumerate `/status` output.
- [ ] 4.2 Update `vulture_whitelist.py` only if vulture flags the new dataclass fields or method.
- [ ] 4.3 No-VM validation with an explicit allowlist only (no `pytest tests`/`make test`, because the Lima fixture could run): `pytest tests/test_model_registry.py tests/test_telegram_formatter.py tests/test_telegram_command_surface.py tests/test_running_agent_visibility.py -v`. Then run `ruff check .` and `vulture . vulture_whitelist.py --min-confidence 80`. Report exit codes.
- [ ] 4.4 Run `openspec validate add-status-model-details --type change --strict` before archive.
