# Implementation tasks

18 tasks. Each implementation task is a focused red-green cycle (target at most two hours of human-with-AI work), followed by its named scope tests and required static checks. Use `senior-dev` for test-first source implementation and `designer` for Telegram interaction changes. Do not start apply until these planning artifacts are committed on `main` and the user explicitly requests implementation. Keep the unrelated existing swap file untouched.

## 1. Configuration and catalog contracts

- [ ] 1.1 Test-first: add optional literal `models_dev_provider` to the typed connection/allowlist and resolve `models_dev_cache_file`/`model_effort_file` through `xdg.py`. Prove four-adapter config compatibility, malformed override errors, default/custom XDG roots, pure resolution and existing private-home/jail protection. Scope: config/path tests; no runtime network.
- [ ] 1.2 Test-first: implement normalized immutable public metadata/controls types and a narrow models.dev decoder with small checked-in response fixtures dated to their verified source. Cover all agreed fields, absent/null versus false, additive toggle/effort/budget objects, optional finite budget bounds, default/null sentinel handling, malformed and non-array fields, independent malformed siblings, source-order deduplication, explicit public reasoning=false, successful removals, ignored pricing/body/header data and malformed/empty top-level rejection. Scope: new decoder tests; no hardcoded model-capability table.
- [ ] 1.3 Test-first: resolve catalog identity from explicit override, the complete official endpoint table in design, then unique exact normalized public endpoint. Cover real collisions, custom proxy override, root/path mismatch, unknown IDs, templates, spoofed hosts/ports/paths, userinfo/query/fragment and exact model-ID mismatch. Scope: new association tests; no inference rerouting.

## 2. Public cache, refresh and merged information

- [ ] 2.1 Test-first: implement the dedicated credential-free fixed-URL HTTPS fetch with 15-second total cooperative deadline, 16-MiB decoded limit, no redirects and ETag revalidation only with a valid cache. Prove headers/cookies/credentials/configured identities are not forwarded and failures log only safe warnings. Scope: mocked HTTP transport tests, including malformed/oversize/304 responses; no live service requirement.
- [ ] 2.2 Test-first: implement independent versioned normalized public-cache load and atomic best-effort writes. Prove old inventory/selection bytes stay compatible, stale data has no expiry, corrupt/oversize data is treated as absent, failed writes preserve old bytes while valid in-memory data remains usable, and private URLs/pricing/secrets are not persisted. Scope: temporary-file cache tests.
- [ ] 2.3 Test-first: inject the public service at composition/registry refresh, fetching once per invocation outside the selection lock and independently of provider outcomes. Cover overlapping refresh ordering, unchanged startup/bootstrap network rules, warning-only public failures and immutable selections/runs. Preserve provider-only `ModelDiscovery` tests; deliberately scope the root no-models.dev expectation to provider discovery or no-refresh startup. Scope: registry/root refresh integration tests.
- [ ] 2.4 Test-first: compose immutable effective metadata without mutating provider records/cache. Cover four adapters, exact provider/model joins, unknown-only fill, explicit false precedence, reasoning=false suppressing controls, uncached explicit targets, removed entries and unchanged ordinary image/tool admission. Scope: merged-view/registry tests; no caps, fit gates or compaction policy.

## 3. Deliberate effort and admission

- [ ] 3.1 Test-first: add separate versioned effort preference storage keyed by configured connection/exact upstream ID, with typed named/toggle intent and default deletion. Cover switch/restart restoration, account isolation, special-character selectors, save-before-publish, write failure, corrupt-file preservation and deliberate recovery without repairing model selection. Scope: temporary-file effort-store tests.
- [ ] 3.2 Test-first: add registry effort selection/effective-control resolution and immutable `RunModel` settings, threaded through `ProviderContext`. Snapshot under the existing lock before once-only credential resolution. Cover unsupported adapters/control types, missing/removed saved choices using effective default without rewriting intent, concurrent changes and existing model-selection revision semantics. Scope: registry/admission tests.

## 4. Wire behavior — Ollama Cloud before OpenAI

- [ ] 4.1 Test-first: implement Ollama `think` injection in the existing serialized-request hook, after origin/auth/model/stream checks and before re-encoding/content-length/send counting. Omit SDK `think` kwargs to preserve dynamic max/other advertised strings despite installed SDK literals. Cover bool toggles, named levels, default omission, conflicting serialized values, text/JSON/native modes, caller tool-schema fidelity and sanitized rejection without changed-effort retries. Scope: real installed SDK through mocked HTTP transport; no dependency update or paid call.
- [ ] 4.2 Test-first: implement exact OpenAI-compatible `reasoning_effort` encoding from the pin across text/JSON/native paths. Cover official/custom endpoints, advertised `none`, default wire equivalence, provider rejection, preserved attempt counting and Google helper reuse receiving no effort; Anthropic/Google default requests remain unchanged. Scope: HTTP wire/native-tool/request-field tests.

## 5. Telegram and shared presentation

- [ ] 5.1 Test-first with designer-owned interaction: add bare `/effort` and `/effort <choice>` using one validation path, selected-model/saved-effective display, future-run note and compact choices. Cover explicit `toggle:on`/`toggle:off`, named off versus boolean false, reserved-prefix escaping, exact rendered-choice lookup without aliases, no model, unsupported adapter/control (including OpenAI toggle-only), no metadata with default still available, existing `/models` refresh guidance and invalid input; register handler/menu/help without `/variant` or hidden-command changes. Scope: Telegram command/formatter/surface tests.
- [ ] 5.2 Test-first: add user/chat/model/selection-revision-bound opaque effort callbacks within 64 bytes; atomically validate and save through the registry. Cover expired/unknown/wrong-owner tokens, changed model/revision, removed options, concurrent valid saves and persistence failure with no false success. Scope: callback/token/auth tests.
- [ ] 5.3 Test-first: route `/models`, prompt builders/loaders and model tool descriptions through the same effective advisory view, showing the newly enriched fields without pricing or per-field provenance UI. Preserve active-versus-pinned identity and existing list size/visibility. Scope: catalog prompt-view, formatter and tool-description regressions.

## 6. Cross-run lifecycle regressions

- [ ] 6.1 Add focused deterministic integration tests proving root, on-demand, plan, diagnostic and scheduled admissions (explicit/implicit selectors) use their target pair's saved effort once, and running requests retain it across operator changes, refresh and request-mode compatibility handling. Scope: existing runtime/admission harness matrices; no live models.
- [ ] 6.2 Add focused regressions proving automatic summaries reuse the pin, manual `/compress` and `/resume` admit current effort, all owned clients close, checkpoint retirement/no-tool-replay/attempt state remain intact, and graph/embedding wires remain unchanged. Scope: summary/recovery/auxiliary inference harness tests.

## 7. Documentation and final verification

- [ ] 7.1 Update README, configuration example and architecture/operator guidance to describe all-adapter enrichment, optional catalog override, separate caches, warning-only offline behavior, saved/effective/default effort and future-run application. Link ADR-0052; retain OpenRouter as an OpenAI-compatible example, not an adapter. Document missing matches and provider rejection honestly; no hypothetical future-provider effort claims.
- [ ] 7.2 Reconcile intended artifacts/changes, run `openspec validate add-model-effort-and-enrichment --type change --strict`, `ruff check .`, `vulture . vulture_whitelist.py --min-confidence 80` and `make check` with the project environment. Record exact commands, exit codes, test counts/skips and failure excerpts; resolve failures and re-run affected checks. Require zero new unexplained skips. Do not commit/merge/archive without user approval; later spec sync must preserve the predecessor OpenRouter-removal delta.

## Verification ownership and traceability

Each source task starts with a failing focused test and passes it before moving on; after each code change run required ruff/vulture checks. Use the existing `.venv`/Makefile environment without installing dependencies. Record the current full-suite/skip baseline before implementation, rather than relying on historical counts. The final execution specialist runs the reconciled applicable suite once at task 7.2; later repairs require revalidation.

| Requirement area | Tasks |
| --- | --- |
| Provider association/config and managed paths | 1.1, 1.3 |
| Dynamic schema, bounded independent public cache/refresh | 1.2, 2.1–2.3 |
| All-adapter advisory enrichment and precedence | 2.4, 5.3 |
| Durable effort/default/removal behavior and pinning | 3.1–3.2 |
| Ollama/OpenAI-only wire behavior, no probes/fallback | 4.1–4.2 |
| Authenticated discoverable command and safe callbacks | 5.1–5.2 |
| All conversational runs/summaries, auxiliary isolation | 6.1–6.2 |
| Policy/documentation and full verification evidence | 7.1–7.2 |
