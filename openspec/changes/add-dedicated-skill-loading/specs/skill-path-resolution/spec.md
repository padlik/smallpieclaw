## ADDED Requirements

### Requirement: skill_load output is returned with paths substituted against the registry skill directory

When `skill_load` returns a full skill body, it SHALL apply the same Tier 1 and Tier 2 substitutions that `file_read` applies to a registered SKILL.md, rooted at `Skill.path`, the same root `file_read` uses for a registered SKILL.md. This root need not equal the grant directory, which is the realpath's parent. `file_read` is unchanged.

Feature: Skill path resolution
Rule: skill_load rewrites against the registered skill directory; file_read behaviour is untouched.

#### Scenario: Tier 1 and Tier 2 references are substituted in skill_load output
- **GIVEN** a registered skill `deploy` at `/abs/skills/deploy`
- **AND** its SKILL.md contains `./scripts/run.sh` in prose and `python scripts/fetch.py` in a fenced code block
- **WHEN** `skill_load` returns the full body for `deploy`
- **THEN** the body contains `/abs/skills/deploy/scripts/run.sh` and `python /abs/skills/deploy/scripts/fetch.py`

#### Scenario: Substitution is rooted at the registry directory through a symlink
- **GIVEN** a registered skill whose registry directory `/abs/skills/team` is a symlink to `/data/real/team`
- **WHEN** `skill_load` returns its full body containing `./assets/.env`
- **THEN** the reference is rewritten to `/abs/skills/team/assets/.env`

#### Scenario: Inline code span references are substituted
- **GIVEN** a registered skill `deploy` at `/abs/skills/deploy` whose SKILL.md contains the inline span `` `references/api.md` ``
- **WHEN** `skill_load` returns its full body
- **THEN** the span reads `` `/abs/skills/deploy/references/api.md` ``

#### Scenario: Unrelated paths with a similar prefix stay unchanged
- **GIVEN** a registered skill whose SKILL.md contains `static-assets/css/style.css` in a fenced code block
- **WHEN** `skill_load` returns its full body
- **THEN** that path is unchanged

#### Scenario: Prose subdirectory references outside code stay unchanged
- **GIVEN** a registered skill whose SKILL.md mentions `scripts/` only in prose outside code contexts
- **WHEN** `skill_load` returns its full body
- **THEN** that prose reference is unchanged

#### Scenario: file_read substitution is unchanged
- **GIVEN** a registered skill
- **WHEN** `file_read` is called with that skill's SKILL.md path
- **THEN** the content is substituted exactly as the existing `file_read` requirements specify
- **AND** the read does not activate the skill
