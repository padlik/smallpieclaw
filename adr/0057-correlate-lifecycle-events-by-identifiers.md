# Correlate lifecycle events by identifiers

## Status

Accepted, supersedes ADR-0023 (partial — size of the closed taxonomy and the fields carried by lifecycle events only)

## Date

2026-12-12

## Supersedes

ADR-0023 (partial — the ten-member `LogEvent` taxonomy and its field sets). Record-exactly-once and component log isolation remain in force.

## Context

Investigating a failure from the log needed timestamp adjacency and message parsing. A tool start could not be paired with its end when calls overlapped. A sub-agent or plan-step run could not be linked to the call that launched it. Failure records had no field to group or count them by cause. Records from different process starts were indistinguishable, so "why did the last startup degrade" had no direct query. Successful LLM requests had no closing record, so duration and token use were invisible.

## Considered Options

- Keep the ten events and add free-text detail to messages: readable but not queryable.
- OpenTelemetry spans and exporters: a full tracing model and dependency for a single-process agent with its own store.
- Extend the closed taxonomy minimally and add identifier fields joined by equality.

## Decision

The closed taxonomy grows to thirteen members with `LLM_END`, `BOOT_BEGIN` and `BOOT_END`. Every record carries `boot_id` and `pid` (added by a processor so every thread has them). Tool calls and LLM requests receive a `call_id` shared by their start and closing records and by records emitted on the same thread during the call; records of a step carry `step`; a child run carries the `parent_call_id` of the call that launched it, and a plan is recorded as a tool call. Failure records carry a classified `error_type` as a correlation-grade field. The detailed error-cause rules, noise reduction and introspection marking are specified in the change's specs and are not part of this decision.

## Consequences

- Good, because start/end, parent/child, run and startup questions are answered by equality on identifiers.
- Good, because failures can be grouped and counted by cause.
- Bad, because records emitted on threads without a bound call still lack `call_id` and `step`.
- Follow-up: replacing `log_query`/`log_detail` with SQL access is a separate decision.
