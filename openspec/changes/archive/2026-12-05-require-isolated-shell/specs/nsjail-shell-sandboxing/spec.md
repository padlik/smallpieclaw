## REMOVED Requirements

### Requirement: nsjail shell backend provides kernel-level isolation

**Reason:** The optional backend and required host fallback are replaced by mandatory isolation.

**Migration:** See "Built-in shell requires nsjail isolation"; remove unsupported `shell_backend` selections.

## ADDED Requirements

### Requirement: Built-in shell requires nsjail isolation

The built-in `shell` tool MUST execute each command only through a fresh nsjail sandbox. It MUST NOT launch commands via an unconfined subprocess, PTY, or other fallback. The launcher subprocess itself is not a shell backend. Existing namespace, mount, network and resource-limit policies remain in force; no seccomp policy is added.

#### Scenario: nsjail backend runs command in sandbox
- **GIVEN** the backend selection is omitted or exactly `"nsjail"` and startup prerequisites are met
- **WHEN** the agent calls the shell tool
- **THEN** the command runs in a fresh nsjail sandbox with the configured mount, PID, network, user, IPC, UTS and cgroup namespace and resource settings
- **AND** stdout and stderr stream to the agent process and the child exit status is passed through

#### Scenario: Unmounted paths are invisible inside the jail
- **GIVEN** the nsjail backend is active
- **WHEN** the agent runs a command that accesses a path not explicitly mounted in the jail config
- **THEN** the path is not found (No such file or directory)
- **AND** the host filesystem outside mounted paths is inaccessible

### Requirement: Shell startup configuration allows only nsjail

Omitted `[agent].shell_backend` MUST default to `"nsjail"`; any other explicit value MUST cause a configuration error. Startup readiness requires Linux, nsjail on `PATH`, agent temp and session scratch paths, and a builder initialized with a frozen `PathPolicy`. Startup MUST NOT launch a test jail.

#### Scenario: Invalid backend configuration is rejected
- **GIVEN** an explicit backend value other than the exact string `"nsjail"`
- **WHEN** the agent starts
- **THEN** startup fails with a configuration error advising the operator to remove the setting or set it to `"nsjail"`

#### Scenario: Startup prerequisites are missing
- **GIVEN** the host is not Linux, nsjail is absent from `PATH`, a required temp path is missing, or the executor has no frozen `PathPolicy` or initialized builder
- **WHEN** the agent starts with otherwise valid configuration
- **THEN** shell is unavailable and other tools remain operational
- **AND** shell is neither offered nor executed
- **AND** an actionable startup warning identifies the missing prerequisite and the need to restart
- **AND** restoring the prerequisite without restarting does not enable shell

### Requirement: Shell runtime failures are isolated to the invocation

The tool MUST check availability on each call after successful startup initialization. A launch, config preparation, or isolation failure MUST affect only that call, without replay or persistent disable. The result MUST claim non-execution only when established; command stderr, a nonzero exit, or a timeout alone are not proof of setup failure.

#### Scenario: Runtime failure is confined to the invocation
- **GIVEN** the backend initialized successfully at startup
- **WHEN** a call cannot find or launch nsjail, prepare its protected config, or establish the jail
- **THEN** the call fails with an actionable diagnostic and no host fallback or automatic replay
- **AND** a later independent call can launch a new jail without an agent restart

#### Scenario: Jailed command returns nonzero
- **GIVEN** a command starts inside nsjail
- **WHEN** it exits with status `1` and writes to stderr
- **THEN** the result reports the command's status and shell remains available

### Requirement: Shell reports observed timeout outcomes

The tool MUST configure nsjail's `time_limit` for the call and retain its own host watchdog. If the watchdog expires, the tool MUST report `error_type: tool_timeout` and `exit_code: -1` without claiming the command did not run. Otherwise, the tool MUST preserve the exit status returned by the launcher and MUST NOT infer a timeout from the status alone. Neither outcome triggers automatic replay by the shell tool.

#### Scenario: Host watchdog expires
- **GIVEN** the nsjail backend is active and a shell command is called with a timeout
- **WHEN** the shell tool's host watchdog expires
- **THEN** the shell tool returns `tool_timeout` with exit code `-1` and a timeout error message
- **AND** shell remains available for a later invocation

#### Scenario: Launcher returns exit code 137
- **GIVEN** the nsjail backend is active
- **WHEN** the launcher returns exit code `137` without the host watchdog expiring
- **THEN** the shell tool returns exit code `137` without inferring a timeout from that status
