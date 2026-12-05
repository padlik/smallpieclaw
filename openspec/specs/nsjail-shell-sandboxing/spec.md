# nsjail-shell-sandboxing Specification

## Purpose

The jail's mount table is derived from the PathPolicy tiers and built once per session; the session-logs read-only mount is removed (logs are served by the SQLite store via `log_query`). Execution-plane isolation semantics (namespaces, cgroups, env, DNS/TLS, network) are unchanged.

## Requirements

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

### Requirement: Mount table is derived from PathPolicy and built once per session

The jail mount table MUST be derived exclusively from the frozen PathPolicy: Tier 1 entries (workspace rw, downloads rw, `/tmp/<agent_name>` rw, `~/.<agent>/skills` r, `~/.<agent>/results` rw) plus Tier 2 operator `allowed_dirs` (rw), minus Tier 0 overlap. The generated nsjail config MUST be built once at session start and reused for every shell call in the session (no per-call rebuilds, no per-call store reads); only the per-call parts (command, `-E` env injection, `time_limit`) vary between calls. An allowed dir that contains a prohibited path MUST NOT be mounted (no partial bind mounts) — its file-plane behavior remains as configured, and the conflict is reported once at startup by PathPolicy validation.

Feature: nsjail-shell-sandboxing
Rule: One config per session. The mount table has a single auditable answer: "what can the jail see this session".

#### Scenario: Config is generated once and reused
- **GIVEN** the nsjail backend is active
- **WHEN** two shell calls execute in the same session
- **THEN** both run against the same generated nsjail config (mount section identical)
- **AND** no per-call trusted-store reads occur

#### Scenario: Allowed dir containing a prohibited path is not mounted
- **GIVEN** `allowed_dirs = ["~/work"]` and `~/work/keys` is prohibited
- **WHEN** the session's nsjail config is generated
- **THEN** `~/work` does not appear in the mount table
- **AND** a startup warning described the conflict (PathPolicy validation)
- **AND** the jail still mounts all other Tier 1 entries (the jail is never silently reduced to no mounts beyond plumbing)

#### Scenario: Skills and results mounts come from Tier 1
- **GIVEN** the nsjail backend is active
- **WHEN** the session config is generated
- **THEN** `~/.<agent>/skills` is mounted `rw: false` and `~/.<agent>/results` is mounted `rw: true`, both at their real host paths

### Requirement: Trusted directories are mounted at their original host paths

Operator extended directories from the static config `[security] allowed_dirs` MUST be bind-mounted at their original host paths inside the jail, read-write (rw-only — no mode syntax exists in config). Tier 1 agent-controlled directories are mounted per their hardcoded modes (skills read-only, results/workspace/downloads/tmp read-write). Paths whose classification is PROHIBITED are never mounted. The three user-prefix/system blocklist tuples are removed from the builder — their job moved to PathPolicy construction-time validation, so the builder performs no path filtering of its own beyond receiving the already-validated mount set.

Feature: nsjail-shell-sandboxing

#### Scenario: RW allowed dir is writable inside jail
- **GIVEN** `/home/user/projects` is in `[security] allowed_dirs`
- **WHEN** the agent runs `shell("echo data > /home/user/projects/file.txt")` inside the jail
- **THEN** the file is written to the host filesystem at `/home/user/projects/file.txt`

#### Scenario: Prohibited path is not mounted under any circumstances
- **GIVEN** `~/.ssh` is a Tier 0 prohibited entry
- **WHEN** the session nsjail config is generated
- **THEN** no mount entry exposes `~/.ssh` inside the jail
- **AND** no config field can cause it to be mounted

#### Scenario: Config change requires a restart to affect mounts
- **GIVEN** the operator edits `[security] allowed_dirs` while the agent is running
- **WHEN** subsequent shell calls execute in the same session
- **THEN** the mount table is unchanged (PathPolicy and the config are session-static)
- **AND** the new dir becomes mounted after agent restart

#### Scenario: Trusted dir under /home is accepted
- **GIVEN** `/home/user/projects/myproject` is in `allowed_dirs`
- **WHEN** the session nsjail config is generated
- **THEN** the directory is mounted read-write inside the jail at its original path

### Requirement: Per-session /tmp persists across nsjail invocations

A per-session temp directory (created at agent startup, cleaned up at agent shutdown) MUST be bind-mounted as `/tmp` inside every nsjail invocation. Files written to `/tmp` in one shell call MUST be visible in subsequent shell calls within the same session.

#### Scenario: File written to /tmp persists across shell calls
- **GIVEN** the nsjail backend is active with a per-session /tmp bind mount
- **WHEN** the agent runs `shell("echo data > /tmp/cache.txt")` in one call
- **AND** the agent runs `shell("cat /tmp/cache.txt")` in a subsequent call
- **THEN** the second call returns `data`
- **AND** the file exists on the host in the per-session temp directory

#### Scenario: Per-session /tmp is cleaned up at agent shutdown
- **GIVEN** the agent has been running with a per-session /tmp directory
- **WHEN** the agent process shuts down
- **THEN** the per-session temp directory is removed from the host filesystem

### Requirement: Agent's default temp directory is bind-mounted into the jail at its real host path

The nsjail config MUST bind-mount `/tmp/{agent_name}` (`agent_name` = `app_cfg.agent.agent_name`, which always has a config default) read-write inside the jail at its real host path (`src == dst`, `is_bind: true`, `rw: true`, `mandatory: true`). There is no other way to configure this path — it is not derived from any separately-overridable setting. The mount MUST be emitted immediately after the existing per-session `/tmp` scratch mount, so it is not shadowed. This is a Tier 1 agent-controlled system mount (see `path-policy`) — it does not require operator approval and is not subject to any blocklist, because the mount table is derived from the already-validated PathPolicy tiers. The directory is guaranteed to exist by agent startup (before the shell tool is ever invoked); `mandatory: true` means a shell call fails loudly if that guarantee is somehow violated, rather than silently degrading.

Feature: nsjail-shell-sandboxing
Rule: The mount closes the stuck-loop bug where a sandboxed script writes results to the agent's default temp directory but the jail boundary makes them invisible to `file_read` outside.

#### Scenario: File written inside the jail is visible outside via file_read
- **GIVEN** the nsjail backend is active with `agent.agent_name` at its default, so the mount resolves to `/tmp/piclaw`
- **WHEN** the agent runs `shell("echo data > /tmp/piclaw/result.txt")` inside the jail
- **THEN** `file_read("/tmp/piclaw/result.txt")` outside the jail returns `data`

#### Scenario: File placed by the agent is visible inside the jail
- **GIVEN** the mount resolves to `/tmp/piclaw` and the agent has written `/tmp/piclaw/input.json` via `file_write`
- **WHEN** the agent runs `shell("cat /tmp/piclaw/input.json")` inside the jail
- **THEN** the command succeeds and returns the file's contents

#### Scenario: Mount entry has the correct attributes and ordering
- **GIVEN** the nsjail backend is active
- **WHEN** the nsjail config is generated
- **THEN** the per-session scratch `/tmp` mount entry appears before the `/tmp/{agent_name}` mount entry
- **AND** the `/tmp/{agent_name}` mount entry has `is_bind: true`, `rw: true`, `mandatory: true`, and `src`/`dst` both equal to `/tmp/{agent_name}`

#### Scenario: A missing directory fails the shell call, not a degraded jail
- **GIVEN** `/tmp/{agent_name}` has been removed from the host after agent startup
- **WHEN** the agent runs a `shell(...)` command
- **THEN** the shell call fails with a non-zero exit and an error
- **AND** no command executes inside a jail that's missing this mount

### Requirement: Reusable nsjail policy is isolated from sandboxed commands

The host MUST reuse the session-static nsjail policy without storing it in or reloading it from any location visible to sandboxed commands.

#### Scenario: Policy isolation preserves scratch and handoff
- **GIVEN** nsjail is active with its per-session scratch mount and `/tmp/<agent_name>` handoff mount
- **WHEN** a sandboxed command writes ordinary scratch and handoff files and a subsequent command runs in the same session
- **THEN** neither command can see reusable policy or active launch files through any jail mount
- **AND** the subsequent command can read the scratch file from `/tmp`
- **AND** the host can read the handoff file at `/tmp/<agent_name>`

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

### Requirement: Minimal /dev nodes are mounted for shell redirections

The nsjail config MUST bind-mount `/dev/null` and `/dev/zero` read-only inside the sandbox so that shell redirections like `2>/dev/null` and `dd if=/dev/zero` work correctly. The mounts MUST use `mandatory: false` so the jail still starts even if the host lacks these device nodes.

Feature: nsjail-shell-sandboxing

#### Scenario: Shell redirection to /dev/null works inside jail
- **GIVEN** the nsjail backend is active
- **WHEN** the agent runs `shell("ls /nonexistent 2>/dev/null")` inside the jail
- **THEN** the command succeeds with empty stderr
- **AND** no "cannot create /dev/null" error occurs

#### Scenario: /dev/zero is accessible inside jail
- **GIVEN** the nsjail backend is active
- **WHEN** the agent runs `shell("dd if=/dev/zero of=/tmp/zero bs=1 count=1")` inside the jail
- **THEN** the command succeeds
- **AND** `/tmp/zero` contains a single null byte

### Requirement: Cgroup delegation uses systemd-run with rlimits fallback

When cgroup v2 with systemd user delegation is available, the nsjail command MUST be wrapped in `systemd-run --user --scope --property=Delegate=yes` and use `use_cgroupv2` with an explicit `cgroupv2_mount` pointing to the user's delegated cgroup subtree. When cgroup v2 or systemd is unavailable, the system MUST fall back to rlimits only (`rlimit_as`, `rlimit_nproc`, `rlimit_fsize`, `rlimit_nofile`) and log a warning that resource limits are weaker.

#### Scenario: systemd delegation provides hard memory limit
- **GIVEN** systemd is available and cgroup v2 is detected
- **WHEN** the nsjail backend runs a command with `shell_nsjail_memory_mb: 256`
- **THEN** the command is wrapped in `systemd-run --user --scope --property=Delegate=yes`
- **AND** the nsjail config sets `cgroup_mem_max` to 268435456 (256 MB)
- **AND** if the command exceeds 256 MB RSS, the kernel kills it

#### Scenario: rlimits fallback when systemd unavailable
- **GIVEN** systemd is not available or cgroup v2 is not detected
- **WHEN** the nsjail backend runs a command
- **THEN** the nsjail config uses `rlimit_as`, `rlimit_nproc`, `rlimit_fsize`, `rlimit_nofile` instead of cgroup limits
- **AND** a warning is logged that resource limits are weaker (no hard RSS limit, no PID limit, no CPU quota)

### Requirement: System mounts are auto-detected at startup

At agent startup, the system MUST detect the host filesystem layout and generate appropriate mount entries. `/usr` is always mounted read-only. For each of `/bin`, `/sbin`, `/lib`, `/lib64`, `/lib32`: if the path is a symlink, it is mounted with `mandatory: false` (nsjail skips if redundant); if it is a real directory, it is mounted with `mandatory: true`; if it does not exist, it is skipped.

#### Scenario: Symlinked system dirs use mandatory: false
- **GIVEN** the host has `/bin → usr/bin` (symlink) and `/lib → usr/lib` (symlink)
- **WHEN** the system mount auto-detection runs at startup
- **THEN** `/usr` is mounted read-only with `mandatory: true`
- **AND** `/bin` and `/lib` are mounted with `mandatory: false`
- **AND** commands inside the jail can access `/bin/sh` via the symlink resolving to `/usr/bin/sh`

#### Scenario: Real system dirs use mandatory: true
- **GIVEN** the host has `/bin` as a real directory (not a symlink)
- **WHEN** the system mount auto-detection runs at startup
- **THEN** `/bin` is mounted read-only with `mandatory: true`
- **AND** if the mount fails, the jail fails to start

### Requirement: Network is isolated by default

The nsjail config MUST set `clone_newnet: true` by default, giving the jail an empty network namespace with no network access. The `allow_net` config field controls whether the network namespace is created: when set to `false` (default), `clone_newnet` is `true` (network isolated, no access); when set to `true`, `clone_newnet` is `false` (jail shares the host network namespace, no network isolation). When `allow_net` is `true`, the system CA certificate store MUST be mounted read-only and `SSL_CERT_FILE` / `SSL_CERT_DIR` env vars MUST be injected so TLS-dependent tools (`curl`, `git`, Python `ssl`) can verify certificates. Future connectivity options (pasta userland NAT, loopback-only) are out of scope.

#### Scenario: Default config has no network
- **GIVEN** `allow_net` is not set (defaults to `false`)
- **WHEN** the agent runs `shell("curl https://example.com")` inside the jail
- **THEN** the command fails with a network error (empty network namespace, no interfaces)

#### Scenario: Network isolation can be disabled via config
- **GIVEN** `allow_net` is set to `true`
- **WHEN** the nsjail config is generated
- **THEN** `clone_newnet` is set to `false`
- **AND** the jail shares the host network namespace (network access is available, subject to host networking)
- **AND** the system CA certificate store is mounted read-only
- **AND** `SSL_CERT_FILE` and `SSL_CERT_DIR` env vars are injected

### Requirement: Environment variables are isolated with three-layer injection

The nsjail config MUST set `keep_env: false` — the shell does NOT inherit the agent process's `os.environ`. A base set of envars (`PATH`, `HOME`, `LANG`, `TERM`, `TMPDIR`, `TMP`, `TEMP`) is always injected via nsjail config `envar` entries as a fallback; `TMPDIR`, `TMP`, and `TEMP` are all set to `/tmp` — the per-session scratch mount, not the agent's default temp directory (see "Agent's default temp directory is bind-mounted into the jail at its real host path") — so tools that call `mktemp`/`tempfile` without an explicit path keep landing in throwaway scratch space, exactly as they do today. When `allow_net` is `true`, `SSL_CERT_FILE` and `SSL_CERT_DIR` are also injected via config `envar` entries (not per-call `-E` flags) to enable TLS certificate verification. Session env vars (managed by `shell_env_set`) are injected via nsjail `-E` flags per call, overriding config `envar` entries.

#### Scenario: Shell does not see agent process secrets
- **GIVEN** the agent process has `OPENAI_API_KEY=sk-...` in its `os.environ`
- **WHEN** the agent runs `shell("echo $OPENAI_API_KEY")` inside the jail
- **THEN** the output is empty (the variable is not visible)

#### Scenario: Base envars are always present
- **GIVEN** the nsjail backend is active with `keep_env: false`
- **WHEN** the agent runs `shell("echo $PATH")` inside the jail
- **THEN** the output contains the base PATH from the config `envar` entry

#### Scenario: Session env vars override base envars
- **GIVEN** the agent has called `shell_env_set("PATH", "/custom/bin")`
- **WHEN** the agent runs `shell("echo $PATH")` inside the jail
- **THEN** the output is `/custom/bin` (the `-E` flag overrides the config `envar`)

#### Scenario: SSL cert env vars present when allow_net=true
- **GIVEN** `allow_net` is `true` and the host is Debian/Ubuntu
- **WHEN** the agent runs `shell("echo $SSL_CERT_FILE")` inside the jail
- **THEN** the output is `/etc/ssl/certs/ca-certificates.crt`

#### Scenario: TMPDIR/TMP/TEMP point at the ephemeral scratch mount
- **GIVEN** the nsjail backend is active
- **WHEN** the agent runs `shell("echo $TMPDIR $TMP $TEMP")` inside the jail
- **THEN** the output is `/tmp /tmp /tmp`

#### Scenario: Session env vars override TMPDIR/TMP/TEMP
- **GIVEN** the agent has called `shell_env_set("TMPDIR", "/custom/tmp")`
- **WHEN** the agent runs `shell("echo $TMPDIR")` inside the jail
- **THEN** the output is `/custom/tmp` (the `-E` flag overrides the config `envar`, same as any other base envar)

### Requirement: System CA certificate store is mounted read-only when networking is enabled

When `allow_net` is `true`, the nsjail config MUST include a read-only, non-mandatory bind mount of the system CA certificate store, detected distro-aware: Debian/Ubuntu (`/etc/ssl/certs` directory), Alpine (`/etc/ssl/cert.pem` file), Fedora/RHEL (`/etc/pki/tls/certs` directory). The mount uses `mandatory: false` so the jail still starts if the path is absent. This is a system mount that bypasses `_BLOCKED_SYSTEM_PREFIXES` by construction. When `allow_net` is `false` (default), no CA cert mount is added.

Feature: nsjail-shell-sandboxing
Rule: The CA cert mount is conditional on `allow_net=true`. When networking is isolated, certs are irrelevant.

#### Scenario: CA cert directory mounted on Debian when allow_net=true
- **GIVEN** `allow_net` is `true` and the host is Debian/Ubuntu with `/etc/ssl/certs` as a directory
- **WHEN** the nsjail config is generated
- **THEN** the config contains a read-only bind mount of `/etc/ssl/certs` with `mandatory: false`

#### Scenario: CA cert file mounted on Alpine when allow_net=true
- **GIVEN** `allow_net` is `true` and the host is Alpine with `/etc/ssl/cert.pem` as a file (no directory)
- **WHEN** the nsjail config is generated
- **THEN** the config contains a read-only bind mount of `/etc/ssl/cert.pem` with `mandatory: false`

#### Scenario: No CA cert mount when allow_net=false
- **GIVEN** `allow_net` is `false` (default)
- **WHEN** the nsjail config is generated
- **THEN** no CA cert mount entry appears in the config

#### Scenario: Missing CA cert path does not break the jail
- **GIVEN** `allow_net` is `true` but no known CA cert path exists on the host
- **WHEN** the nsjail config is generated
- **THEN** no CA cert mount entry appears in the config
- **AND** no SSL_CERT_FILE or SSL_CERT_DIR env vars are injected
- **AND** the jail starts normally

### Requirement: SSL_CERT_FILE and SSL_CERT_DIR env vars injected when networking is enabled

When `allow_net` is `true` and a CA cert path was detected, the nsjail config MUST inject `SSL_CERT_FILE` (set to the detected cafile) and `SSL_CERT_DIR` (set to the detected capath) as `envar` entries in the config (not per-call `-E` flags). These env vars bypass the `/usr/lib/ssl/cert.pem → /etc/ssl/certs/...` broken-symlink problem by telling programs directly where to find certs. They are honored by Python `ssl`, OpenSSL, `curl`, `git`, and `httpx`. When `allow_net` is `false` or no CA cert path is detected, these env vars are not injected.

Feature: nsjail-shell-sandboxing

#### Scenario: SSL_CERT_FILE and SSL_CERT_DIR set on Debian
- **GIVEN** `allow_net` is `true` and the host is Debian/Ubuntu
- **WHEN** the nsjail config is generated
- **THEN** the config contains `envar: "SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt"`
- **AND** the config contains `envar: "SSL_CERT_DIR=/etc/ssl/certs"`

#### Scenario: SSL_CERT_FILE set on Alpine
- **GIVEN** `allow_net` is `true` and the host is Alpine
- **WHEN** the nsjail config is generated
- **THEN** the config contains `envar: "SSL_CERT_FILE=/etc/ssl/cert.pem"`

#### Scenario: No SSL cert env vars when allow_net=false
- **GIVEN** `allow_net` is `false`
- **WHEN** the nsjail config is generated
- **THEN** no `SSL_CERT_FILE` or `SSL_CERT_DIR` envar entries appear in the config

#### Scenario: curl HTTPS works inside the jail when allow_net=true
- **GIVEN** `allow_net` is `true` and the CA cert store is mounted and env vars are set
- **WHEN** the agent runs `shell("curl https://example.com")` inside the jail
- **THEN** the command succeeds (TLS verification passes using the mounted CA bundle)

### Requirement: DNS resolv.conf injected when networking is enabled

When `allow_net` is `true`, the nsjail config MUST include a `src_content` mount that writes a `nameserver` line to `/etc/resolv.conf` inside the jail. The jail has an isolated mount namespace (`clone_newns: true`), so the host's `/etc/resolv.conf` is not visible and DNS resolution would fail without this entry. The nameserver IP is configurable via the `dns_nameserver` parameter (default `8.8.8.8`). When `allow_net` is `false` (default), no resolv.conf mount is added.

Feature: nsjail-shell-sandboxing
Rule: The resolv.conf mount is conditional on `allow_net=true`. When networking is isolated, DNS is irrelevant.

#### Scenario: resolv.conf injected when allow_net=true
- **GIVEN** `allow_net` is `true`
- **WHEN** the nsjail config is generated
- **THEN** the config contains a `mount` entry with `src_content` set to `"nameserver 8.8.8.8\n"` and `dst` set to `"/etc/resolv.conf"`

#### Scenario: custom nameserver used when configured
- **GIVEN** `allow_net` is `true` and `dns_nameserver` is set to `"1.1.1.1"`
- **WHEN** the nsjail config is generated
- **THEN** the config contains a `mount` entry with `src_content` set to `"nameserver 1.1.1.1\n"`

#### Scenario: no resolv.conf mount when allow_net=false
- **GIVEN** `allow_net` is `false` (default)
- **WHEN** the nsjail config is generated
- **THEN** no `src_content` mount for `/etc/resolv.conf` appears in the config
