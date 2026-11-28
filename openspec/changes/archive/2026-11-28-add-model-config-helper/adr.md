# ADR Review Manifest

- Status: completed
- Review date: 2026-11-26

## Review Summary

ADR inventory and supersession review completed for this change. All 49 prior canonical ADRs were inspected; full supersessions exclude 0001, 0002, 0010, 0011, 0017, 0018 and 0024. Partial supersessions retain their remaining clauses. The schema-mandated concise ADR records only the stdout-helper exception; prior accepted records remain untouched.

## In-Force ADRs Reviewed

0003–0009, 0012–0016, 0019–0023, 0025–0049, including partially superseded records. Relevant constraints: 0042 explicit auxiliary services, 0043 compaction semantics, 0044 runtime/scheduler rejection, 0045 button selection, 0046 retired-file non-access. No scope beyond the 0044 helper exception changes.

## New Durable ADRs Created

- `adr/0050-allow-stdout-only-config-suggestions.md`: narrowly supersedes ADR-0044's blanket exclusion of this manually invoked, non-writing helper.
