# structured-prompts Specification

## Purpose
Define file-based prompt section loading and rendering.

## Requirements

### Requirement: Prompt sections are file-based
The system SHALL load system prompt sections from `prompts/system/*.md` files rather than a hardcoded Python string.

#### Scenario: Startup loads sections
- **WHEN** the agent starts
- **THEN** it discovers all `.md` files in `prompts/system/`, parses YAML frontmatter, validates structure, and assembles the system prompt in declared order

### Requirement: Jinja2 templating for variables
Each section SHALL support Jinja2 variable substitution using `{{variable_name}}` syntax. Variables are declared in frontmatter and provided at build time.

#### Scenario: Memory section renders dynamic content
- **WHEN** building the system prompt with `memory_text="key: value"`
- **THEN** the section containing `PERSISTENT MEMORY:\n{{memory_text}}` renders as `PERSISTENT MEMORY:\nkey: value`

### Requirement: Section ordering
Sections SHALL be assembled in ascending `order` value. The system SHALL reject duplicate `order` values.

#### Scenario: Sections ordered correctly
- **WHEN** sections have orders 1, 2, 5, 10
- **THEN** the assembled prompt contains sections in that exact sequence

### Requirement: Mode-conditional inclusion
Each section SHALL declare which creativity modes it applies to (`all`, `default`, `planner`, `explorer`, `resilient`, or a list). Sections not matching the active mode are excluded from assembly.

#### Scenario: Planner mode includes planning section
- **WHEN** creativity mode is `planner`
- **THEN** sections with `mode: planner` are included and sections with `mode: explorer` are excluded

### Requirement: Validation at load time
The prompt loader SHALL validate: all required sections present, no unresolved variables, no mode conflicts (two sections with same mode and conflicting `conflicts_with`), and all declared variables provided at build time.

#### Scenario: Missing required section
- **WHEN** the `response-format` section (required: true) is missing from `prompts/system/`
- **THEN** the agent fails to start with a clear error naming the missing section

### Requirement: Backward compatibility
The system SHALL fall back to the legacy `SYSTEM_PROMPT_TEMPLATE` if `prompts/system/` directory does not exist, logging a deprecation warning.

#### Scenario: Legacy mode fallback
- **WHEN** no `prompts/` directory exists
- **THEN** the agent uses the hardcoded template from `prompt_builder.py` and logs a warning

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
