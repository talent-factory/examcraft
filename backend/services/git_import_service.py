"""Git import: validate a public GitHub repository URL and list its file tree.

EXAMCRAFT-274 (first step of the "upload via Git repo" series). Nothing is
persisted here: the repository is cloned shallowly into a temporary directory,
its file tree is read and the directory is removed again, on success and on
every failure path alike.

Security model — the clone target is attacker-controlled input, so:

* only ``https://github.com/<owner>/<repo>`` is accepted (no userinfo, port,
  query or fragment); the clone URL is rebuilt from the parsed parts, never
  taken verbatim from the request;
* the host is resolved before cloning and rejected unless every address is
  public (best-effort guard against an internal resolver override);
* git runs with hooks disabled, symlinks off, redirects off, only the https
  protocol, no credential prompts and no system/global config;
* the clone uses ``--no-checkout`` and the tree is read with ``git ls-tree``,
  so no working tree is ever written; symlinks and submodules are skipped;
* concurrent clones are capped process-wide;
* clone size, file count, per-file size and wall-clock time are capped, all
  configurable via environment variables.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import shutil
import signal
import threading
import socket
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

ALLOWED_HOST = "github.com"

_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")

# Pre-selected in the tree: course documents and common source files.
DOCUMENT_EXTENSIONS = frozenset({".pdf", ".doc", ".docx", ".txt", ".md", ".rst"})
CODE_EXTENSIONS = frozenset(
    {
        ".py",
        ".ipynb",
        ".java",
        ".kt",
        ".js",
        ".jsx",
        ".ts",
        ".tsx",
        ".c",
        ".h",
        ".cpp",
        ".hpp",
        ".cs",
        ".go",
        ".rs",
        ".rb",
        ".php",
        ".sql",
        ".sh",
        ".html",
        ".css",
        ".json",
        ".yml",
        ".yaml",
        ".toml",
    }
)
PRESELECT_EXTENSIONS = DOCUMENT_EXTENSIONS | CODE_EXTENSIONS


class GitImportError(Exception):
    """Failure with a stable code that doubles as the locale key."""

    def __init__(self, code: str, **params: object) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


def _env_int(name: str, default: int) -> int:
    """Positive int from the environment; bad values fall back with a warning."""
    raw = os.getenv(name)
    try:
        value = int(raw) if raw else default
    except ValueError:
        logger.warning("Invalid %s=%r, using %d", name, raw, default)
        return default
    return value if value > 0 else default


@dataclass(frozen=True)
class GitImportLimits:
    max_clone_bytes: int
    max_files: int
    max_file_bytes: int
    timeout_seconds: int

    @classmethod
    def from_env(cls) -> "GitImportLimits":
        return cls(
            max_clone_bytes=_env_int("GIT_IMPORT_MAX_CLONE_MB", 100) * 1024 * 1024,
            max_files=_env_int("GIT_IMPORT_MAX_FILES", 2000),
            max_file_bytes=_env_int("GIT_IMPORT_MAX_FILE_MB", 10) * 1024 * 1024,
            timeout_seconds=_env_int("GIT_IMPORT_TIMEOUT_SECONDS", 60),
        )


@dataclass(frozen=True)
class GitFileEntry:
    path: str
    size: int
    selected: bool
    too_large: bool


@dataclass(frozen=True)
class GitRepoTree:
    owner: str
    repo: str
    files: list[GitFileEntry]
    total_files: int
    max_file_bytes: int


def parse_github_url(url: str) -> tuple[str, str]:
    """Return ``(owner, repo)`` for a public-looking GitHub repository URL."""
    raw = (url or "").strip()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise GitImportError("documents_git_url_invalid")
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise GitImportError("documents_git_url_invalid")
    if parts.hostname.lower() != ALLOWED_HOST:
        raise GitImportError("documents_git_host_not_allowed")
    if parts.username or parts.password or port or parts.query or parts.fragment:
        raise GitImportError("documents_git_url_invalid")

    segments = [s for s in parts.path.split("/") if s]
    if len(segments) < 2:
        raise GitImportError("documents_git_url_invalid")
    owner, repo = segments[0], segments[1]
    if len(segments) > 2 and segments[2] not in {"tree", "blob"}:
        raise GitImportError("documents_git_url_invalid")
    repo = repo[:-4] if repo.endswith(".git") else repo
    if (
        not _OWNER_RE.match(owner)
        or not _REPO_RE.match(repo)
        or repo in {".", ".."}
        or owner.endswith("-")
    ):
        raise GitImportError("documents_git_url_invalid")
    return owner, repo


def _assert_public_host() -> None:
    """Reject the clone if github.com resolves to a non-public address.

    Best-effort pre-check: git resolves the host again itself, so this is not
    a complete DNS-rebinding defence. The URL is pinned to github.com over
    https with redirects disabled, which is the primary control.
    """
    try:
        infos = socket.getaddrinfo(ALLOWED_HOST, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        logger.warning("git import: cannot resolve %s: %s", ALLOWED_HOST, exc)
        raise GitImportError("documents_git_clone_failed")
    for info in infos:
        raw = str(info[4][0]).split("%", 1)[0]  # drop IPv6 scope id
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            logger.warning("git import: unparsable address %r", info[4][0])
            raise GitImportError("documents_git_host_not_allowed")
        if not addr.is_global:
            logger.warning(
                "git import: %s resolved to non-public %s", ALLOWED_HOST, addr
            )
            raise GitImportError("documents_git_host_not_allowed")


def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(root, name)).st_size
            except OSError:
                continue
    return total


def _git_env(home: str) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": home,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ALLOW_PROTOCOL": "https",
        "GIT_LFS_SKIP_SMUDGE": "1",
        "LC_ALL": "C",
    }


_GIT_SAFE_CONFIG = [
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.symlinks=false",
    "-c",
    "http.followRedirects=false",
    "-c",
    "protocol.allow=never",
    "-c",
    "protocol.https.allow=always",
    "-c",
    "core.fsmonitor=false",
]

_UNAVAILABLE_MARKERS = (
    "repository not found",
    "could not read username",
    "authentication failed",
    "terminal prompts disabled",
)

# Concurrent clones are bounded process-wide: each one holds a worker thread
# and up to ``max_clone_bytes`` of disk for up to ``timeout_seconds``.
_SLOTS = threading.BoundedSemaphore(_env_int("GIT_IMPORT_MAX_CONCURRENT", 2))


def _kill_group(proc: subprocess.Popen) -> None:
    """Kill git and its ``git-remote-https`` child (own process group)."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


def _clone(
    owner: str, repo: str, dest: Path, home: str, limits: GitImportLimits
) -> None:
    """Shallow clone without checkout: only the object database is written, so
    a repo cannot expand into a huge working tree. The tree is read from the
    objects with ``git ls-tree`` afterwards."""
    cmd = [
        "git",
        *_GIT_SAFE_CONFIG,
        "clone",
        "--depth=1",
        "--single-branch",
        "--no-tags",
        "--no-checkout",
        "--no-recurse-submodules",
        "--quiet",
        f"https://{ALLOWED_HOST}/{owner}/{repo}.git",
        str(dest),
    ]
    err_path = Path(home) / "clone.stderr"
    try:
        with open(err_path, "wb") as err_file:
            proc = subprocess.Popen(
                cmd,
                env=_git_env(home),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err_file,
                start_new_session=True,
            )
    except FileNotFoundError:
        logger.error("git import: git executable not found")
        raise GitImportError("documents_git_unavailable")
    except OSError:
        logger.exception("git import: cannot start git")
        raise GitImportError("documents_git_clone_failed")

    deadline = time.monotonic() + limits.timeout_seconds
    try:
        while proc.poll() is None:
            if time.monotonic() > deadline:
                raise GitImportError(
                    "documents_git_timeout", seconds=limits.timeout_seconds
                )
            if dest.exists() and _dir_size(dest) > limits.max_clone_bytes:
                raise GitImportError(
                    "documents_git_repo_too_large",
                    limit_mb=limits.max_clone_bytes // (1024 * 1024),
                )
            time.sleep(0.2)
    finally:
        if proc.poll() is None:
            _kill_group(proc)
        proc.wait()

    if proc.returncode != 0:
        try:
            stderr = err_path.read_text(errors="replace")
        except OSError:
            stderr = ""
        lowered = stderr.lower()
        if any(marker in lowered for marker in _UNAVAILABLE_MARKERS):
            # Private and non-existent repos look the same; expected case.
            logger.info("git import: %s/%s unavailable", owner, repo)
            raise GitImportError("documents_git_repo_unavailable")
        # Don't leak git's raw output to the client; keep it for operators.
        logger.warning(
            "git import: clone of %s/%s failed (rc=%s): %s",
            owner,
            repo,
            proc.returncode,
            stderr[:500],
        )
        raise GitImportError("documents_git_clone_failed")

    if _dir_size(dest) > limits.max_clone_bytes:
        raise GitImportError(
            "documents_git_repo_too_large",
            limit_mb=limits.max_clone_bytes // (1024 * 1024),
        )


def _parse_record(record: bytes, limits: GitImportLimits) -> GitFileEntry | None:
    """One ``ls-tree -l -z`` record, or None for non-files / bad entries."""
    if not record:
        return None
    meta, _, raw_path = record.partition(b"\t")
    fields = meta.split()
    if len(fields) < 4 or fields[1] != b"blob" or fields[0] == b"120000":
        return None
    try:
        path = raw_path.decode("utf-8")
        size = int(fields[3])
    except (UnicodeDecodeError, ValueError):
        logger.info("git import: skipped entry with undecodable path/size")
        return None
    too_large = size > limits.max_file_bytes
    ext = os.path.splitext(path)[1].lower()
    return GitFileEntry(
        path=path,
        size=size,
        selected=(ext in PRESELECT_EXTENSIONS) and not too_large,
        too_large=too_large,
    )


def _list_tree(
    dest: Path, home: str, limits: GitImportLimits, timeout: float | None = None
) -> list[GitFileEntry]:
    """Read regular files of ``HEAD`` via ``git ls-tree`` (no checkout).

    ``timeout`` is the time left of the request's shared budget; it defaults
    to ``limits.timeout_seconds``.

    Symlinks (mode 120000) and submodules (160000) are skipped.
    """
    # Stream the output: a "tree bomb" (many identical subtrees) has a tiny
    # pack but an enormous ls-tree listing, so never buffer it unbounded.
    err_path = Path(home) / "ls-tree.stderr"
    try:
        with open(err_path, "wb") as err_file:
            proc = subprocess.Popen(
                ["git", *_GIT_SAFE_CONFIG, "ls-tree", "-r", "-l", "-z", "HEAD"],
                cwd=dest,
                env=_git_env(home),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=err_file,
                start_new_session=True,
            )
    except OSError:
        logger.exception("git import: ls-tree could not run")
        raise GitImportError("documents_git_clone_failed")

    timed_out = threading.Event()

    def _on_timeout() -> None:
        timed_out.set()
        _kill_group(proc)

    timer = threading.Timer(
        limits.timeout_seconds if timeout is None else timeout, _on_timeout
    )
    timer.start()
    entries: list[GitFileEntry] = []
    seen = 0  # every record, also skipped ones, counts against the cap
    max_records = limits.max_files * 4
    pending = b""
    completed = False  # reached EOF: git is exiting on its own, don't kill it
    try:
        assert proc.stdout is not None
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                completed = True
                break
            pending += chunk
            *records, pending = pending.split(b"\0")
            if len(pending) > 8192:  # no single record is this long
                raise GitImportError(
                    "documents_git_too_many_files", limit=limits.max_files
                )
            for record in records:
                seen += 1
                if seen > max_records:
                    raise GitImportError(
                        "documents_git_too_many_files", limit=limits.max_files
                    )
                entry = _parse_record(record, limits)
                if entry is None:
                    continue
                if len(entries) >= limits.max_files:
                    raise GitImportError(
                        "documents_git_too_many_files", limit=limits.max_files
                    )
                entries.append(entry)
        if proc.stdout:
            proc.stdout.close()
        try:
            proc.wait(timeout=10)  # EOF arrives slightly before git exits
        except subprocess.TimeoutExpired:
            _kill_group(proc)
            proc.wait()
    finally:
        timer.cancel()
        if not completed and proc.poll() is None:
            _kill_group(proc)
        if proc.stdout and not proc.stdout.closed:
            proc.stdout.close()
        proc.wait()
    if timed_out.is_set():
        raise GitImportError("documents_git_timeout", seconds=limits.timeout_seconds)
    if proc.returncode != 0:
        try:
            stderr = err_path.read_text(errors="replace")
        except OSError:
            stderr = ""
        if proc.returncode == 128 and "not a valid object name" in stderr.lower():
            return []  # empty repository: no HEAD commit
        logger.warning(
            "git import: ls-tree failed (rc=%s): %s", proc.returncode, stderr[:500]
        )
        raise GitImportError("documents_git_clone_failed")

    entries.sort(key=lambda e: e.path)
    return entries


def _log_rmtree_error(func, path, exc_info) -> None:  # noqa: ANN001
    logger.warning("git import: could not remove %s: %s", path, exc_info[1])


@dataclass(frozen=True)
class RepoWorkspace:
    """A shallow clone that lives only inside :func:`open_repo`."""

    owner: str
    repo: str
    dest: Path
    home: str
    files: list[GitFileEntry]
    limits: GitImportLimits


@contextmanager
def open_repo(
    url: str, limits: GitImportLimits | None = None
) -> Iterator[RepoWorkspace]:
    """Validate ``url``, shallow-clone into a temp dir and yield the workspace.

    The temp dir is removed on exit, on success and on every failure path. The
    concurrency slot is held for the whole block. Blocking (subprocess + disk):
    call from a worker thread.
    """
    limits = limits or GitImportLimits.from_env()
    owner, repo = parse_github_url(url)
    _assert_public_host()

    if not _SLOTS.acquire(blocking=False):
        raise GitImportError("documents_git_busy")
    try:
        try:
            tmp = tempfile.mkdtemp(prefix="examcraft-git-import-")
        except OSError:
            logger.exception("git import: cannot create temp dir")
            raise GitImportError("documents_git_clone_failed")
        try:
            try:
                dest = Path(tmp) / "repo"
                home = Path(tmp) / "home"
                home.mkdir()
                started = time.monotonic()
                _clone(owner, repo, dest, str(home), limits)
                # One wall-clock budget for the whole request: ls-tree only
                # gets what the clone left over.
                remaining = limits.timeout_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    raise GitImportError(
                        "documents_git_timeout", seconds=limits.timeout_seconds
                    )
                files = _list_tree(dest, str(home), limits, timeout=remaining)
            except OSError:
                logger.exception("git import: filesystem error")
                raise GitImportError("documents_git_clone_failed")
            # Outside the OSError handler: errors of the caller's block (a DB or
            # broker OSError subclass) must not be relabelled as clone failures.
            yield RepoWorkspace(owner, repo, dest, str(home), files, limits)
        finally:
            shutil.rmtree(tmp, onerror=_log_rmtree_error)
    finally:
        _SLOTS.release()


def fetch_repo_tree(url: str, limits: GitImportLimits | None = None) -> GitRepoTree:
    """Validate ``url``, shallow-clone into a temp dir and return its file tree.

    Blocking (subprocess + disk): call from a worker thread.
    """
    with open_repo(url, limits) as ws:
        return GitRepoTree(
            owner=ws.owner,
            repo=ws.repo,
            files=ws.files,
            total_files=len(ws.files),
            max_file_bytes=ws.limits.max_file_bytes,
        )


def _git_output(
    ws: RepoWorkspace,
    *args: str,
    max_bytes: int = 1024 * 1024,
    error_code: str = "documents_git_clone_failed",
) -> bytes:
    """Run a read-only git command in the clone and return its stdout."""
    try:
        proc = subprocess.run(
            ["git", *_GIT_SAFE_CONFIG, *args],
            cwd=ws.dest,
            env=_git_env(ws.home),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            start_new_session=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.exception("git import: git %s could not run", args[0])
        raise GitImportError(error_code)
    if proc.returncode != 0 or len(proc.stdout) > max_bytes:
        logger.warning(
            "git import: git %s failed (rc=%s): %s",
            args[0],
            proc.returncode,
            proc.stderr[:300],
        )
        raise GitImportError(error_code)
    return proc.stdout


def head_info(ws: RepoWorkspace) -> tuple[str, str]:
    """Return ``(branch, commit_sha)`` of the cloned ``HEAD`` (the snapshot)."""
    sha = _git_output(ws, "rev-parse", "HEAD").decode().strip()
    try:
        branch = _git_output(ws, "symbolic-ref", "--short", "HEAD").decode().strip()
    except GitImportError:
        branch = "HEAD"  # detached; shallow single-branch clones normally have one
    return branch, sha


def read_file(ws: RepoWorkspace, entry: GitFileEntry) -> bytes:
    """Content of one regular file of ``HEAD`` (size already capped by listing)."""
    return _git_output(
        ws,
        "cat-file",
        "blob",
        f"HEAD:{entry.path}",
        max_bytes=ws.limits.max_file_bytes,
        error_code="documents_git_file_unreadable",
    )
