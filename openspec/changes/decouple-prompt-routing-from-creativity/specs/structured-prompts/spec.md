## ADDED Requirements

### Requirement: Explicit live prompt template selection

Live prompt assembly SHALL select the `system` template family for Main (including `/resume`), on-demand, scheduled, and diagnostic runs, and the `sub-agent` family for plan steps. Section filtering SHALL continue independently using the existing effective mode. The normal Markdown routes SHALL retain existing context visibility.

#### Scenario: Main creativity mode matches the child family name
- **WHEN** a Main run starts or resumes with creativity mode `sub-agent`
- **THEN** its prompt uses system Markdown filtered in `sub-agent` mode

#### Scenario: On-demand, scheduled, and diagnostic runs use system Markdown
- **WHEN** an on-demand, scheduled, or diagnostic run renders its normal prompt, including with creativity mode `sub-agent`
- **THEN** it uses system Markdown filtered by the configured creativity mode
- **AND** ordinary on-demand `context_payload` is not rendered and scheduled runs omit operator memory, result recall, graph recall, and parent payload

#### Scenario: Another construction override changes filtering only
- **WHEN** a depth-one run has the existing `planner` prompt-variant override
- **THEN** it uses system Markdown filtered in `planner` mode

#### Scenario: A plan step receives its delegated context
- **WHEN** a plan-step run renders its normal prompt with a parent summary
- **THEN** it uses sub-agent Markdown filtered in `sub-agent` mode and renders the supplied parent summary

### Requirement: Prompt builder compatibility and fallbacks

The prompt builder SHALL use an explicit template family when supplied and accept only `system` and `sub-agent` as explicit families. Without an explicit selection it SHALL preserve legacy inference from `mode`. It SHALL check for missing system Markdown before checking for missing child Markdown.

#### Scenario: A direct caller uses legacy mode inference
- **WHEN** a direct caller supplies `mode="sub-agent"` without an explicit family and both directories exist
- **THEN** the builder renders sub-agent Markdown

#### Scenario: An unsupported family is requested
- **WHEN** a caller supplies an unsupported explicit family
- **THEN** the builder rejects it rather than using it as a directory name

#### Scenario: The child directory is missing
- **WHEN** sub-agent Markdown is selected but its directory is missing and the system directory exists
- **THEN** the builder renders system Markdown using the original section mode

#### Scenario: The system directory is missing
- **WHEN** the system directory is missing, even if the child directory exists
- **THEN** the builder uses the legacy Python template with its existing context handling
