## proposal Round 1 — 2026-12-06

PASS: TEST-01 scope, existing Telegram policy, and no spec delta confirmed. Clarify in design that “silently” means no Telegram reply and that the document case exercises the guard common to all file types.

## design Round 1 — 2026-12-06

PASS: Design covers every sender/handler case, preserves the existing policy, and verifies the no-write claim at an initially absent downloads directory.

## tasks Round 1 — 2026-12-06

PASS: The tasks cover the full test matrix, the red/green checks, and explicit offline validation. The required AGENTS.md vulture invocation remains in the plan; if it reports findings, preserve the output and distinguish baseline findings from regressions rather than weakening the check.

## apply validation — 2026-12-06

Branch `fix/telegram-inbound-auth`, uncommitted working tree.

### Task 1.2 — red run (before the guard)

- Command: `.venv/bin/python -m pytest -q tests/test_telegram_inbound_auth.py`
- Exit status: 1 — 4 failed, 8 passed.
- Failures: exactly the four missing-sender cases (`_on_message` and `_on_file` × `allowlist`/`pairing`), each `AttributeError: 'NoneType' object has no attribute 'id'` at the `self._is_authorized(user.id)` call. All known-sender cases passed.

### Task 1.3 — green run (after the guard)

- Command: same as 1.2.
- Exit status: 0 — 12 passed.

### Task 2.1 — final validation (single runner)

| Command | Exit | Result |
|---|---|---|
| `.venv/bin/python -m pytest -q tests/test_telegram_inbound_auth.py tests/test_telegram_file_upload.py tests/test_telegram_pairing_security.py tests/test_telegram_command_surface.py` | 0 | 186 passed in 0.69s; no skips, no VM fixtures |
| `.venv/bin/ruff check .` | 127 | executable absent from `.venv`; reran as `ruff check .` from PATH |
| `ruff check .` (PATH) | 0 | All checks passed! |
| `.venv/bin/vulture . vulture_whitelist.py --min-confidence 80` (runner reported `.venv/bin/vulture` or its `.venv/bin/python -m vulture` equivalent without distinguishing) | 0 | no findings |
| `git diff --check` | 0 | no whitespace errors |

No broad pytest selection, live Telegram polling, or Lima was used.

## review panel — 2026-12-06

APPROVE (judge). Architecture (senior-dev, standing in for architect after a provider usage limit), implementation, and risk reviews all PASS; no required fixes. Non-blocking notes: this validation evidence was missing from the change directory (resolved by the section above); `_send_unauthorized` dereferences `effective_user.id` and command handlers outside this change's scope remain unguarded (follow-up).

## proposal Round 2 — 2026-12-07 (reopened: command path folded in)

### 🔴 Fixed
 - None raised.
### 🟡 Addressed
 - No verification for senderless command cases → verification bullet now names senderless decorated, `/pair`, `/myid` (no reply, no body, no pairing-state change).
 - Authorized `/pair` unchanged-behavior check missing → added `/pair` token issuance.
 - Primary vs backstop guard ambiguity → deferred to design (Decision 5).
### 🔴 Outstanding
 - None. Proposal frozen; explore-brief addendum added for the command path.

## design Round 2 — 2026-12-07 (reopened)

### 🔴 Fixed
 - `/pair` allowlist-mode missing-sender case untested (guard-before-mode-check ordering unobservable) → Decision 6 adds senderless allowlist `/pair` (no reply) plus present-sender control ("Pairing mode is not enabled.").
### 🟡 Addressed
 - Token redemption positive control added for `/pair`.
 - `cmd_myid` and direct `_send_unauthorized` tests stated explicitly for both modes.
 - `cmd_unpair` uses a separately seeded target with a pending token; asserts on `allowed_ids` and `_pending_pairs`.
### 🔴 Outstanding
 - None pending re-review.

## design Round 3 — 2026-12-07 (reopened)

PASS. 🟡 Addressed: known-unauthorized `/pair` (pairing mode, no args) case added to Decision 6 as a declarative scenario. Design frozen.

## tasks Round 2 — 2026-12-07 (reopened)

PASS. 🟡 Addressed: 2.1 split into 2.1a (`cmd_unpair`, `_send_unauthorized`) and 2.1b (`cmd_pair`, `cmd_myid`); 3.1 allowlist adds `tests/test_resume_command.py` and `tests/test_stop_cascade.py`; 1.4 marked historical with 3.1 as evidence of record. Tasks frozen.

## apply validation (command path) — 2026-12-07

### Task 2.2 — red run (before the command guards)

- Command: `.venv/bin/python -m pytest -q tests/test_telegram_inbound_auth.py`
- Exit status: 1 — 9 failed, 25 passed.
- Failures (all expected): `test_cmd_unpair_authorization[allowlist-missing|pairing-missing]`, `test_send_unauthorized_direct[missing-allowlist|missing-pairing]`, `test_cmd_pair_pairing_missing_sender[args0|args1]`, `test_cmd_myid[missing-allowlist|missing-pairing]` — each `AttributeError: 'NoneType' object has no attribute 'id'`; `test_cmd_pair_allowlist_mode[missing]` — assertion "Expected reply_text to not have been awaited. Awaited 1 times." All known-sender/authorized controls and all task 1.1 cases passed.

### Task 2.3 — green run

- Command: same as 2.2. Exit status: 0 — 34 passed.

### Task 3.1 — final validation (single runner; evidence of record)

| Command | Exit | Result |
|---|---|---|
| `.venv/bin/python -m pytest -q tests/test_telegram_inbound_auth.py tests/test_telegram_file_upload.py tests/test_telegram_pairing_security.py tests/test_telegram_command_surface.py tests/test_cmd_context.py tests/test_telegram_session_commands.py tests/test_telegram_effort.py tests/test_resume_command.py tests/test_stop_cascade.py` | 0 | 296 passed, 0 failed, 0 skipped in 0.97s |
| `ls .venv/bin/ruff` | 1 | absent; ruff run from PATH |
| `ruff check .` | 0 | All checks passed! |
| `.venv/bin/python -m vulture . vulture_whitelist.py --min-confidence 80` | 0 | no findings |
| `git diff --check` | 0 | clean |

No broad pytest selection, live Telegram polling, or Lima was used.

## verify — 2026-12-07

No critical issues or warnings. Two suggestions were fixed: `_require_auth` uses a bare `return` for the senderless branch, consistent with its denial branch; the command-test imports (`time`, `cmd_unpair`, `cmd_pair`, `cmd_myid`) were moved to module level in `tests/test_telegram_inbound_auth.py`.

3.1 re-run after those edits (evidence of record supersedes the table above): the same pytest allowlist exited 0 with 296 passed in 0.91s; `ruff check .` (PATH) exited 0; `.venv/bin/python -m vulture . vulture_whitelist.py --min-confidence 80` exited 0 with no findings; `git diff --check` exited 0.

## oracle pre-commit review — 2026-12-07

APPROVE, no Critical or Warning findings. Suggestions: (1) log senderless drops at DEBUG → implemented as task 2.4; (2) dead `user.id if user else 0` fallback at `telegram_interface.py:913` → deliberately left for a later cleanup, per oracle; (3) document-only upload coverage → no change (guard precedes per-type branching; tasks forbid per-type checks).

### Task 2.4 — red/green

- Red: `.venv/bin/python -m pytest -q tests/test_telegram_inbound_auth.py` exit 1, 13 failed / 21 passed — exactly the 13 senderless cases, each `assert 0 == 1` on the drop-record count.
- Green: same command exit 0, 34 passed.

### Task 3.1 — re-run after 2.4 (evidence of record)

| Command | Exit | Result |
|---|---|---|
| `.venv/bin/python -m pytest -q` (the nine-file 3.1 allowlist) | 0 | 296 passed in 0.88s |
| `ls .venv/bin/ruff` | 1 | absent; ruff run from PATH |
| `ruff check .` | 0 | All checks passed! |
| `.venv/bin/python -m vulture . vulture_whitelist.py --min-confidence 80` | 0 | no findings |
| `git diff --check` | 0 | clean |

## oracle re-review — 2026-12-07

APPROVE, no Critical or Warning findings. Suggestion 1 (constant passed through `%s`) intentionally left. Suggestion 2 fixed: each of the seven `caplog.at_level(logging.DEBUG)` blocks in `tests/test_telegram_inbound_auth.py` is preceded by `caplog.clear()`, so the INFO-or-above check judges only the handler call, not interface construction.

3.1 re-run after that edit (evidence of record): nine-file allowlist exit 0, 296 passed in 0.89s; `ruff check .` (PATH) exit 0; vulture exit 0, no findings; `git diff --check` exit 0.
