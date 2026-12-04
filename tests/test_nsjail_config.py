"""Tests for NsjailConfigBuilder — system mount detection and config generation.

These tests mock filesystem calls to verify config generation logic without
requiring a real Linux host or nsjail binary.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, mock_open, patch

import pytest

from nsjail_config import NsjailConfigBuilder, NsjailLaunch
from path_policy import PathPolicy


_TEST_FD = 9


def _build(
    builder: NsjailConfigBuilder,
    command: str,
    timeout: int,
    shell_env: dict | None = None,
) -> tuple[str, list[str]]:
    """Test-only adapter: render in memory, then persist text for inspection.

    Production never writes the rendered config to a named file; this helper
    writes it into a pytest-owned temp file so content assertions can read it.
    """
    launch = builder.render(command, timeout, shell_env=shell_env)
    fd, path = tempfile.mkstemp(suffix=".cfg")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(launch.config_text)
    return path, launch.argv(_TEST_FD)


def _make_policy(
    tmp_path: str,
    *,
    allowed_dirs: list[str] | None = None,
    prohibited_dirs: list[str] | None = None,
    logger: logging.Logger | None = None,
    agent_name: str = "test-agent",
) -> PathPolicy:
    """Create a PathPolicy using temp paths and monkeypatched HOME/XDG env."""
    workspace = os.path.join(tmp_path, "workspace")
    downloads = os.path.join(tmp_path, "downloads")
    data_home = os.path.join(tmp_path, "xdg", "data", agent_name)
    state_home = os.path.join(tmp_path, "xdg", "state", agent_name)
    config_home = os.path.join(tmp_path, "xdg", "config", agent_name)
    vault = os.path.join(tmp_path, "vault.toml")
    config = os.path.join(config_home, "config.toml")
    skills = os.path.join(tmp_path, "skills")
    results = os.path.join(tmp_path, "results")

    for d in (workspace, downloads, data_home, state_home, config_home, skills, results):
        os.makedirs(d, exist_ok=True)
    with open(vault, "w") as f:
        f.write("[secrets]\n")
    with open(config, "w") as f:
        f.write("\n")

    return PathPolicy.create(
        agent_name=agent_name,
        workspace_dir=workspace,
        downloads_dir=downloads,
        tmp_dir=f"/tmp/{agent_name}",
        skills_dir=skills,
        results_dir=results,
        data_home=data_home,
        state_home=state_home,
        config_home=config_home,
        vault_path=vault,
        config_path=config,
        allowed_dirs=allowed_dirs,
        prohibited_dirs=prohibited_dirs,
        logger=logger,
    )


class TestDetectSystemMounts:
    """Tests for _detect_system_mounts() — symlink vs real dir detection."""

    def _make_builder(self, tmp_path: str) -> NsjailConfigBuilder:
        policy = _make_policy(str(tmp_path))
        return NsjailConfigBuilder(
            session_tmpdir="/tmp/test-session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )

    def test_usr_always_mounted_first_and_mandatory(self, tmp_path: str) -> None:
        """/usr is always mounted read-only with mandatory: true."""
        builder = self._make_builder(tmp_path)
        with patch("os.path.exists", return_value=False):
            mounts = builder._detect_system_mounts()
        # /usr should be the first line
        assert 'src: "/usr"' in mounts[0]
        assert "mandatory: true" in mounts[0]
        assert "rw: false" in mounts[0]

    def test_symlinked_dirs_use_mandatory_false(self, tmp_path: str) -> None:
        """Symlinked system dirs (e.g. /bin → usr/bin) use mandatory: false."""
        builder = self._make_builder(tmp_path)

        def mock_exists(path: str) -> bool:
            return path in {"/usr", "/bin", "/lib"}

        with patch("os.path.exists", side_effect=mock_exists), \
             patch("os.path.islink", side_effect=lambda p: p in {"/bin", "/lib"}), \
             patch("os.path.realpath", side_effect=lambda p: f"/usr{p}"):
            mounts = builder._detect_system_mounts()
        # /usr first, then /bin and /lib with mandatory: false
        assert len(mounts) == 3
        assert "mandatory: true" in mounts[0]  # /usr
        assert "mandatory: false" in mounts[1]  # /bin
        assert "mandatory: false" in mounts[2]  # /lib

    def test_real_dirs_use_mandatory_true(self, tmp_path: str) -> None:
        """Real (non-symlink) system dirs use mandatory: true."""
        builder = self._make_builder(tmp_path)

        def mock_exists(path: str) -> bool:
            return path in {"/usr", "/bin", "/sbin"}

        with patch("os.path.exists", side_effect=mock_exists), \
             patch("os.path.islink", return_value=False):
            mounts = builder._detect_system_mounts()
        assert len(mounts) == 3
        for line in mounts:
            assert "mandatory: true" in line

    def test_absent_dirs_are_skipped(self, tmp_path: str) -> None:
        """Non-existent system dirs are skipped entirely."""
        builder = self._make_builder(tmp_path)

        def mock_exists(path: str) -> bool:
            return path == "/usr"

        with patch("os.path.exists", side_effect=mock_exists):
            mounts = builder._detect_system_mounts()
        # Only /usr
        assert len(mounts) == 1
        assert 'src: "/usr"' in mounts[0]


class TestBuild:
    """Tests for build() — full config generation."""

    def test_config_contains_time_limit(self, tmp_path: str) -> None:
        """Config contains the correct time_limit from the timeout parameter."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "make test", timeout=60)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "time_limit: 60" in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_cwd(self, tmp_path: str) -> None:
        """Config contains the cwd set to /tmp."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert 'cwd: "/tmp"' in content
        finally:
            os.unlink(cfg_path)

    def test_config_has_no_project_mount(self, tmp_path: str) -> None:
        """Config does not contain a bind mount for the project directory."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert '/home/user/project' not in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_tmp_mount(self, tmp_path: str) -> None:
        """Config contains a RW bind mount for the session tmpdir as /tmp."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert f'src: {json.dumps(builder.session_tmpdir)}' in content
            assert 'dst: "/tmp"' in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_tmp_dir_mount_after_scratch_mount(self, tmp_path: str) -> None:
        """tmp_dir is bind-mounted RW at its real path, immediately after the /tmp scratch mount."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir=f"/tmp/{policy.agent_name}",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            scratch_idx = content.index('dst: "/tmp"')
            tmp_dir_idx = content.index(json.dumps(builder.tmp_dir))
            assert scratch_idx < tmp_dir_idx
            assert (
                f'mount: {{ src: {json.dumps(builder.tmp_dir)} '
                f'dst: {json.dumps(builder.tmp_dir)} '
                f'is_bind: true rw: true mandatory: true }}'
            ) in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_dev_null_and_dev_zero_mounts(self, tmp_path: str) -> None:
        """Config contains bind mounts for /dev/null and /dev/zero (quoted paths)."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "echo test", timeout=10)
        try:
            with open(cfg_path) as f:
                content = f.read()
            # Paths must be quoted — nsjail's config parser rejects bare paths.
            assert 'src: "/dev/null"' in content
            assert 'dst: "/dev/null"' in content
            assert 'src: "/dev/zero"' in content
            assert 'dst: "/dev/zero"' in content
            assert "is_bind: true" in content
            assert "rw: false" in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_base_envars(self, tmp_path: str) -> None:
        """Config contains base envar entries for PATH, HOME, LANG, TERM."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "envar: \"PATH=" in content
            assert "envar: \"HOME=" in content
            assert "envar: \"LANG=" in content
            assert "envar: \"TERM=" in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_tmpdir_tmp_temp_envars_set_to_scratch_tmp(self, tmp_path: str) -> None:
        """TMPDIR/TMP/TEMP are injected as base envars pointing at /tmp (scratch), not tmp_dir."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert 'envar: "TMPDIR=/tmp"' in content
            assert 'envar: "TMP=/tmp"' in content
            assert 'envar: "TEMP=/tmp"' in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_keep_env_false(self, tmp_path: str) -> None:
        """Config sets keep_env: false for environment isolation."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "keep_env: false" in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_namespaces(self, tmp_path: str) -> None:
        """Config contains all required namespace clone directives."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "clone_newuser: true" in content
            assert "clone_newns: true" in content
            assert "clone_newpid: true" in content
            assert "clone_newipc: true" in content
            assert "clone_newuts: true" in content
            assert "clone_newcgroup: true" in content
        finally:
            os.unlink(cfg_path)

    def test_config_contains_command(self, tmp_path: str) -> None:
        """Config contains the command as the exec target."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "make test", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert 'path: "/bin/sh"' in content
            assert "make test" in content
        finally:
            os.unlink(cfg_path)

    def test_config_allow_net_false_creates_net_namespace(self, tmp_path: str) -> None:
        """allow_net=False sets clone_newnet: true (network isolated)."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=False,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "clone_newnet: true" in content
        finally:
            os.unlink(cfg_path)

    def test_config_allow_net_true_shares_net_namespace(self, tmp_path: str) -> None:
        """allow_net=True sets clone_newnet: false (host network)."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=True,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "clone_newnet: false" in content
        finally:
            os.unlink(cfg_path)

    def test_tier1_mounts_present(self, tmp_path: str) -> None:
        """Tier 1 directories from PathPolicy appear as bind mounts."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir=policy.tmp_dir,
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert f'src: {json.dumps(policy.workspace_dir)}' in content
            assert f'src: {json.dumps(policy.downloads_dir)}' in content
            assert f'src: {json.dumps(policy.results_dir)}' in content
            assert f'src: {json.dumps(policy.skills_dir)}' in content
        finally:
            os.unlink(cfg_path)

    def test_every_tier1_entry_present_or_subsumed_by_session_mount(
        self, tmp_path: str
    ) -> None:
        """Each Tier-1 entry is either emitted as a bind mount or, when it equals
        tmp_dir, is covered by the dedicated tmp_dir system mount."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir=policy.tmp_dir,
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            for path, mode in policy.tier1_entries():
                if path == builder.tmp_dir:
                    assert (
                        f"mount: {{ src: {json.dumps(builder.tmp_dir)} "
                        f"dst: {json.dumps(builder.tmp_dir)} "
                        f"is_bind: true rw: true mandatory: true }}"
                    ) in content
                    continue
                if not os.path.isdir(path):
                    continue
                rw = "true" if mode == "rw" else "false"
                assert (
                    f"mount: {{ src: {json.dumps(path)} "
                    f"dst: {json.dumps(path)} "
                    f"is_bind: true rw: {rw} mandatory: true }}"
                ) in content, f"missing Tier-1 mount for {path!r} mode={mode}"
        finally:
            os.unlink(cfg_path)


    def test_results_mount_is_rw(self, tmp_path: str) -> None:
        """results_dir is mounted read-write."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            results_escaped = json.dumps(policy.results_dir).replace("\\", "\\\\")
            assert f"src: {results_escaped} dst: {results_escaped} is_bind: true rw: true" in content
        finally:
            os.unlink(cfg_path)

    def test_skills_mount_is_ro(self, tmp_path: str) -> None:
        """skills_dir is mounted read-only."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            skills_escaped = json.dumps(policy.skills_dir).replace("\\", "\\\\")
            assert f"src: {skills_escaped} dst: {skills_escaped} is_bind: true rw: false" in content
        finally:
            os.unlink(cfg_path)

    def test_tmp_dir_skipped_when_equal_to_skills_dir(self, tmp_path: str) -> None:
        """A read-only tier-1 entry exactly matching tmp_dir is not double-mounted."""
        shared_dir = os.path.join(str(tmp_path), "shared")
        os.makedirs(shared_dir, exist_ok=True)
        # Use the realpath of the shared dir as tmp_dir so macOS /tmp → /private/tmp
        # handling does not introduce a mismatch.
        shared_real = os.path.realpath(shared_dir)
        policy = PathPolicy.create(
            agent_name="test-agent",
            workspace_dir=os.path.join(str(tmp_path), "workspace"),
            downloads_dir=os.path.join(str(tmp_path), "downloads"),
            tmp_dir=shared_real,
            skills_dir=shared_real,
            results_dir=os.path.join(str(tmp_path), "results"),
            data_home=os.path.join(str(tmp_path), "xdg", "data", "test-agent"),
            state_home=os.path.join(str(tmp_path), "xdg", "state", "test-agent"),
            config_home=os.path.join(str(tmp_path), "xdg", "config", "test-agent"),
            vault_path=os.path.join(str(tmp_path), "vault.toml"),
            config_path=os.path.join(str(tmp_path), "xdg", "config", "test-agent", "config.toml"),
            allowed_dirs=None,
            prohibited_dirs=None,
        )
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir=shared_real,
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            escaped = json.dumps(shared_real)
            matches = content.count(f"src: {escaped} dst: {escaped}")
            # Exactly one bind mount for the shared path (the dedicated /tmp/<agent>
            # system mount covers it; the tier-1 read-only skills entry is skipped).
            assert matches == 1
        finally:
            os.unlink(cfg_path)

    def test_config_skills_dir_skipped_when_missing(self, tmp_path: str) -> None:
        """A non-existent skills_dir path does not appear in the config."""
        policy = _make_policy(str(tmp_path))
        missing_skills = os.path.join(tmp_path, "no-such-skills")
        # Replace the policy's skills entry with a non-existent path.
        policy = PathPolicy.create(
            agent_name=policy.agent_name,
            workspace_dir=policy.workspace_dir,
            downloads_dir=policy.downloads_dir,
            tmp_dir=policy.tmp_dir,
            skills_dir=missing_skills,
            results_dir=policy.results_dir,
            data_home=policy.data_home,
            state_home=policy.state_home,
            config_home=policy.config_home,
            vault_path=policy.vault_path,
            config_path=policy.config_path,
            logger=policy.logger,
        )
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert missing_skills not in content
        finally:
            os.unlink(cfg_path)

    def test_tier2_mounts_present(self, tmp_path: str) -> None:
        """Operator allowed_dirs appear as RW bind mounts."""
        projects = os.path.join(str(tmp_path), "projects")
        os.makedirs(projects, exist_ok=True)
        policy = _make_policy(str(tmp_path), allowed_dirs=[projects])
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert projects in content
            assert f"dst: {json.dumps(projects)} is_bind: true rw: true" in content
        finally:
            os.unlink(cfg_path)

    def test_tier2_conflict_skip_not_mounted(self, tmp_path: str, caplog) -> None:
        """An allowed dir that contains a prohibited path is absent from mounts."""
        caplog.set_level(logging.WARNING)
        work = os.path.join(str(tmp_path), "work")
        vaults = os.path.join(work, "vaults")
        os.makedirs(vaults, exist_ok=True)
        policy = _make_policy(str(tmp_path), allowed_dirs=[work], prohibited_dirs=[vaults])
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            work_real = os.path.realpath(work)
            assert f"src: {json.dumps(work_real)} dst: {json.dumps(work_real)}" not in content
            # Other Tier 1 entries are still present.
            assert f'src: {json.dumps(policy.workspace_dir)}' in content
            assert f'src: {json.dumps(policy.downloads_dir)}' in content
            assert f'src: {json.dumps(policy.results_dir)}' in content
        finally:
            os.unlink(cfg_path)

    def test_command_list_contains_nsjail_and_config(self, tmp_path: str) -> None:
        """Returned command list starts with nsjail --config."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, nsjail_cmd = _build(builder, "ls", timeout=30)
        try:
            assert nsjail_cmd[0] == "nsjail"
            assert nsjail_cmd[1] == "--config"
            assert nsjail_cmd[2] == f"/proc/self/fd/{_TEST_FD}"
        finally:
            os.unlink(cfg_path)

    def test_command_list_includes_env_flags(self, tmp_path: str) -> None:
        """Returned command list includes -E KEY=VALUE flags from shell_env."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, nsjail_cmd = _build(builder,
            "ls", timeout=30, shell_env={"FOO": "bar", "BAZ": "qux"},
        )
        try:
            # nsjail --config <path> -E FOO=bar -E BAZ=qux
            assert "-E" in nsjail_cmd
            assert "FOO=bar" in nsjail_cmd
            assert "BAZ=qux" in nsjail_cmd
        finally:
            os.unlink(cfg_path)

    def test_session_logs_mount_absent(self, tmp_path: str) -> None:
        """No session-logs mount is emitted regardless of caller kwarg."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "# Session logs" not in content
            assert 'dst: "/tmp/session/session_logs"' not in content
        finally:
            os.unlink(cfg_path)

    def test_rlimits_fallback_when_no_cgroup(self, tmp_path: str) -> None:
        """When cgroup delegation is unavailable, rlimits are used."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            memory_mb=512,
        )
        # Force cgroup unavailable
        builder._cgroup_info = {"available": False, "cgroupv2_mount": None}
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "rlimit_as:" in content
            assert "rlimit_nproc:" in content
            assert "rlimit_fsize:" in content
            assert "rlimit_nofile:" in content
            assert "cgroup_mem_max" not in content
        finally:
            os.unlink(cfg_path)

    def test_cgroup_limits_when_delegation_available(self, tmp_path: str) -> None:
        """When cgroup delegation is available, cgroup limits are used."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            memory_mb=256,
            pids_max=64,
            cpu_percent=50,
        )
        # Force cgroup available
        builder._cgroup_info = {
            "available": True,
            "cgroupv2_mount": "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service",
        }
        with patch("nsjail_config.os.path.isdir", return_value=True):
            cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "cgroup_mem_max: 268435456" in content  # 256 MB in bytes
            assert "cgroup_pids_max: 64" in content
            assert "cgroup_cpu_ms_per_sec: 500" in content  # 50% * 10
            assert "use_cgroupv2: true" in content
            assert "rlimit_as" not in content
        finally:
            os.unlink(cfg_path)

    def test_systemd_run_wrapper_when_cgroup_available(self, tmp_path: str) -> None:
        """When cgroup delegation is available, command is wrapped in systemd-run."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        builder._cgroup_info = {
            "available": True,
            "cgroupv2_mount": "/sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service",
        }
        with patch("nsjail_config.os.path.isdir", return_value=True):
            cfg_path, nsjail_cmd = _build(builder, "ls", timeout=30)
        try:
            assert nsjail_cmd[0] == "systemd-run"
            assert "--user" in nsjail_cmd
            assert "--scope" in nsjail_cmd
            assert "--property=Delegate=yes" in nsjail_cmd
        finally:
            os.unlink(cfg_path)

    def test_no_systemd_run_wrapper_when_cgroup_unavailable(self, tmp_path: str) -> None:
        """When cgroup delegation is unavailable, command is raw nsjail."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        builder._cgroup_info = {"available": False, "cgroupv2_mount": None}
        cfg_path, nsjail_cmd = _build(builder, "ls", timeout=30)
        try:
            assert nsjail_cmd[0] == "nsjail"
        finally:
            os.unlink(cfg_path)


class TestStaticConfigCaching:
    """Tests for once-per-session config generation held in host memory."""

    def _builder(self, tmp_path) -> NsjailConfigBuilder:
        return NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=_make_policy(str(tmp_path)),
        )

    def test_static_config_cached_between_renders(self, tmp_path) -> None:
        """Two renders share an identical static section."""
        builder = self._builder(tmp_path)
        a = builder.render("echo a", 10).config_text
        b = builder.render("echo b", 10).config_text
        assert a != b
        assert a.partition("exec_bin {")[0] == b.partition("exec_bin {")[0]

    def test_static_config_rendered_once_across_renders(self, tmp_path) -> None:
        """Static policy rendering runs once; later renders reuse the cache."""
        builder = self._builder(tmp_path)
        with patch.object(
            builder, "_build_mount_lines", wraps=builder._build_mount_lines
        ) as spy:
            for i in range(3):
                builder.render(f"echo {i}", 10)
        assert spy.call_count == 1

    def test_concurrent_renders_render_static_once(self, tmp_path) -> None:
        """Concurrent first renders render the static policy exactly once."""
        builder = self._builder(tmp_path)
        barrier = threading.Barrier(8)

        def _render(i: int) -> str:
            barrier.wait()
            return builder.render(f"echo job{i}", 10).config_text

        with patch.object(
            builder, "_build_mount_lines", wraps=builder._build_mount_lines
        ) as spy:
            with ThreadPoolExecutor(max_workers=8) as pool:
                texts = list(pool.map(_render, range(8)))
        assert spy.call_count == 1
        assert all(f"echo job{i}" in t for i, t in enumerate(texts))

    def test_render_creates_no_file(self, tmp_path) -> None:
        """Rendering never opens or creates a file (no named launch artifact)."""
        builder = self._builder(tmp_path)
        builder.render("echo warm", 10)
        with patch("builtins.open", side_effect=AssertionError("open")), \
             patch("os.open", side_effect=AssertionError("os.open")):
            builder.render("echo hi", 10)
        assert not (tmp_path / "session").exists()


class TestNsjailLaunchArgv:
    """The launch argv references the config only via an inherited descriptor."""

    def _builder(self, tmp_path, cgroup: bool) -> NsjailConfigBuilder:
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=_make_policy(str(tmp_path)),
        )
        builder._cgroup_info = (
            {"available": True, "cgroupv2_mount": "/sys/fs/cgroup/u"}
            if cgroup else {"available": False, "cgroupv2_mount": None}
        )
        return builder

    def test_render_returns_launch(self, tmp_path) -> None:
        launch = self._builder(tmp_path, False).render("echo hi", 7)
        assert isinstance(launch, NsjailLaunch)
        assert "time_limit: 7" in launch.config_text
        assert 'cwd: "/tmp"' in launch.config_text

    def test_direct_argv_uses_proc_fd_path(self, tmp_path) -> None:
        launch = self._builder(tmp_path, False).render("echo", 5, shell_env={"A": "1"})
        assert launch.argv(7) == ["nsjail", "--config", "/proc/self/fd/7", "-E", "A=1"]

    def test_scope_argv_uses_same_proc_fd_path(self, tmp_path) -> None:
        with patch("nsjail_config.os.path.isdir", return_value=True):
            launch = self._builder(tmp_path, True).render("echo", 5)
        assert launch.argv(7) == [
            "systemd-run", "--user", "--scope", "--property=Delegate=yes",
            "nsjail", "--config", "/proc/self/fd/7",
        ]

    def test_negative_descriptor_rejected(self, tmp_path) -> None:
        launch = self._builder(tmp_path, False).render("echo", 5)
        with pytest.raises(ValueError):
            launch.argv(-1)

class TestCgroup2Detection:
    """Tests for _is_cgroup2_mounted() — statfs and /proc/filesystems fallback."""

    def test_statfs_detects_cgroup2(self) -> None:
        """When os.statfs is available and f_type matches, returns True."""
        from nsjail_config import CGROUP2_SUPER_MAGIC

        class FakeStatResult:
            f_type = CGROUP2_SUPER_MAGIC

        with patch("nsjail_config.os.statfs", return_value=FakeStatResult(), create=True):
            assert NsjailConfigBuilder._is_cgroup2_mounted() is True

    def test_statfs_rejects_non_cgroup2(self) -> None:
        """When os.statfs returns a different magic number, returns False."""
        class FakeStatResult:
            f_type = 0x73717368  # squashfs magic, not cgroup2

        with patch("nsjail_config.os.statfs", return_value=FakeStatResult(), create=True):
            assert NsjailConfigBuilder._is_cgroup2_mounted() is False

    def test_statfs_oserror_returns_false(self) -> None:
        """When os.statfs raises OSError, returns False."""
        with patch("nsjail_config.os.statfs", side_effect=OSError("nope"), create=True):
            assert NsjailConfigBuilder._is_cgroup2_mounted() is False

    def test_proc_filesystems_fallback_detects_cgroup2(self) -> None:
        """When os.statfs is missing, /proc/filesystems fallback detects cgroup2."""
        proc_content = (
            "nodev\tdevtmpfs\n"
            "nodev\tproc\n"
            "nodev\tcgroup2\n"
            "nodev\ttmpfs\n"
        )
        # Remove os.statfs to simulate a Python build without it
        with patch("nsjail_config.os.statfs", None, create=True), \
             patch("builtins.open", mock_open(read_data=proc_content)):
            assert NsjailConfigBuilder._is_cgroup2_mounted() is True

    def test_proc_filesystems_fallback_rejects_no_cgroup2(self) -> None:
        """When /proc/filesystems has no cgroup2 entry, returns False."""
        proc_content = "nodev\tdevtmpfs\nnodev\tproc\nnodev\ttmpfs\n"
        with patch("nsjail_config.os.statfs", None, create=True), \
             patch("builtins.open", mock_open(read_data=proc_content)):
            assert NsjailConfigBuilder._is_cgroup2_mounted() is False

    def test_proc_filesystems_fallback_oserror_returns_false(self) -> None:
        """When /proc/filesystems can't be read, returns False."""
        with patch("nsjail_config.os.statfs", None, create=True), \
             patch("builtins.open", side_effect=OSError("nope")):
            assert NsjailConfigBuilder._is_cgroup2_mounted() is False


class TestCaCertDetection:
    """Tests for CA certificate detection and env var injection."""

    def test_allow_net_true_injects_mount_and_envars(self, tmp_path: str) -> None:
        """allow_net=True with detected CA certs adds mount + SSL_CERT_* envars."""
        policy = _make_policy(str(tmp_path))
        with tempfile.TemporaryDirectory() as capath, \
             tempfile.NamedTemporaryFile(suffix=".crt") as cafile_fh:
            cafile = cafile_fh.name
            builder = NsjailConfigBuilder(
                session_tmpdir=str(tmp_path / "session"),
                tmp_dir="/tmp/test-tmpdir",
                path_policy=policy,
                allow_net=True,
            )
            with patch.object(
                builder, "_detect_ca_certs", return_value=(cafile, capath),
            ):
                cfg_path, _ = _build(builder, "ls", timeout=30)
            try:
                with open(cfg_path) as f:
                    content = f.read()
                assert "# TLS cert env vars (allow_net=true)" in content
                assert f'envar: "SSL_CERT_FILE={cafile}"' in content
                assert f'envar: "SSL_CERT_DIR={capath}"' in content
                assert "# CA certificate store (read-only, allow_net=true)" in content
                assert f'src: {json.dumps(capath)}' in content
                assert f'dst: {json.dumps(capath)}' in content
                assert "rw: false" in content
            finally:
                os.unlink(cfg_path)

    def test_allow_net_false_skips_ca_certs(self, tmp_path: str) -> None:
        """allow_net=False does not inject SSL_CERT_* envars or CA cert mount."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=False,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "SSL_CERT_FILE" not in content
            assert "SSL_CERT_DIR" not in content
            assert "# CA certificate store" not in content
        finally:
            os.unlink(cfg_path)

    def test_allow_net_true_no_ca_certs_graceful(self, tmp_path: str) -> None:
        """allow_net=True with no detected CA certs still generates valid config."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=True,
        )
        with patch.object(builder, "_detect_ca_certs", return_value=(None, None)):
            cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "SSL_CERT_FILE" not in content
            assert "SSL_CERT_DIR" not in content
            assert "# CA certificate store" not in content
            assert "time_limit: 30" in content
        finally:
            os.unlink(cfg_path)

    def test_detect_ca_certs_debian(self, tmp_path: str) -> None:
        """Debian/Ubuntu layout returns ca-certificates.crt + certs dir."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )

        def mock_isdir(path: str) -> bool:
            return path in {"/etc/ssl/certs"}

        def mock_isfile(path: str) -> bool:
            return path == "/etc/ssl/certs/ca-certificates.crt"

        with patch("os.path.isdir", side_effect=mock_isdir), \
             patch("os.path.isfile", side_effect=mock_isfile):
            cafile, capath = builder._detect_ca_certs()
        assert cafile == "/etc/ssl/certs/ca-certificates.crt"
        assert capath == "/etc/ssl/certs"

    def test_detect_ca_certs_alpine(self, tmp_path: str) -> None:
        """Alpine layout returns cert.pem file with no capath."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )

        def mock_isfile(path: str) -> bool:
            return path == "/etc/ssl/cert.pem"

        with patch("os.path.isdir", return_value=False), \
             patch("os.path.isfile", side_effect=mock_isfile):
            cafile, capath = builder._detect_ca_certs()
        assert cafile == "/etc/ssl/cert.pem"
        assert capath is None

    def test_detect_ca_certs_fedora(self, tmp_path: str) -> None:
        """Fedora/RHEL layout returns ca-bundle.crt + certs dir."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )

        def mock_isdir(path: str) -> bool:
            return path in {"/etc/pki/tls/certs"}

        def mock_isfile(path: str) -> bool:
            return path == "/etc/pki/tls/certs/ca-bundle.crt"

        with patch("os.path.isdir", side_effect=mock_isdir), \
             patch("os.path.isfile", side_effect=mock_isfile):
            cafile, capath = builder._detect_ca_certs()
        assert cafile == "/etc/pki/tls/certs/ca-bundle.crt"
        assert capath == "/etc/pki/tls/certs"

    def test_detect_ca_certs_none_when_missing(self, tmp_path: str) -> None:
        """When no known CA layout exists, returns (None, None)."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir="/tmp/session",
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
        )
        with patch("os.path.isdir", return_value=False), \
             patch("os.path.isfile", return_value=False):
            cafile, capath = builder._detect_ca_certs()
        assert cafile is None
        assert capath is None


class TestDnsResolvConf:
    """Tests for /etc/resolv.conf injection when allow_net is true."""

    def test_allow_net_true_injects_resolv_conf(self, tmp_path: str) -> None:
        """allow_net=True injects a src_content mount for /etc/resolv.conf."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=True,
        )
        with patch.object(builder, "_detect_ca_certs", return_value=(None, None)):
            cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "# DNS resolution (allow_net=true)" in content
            assert 'dst: "/etc/resolv.conf"' in content
            assert "src_content:" in content
            assert "nameserver 8.8.8.8" in content
        finally:
            os.unlink(cfg_path)

    def test_allow_net_false_skips_resolv_conf(self, tmp_path: str) -> None:
        """allow_net=False does not inject a resolv.conf mount."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=False,
        )
        cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "/etc/resolv.conf" not in content
            assert "src_content:" not in content
        finally:
            os.unlink(cfg_path)

    def test_custom_dns_nameserver_used(self, tmp_path: str) -> None:
        """A custom dns_nameserver is written into the resolv.conf content."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=True,
            dns_nameserver="1.1.1.1",
        )
        with patch.object(builder, "_detect_ca_certs", return_value=(None, None)):
            cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            assert "nameserver 1.1.1.1" in content
            assert "nameserver 8.8.8.8" not in content
        finally:
            os.unlink(cfg_path)

    def test_resolv_conf_src_content_has_real_newline(self, tmp_path: str) -> None:
        """src_content value contains a real newline, not a literal backslash-n."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=True,
        )
        with patch.object(builder, "_detect_ca_certs", return_value=(None, None)):
            cfg_path, _ = _build(builder, "ls", timeout=30)
        try:
            with open(cfg_path) as f:
                content = f.read()
            # json.dumps("nameserver 8.8.8.8\n") => "nameserver 8.8.8.8\n"
            # The \n is the two-character JSON escape (backslash + n),
            # which nsjail's protobuf text parser interprets as a real
            # newline. A double-escaped \\n (literal backslash + n) would
            # be a bug.
            assert '"nameserver 8.8.8.8\\n"' in content, (
                "src_content must contain the JSON newline escape (\\n), not a literal backslash-n (\\\\n)"
            )
            assert '"nameserver 8.8.8.8\\\\n"' not in content
        finally:
            os.unlink(cfg_path)

    def test_dns_and_ca_certs_both_present_when_allow_net(self, tmp_path: str) -> None:
        """allow_net=True with detected CA certs produces both DNS and CA mounts."""
        policy = _make_policy(str(tmp_path))
        with tempfile.TemporaryDirectory() as capath, \
             tempfile.NamedTemporaryFile(suffix=".crt") as cafile_fh:
            cafile = cafile_fh.name
            builder = NsjailConfigBuilder(
                session_tmpdir=str(tmp_path / "session"),
                tmp_dir="/tmp/test-tmpdir",
                path_policy=policy,
                allow_net=True,
            )
            with patch.object(
                builder, "_detect_ca_certs", return_value=(cafile, capath),
            ):
                cfg_path, _ = _build(builder, "ls", timeout=30)
            try:
                with open(cfg_path) as f:
                    content = f.read()
                # DNS mount
                assert "# DNS resolution (allow_net=true)" in content
                assert 'dst: "/etc/resolv.conf"' in content
                # CA cert env vars + mount
                assert f'envar: "SSL_CERT_FILE={cafile}"' in content
                assert f'envar: "SSL_CERT_DIR={capath}"' in content
                assert "# CA certificate store (read-only, allow_net=true)" in content
            finally:
                os.unlink(cfg_path)

    def test_invalid_dns_nameserver_falls_back_to_default(self, tmp_path: str) -> None:
        """An invalid dns_nameserver falls back to 8.8.8.8 with a warning."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=True,
            dns_nameserver="not-an-ip",
        )
        assert builder.dns_nameserver == "8.8.8.8"

    def test_empty_dns_nameserver_falls_back_to_default(self, tmp_path: str) -> None:
        """An empty dns_nameserver falls back to 8.8.8.8."""
        policy = _make_policy(str(tmp_path))
        builder = NsjailConfigBuilder(
            session_tmpdir=str(tmp_path / "session"),
            tmp_dir="/tmp/test-tmpdir",
            path_policy=policy,
            allow_net=True,
            dns_nameserver="",
        )
        assert builder.dns_nameserver == "8.8.8.8"


class TestShellArtifactRelocation:
    """Tests for _finalize_shell_log artifact relocation to results_dir."""

    def _make_shell(self, results_dir: str, max_output: int = 50, vault_secrets=None):
        owner = MagicMock()
        owner._paths.results_dir = results_dir
        owner.max_output = max_output
        owner._vault_secrets = vault_secrets or []
        from builtin_tools.shell import ShellTools
        return ShellTools(owner)

    def _read_results_artifact(self, tmp_path: pathlib.Path, kept: str) -> str:
        """Find and read the relocated artifact file under results_dir."""
        results_dir = tmp_path / "results"
        candidates = list(results_dir.rglob("shell-*"))
        assert len(candidates) == 1, candidates
        return candidates[0].read_text()

    def test_artifact_relocated_to_results_trace_dir(self, tmp_path: str) -> None:
        """Oversized output is moved to results/<trace-id>/shell-<name>."""
        results_dir = str(tmp_path / "results")
        shell = self._make_shell(results_dir)
        session_log = tmp_path / "session_logs" / "conv" / "shell-test.log"
        session_log.parent.mkdir(parents=True)
        session_log.write_text("x" * 100)
        kept = shell._finalize_shell_log(
            None, str(session_log), 100, caller_tag="main r-deadbeef"
        )
        assert kept is not None
        assert kept.startswith(results_dir)
        assert "r-deadbeef" in kept
        assert "shell-" in os.path.basename(kept)
        assert not session_log.exists()
        assert os.path.exists(kept)

    def test_artifact_path_reported_in_result(self, tmp_path: str) -> None:
        """The relocated artifact path flows through full_log_path in the result."""
        results_dir = str(tmp_path / "results")
        shell = self._make_shell(results_dir)
        session_log = tmp_path / "session_logs" / "conv" / "shell-test.log"
        session_log.parent.mkdir(parents=True)
        session_log.write_text("x" * 100)
        kept = shell._finalize_shell_log(
            None, str(session_log), 100, caller_tag="main r-cafebabe"
        )
        assert kept is not None
        assert kept.startswith(results_dir)
        assert "r-cafebabe" in kept
        assert "file_read" not in kept

    def test_redaction_applied_to_relocated_artifact(self, tmp_path: str) -> None:
        """Vault secrets are redacted from the retained artifact."""
        results_dir = str(tmp_path / "results")
        shell = self._make_shell(results_dir, vault_secrets=["supersecret"])
        session_log = tmp_path / "session_logs" / "conv" / "shell-test.log"
        session_log.parent.mkdir(parents=True)
        session_log.write_text("prefix supersecret suffix\n")
        kept = shell._finalize_shell_log(None, str(session_log), 100)
        assert kept is not None
        text = self._read_results_artifact(tmp_path, kept)
        assert "supersecret" not in text
        assert "[REDACTED]" in text

    def test_results_dir_empty_fallback(self, tmp_path: str) -> None:
        """When results_dir is empty, the artifact stays in session_logs."""
        shell = self._make_shell(results_dir="", max_output=50)
        session_log = tmp_path / "session_logs" / "conv" / "shell-test.log"
        session_log.parent.mkdir(parents=True)
        session_log.write_text("x" * 100)
        kept = shell._finalize_shell_log(None, str(session_log), 100)
        assert kept == str(session_log)
        assert session_log.exists()

    def test_artifacts_persist_for_manual_cleanup(self, tmp_path: str) -> None:
        """Repeated finalize calls do not delete anything under results_dir."""
        results_dir = str(tmp_path / "results")
        shell = self._make_shell(results_dir)
        for i in range(3):
            session_log = tmp_path / "session_logs" / "conv" / f"shell-{i}.log"
            session_log.parent.mkdir(parents=True, exist_ok=True)
            session_log.write_text("x" * 100)
            shell._finalize_shell_log(None, str(session_log), 100, caller_tag="main")
        assert len(list((tmp_path / "results").rglob("shell-*"))) == 3

    def test_artifact_file_permissions_after_relocation(self, tmp_path: str) -> None:
        """Relocated artifact retains owner-only (0600) permissions."""
        if os.name == "nt":
            return
        import stat
        results_dir = str(tmp_path / "results")
        shell = self._make_shell(results_dir)
        session_log = tmp_path / "session_logs" / "conv" / "shell-test.log"
        session_log.parent.mkdir(parents=True)
        # Open with _open_shell_log to ensure the file is created with 0600.
        fh, log_path = shell._open_shell_log()
        assert log_path is not None
        try:
            fh.write("x" * 100)
        finally:
            fh.close()
        kept = shell._finalize_shell_log(None, log_path, 100)
        assert kept is not None
        mode = stat.S_IMODE(os.stat(kept).st_mode)
        assert mode == 0o600


class TestConfigHandoff:
    """Anonymous config descriptor creation (memfd mocked off-Linux)."""

    def _fake_memfd(self, tmp_path, calls):
        def _memfd_create(name: str, flags: int = 0) -> int:
            calls.append((name, flags))
            # Test-only stand-in for an anonymous memory file.
            return os.open(tmp_path / f"memfd-{len(calls)}", os.O_RDWR | os.O_CREAT, 0o600)
        return _memfd_create

    def test_descriptor_holds_complete_config(self, tmp_path) -> None:
        import nsjail_handoff

        calls: list = []
        text = "name: x\n" * 5000
        with patch.object(nsjail_handoff.os, "memfd_create",
                          self._fake_memfd(tmp_path, calls), create=True):
            fd = nsjail_handoff.open_config_fd(text)
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            data = b""
            while chunk := os.read(fd, 65536):
                data += chunk
            assert data.decode("utf-8") == text
        finally:
            os.close(fd)

    def test_descriptor_created_close_on_exec(self, tmp_path) -> None:
        import nsjail_handoff

        calls: list = []
        with patch.object(nsjail_handoff.os, "memfd_create",
                          self._fake_memfd(tmp_path, calls), create=True):
            os.close(nsjail_handoff.open_config_fd("x"))
        assert calls[0][1] & nsjail_handoff.MFD_CLOEXEC

    def test_unavailable_memfd_is_handoff_error(self) -> None:
        import nsjail_handoff

        with patch.object(nsjail_handoff.os, "memfd_create", None, create=True):
            with pytest.raises(nsjail_handoff.NsjailConfigHandoffError, match="anonymous"):
                nsjail_handoff.open_config_fd("x")

    def test_memfd_create_failure_is_handoff_error(self) -> None:
        import nsjail_handoff

        with patch.object(nsjail_handoff.os, "memfd_create",
                          side_effect=OSError(24, "Too many open files"), create=True):
            with pytest.raises(nsjail_handoff.NsjailConfigHandoffError):
                nsjail_handoff.open_config_fd("x")

    def test_partial_write_closes_descriptor(self, tmp_path) -> None:
        import nsjail_handoff

        calls: list = []
        closed: list = []
        real_close = os.close
        with patch.object(nsjail_handoff.os, "memfd_create",
                          self._fake_memfd(tmp_path, calls), create=True), \
             patch.object(nsjail_handoff.os, "write", side_effect=OSError(28, "ENOSPC")), \
             patch.object(nsjail_handoff.os, "close",
                          side_effect=lambda fd: (closed.append(fd), real_close(fd))):
            with pytest.raises(nsjail_handoff.NsjailConfigHandoffError):
                nsjail_handoff.open_config_fd("x")
        assert len(closed) == 1


class TestConfigDescriptorPlacement:
    """The config descriptor never occupies a stdio slot."""

    def test_low_descriptor_moved_atomically_close_on_exec(self, tmp_path) -> None:
        import nsjail_handoff

        real = os.open(tmp_path / "stand-in", os.O_RDWR | os.O_CREAT, 0o600)
        closed: list[int] = []
        seen: list[tuple[int, int]] = []

        def _dupfd(fd: int, cmd: int, arg: int = 0) -> int:
            seen.append((cmd, arg))
            return os.dup(real)

        with patch.object(nsjail_handoff.os, "memfd_create", lambda *_a: 0, create=True), \
             patch.object(nsjail_handoff.os, "write", side_effect=lambda fd, d: len(d)), \
             patch.object(nsjail_handoff.os, "close", side_effect=closed.append), \
             patch.object(nsjail_handoff.os, "set_inheritable",
                          side_effect=AssertionError("non-atomic")), \
             patch.object(nsjail_handoff.fcntl, "fcntl", side_effect=_dupfd):
            fd = nsjail_handoff.open_config_fd("x")
        try:
            assert fd >= 3
            assert seen == [(nsjail_handoff.F_DUPFD_CLOEXEC, 3)]
            assert closed == [0]
        finally:
            os.close(fd)
            os.close(real)

    def test_relocation_failure_closes_original_once(self) -> None:
        import nsjail_handoff

        closed: list[int] = []
        with patch.object(nsjail_handoff.os, "memfd_create", lambda *_a: 1, create=True), \
             patch.object(nsjail_handoff.os, "close", side_effect=closed.append), \
             patch.object(nsjail_handoff.fcntl, "fcntl", side_effect=OSError(24, "EMFILE")):
            with pytest.raises(nsjail_handoff.NsjailConfigHandoffError):
                nsjail_handoff.open_config_fd("x")
        assert closed == [1]

    def test_relocation_closes_duplicate_if_original_close_fails(self) -> None:
        import nsjail_handoff

        with patch.object(nsjail_handoff.os, "memfd_create", return_value=1, create=True), \
             patch.object(nsjail_handoff.os, "close", side_effect=[OSError("close failed"), None]) as close, \
             patch.object(nsjail_handoff.fcntl, "fcntl", return_value=9):
            with pytest.raises(nsjail_handoff.NsjailConfigHandoffError):
                nsjail_handoff.open_config_fd("x")
        assert [entry.args for entry in close.call_args_list] == [(1,), (9,)]

    def test_dupfd_cloexec_constant_is_linux_value(self) -> None:
        import fcntl as _fcntl

        import nsjail_handoff

        assert nsjail_handoff.F_DUPFD_CLOEXEC == getattr(_fcntl, "F_DUPFD_CLOEXEC", 1030)

    def test_descriptor_above_stdio_kept(self, tmp_path) -> None:
        import nsjail_handoff

        real = os.open(tmp_path / "stand-in", os.O_RDWR | os.O_CREAT, 0o600)
        with patch.object(nsjail_handoff.os, "memfd_create", lambda *_a: real, create=True), \
             patch.object(nsjail_handoff.fcntl, "fcntl",
                          side_effect=AssertionError("no dup needed")):
            assert nsjail_handoff.open_config_fd("x") == real
        os.close(real)

    def test_no_filesystem_fallback_without_memfd(self, tmp_path) -> None:
        """Off-Linux the handoff refuses; it never creates any temp file."""
        import nsjail_handoff

        with patch.object(nsjail_handoff.os, "memfd_create", None, create=True), \
             patch("tempfile.mkstemp", side_effect=AssertionError("mkstemp")), \
             patch("tempfile.TemporaryFile", side_effect=AssertionError("TemporaryFile")), \
             patch("os.open", side_effect=AssertionError("os.open")):
            with pytest.raises(nsjail_handoff.NsjailConfigHandoffError):
                nsjail_handoff.open_config_fd("x")


# Upstream nsjail stderr shapes (logs.cc logMsg: "[L][time][pid] fn():line msg",
# INFO without pid/fn).  2.9 uses __PRETTY_FUNCTION__ and '%s' quoting;
# 3.6 uses QC() == std::quoted(path, '\'').
_CFG = "/proc/self/fd/7"
_T = "[2026-12-04T10:00:00+0000]"
_FATAL_29 = (
    f"[F]{_T}[42] std::unique_ptr<nsjconf_t> cmdline::parseArgs(int, char**)():489 "
    f"Couldn't parse configuration from '{_CFG}' file"
)
_FATAL_36 = (
    f"[F]{_T}[42] std::unique_ptr<nsj_t> cmdline::parseArgs(int, char**)():500 "
    f"Couldn't parse configuration from '{_CFG}' file"
)
_SEQ_29 = [
    f"[W]{_T}[42] void config::LogHandler(...)():291 config.cc: '1:1: Expected identifier'",
    f"[W]{_T}[42] bool config::parseFile(nsjconf_t*, const char*)():312 "
    f"Couldn't parse file '{_CFG}' from Text into ProtoBuf",
    _FATAL_29,
]
_SEQ_36 = [
    f"[W]{_T}[42] bool util::readFromFileToStr(...)():100 Couldn't open file '{_CFG}': "
    "No such file or directory",
    f"[E]{_T}[42] bool config::parseFile(nsj_t*, const char*)():170 "
    f"Couldn't read config file '{_CFG}'",
    _FATAL_36,
]


def _feed(lines: list[str], *, chunk: int = 0) -> "object":
    import nsjail_handoff

    tracker = nsjail_handoff.ConfigLoadTracker(_CFG)
    text = "".join(line + "\n" for line in lines)
    if chunk:
        for i in range(0, len(text), chunk):
            tracker.feed(text[i:i + chunk])
    else:
        tracker.feed(text)
    return tracker


class TestConfigLoadTracker:
    """Streaming startup state for nsjail's own config-load diagnostics."""

    def test_29_warnings_then_fatal_detected(self) -> None:
        assert _feed(_SEQ_29).config_load_failed is True

    def test_36_warning_error_then_fatal_detected(self) -> None:
        assert _feed(_SEQ_36).config_load_failed is True

    def test_split_across_chunks_detected(self) -> None:
        assert _feed(_SEQ_36, chunk=7).config_load_failed is True

    def test_scope_preamble_tolerated(self) -> None:
        lines = ["Running scope as unit: run-r1234.scope", *_SEQ_36]
        assert _feed(lines).config_load_failed is True

    def test_startup_latch_ignores_later_lines(self) -> None:
        lines = [f"[I]{_T} Mode: STANDALONE_ONCE", _FATAL_36]
        tracker = _feed(lines)
        assert tracker.started is True
        assert tracker.config_load_failed is False

    def test_other_descriptor_not_matched(self) -> None:
        line = _FATAL_36.replace(f"'{_CFG}'", "'/proc/self/fd/70'")
        assert _feed([line]).config_load_failed is False

    def test_unrelated_fatal_not_matched(self) -> None:
        line = f"[F]{_T}[42] int main(int, char**)():359 Couldn't prepare sandboxing policy"
        assert _feed([line]).config_load_failed is False

    def test_unterminated_fatal_not_matched(self) -> None:
        import nsjail_handoff

        tracker = nsjail_handoff.ConfigLoadTracker(_CFG)
        tracker.feed(_FATAL_36)
        assert tracker.config_load_failed is False

    def test_oversized_line_does_not_hide_following_diagnostic(self) -> None:
        import nsjail_handoff

        tracker = nsjail_handoff.ConfigLoadTracker(_CFG)
        tracker.feed("x" * (nsjail_handoff.ConfigLoadTracker.MAX_LINE + 1))
        tracker.feed(_FATAL_36 + "\n" + _FATAL_36 + "\n")
        assert tracker.config_load_failed is True

    def test_tty_colour_codes_not_matched(self) -> None:
        assert _feed(["\033[7;35m" + _FATAL_36 + "\033[0m"]).config_load_failed is False


def test_nsjail_launch_repr_hides_config_and_env() -> None:
    """repr() of a launch omits config text and env flags, keeps the mode."""
    launch = NsjailLaunch(
        config_text="name: confidential-policy\n",
        env_flags=("API_TOKEN=env-secret",),
        use_scope=True,
    )
    text = repr(launch)
    assert "confidential-policy" not in text
    assert "env-secret" not in text
    assert "config_text" not in text and "env_flags" not in text
    assert "use_scope=True" in text
