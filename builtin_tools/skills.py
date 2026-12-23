"""Phase-1 dispatch handler for the ``skill_load`` built-in.

Dispatch only resolves an exact :class:`~skill_registry.SkillRegistry` name. It
performs no path-policy check, no confirmation and no file read: an unknown,
empty or non-string ID is refused with the available IDs, and a known ID is
returned as a ``deferred`` outcome that the ReAct loop resolves before the
next model request (design D1).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Optional

from builtin_tools.files import _expand_skill_paths
from outcome_utils import with_execution

if TYPE_CHECKING:
    from skill_registry import SkillRegistry

# Outcome key marking a deferred skill_load (distinct from requires_confirmation).
SKILL_LOAD_PENDING_KEY = "skill_load_pending"
# Outcome key marking a complete full-load result (the only activation source).
SKILL_LOAD_FULL_KEY = "skill_load_full"
# Outcome key marking a SHORT "already active" answer (progress wording only).
SKILL_LOAD_SHORT_KEY = "skill_load_short"
# Staged-argument key carrying the canonical SKILL.md path that was authorized.
CHECKED_PATH_KEY = "_checked_path"
# Staged-argument key carrying that file's (st_dev, st_ino) at authorization time.
CHECKED_FILE_KEY = "_checked_file"


def file_identity(path: str) -> Optional[tuple[int, int]]:
    """Return ``(st_dev, st_ino)`` of *path*, or ``None`` when it cannot be stat'ed."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino)
# Private outcome key: a sub-agent full load was denied (or timed out) by the operator.
SKILL_LOAD_DENIED_KEY = "_skill_load_denied"


def _refused(error: str) -> dict[str, Any]:
    """Return a refused skill_load outcome carrying *error*."""
    return with_execution(
        {"success": False, "output": "", "error": error, "exit_code": -1},
        "refused",
    )


def exec_skill_load(args: dict, registry: Optional["SkillRegistry"]) -> dict[str, Any]:
    """Resolve ``args["id"]`` by exact registry name without any I/O.

    Args:
        args: Tool arguments; ``id`` must be a string.
        registry: The skill registry, or ``None`` when no skills are wired.

    Returns:
        A refused outcome for an invalid or unknown ID, or a ``deferred``
        outcome naming the skill for a known ID.
    """
    skill_id = args.get("id")
    if not isinstance(skill_id, str):
        return _refused("Invalid argument: id must be a string skill id.")
    skill = registry.get(skill_id) if registry is not None and skill_id else None
    if skill is None:
        names = sorted(s.name for s in registry.all()) if registry is not None else []
        available = ", ".join(f"`{name}`" for name in names) or "(none)"
        return _refused(f"Unknown skill id `{skill_id}`. Available: {available}.")
    return with_execution(
        {"success": True, "output": "", SKILL_LOAD_PENDING_KEY: True, "skill_id": skill.name},
        "deferred",
    )


def is_skill_load_pending(result: object) -> bool:
    """Return whether *result* is a deferred skill_load outcome."""
    return isinstance(result, dict) and result.get(SKILL_LOAD_PENDING_KEY) is True


def activation_header(skill_id: str, call_id: str) -> str:
    """Return the unique activation header for a FULL result (design D4)."""
    return f"[skill {skill_id} activated · {call_id}]\n\n"


def full_load_description(skill_id: str, directory: str) -> str:
    """Return the confirmation description for a full load (design D8)."""
    return (
        f"Load skill `{skill_id}` from `{directory}`\n"
        f"📦 Scope: confirmation grants `{directory}` (all files under each) for this prompt; "
        "Till /reset grants them for the whole session."
    )


def _read_bound(checked_path: str, checked_file: Optional[tuple[int, int]]) -> str:
    """Read *checked_path* only if it still is the file that was authorized.

    Opens without following a final-component symlink and requires the opened
    file to be the one the path names now and the one identified at
    authorization. Raises ``OSError`` on any mismatch.
    """
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(checked_path, flags)
    try:
        opened, named = os.fstat(fd), os.stat(checked_path)
        if (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino) \
                or checked_file is None or (opened.st_dev, opened.st_ino) != tuple(checked_file) \
                or os.path.realpath(checked_path) != checked_path:
            raise OSError("skill file changed after authorization")
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as stream:
            fd = -1
            return stream.read()
    finally:
        if fd >= 0:
            os.close(fd)


def run_full_load(
    skill_id: str, call_id: str, registry: Optional["SkillRegistry"], checked_path: str,
    checked_file: Optional[tuple[int, int]],
) -> dict[str, Any]:
    """Read the registered SKILL.md in full and return the FULL result.

    Called only after authorization passed (directly or via confirmation) for
    *checked_path*, the canonical path that was authorized, whose file identity
    was *checked_file*. The read fails closed when that path is missing, no
    longer the skill's canonical path, or no longer names the same file. The whole file is read, with no size window,
    and skill-relative paths are rewritten against ``Skill.path``. A read
    failure is an executed but unsuccessful outcome, never an activation.
    """
    skill = registry.get(skill_id) if registry is not None else None
    if skill is None:
        return _refused(f"Unknown skill id `{skill_id}`.")
    if not checked_path or os.path.realpath(skill.skill_md_path) != checked_path:
        return _refused(f"Skill `{skill_id}` changed after authorization; call skill_load again.")
    try:
        body = _read_bound(checked_path, checked_file)
    except OSError as exc:
        return with_execution(
            {"success": False, "output": "", "error": f"Could not read skill `{skill_id}`: {exc}",
             "exit_code": 1},
            "executed",
        )
    # Skill-relative paths are rooted at the registry skill directory (SPR).
    body = _expand_skill_paths(body, skill.path)
    return with_execution(
        {"success": True, "output": activation_header(skill_id, call_id) + body, "error": "",
         "exit_code": 0, SKILL_LOAD_FULL_KEY: True},
        "executed",
    )
