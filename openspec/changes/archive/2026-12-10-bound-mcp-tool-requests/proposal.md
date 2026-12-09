## Why

An application-managed MCP request can start after its caller times out, or change external state without returning a result. Today the agent or plan can treat that missing result as an ordinary failure and try the operation again.

## What Changes

- Bound per-server tool-call admission and enforce one local request budget through SDK handoff and result waiting. Expired or withdrawn work must not start.
- Distinguish **not dispatched** (the request never reached the MCP SDK) from **may have run** (it reached the SDK but no definitive tool result was observed). Preserve normal handling for a definitive result and actionable authorization guidance where applicable.
- Carry uncertainty through ownership boundaries using a runtime signal that a model reply or tool result body cannot set or override. End the affected model loop with fixed guidance, without another model call; veto retries, tool-enabled diagnostics, and replanning even if another error is marked recoverable. Preserve uncertainty when an outer timeout or cancellation races it.
- Tell the operator to verify external state before trying again. For a **scheduled run**, retain the failure and guidance in its **job execution record** and use the existing notification policy.
- Keep independent workflows and future scheduled firings unchanged. Do not promise wire-level deadlines, remote cancellation, rollback, or exactly-once execution. The OAuth probe, SDK-internal retransmission, protection across restarts, durable deduplication, and new configuration knobs are out of scope.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `mcp-transport`: bounded local tool-call lifecycle and truthful outcomes at the SDK handoff boundary, alongside existing connection lifecycle and authorization status.
- `agent-recovery`: define the terminal ReAct outcome and give locally established MCP uncertainty precedence over ordinary recoverability and diagnostic policies. It is not a generic retryable `tool_timeout`; the policy is enforced independently of the reporting label.
- `execution-planning`: preserve uncertainty across child-to-plan aggregation and outer plan termination, including the timeout result and feedback-to-conversation rules. Do not use the uncertain result to continue model execution.
- `sub-agent-supervision`: preserve uncertainty from a **turn-owned child** in its **operator turn** even when an existing timeout releases the waiter; retain the existing cancellation and ownership rules.
- `scheduled-job-execution`: retain the uncertain failure and verification guidance in the **job execution record**, without changing notification suppression or the next trigger.

## Impact

- Carry cancellation and workflow ownership from shared ReAct/runtime paths through the MCP manager to the wrapper. Propagate uncertainty back through the plan executor and bridge, supervisor, and scheduled result reporting without leaking arguments or credentials. Preserve existing tool trace and working-memory recording.
- Keep existing transports, OAuth probe and status handling, approval rules, and daemon drain ownership. No configuration or persisted-data migration.
- Use deterministic tests for bounded submissions, expiry and cancellation races, late results, and no replay across direct, child, and plan execution paths.
