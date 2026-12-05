# Nsjail Shell Backend Setup

nsjail is Google's Linux sandboxing tool, built on kernel namespaces and cgroup v2 (seccomp-bpf filtering is not currently applied by this agent). The agent requires it for every built-in shell call.

nsjail is **Linux-only**. The built-in shell is unavailable on macOS; other tools remain available. There is no host subprocess or PTY fallback. Minimum supported version: **v2.9** (cgroup v2 support). Recommended version: **v3.6** (pinned in the test infrastructure).

## Prerequisites (all methods)

- Linux host (Ubuntu 22.04+ or similar with systemd, cgroup v2)
- Kernel >= 4.6 (required for `CLONE_NEWCGROUP`); >= 5.3 recommended
- For Ubuntu 24.04+: AppArmor restricts unprivileged user namespaces. Apply this one-time fix:
  ```bash
  echo "kernel.apparmor_restrict_unprivileged_userns=0" | sudo tee /etc/sysctl.d/99-nsjail.conf
  sudo sysctl -p /etc/sysctl.d/99-nsjail.conf
  ```

## Method 1: Build from source on a Linux host

1. Install build dependencies:
   ```bash
   sudo apt-get update
   sudo apt-get install -y autoconf bison flex libprotobuf-dev libnl-route-3-dev protobuf-compiler pkg-config build-essential git
   ```

2. Clone and build (pinned to v3.6):
   ```bash
   cd /tmp
   git clone --depth=1 --branch 3.6 https://github.com/google/nsjail.git
   cd nsjail
   make -j$(nproc)
   sudo cp nsjail /usr/local/bin/nsjail
   ```

3. Verify:
   ```bash
   nsjail --help | head -1
   ```

4. Configure shell options in the agent config. `shell_backend` may be omitted:
   ```toml
   [agent]
   shell_backend = "nsjail"
   shell_nsjail_confirm_mode = "always"  # or "adaptive" or "never"
   shell_nsjail_memory_mb = 256
   shell_nsjail_pids_max = 64
   shell_nsjail_cpu_percent = 50
   allow_net = false
   ```

5. Verify cgroup v2 delegation is working:
   ```bash
   # Check cgroup v2 is mounted
   stat -f -c '%T' /sys/fs/cgroup
   # Should output: cgroup2
   
   # Check systemd-run is available
   which systemd-run
   ```

If cgroup v2 delegation is unavailable, nsjail falls back to rlimits. rlimits provide weaker isolation: no CPU quota, and ``rlimit_nproc`` limits are user-wide rather than per-jail. A warning is logged in this case.

## Method 2: Docker container

nsjail does not have an official Docker image. Build a simple image from Ubuntu:

```dockerfile
FROM ubuntu:26.04
RUN apt-get update && apt-get install -y \
    autoconf bison flex libprotobuf-dev libnl-route-3-dev \
    protobuf-compiler pkg-config build-essential git \
    && rm -rf /var/lib/apt/lists/*
RUN cd /tmp && git clone --depth=1 --branch 3.6 https://github.com/google/nsjail.git \
    && cd nsjail && make -j$(nproc) && cp nsjail /usr/local/bin/ && rm -rf /tmp/nsjail
RUN echo "kernel.apparmor_restrict_unprivileged_userns=0" > /etc/sysctl.d/99-nsjail.conf
ENTRYPOINT ["nsjail"]
```

Build and sanity-check:
```bash
docker build -t nsjail .
docker run --rm nsjail --help | head -1
```

**Important:** Running nsjail inside Docker requires `--privileged` or specific capabilities such as `CAP_SYS_ADMIN` and `CAP_NET_ADMIN`, because nsjail creates kernel namespaces. The agent process itself should run on the host and invoke the nsjail binary directly. The Docker image is mainly useful for building or porting the binary, not for running the agent inside it.

To extract the binary from the image for host use:
```bash
docker create --name nsjail-tmp nsjail
docker cp nsjail-tmp:/usr/local/bin/nsjail /usr/local/bin/nsjail
docker rm nsjail-tmp
```

## Method 3: Lima VM (macOS development/testing)

Use this path to run the nsjail integration test suite on macOS. The test infrastructure auto-provisions the VM.

1. Install Lima:
   ```bash
   brew install lima
   ```

2. Run the nsjail integration tests:
   ```bash
   pytest tests/nsjail/ -v
   ```

3. Manual VM management:
   ```bash
   # List VMs
   limactl list
   
   # Stop/start the test VM
   limactl stop nsjail-test
   limactl start nsjail-test
   
   # Shell into the VM
   limactl shell nsjail-test bash
   
   # Delete and recreate (forces a fresh nsjail build)
   limactl delete nsjail-test
   ```

The VM uses the VZ backend (Apple Virtualization.framework), Ubuntu 26.04 ARM64, 2 CPUs, 2 GiB RAM, and 10 GiB disk. It persists between test runs.

## Configuration reference

| Field | Default | Description |
|---|---|---|
| `shell_backend` | `"nsjail"` | Only `"nsjail"` is accepted. Remove legacy values or replace them with `"nsjail"` before starting the agent. |
| `shell_nsjail_confirm_mode` | `"always"` | Confirmation mode: `"always"`, `"adaptive"`, `"never"` |
| `shell_nsjail_memory_mb` | `256` | Memory limit in MB (cgroup) or `RLIMIT_AS` (rlimits fallback) |
| `shell_nsjail_pids_max` | `64` | Max PIDs inside the jail (cgroup only) |
| `shell_nsjail_cpu_percent` | `50` | CPU quota as a percentage of one core (cgroup only) |
| `allow_net` | `false` | `false` = isolated (no network), `true` = share host network |

## Confirmation modes

- `"always"` (default): Confirm all dangerous shell patterns.
- `"adaptive"`: Skip confirmation for `network`-category patterns (`curl|sh`, `wget|sh`, `/dev/tcp`, `nc -e`) when network isolation is active (`allow_net = false`). All other categories (`host_escape`, `project`, `resource`, `policy`) still require confirmation.
- `"never"`: Skip all confirmation while nsjail is active. **Warning:** RW-mounted host directories such as the project directory and RW trusted dirs are **not** protected by the jail. A command like `rm -rf` on a project path will delete real host files. Use with caution.

Confirmation cannot override isolation. A call known to be unavailable is refused without a prompt. Legacy PTY dimensions and streaming settings no longer affect shell execution.

## Trusted directories and XDG state location

The trusted-directory store (`trusted_dirs.json`) doubles as the nsjail mount list: every user-added trusted directory is bind-mounted at its original host path inside the jail (RW entries read-write, `r` entries read-only). Because this file influences sandbox configuration, it **must reside outside the sandbox's write scope** — otherwise a jailed command could overwrite it and inject arbitrary host paths as trusted mounts on the next `build()` call (see ADR-0015).

The store is kept under the XDG state directory, never inside the project dir:

```
~/.local/state/<agent_name>/trusted_dirs.json
```

Resolved at startup in `main.py` from `XDG_STATE_HOME` (defaulting to `~/.local/state`) joined with `agent_name`. The path is passed to both `TrustedZoneChecker` (file-access-zone enforcement) and `NsjailConfigBuilder` (mount generation); neither reads the environment directly.

- A one-time migration copies `data/trusted_dirs.json` → the XDG location on first start if the new path does not yet exist.
- The agent installation directory (`_AGENT_DIR`) and XDG state/data dirs are on the trusted-mount blocklist, so no `trusted_dirs.json` entry can re-expose them.
- Managed at runtime via the `/dir` command: `/dir list`, `/dir del <n>`, `/dir reload`.

Operators who override `XDG_STATE_HOME` (e.g. container deployments) get the new location automatically; there is no separate `nsjail_state_dir` config key.

## Troubleshooting

- **Shell unavailable at startup** (`shell_unavailable`): Check the startup warning for the missing prerequisite (Linux, nsjail on the agent's `PATH`, required temp directories, or initialized path policy and configuration builder). Restore it and restart the agent. Startup does not launch a test jail. While unavailable, `shell` and the `shell_env_*` helpers are not offered to the model.
- **nsjail disappears after startup** (`nsjail_launch_failed`): Restore it on the agent's `PATH` and make a new call. No restart is required, and the failed call is not replayed.
- **Sandbox launcher could not start** (`nsjail_launch_failed`): The command did not run. The error names the launcher (`nsjail` or `systemd-run`) and reports the OS error. Check that the named launcher is installed and executable by the agent user; for `systemd-run`, also check that the agent has an active systemd user session. Increasing the shell timeout will not fix a launcher start failure.
- **Recognized sandbox setup failure**: Check `nsjail_launch_mode` (`direct` or `scope`), `exit_code`, and the nsjail messages in `error` or the full-output artifact if one was saved. The agent also logs a summary for the trace without copying the config, command arguments, or environment into that summary.
- **nsjail config handoff failed** (`nsjail_config_handoff`): The agent could not prepare or pass the anonymous in-memory launch config. Check that the Linux host and runtime allow `memfd_create` and that nsjail can open inherited descriptors through `/proc/self/fd`. Fix the reported problem before retrying. The agent does not create a named launch file or retry a failed config handoff on the host.
  nsjail builds with an unrecognized startup diagnostic may report a generic error instead of `nsjail_config_handoff`. A failed config load still prevents the jailed command from starting and does not trigger a host retry.
- **Config dump skipped**: The legacy `shell_nsjail_dump_config_on_error` setting is still accepted, but this launcher does not write a dump because it cannot verify that the destination is inaccessible from the jail. Use the nsjail error output to diagnose setup failures. Remove the setting or set it to `false` to silence the warning.
- **Permission denied on cgroup writes**: cgroup v2 delegation is not set up. The agent falls back to rlimits. For full limits, ensure systemd user delegation is available.
- **AppArmor blocks user namespaces (Ubuntu 24.04+)**: Apply the sysctl fix shown in Prerequisites.
- **`clone_newcgroup` fails on old kernels**: Kernel >= 4.6 is required. Upgrade the kernel before using the built-in shell.

## Version compatibility note

The agent uses text-format nsjail config files (field names, not protobuf wire numbers), so config compatibility across nsjail versions is not a concern. Minimum version is **v2.9** for cgroup v2 support. **v3.6** is recommended and is the version pinned in the test infrastructure.
