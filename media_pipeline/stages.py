"""Stage contracts and artifact checkpoint validation."""

import hashlib
import json
import os
from pathlib import Path

STAGES = ("lint", "voice", "audio", "render", "qa", "queue_upload")


class NeedsReview(Exception):
    """A content check failed and requires human review."""


class StageSkipped(Exception):
    """A stage is blocked by an unavailable local capability."""


def is_link_or_junction(path: Path) -> bool:
    """Return True if path is a symbolic link or Windows junction."""
    if path.is_symlink():
        return True
    isjunction = getattr(os.path, "isjunction", None)
    return bool(isjunction and isjunction(path))


def assert_regular_subpath(root: Path, relative: Path) -> Path:
    """Ensure relative stays inside root without traversing any symlink or Windows junction."""
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Path must be relative and remain inside the target directory")
    if is_link_or_junction(root):
        raise ValueError(f"Refusing symlink or junction root: {root}")
    current = root
    for part in relative.parts:
        current = current / part
        if is_link_or_junction(current):
            raise ValueError(f"Refusing symlink or junction path component: {relative}")
    resolved_root = root.resolve()
    resolved_target = current.resolve()
    if resolved_target != resolved_root and resolved_root not in resolved_target.parents:
        raise ValueError(f"Resolved path escapes target root: {relative}")
    return current


def file_digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def artifact_manifest(project, artifacts):
    """Record the nonempty regular files produced by a completed stage."""
    result = {}
    for item in artifacts or ():
        relative = Path(item)
        path = assert_regular_subpath(project.directory, relative)
        if not path.is_file() or path.stat().st_size == 0:
            raise ValueError(f"Missing or empty artifact {relative}")
        result[relative.as_posix()] = file_digest(path)
    return json.dumps(result, sort_keys=True)


def checkpoint_valid(project, manifest):
    expected = json.loads(manifest)
    try:
        return json.loads(artifact_manifest(project, expected)) == expected
    except (OSError, ValueError):
        return False
