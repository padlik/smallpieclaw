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

Any per-call config file MUST be created in private host storage outside all resolved jail mount sources, including operator-approved and read-only mounts. If safe placement cannot be assured, the shell call MUST return an error identifying policy storage as the cause, without executing the command in nsjail or on the host. Any complete or partial per-call config file MUST be deleted when the invocation or config build ends.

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
- **GIVEN** the nsjail backend generates a per-call config tempfile
- **WHEN** the shell command completes (success, failure, or timeout)
- **THEN** the tempfile is deleted from the filesystem

#### Scenario: Partial launch file is cleaned up after a build failure
- **GIVEN** a per-call config file has been created
- **WHEN** config generation fails before execution
- **THEN** the partial file is deleted and the command does not run

#### Scenario: Unsafe launch-file placement prevents execution
- **GIVEN** the nsjail backend is active but no safe launch-file placement can be assured
- **WHEN** a shell call is attempted
- **THEN** it returns a policy-storage error
- **AND** the command does not run, either inside nsjail or on the host
