from __future__ import annotations

import pathlib
import re
from dataclasses import dataclass

from .proc import capture


@dataclass
class WorktreeInfo:
    repo_root: str
    worktree_path: str
    branch_name: str
    base_sha: str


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
    )


async def get_porcelain_status(worktree_path: str) -> list[str]:
    """Inspect dirty/untracked files using null-delimited git status --porcelain=v1 -z."""
    rc, out, err = await capture(["git", "status", "--porcelain=v1", "-z"], worktree_path)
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


async def get_unified_diff(worktree_path: str, base_sha: str) -> tuple[str, str]:
    """Return (stat_summary, unified_diff) comparing base_sha against current worktree state."""
    if not pathlib.Path(worktree_path).exists():
        return ("", "")
    _, stat_out, _ = await _run_git(worktree_path, "diff", "--stat", base_sha)
    _, diff_out, _ = await _run_git(worktree_path, "diff", base_sha)
    _, paths, _ = await _run_git(worktree_path, "ls-files", "--others", "--exclude-standard", "-z")
    for name in filter(None, paths.split("\0")):
        stat_out += f"\n  + {name}"
        _, patch, _ = await _run_git(worktree_path, "diff", "--no-index", "--", "/dev/null", name)
        diff_out += patch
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
    repo_root: str, branch_name: str, worktree_path: str, expected_sha: str | None = None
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
    rc, out, err = await _run_git(
        repo_root, "merge", "--no-ff", expected_sha or branch_name, "-m", f"Merge {branch_name}"
    )
    if rc != 0:
        return False, (err or out).strip()
    return True, out.strip() or f"Merged {branch_name} successfully."
