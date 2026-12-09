# Stop workflow recovery on uncertain MCP outcomes

## Status

Proposed

## Date

2026-12-09

## Supersedes

None.

## Context

After an MCP SDK handoff, a missing definitive result does not tell the application whether an external operation took effect. An ordinary failure or a child result string can be lost when a parent stops waiting, or be interpreted as a reason to retry. ADR-0033 defines result ownership but not how this evidence reaches the owner independently of result collection.

## Considered Options

- Stop only at the call site: leaves plan recovery and parent workflows able to repeat the operation.
- Tell the model not to retry: advice cannot enforce the boundary, and a child timeout can discard the result entirely.
- Keep runtime-owned uncertainty in the current workflow: the owner can enforce the same stop across direct, child, and plan execution without trusting output text.

## Decision

The application stamps uncertainty when an application-managed MCP tool request settles without a definitive result after SDK handoff. The state belongs to the current workflow, including owned children and plan branches, and reaches the owner independently of result collection. Once established, it ends automatic continuation and recovery of that workflow. The application reports that the operation may have run and directs the operator to verify external state before trying again.

A request withdrawn before handoff does not establish uncertainty. Existing result ownership, LLM request retry, and explicit checkpoint contracts remain in place. The decision does not change remote cancellation, SDK retransmission, the OAuth probe, or future independent executions.

## Consequences

- A missing child result cannot turn an uncertain external effect into a retryable failure.
- A workflow may stop even when the external service did nothing; after SDK handoff, safety takes precedence over automatic recovery.
- The state is local and in memory. There is no exactly-once guarantee or protection against a later independent invocation or a restart.
