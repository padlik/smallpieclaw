## 1. Fit complete catalog pages

- [x] 1.1 Use the no-VM allowlist in 5.2 throughout. In `tests/test_models_catalog_9_1.py`, replace obsolete omission expectations and demonstrate failing range and visible-ID assertions for 1, 20, 21 and 27 candidates. Retain empty-cache guidance and escaping checks. Use real catalog logic, temporary files and controlled clock, network and Telegram boundaries throughout; no live calls or sleeps.
- [x] 1.2 In `telegram_formatter.py`, return page boundaries and ordered rendered IDs with the text. Cap at 20 complete entries; show `Showing X–Y of N`, advisory labels, provider freshness and saved/automatic active choice even if uncached on every nonempty page. Re-run the focused cases to green.
- [x] 1.3 Add and run failing cases with oversized metadata, many providers, long escaped names and notices. Walk uneven pages to exhaustion and back; check Telegram's text budget, exact reverse boundaries and that concatenated forward IDs equal the original ordered inventory.
- [x] 1.4 Reserve space for at least one compact entry before optional details, advance by the actual count and retain the resulting boundaries. Re-run the formatter cases; verify no empty intermediate page, partial entry, duplicate or skipped ID.

## 2. Open from cache and throttle automatic discovery

- [x] 2.1 In `tests/test_telegram_models.py`, demonstrate failures for cached opens using fixed UTC times. Cover no configured providers, empty inventory despite recent successes, one missing/unusable timestamp among fresh providers, exactly 24 hours and just over. Check that a later failure neither erases nor advances last success.
- [x] 2.2 Make plain `cmd_models` inspect the cached view first. With configured providers, request one refresh of all only for empty inventory or a missing, unusable or over-24-hour configured-provider success; ignore file age and revision. Present page one and re-run 2.1 to green.
- [x] 2.3 Add failing deterministic cases for overlapping opens and repeated opens across users after failed, partial and successful empty attempts. Assert no second attempt before 60 seconds and renewed eligibility at exactly 60 seconds if still needed.
- [x] 2.4 Reserve one process-local monotonic automatic-attempt gate in the Telegram interface before the first await. Measure from attempt start regardless of outcome; serve cached results during cooldown. Re-run 2.3 to green.

## 3. Browse one stable Telegram message

- [x] 3.1 In `tests/test_telegram_models.py`, demonstrate failing checks for bounded browse state, expiry, unknown tokens, and wrong user, chat or message. Require no edit or selection on rejection, reopen guidance for expired/unknown state and no disturbance to the owner's view on foreign taps.
- [x] 3.2 Capture one sanitized `CatalogView`, notices and page boundaries per open. Bind bounded expiring in-memory state to the owner, chat and sent message; issue opaque navigation callbacks of at most 64 bytes. Implement rejection handling and re-run 3.1 to green.
- [x] 3.3 Add failing command/callback cases walking first, middle and last pages in both directions. Change the underlying inventory mid-walk; assert stable ranges, notices and visible selectors, acknowledgement and same-message edits. Check neither direction contacts providers or models.dev, changes active selection or writes preferences.
- [x] 3.4 Wire authenticated navigation callbacks and the catalog keyboard. Restore recorded boundaries, omit unavailable `← Previous` and `Next →` controls, keep Refresh and show Select only for visible entries. Render from the captured view without a second registry lookup. Re-run 3.3 to green.
- [x] 3.5 In `tests/test_models_selection_tokens_9_3.py`, demonstrate selection from a later page with short and long IDs, including a candidate later removed. Verify every Select payload is opaque and at most 64 bytes; exercise expired, unknown and raw legacy callbacks and persistence failure.
- [x] 3.6 Mint Select tokens from the visible snapshot selectors through the existing button-only path. Re-run 3.5 and confirm unchanged expiry, configured-connection validation, no cache or active-Main prerequisite and atomic persistence before publication (ADR-0040/0041/0045).

## 4. Force refresh and retain usable results

- [x] 4.1 Add failing cases in `tests/test_models_list_only_9_2.py` and `tests/test_telegram_models.py` for exact `/models refresh` and Refresh from a later page during cooldown and on fresh inventory. Check `/models refresh now`, `/models refresh-all` and typed selection behave like plain opens and never select.
- [x] 4.2 Route both manual actions past the gate through existing all-provider refresh including public enrichment (ADR-0052). Present page one; replace the edited message's browse state on successful edit without invalidating existing Select tokens. Re-run 4.1 to green.
- [x] 4.3 Exercise partial and total failure on automatic and forced refresh in `tests/test_models_catalog_9_1.py`. Demonstrate missing coverage with failing page-level assertions for stale selectable inventory, sanitized notices across navigation, Refresh-only empty guidance, and unchanged saved, absent or corrupt preferences.
- [x] 4.4 Preserve last-good results and safe notices in the refreshed snapshot. Re-run 4.3 and check recovery by deliberate button selection after inventory returns, no automatic preference repair and no effect on running work.

## 5. Document and verify

- [x] 5.1 Update README `/models` usage and related help examples: ranges, Previous/Next, button-only selection, expiration and reopening, cache age and cooldown, forced page-one refresh and stale results. Remove obsolete first-20-only and unconditional refresh guidance.
- [x] 5.2 Run the explicit no-VM regression allowlist: `pytest -q tests/test_models_catalog_9_1.py tests/test_models_list_only_9_2.py tests/test_models_selection_tokens_9_3.py tests/test_telegram_models.py tests/test_model_enrichment.py`. Record results and investigate failures or new skips. Do not run broad pytest targets, Make test targets or Lima fixtures.
- [x] 5.3 Record passing `ruff check .` and `vulture . vulture_whitelist.py --min-confidence 80` results after each code change and at final validation. Resolve findings without weakening checks.
- [x] 5.4 Before archive, run `openspec validate paginate-telegram-models --type change --strict` and confirm the delta passes.

Final worktree validation: 218 allowlisted tests passed with no skips; Ruff, Vulture, and strict OpenSpec validation exited 0. No VM-backed tests ran.
