## ADDED Requirements

### Requirement: Reusable nsjail policy is isolated from sandboxed commands

The host MUST reuse the session-static nsjail policy without storing it in or reloading it from any location visible to sandboxed commands.

#### Scenario: Policy isolation preserves scratch and handoff
- **GIVEN** nsjail is active with its per-session scratch mount and `/tmp/<agent_name>` handoff mount
- **WHEN** a sandboxed command writes ordinary scratch and handoff files and a subsequent command runs in the same session
- **THEN** neither command can see reusable policy or active launch files through any jail mount
- **AND** the subsequent command can read the scratch file from `/tmp`
- **AND** the host can read the handoff file at `/tmp/<agent_name>`

## MODIFIED Requirements

### Requirement: nsjail config is generated dynamically per shell call

The static parts of the nsjail config (namespaces, system mounts, base envars, tier-derived mounts, limits) MUST be generated once per session and cached. The command as exec target, `time_limit`, and `-E` env flags MUST be supplied per call, with `cwd` set to `/tmp`.

Each invocation MUST provide nsjail with independent anonymous config input and MUST NOT create a named launch file. nsjail MUST consume the same generated policy on direct and scope-wrapped launches. The config descriptor MUST NOT reach the jailed command and MUST NOT replace its stdin. The host MUST close its descriptor on all completion and failure paths. A failed config handoff MUST NOT run the command in nsjail or on the host and MUST return an actionable error. An optional setup-failure diagnostic copy MAY be written to private host storage but MUST NOT be reused as launch input; skip the dump if the destination cannot be kept host-only.

#### Scenario: Per-call parts include timeout and command
- **GIVEN** the nsjail backend is active
- **WHEN** the agent calls `shell("make test", timeout=60)`
- **THEN** the per-call invocation uses `time_limit: 60` and the command as the exec target
- **AND** the session-static mount section is identical to the previous call's

#### Scenario: Config sets cwd to /tmp
- **GIVEN** the nsjail backend is active
- **WHEN** the agent calls `shell("pwd")`
- **THEN** the output is `/tmp`
- **AND** the invocation uses `cwd: "/tmp"`

#### Scenario: Per-call tempfile is cleaned up after execution
- **GIVEN** the nsjail backend prepares anonymous config input
- **WHEN** the shell command completes (success, failure, or timeout)
- **THEN** the host closes the per-call descriptor
- **AND** no named launch file was created

#### Scenario: Anonymous config does not replace command input
- **GIVEN** nsjail is launched directly or in a delegated systemd scope with anonymous config input and independent stdin
- **WHEN** the jailed command starts
- **THEN** the command can read its own stdin
- **AND** the config descriptor is closed in the jailed command

#### Scenario: Failed config handoff prevents execution
- **GIVEN** the nsjail backend is active but anonymous config input cannot be created, fully prepared or consumed
- **WHEN** a shell call is attempted
- **THEN** it returns an actionable config-handoff error
- **AND** the host closes any descriptor it opened without creating a named launch file
- **AND** the command does not run, either inside nsjail or on the host
