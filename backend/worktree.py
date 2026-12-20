from __future__ import annotations

import asyncio
import hashlib
import os
import pathlib
import stat
import re
from dataclasses import dataclass

from .proc import capture


@dataclass
class WorktreeInfo:
    repo_root: str
    worktree_path: str
    branch_name: str
    base_sha: str
    base_branch: str


async def current_branch(repo: str) -> str:
    rc, ref, _ = await _run_git(repo, "symbolic-ref", "--quiet", "HEAD")
    return ref.strip().removeprefix("refs/heads/") if rc == 0 and ref.startswith("refs/heads/") else ""


async def pending_paths(path: str) -> tuple[list[str], list[str]]:
    rc, out, err = await capture(
        ["git", "diff", "--no-renames", "--name-only", "-z", "HEAD", "--"], path
    )
    if rc:
        raise RuntimeError(os.fsdecode(err))
    return [os.fsdecode(name) for name in out.split(b"\0") if name], await _untracked(path)


async def _run_git(cwd: str, *args: str) -> tuple[int, str, str]:
    rc, out, err = await capture(["git", *args], cwd, timeout=120)
    return (
        rc,
        out.decode("utf-8", errors="replace"),
        err.decode("utf-8", errors="replace"),
    )


async def get_repo_root(path: str) -> str:
    rc, out, err = await _run_git(path, "rev-parse", "--show-toplevel")
    if rc != 0:
        raise RuntimeError(f"Not a Git repository ({path}): {err.strip()}")
    return out.strip()


async def create_peer_worktree(repo_path: str, run_id: str) -> WorktreeInfo:
    """Create an isolated sibling Git worktree outside the main repository tree."""
    repo_root = await get_repo_root(repo_path)
    root_path = pathlib.Path(repo_root)
    base_branch = await current_branch(repo_root)

    rc, base_sha_out, err = await _run_git(repo_root, "rev-parse", "HEAD")
    if rc != 0:
        raise RuntimeError(f"Repository must have at least one commit: {err.strip()}")
    base_sha = base_sha_out.strip()

    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "-", run_id)
    branch_name = f"orch/{safe_id}"
    peer_dir = root_path.parent / ".orch-worktrees" / f"{root_path.name}-{safe_id}"
    peer_dir.parent.mkdir(parents=True, exist_ok=True)

    rc, _, err = await _run_git(repo_root, "worktree", "add", "-b", branch_name, str(peer_dir), base_sha)
    if rc != 0:
        raise RuntimeError(f"Failed to create Git worktree at {peer_dir}: {err.strip()}")

    return WorktreeInfo(
        repo_root=repo_root,
        worktree_path=str(peer_dir),
        branch_name=branch_name,
        base_sha=base_sha,
        base_branch=base_branch,
    )


async def get_porcelain_status(worktree_path: str) -> list[str]:
    """Inspect dirty/untracked files using null-delimited git status --porcelain=v1 -z."""
    rc, out, err = await capture(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all"], worktree_path
    )
    if rc:
        raise RuntimeError(err.decode(errors="replace"))
    if not out:
        return []
    return [entry.decode("utf-8", errors="replace") for entry in out.split(b"\x00") if entry]


async def checkpoint_wip(worktree_path: str, message: str) -> str | None:
    """Stage and commit any dirty/untracked files on the private worktree branch."""
    dirty = await get_porcelain_status(worktree_path)
    if not dirty:
        rc, head_out, _ = await _run_git(worktree_path, "rev-parse", "HEAD")
        return head_out.strip() if rc == 0 else None

    rc, _, err = await _run_git(worktree_path, "add", "-A")
    if rc != 0:
        raise RuntimeError(f"git add -A failed during WIP checkpoint: {err.strip()}")

    rc, _, err = await _run_git(
        worktree_path,
        "-c",
        "user.name=Orchestrator WIP",
        "-c",
        "user.email=orchestrator@localhost",
        "commit",
        "--no-verify",
        "-m",
        message,
    )
    if rc != 0:
        raise RuntimeError(f"git commit failed during WIP checkpoint: {err.strip()}")

    rc, sha_out, _ = await _run_git(worktree_path, "rev-parse", "HEAD")
    return sha_out.strip() if rc == 0 else None


MAX_UNTRACKED_PREVIEWS = 32
MAX_PREVIEW_BYTES = 2 * 1024 * 1024


async def _untracked(worktree_path: str) -> list[str]:
    rc, out, err = await capture(
        ["git", "ls-files", "--others", "--exclude-standard", "-z"], worktree_path
    )
    if rc:
        raise RuntimeError(os.fsdecode(err))
    return [os.fsdecode(name) for name in out.split(b"\0") if name]


def _fingerprint(root: pathlib.Path, tracked: bytes, names: list[str]) -> bytes | None:
    # A timestamp alone is not evidence of an edit. Bound the work and require
    # an agent message if the full untracked state cannot be compared.
    if len(names) > 512:
        return None
    digest = hashlib.sha256(tracked)
    remaining = 16 * 1024 * 1024
    for name in names:
        path = root / name
        try:
            info = path.lstat()
            remaining -= info.st_size
            if remaining < 0:
                return None
            if stat.S_ISLNK(info.st_mode):
                data = os.fsencode(os.readlink(path))
            elif stat.S_ISREG(info.st_mode):
                with path.open("rb") as stream:
                    data = stream.read(info.st_size + 1)
                if len(data) != info.st_size:
                    return None
            else:
                return None
        except OSError:
            return None
        digest.update(os.fsencode(name) + b"\0")
        digest.update(info.st_mode.to_bytes(4, "big"))
        digest.update(hashlib.sha256(data).digest())
    return digest.digest()


async def worktree_fingerprint(worktree_path: str) -> bytes | None:
    rc, tracked, err = await capture(
        ["git", "diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD", "--"], worktree_path
    )
    if rc:
        raise RuntimeError(os.fsdecode(err))
    names = await _untracked(worktree_path)
    return await asyncio.to_thread(_fingerprint, pathlib.Path(worktree_path), tracked, names)


async def get_unified_diff(worktree_path: str, base_sha: str) -> tuple[str, str]:
    """Return tracked changes and a bounded preview of untracked files."""
    if not pathlib.Path(worktree_path).exists():
        return ("", "")
    _, stat_out, _ = await _run_git(worktree_path, "diff", "--stat", base_sha)
    _, diff_out, _ = await _run_git(worktree_path, "diff", base_sha)
    names = await _untracked(worktree_path)
    remaining = MAX_PREVIEW_BYTES
    shown = 0
    for name in names[:MAX_UNTRACKED_PREVIEWS]:
        try:
            info = (pathlib.Path(worktree_path) / name).lstat()
        except OSError:
            continue
        if not (stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)) or info.st_size > remaining:
            continue
        rc, patch, _ = await _run_git(worktree_path, "diff", "--no-index", "--", "/dev/null", name)
        if rc != 1:
            continue
        remaining -= info.st_size
        shown += 1
        stat_out += f"\n  + {os.fsencode(name).decode(errors='replace')}"
        diff_out += patch
    if shown < len(names):
        stat_out += f"\nPreview incomplete. Inspect {len(names) - shown} omitted untracked files in the worktree."
    return stat_out.strip(), diff_out


async def list_deleted_test_files(worktree_path: str, base_sha: str) -> list[str]:
    """Flag removed or renamed tests and obvious test disabling."""
    rc, out, err = await _run_git(worktree_path, "diff", "--no-renames", "--name-only", "-z", base_sha)
    if rc:
        raise RuntimeError(err)
    flagged = []
    for name in filter(None, out.split("\0")):
        if not re.search(
            r"(?:^|[./_-])(?:tests?|specs?)(?:[./_-]|$)|(?-i:Test|Spec)\.", name, re.IGNORECASE
        ):
            continue
        path = pathlib.Path(worktree_path) / name
        if not path.is_file() or path.is_symlink() or not path.read_bytes().strip():
            flagged.append(name)
            continue
        _, patch, _ = await _run_git(worktree_path, "diff", "-U0", base_sha, "--", name)
        if re.search(
            r"^\+\s*(?:@pytest\.mark\.skip|pytest\.skip\(|@unittest\.skip)", patch, re.MULTILINE
        ):
            flagged.append(name)
    return flagged


async def reconcile_worktree(worktree_path: str, expected_sha: str | None) -> tuple[bool, str]:
    """Verify worktree exists and reconcile HEAD against expected WIP checkpoint SHA."""
    p = pathlib.Path(worktree_path)
    if not p.exists():
        return False, f"Worktree directory missing: {worktree_path}"
    rc, head_out, err = await _run_git(worktree_path, "rev-parse", "HEAD")
    if rc != 0:
        return False, f"Worktree Git metadata invalid: {err.strip()}"
    head = head_out.strip()
    dirty = await get_porcelain_status(worktree_path)
    if dirty:
        head = (
            await checkpoint_wip(worktree_path, "chore(orch): crash-recovery WIP checkpoint")
        ) or head
    if expected_sha and head != expected_sha:
        return True, f"Worktree reconciled at {head[:8]} (advanced from {expected_sha[:8]})"
    return True, f"Worktree clean at {head[:8]}"


async def merge_worktree_to_main(
    repo_root: str,
    branch_name: str,
    worktree_path: str,
    expected_sha: str | None = None,
    *,
    base_branch: str,
    squash: bool = False,
) -> tuple[bool, str]:
    """Only merge a clean worktree on the expected branch."""
    if not worktree_path or not pathlib.Path(worktree_path).is_dir():
        return False, "The task worktree is missing"
    rc, branch, _ = await _run_git(worktree_path, "branch", "--show-current")
    if rc or branch.strip() != branch_name or await get_porcelain_status(worktree_path):
        return False, "Worktree branch or contents changed after verification"
    if expected_sha:
        rc, head, _ = await _run_git(worktree_path, "rev-parse", "HEAD")
        if rc or head.strip() != expected_sha:
            return False, "The worktree advanced after verification"
    if await get_porcelain_status(repo_root):
        return False, "Clean the original checkout before merging"
    if not base_branch or await current_branch(repo_root) != base_branch:
        return (
            False,
            "Destination branch differs from launch or was not recorded. Check the original checkout.",
        )
    target = expected_sha or branch_name
    message = f"Merge {branch_name}"
    args = ["--squash", target] if squash else ["--no-ff", target, "-m", message]
    rc, out, err = await _run_git(repo_root, "--no-replace-objects", "merge", *args)
    if rc != 0:
        return False, (err or out).strip()
    if squash:
        if await current_branch(repo_root) != base_branch:
            return False, "Branch changed during squash. Inspect the staged changes."
        rc, out, err = await _run_git(repo_root, "commit", "-m", f"Squash {branch_name}")
        if rc:
            return False, "Squash commit failed. Inspect the original index. " + (err or out).strip()
    return True, out.strip() or f"Merged {branch_name} successfully."
