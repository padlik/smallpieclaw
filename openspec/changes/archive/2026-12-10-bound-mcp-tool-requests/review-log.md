## proposal Round 1

### 🟡 Addressed

- Clarified that only runtime-owned state can establish uncertainty; the affected loop returns fixed guidance without asking the model again. Preserved trace and working-memory recording, described the ownership path, and excluded protection across restarts.

### 🔴 Outstanding

- The first draft did not declare the supervision and scheduled-result contract changes, and did not explicitly reconcile plan timeout/feedback and generic retry/diagnostic requirements. The author revised the draft; confirmation is pending in round 2.

## proposal Round 2

### 🔴 Fixed

- The reviewer confirmed that the revised proposal declares supervision and scheduled reporting, gives locally established uncertainty precedence over ordinary recovery, and preserves it across plan timeout and feedback boundaries.

### 🟡 Addressed

- Carry the background sub-agent ownership distinction into design; retain the proposal's fixed guidance and no-argument/no-credential disclosure constraints.

### 🔴 Outstanding

None. Proposal frozen.

## design Round 1

The reviewer confirmed bounded pre-loop admission, atomic withdrawal versus SDK handoff, retention of uncertainty across abandoned child waits, and the workflow-level replay veto. No changes were required.

### 🟡 Follow-up

- In the scheduled delta and regression tests, explicitly check that uncertainty leaves the next firing and existing notification suppression unchanged.

### 🔴 Outstanding

None. Design frozen.

## specs Round 1

### 🟡 Addressed

- Made the no-uncertainty controls explicit, specified cooperative cancellation for owned parallel branches, clarified existing scheduled notice suppression, and removed unused glossary entries.

### 🔴 Outstanding

- The first draft required uncertainty guidance after every child timeout, even before dispatch. The author conditioned it on latched uncertainty; confirmation is pending in round 2.

## specs Round 2

### 🔴 Fixed

- The reviewer confirmed that a child timeout keeps ordinary handling unless the owning turn has latched uncertainty. The five deltas preserve the required existing behavior outside that boundary.

### 🔴 Outstanding

None. Specs frozen.

## adr Round 1

The reviewer confirmed the manifest and proposed ADR-0054 describe a durable workflow boundary without changing explicit checkpoint recovery or superseding existing decisions.

### 🟡 Addressed

- Made the MCP-only scope explicit in the decision text.

### 🔴 Outstanding

None. ADR batch frozen.

## specs editorial Round 3

- Split six requirements over 500 characters and made three wording-only clarifications (named requirement reference, standalone supervised-timeout trigger, proactive OAuth probe wording). The reviewer confirmed equivalence; strict validation passes.

## tasks Round 1

### 🟡 Addressed

- Added a pre-timeout latch case, a plain-text spoof control, concurrent independent scheduled runs, and isolation checks; split the handoff race task.

### 🔴 Outstanding

- TASK-01: task 3.2 combined plumbing with owner cancellation that only production owners can trigger. Split into 3.2–3.5 and wired the supervisor and plan bridge in 5.1 and 6.1.

## tasks Round 2

### 🔴 Fixed

- TASK-01 confirmed resolved.
- TASK-02: limited the 5.1/6.1 disclosure checks to the uncertainty result; ordinary child and plan results are unchanged.

### 🟡 Addressed

- 3.5 names the existing sentinels and records whether the marker extends `ExecutionDisposition`; 7.1 derives failed status from the marker rather than a text prefix. 6.1 may be split during apply if it exceeds two hours.

### 🔴 Outstanding

None. Tasks frozen.
