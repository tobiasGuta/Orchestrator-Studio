from __future__ import annotations

import asyncio
import hashlib
import os
import pathlib
import re
import stat
import tempfile
from contextlib import asynccontextmanager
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


# Only populate this from the original checkout, including after server restarts.
# Never discover Git configuration through the worker-controlled .git pointer.
_peer_dirs: dict[pathlib.Path, pathlib.Path] = {}


class GitFilterError(RuntimeError):
    """Studio cannot safely use this repository's conversion filters."""


# Match whole command strings, including the argument order installed by git-lfs.
_LFS_COMMANDS = {
    b"clean": {b"git-lfs clean -- %f"},
    b"smudge": {b"git-lfs smudge -- %f", b"git-lfs smudge --skip -- %f"},
    b"process": {b"git-lfs filter-process", b"git-lfs filter-process --skip"},
}


async def _check_filters(cwd: str, prefix: list[str]) -> None:
    # Re-read every scope, including conditional includes and duplicate entries,
    # with exactly the Git directory and worktree of the operation about to run.
    rc, out, err = await capture(
        [
            *prefix,
            "config",
            "--includes",
            "--null",
            "--get-regexp",
            r"^filter\..*\.(clean|smudge|process)$",
        ],
        cwd,
    )
    if rc == 1 and not out and not err:  # No matching keys.
        return
    if rc or err or not out.endswith(b"\0"):
        raise GitFilterError("Could not verify Git filters. Check the repository and Git configuration.")
    for entry in out[:-1].split(b"\0"):
        key, _, command = entry.partition(b"\n")
        operation = key.rsplit(b".", 1)[-1]
        if command not in _LFS_COMMANDS.get(operation, ()):
            raise GitFilterError(
                f"Refusing to run Git with unsupported filter {os.fsdecode(key)!r}. "
                "Only standard git-lfs filter commands are allowed."
            )


async def bind_peer(repo: str, path: str) -> None:
    root = pathlib.Path(path).absolute()
    rc, out, err = await _run_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if rc:
        raise RuntimeError(err)
    common = pathlib.Path(out.rstrip("\n"))
    for entry in (common / "worktrees").iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        try:
            backlink = (entry / "gitdir").read_bytes().rstrip(b"\n")
        except FileNotFoundError:
            continue
        target = pathlib.Path(os.fsdecode(backlink))
        if not target.is_absolute():
            target = pathlib.Path(os.path.abspath(entry / target))
        if target == root / ".git":
            _peer_dirs[root] = entry
            return
    raise RuntimeError("Task worktree is not registered in the original repository")


async def _git_bytes(cwd: str, command: str, *args: str) -> tuple[int, bytes, bytes]:
    root = pathlib.Path(cwd).absolute()
    cmd = [
        "git",
        "--no-replace-objects",
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "submodule.recurse=false",
    ]
    metadata = _peer_dirs.get(root)
    if metadata:
        if root.resolve(strict=True) != root or metadata.is_symlink() or not metadata.is_dir():
            raise RuntimeError("Task worktree or Git metadata changed")
        cmd.extend([f"--git-dir={metadata}", f"--work-tree={root}"])
    elif root.parent.name == ".orch-worktrees":
        raise RuntimeError("Unregistered task worktree")
    await _check_filters(cwd, cmd)
    cmd.append(command)
    if command in {"status", "diff"}:
        cmd.append("--ignore-submodules=all")
    if command == "diff":
        cmd.extend(["--no-ext-diff", "--no-textconv", "--text"])
    return await capture([*cmd, *args], cwd, timeout=120)


async def pending_paths(path: str, base_sha: str = "HEAD") -> tuple[list[str], list[str]]:
    rc, out, err = await _git_bytes(path, "diff", "--no-renames", "--name-only", "-z", base_sha, "--")
    if rc:
        raise RuntimeError(os.fsdecode(err))
    return [os.fsdecode(name) for name in out.split(b"\0") if name], await _untracked(path)


async def _run_git(cwd: str, *args: str) -> tuple[int, str, str]:
    rc, out, err = await _git_bytes(cwd, *args)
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

    rc, _, err = await _run_git(
        repo_root, "worktree", "add", "--no-checkout", "-b", branch_name, str(peer_dir), base_sha
    )
    if rc != 0:
        raise RuntimeError(f"Failed to create Git worktree at {peer_dir}: {err.strip()}")

    await _populate_checkout(repo_root, str(peer_dir))
    return WorktreeInfo(
        repo_root=repo_root,
        worktree_path=str(peer_dir),
        branch_name=branch_name,
        base_sha=base_sha,
        base_branch=base_branch,
    )


async def get_porcelain_status(worktree_path: str) -> list[str]:
    """Inspect dirty/untracked files using null-delimited git status --porcelain=v1 -z."""
    await _reject_gitlink_changes(worktree_path, "HEAD")
    rc, out, err = await _git_bytes(
        worktree_path, "status", "--porcelain=v1", "-z", "--untracked-files=all"
    )
    if rc:
        raise RuntimeError(err.decode(errors="replace"))
    if not out:
        return []
    return [entry.decode("utf-8", errors="replace") for entry in out.split(b"\x00") if entry]


def _reject_nested_repos(root: str) -> None:
    def fail(exc):
        raise exc

    for directory, dirs, files in os.walk(root, onerror=fail, followlinks=False):
        if directory == root:
            if ".git" in dirs:
                dirs.remove(".git")
            continue
        if any(name.casefold() == ".git" for name in dirs + files):
            raise RuntimeError(f"Refusing to stage nested Git repository in {directory}")


async def _reject_gitlink_changes(path: str, base: str) -> None:
    # status/diff deliberately skip submodules. Compare index metadata only so
    # staged or committed gitlinks cannot pass review as an empty change.
    rc, raw, err = await _git_bytes(
        path, "diff-index", "--cached", "--raw", "--no-renames", "--ignore-submodules=none", base, "--"
    )
    if rc:
        raise RuntimeError(os.fsdecode(err))
    if re.search(rb"^:(?:160000 |[0-7]{6} 160000 )", raw, re.MULTILINE):
        raise RuntimeError("Submodule changes require manual review outside Studio")


async def checkpoint_wip(worktree_path: str, message: str, base_sha: str = "HEAD") -> str | None:
    """Stage and commit any dirty/untracked files on the private worktree branch."""
    dirty = await get_porcelain_status(worktree_path)
    await asyncio.to_thread(_reject_nested_repos, worktree_path)
    if not dirty:
        if base_sha != "HEAD":
            await _reject_gitlink_changes(worktree_path, base_sha)
        rc, head_out, _ = await _run_git(worktree_path, "rev-parse", "HEAD")
        return head_out.strip() if rc == 0 else None

    rc, _, err = await _run_git(worktree_path, "add", "-A")
    if rc != 0:
        raise RuntimeError(f"git add -A failed during WIP checkpoint: {err.strip()}")

    await _reject_gitlink_changes(worktree_path, base_sha)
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
    rc, out, err = await _git_bytes(
        worktree_path, "ls-files", "--others", "--exclude-standard", "-z"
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
    rc, tracked, err = await _git_bytes(worktree_path, "diff", "--binary", "HEAD", "--")
    if rc:
        raise RuntimeError(os.fsdecode(err))
    names = await _untracked(worktree_path)
    return await asyncio.to_thread(_fingerprint, pathlib.Path(worktree_path), tracked, names)


async def get_unified_diff(worktree_path: str, base_sha: str, head: str | None = None) -> tuple[str, str]:
    """Return tracked changes and a bounded preview of untracked files."""
    if not pathlib.Path(worktree_path).exists():
        if head:
            raise RuntimeError("Reviewed worktree is missing")
        return ("", "")
    await _reject_gitlink_changes(worktree_path, base_sha)
    revisions = [base_sha, head] if head else [base_sha]
    rc, stat_out, err = await _run_git(worktree_path, "diff", "--stat", *revisions, "--")
    if rc:
        raise RuntimeError(err)
    # Git can still mark paths binary in --stat even when --text shows a full patch.
    if " | Bin " in stat_out:
        rc, names_out, err = await _run_git(worktree_path, "diff", "--name-status", *revisions, "--")
        if rc:
            raise RuntimeError(err)
        stat_out = "Git marked files as binary. Review the text diff below.\n" + names_out
    rc, diff_out, err = await _run_git(worktree_path, "diff", *revisions, "--")
    if rc:
        raise RuntimeError(err)
    if head:
        return stat_out.strip(), diff_out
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
        stat_out += (
            f"\nPreview incomplete. Inspect {len(names) - shown} omitted untracked files in the worktree."
        )
    return stat_out.strip(), diff_out


TEST_PATH = re.compile(r"(?:^|[./_-])(?:tests?|specs?)(?:[./_-]|$)|(?-i:Test|Spec)\.", re.IGNORECASE)
REVIEW_FILES = {
    ".gitattributes",
    "conftest.py",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "package.json",
    "tox.ini",
    "setup.cfg",
    "cargo.toml",
}


async def review_paths(worktree_path: str, base_sha: str) -> list[str]:
    tracked, new = await pending_paths(worktree_path, base_sha)
    return sorted(
        {
            name
            for name in tracked + new
            if TEST_PATH.search(name) or pathlib.Path(name).name.lower() in REVIEW_FILES
        }
    )


async def list_deleted_test_files(worktree_path: str, base_sha: str) -> list[str]:
    """Flag removed or renamed tests and obvious test disabling."""
    rc, out, err = await _run_git(worktree_path, "diff", "--no-renames", "--name-only", "-z", base_sha)
    if rc:
        raise RuntimeError(err)
    flagged = []
    for name in filter(None, out.split("\0")):
        if not TEST_PATH.search(name):
            continue
        path = pathlib.Path(worktree_path) / name
        if not path.is_file() or path.is_symlink() or not path.read_bytes().strip():
            flagged.append(name)
            continue
        rc, patch, err = await _run_git(worktree_path, "diff", "-U0", base_sha, "--", name)
        if rc:
            raise RuntimeError(err)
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
    base_sha: str = "HEAD",
    squash: bool = False,
) -> tuple[bool, str]:
    """Only merge a clean worktree on the expected branch."""
    if not worktree_path or not pathlib.Path(worktree_path).is_dir():
        return False, "The task worktree is missing"
    await bind_peer(repo_root, worktree_path)
    rc, branch, _ = await _run_git(worktree_path, "branch", "--show-current")
    if rc or branch.strip() != branch_name or await get_porcelain_status(worktree_path):
        return False, "Worktree branch or contents changed after verification"
    if expected_sha:
        rc, head, _ = await _run_git(worktree_path, "rev-parse", "HEAD")
        if rc or head.strip() != expected_sha:
            return False, "The worktree advanced after verification"
    await _reject_gitlink_changes(worktree_path, base_sha)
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
    rc, out, err = await _run_git(repo_root, "merge", *args)
    if rc != 0:
        return False, (err or out).strip()
    if squash:
        if await current_branch(repo_root) != base_branch:
            return False, "Branch changed during squash. Inspect the staged changes."
        rc, out, err = await _run_git(repo_root, "commit", "-m", f"Squash {branch_name}")
        if rc:
            return False, "Squash commit failed. Inspect the original index. " + (err or out).strip()
    return True, out.strip() or f"Merged {branch_name} successfully."


async def require_checkpoint(path: str, sha: str) -> None:
    rc, head, _ = await _run_git(path, "rev-parse", "HEAD")
    if rc or head.strip() != sha or await get_porcelain_status(path):
        raise RuntimeError("Task worktree changed since verification was requested")


async def _populate_checkout(repo: str, path: str) -> None:
    # A different branch or gitdir can activate additional conditional filters.
    # Check that configuration before Git materializes any files.
    await bind_peer(repo, path)
    rc, _, err = await _run_git(path, "read-tree", "-m", "-u", "HEAD")
    if rc:
        raise RuntimeError(f"Could not populate Git worktree: {err.strip()}")


@asynccontextmanager
async def verification_checkout(repo: str, sha: str):
    """Test exactly the reviewed commit, excluding ignored files and subsequent edits."""
    with tempfile.TemporaryDirectory(prefix="orch-verify-") as tmp:
        path = str(pathlib.Path(tmp).resolve() / "checkout")
        rc, _, err = await _run_git(repo, "worktree", "add", "--no-checkout", "--detach", path, sha)
        if rc:
            raise RuntimeError(err)
        try:
            await _populate_checkout(repo, path)
            yield path
        finally:
            _peer_dirs.pop(pathlib.Path(path), None)
            rc, _, err = await _run_git(repo, "worktree", "remove", "--force", path)
            if rc:
                raise RuntimeError(f"Could not remove verification checkout: {err}")
