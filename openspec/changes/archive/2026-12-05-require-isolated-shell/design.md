## Context

The shared built-in executor serves the main agent, post-approval dispatch, sub-agents, scheduled jobs and plan steps. Today its shell selector can route to unconfined subprocess or PTY execution. SEC-01 already protects the config handoff to nsjail; this change removes the routes that bypass it.

## Goals / Non-Goals

**Goals:** Make isolation mandatory, separate startup readiness from per-call launch failures, and report unavailability consistently without disabling other tools.

**Non-Goals:** Changing SEC-01, mount/network/resource or consent policy for isolated calls, enabling another provider, or adding a startup test jail.

## Decisions

```mermaid
flowchart LR
    C["Configuration validation"] --> R["Startup readiness"]
    R --> O["Model tool offers"]
    I["Interactive, approved, headless, scheduled and plan calls"] --> G["Shared shell execution check"]
    R --> G
    G -->|Not initialized or launcher unavailable| F["Refuse invocation"]
    G -->|Ready| H["Protected SEC-01 config handoff"]
    H --> J["Fresh nsjail invocation"]
```

1. **Validate configuration before constructing the executor.** Omission defaults to `nsjail`; any explicit value other than the exact string `"nsjail"` is a configuration error. Keep startup readiness fixed for the process after checking platform support, launcher availability and the required paths and policy for the builder. Do not equate launcher discovery with successful jail setup.
2. **Separate registration from availability.** Keep `shell` registered so direct and previously issued calls reach a structured refusal when startup readiness is false. Filter it from model-facing offers, including native definitions and textual tool discovery, without removing unrelated tools or changing the confirmation-capable registry. Refuse known-unavailable calls without asking the operator to approve an impossible execution.
3. **Enforce isolation at execution.** Reuse the same execution gate after approval and for every caller. Once initialized, recheck launcher availability on each call; also handle failure between discovery and launch. Remove host and PTY launch paths rather than retaining them behind guard logic. The subprocess runner may launch nsjail or its scope wrapper without a host shell, retaining the SEC-01 handoff.
4. **Report per-call outcomes accurately.** Config preparation and launcher/setup failures affect only that invocation. Do not automatically replay, alter startup readiness, or assert that the command did not run absent positive evidence. Command stderr and nonzero exit alone do not prove a setup failure. Preserve normal command output, status and timeout behavior.

## Risks / Trade-offs

- [Tool offers are not an execution boundary] → Also guard direct dispatch and recheck after approval.
- [Not every launcher exit proves whether the command started] → Report uncertainty rather than claiming non-execution; never automatically replay.
- [Non-Linux and other unsupported deployments lose shell access] → Keep other tools available and log actionable startup guidance.

## Migration Plan

Remove legacy backend selections or replace them with `"nsjail"` before deploying. Document removal of host PTY behavior. If startup prerequisites were missing, restore them and restart to enable shell; if an initialized backend fails a call, another call can try again after the cause is resolved. There is no unconfined rollback mode in the new release.

## Open Questions

No unresolved policy questions. The ADR step must partially supersede ADR-0012's optional backend and inactive-confirmation fallback, preserving the existing confirmation policy for isolated calls.
