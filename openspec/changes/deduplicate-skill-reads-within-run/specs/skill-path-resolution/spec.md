## ADDED Requirements

### Requirement: Repeated registered skill reads are shortened only within one run

For ordinary model requests, the agent SHALL shorten a repeated registered `SKILL.md` result only when a verified matching full result from the current run remains in the same outgoing request after compaction and tool-format conversion.

#### Scenario: An identical full result is still visible

- **WHEN** a registered skill is read successfully and completely twice in one run with the same resolved path, effective range, and formatted result
- **AND** both results are present after compaction and mode conversion
- **THEN** the outgoing request SHALL include the earlier result in full and a short success for the repeat in either native or JSON mode
- **AND** the short result SHALL preserve its role and any native tool-call ID

#### Scenario: Compaction removes the earlier result before sending

- **WHEN** an otherwise eligible repeat is retained but its earlier full result is removed by compaction
- **THEN** the outgoing request SHALL include the repeat in full

#### Scenario: The result is not eligible

- **WHEN** a read is partial, failed, denied, not verified as a registered skill read, or differs from the earlier result in path, range, or exact formatted content
- **THEN** the agent SHALL send the normal result unchanged

#### Scenario: A new run or resume reads the skill afresh

- **WHEN** a new run or `/resume` successfully reads a registered skill for the first time in that run
- **THEN** the agent SHALL send the current read result in full regardless of past reads
- **AND** `/resume` SHALL retain restored checkpoint history, including tool calls and results, without treating restored results as eligible earlier reads

#### Scenario: Shortening does not modify execution or stored state

- **WHEN** a repeat is shortened in an outgoing request
- **THEN** `file_read` SHALL execute normally with existing permissions and reporting
- **AND** canonical history, checkpoints, and compaction and context-monitor accounting SHALL remain unchanged by shortening
