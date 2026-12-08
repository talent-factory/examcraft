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
  public (SSRF / DNS-rebinding guard for an internal resolver override);
* git runs with hooks disabled, symlinks off, redirects off, only the https
  protocol, no credential prompts and no system/global config;
* the walk never follows symlinks and skips everything inside ``.git``;
* clone size, file count, per-file size and wall-clock time are capped, all
  configurable via environment variables.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import shutil
import socket
import stat
import subprocess
import tempfile
import time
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


@dataclass(frozen=True)
class GitImportLimits:
    max_clone_bytes: int
    max_files: int
    max_file_bytes: int
    timeout_seconds: int

    @classmethod
    def from_env(cls) -> "GitImportLimits":
        def _int(name: str, default: int) -> int:
            raw = os.getenv(name)
            try:
                value = int(raw) if raw else default
            except ValueError:
                logger.warning("Invalid %s=%r, using %d", name, raw, default)
                return default
            return value if value > 0 else default

        return cls(
            max_clone_bytes=_int("GIT_IMPORT_MAX_CLONE_MB", 100) * 1024 * 1024,
            max_files=_int("GIT_IMPORT_MAX_FILES", 2000),
            max_file_bytes=_int("GIT_IMPORT_MAX_FILE_MB", 10) * 1024 * 1024,
            timeout_seconds=_int("GIT_IMPORT_TIMEOUT_SECONDS", 60),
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
    """Reject the clone if github.com resolves to a non-public address."""
    try:
        infos = socket.getaddrinfo(ALLOWED_HOST, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise GitImportError("documents_git_clone_failed")
    for info in infos:
        addr = ipaddress.ip_address(info[4][0])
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


def _clone(
    owner: str, repo: str, dest: Path, home: str, limits: GitImportLimits
) -> None:
    cmd = [
        "git",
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
        "-c",
        "filter.lfs.smudge=",
        "-c",
        "filter.lfs.process=",
        "-c",
        "filter.lfs.required=false",
        "clone",
        "--depth=1",
        "--single-branch",
        "--no-tags",
        "--no-recurse-submodules",
        "--quiet",
        f"https://{ALLOWED_HOST}/{owner}/{repo}.git",
        str(dest),
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            env=_git_env(home),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
    except FileNotFoundError:
        logger.error("git import: git executable not found")
        raise GitImportError("documents_git_unavailable")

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
            proc.kill()
        proc.wait()

    stderr = ""
    if proc.stderr:
        stderr = proc.stderr.read() or ""
        proc.stderr.close()
    if proc.returncode != 0:
        # Private and non-existent repos both end in an auth prompt / 404.
        # Don't leak git's raw output to the client; log it for operators.
        logger.info("git import: clone of %s/%s failed: %s", owner, repo, stderr[:500])
        lowered = stderr.lower()
        if any(
            marker in lowered
            for marker in (
                "not found",
                "could not read username",
                "authentication failed",
                "terminal prompts disabled",
            )
        ):
            raise GitImportError("documents_git_repo_unavailable")
        raise GitImportError("documents_git_clone_failed")

    if _dir_size(dest) > limits.max_clone_bytes:
        raise GitImportError(
            "documents_git_repo_too_large",
            limit_mb=limits.max_clone_bytes // (1024 * 1024),
        )


def _collect_files(root: Path, limits: GitImportLimits) -> list[GitFileEntry]:
    entries: list[GitFileEntry] = []
    for current, dirs, files in os.walk(root, followlinks=False):
        # Never descend into .git or into symlinked directories.
        dirs[:] = sorted(
            d
            for d in dirs
            if d != ".git" and not os.path.islink(os.path.join(current, d))
        )
        for name in sorted(files):
            full = os.path.join(current, name)
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue  # symlinks, sockets, devices
            if len(entries) >= limits.max_files:
                raise GitImportError(
                    "documents_git_too_many_files", limit=limits.max_files
                )
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            too_large = st.st_size > limits.max_file_bytes
            ext = os.path.splitext(name)[1].lower()
            entries.append(
                GitFileEntry(
                    path=rel,
                    size=st.st_size,
                    selected=(ext in PRESELECT_EXTENSIONS) and not too_large,
                    too_large=too_large,
                )
            )
    return entries


def fetch_repo_tree(url: str, limits: GitImportLimits | None = None) -> GitRepoTree:
    """Validate ``url``, shallow-clone into a temp dir and return its file tree.

    Blocking (subprocess + disk): call from a worker thread.
    """
    limits = limits or GitImportLimits.from_env()
    owner, repo = parse_github_url(url)
    _assert_public_host()

    tmp = tempfile.mkdtemp(prefix="examcraft-git-import-")
    try:
        dest = Path(tmp) / "repo"
        home = Path(tmp) / "home"
        home.mkdir()
        _clone(owner, repo, dest, str(home), limits)
        files = _collect_files(dest, limits)
        return GitRepoTree(
            owner=owner,
            repo=repo,
            files=files,
            total_files=len(files),
            max_file_bytes=limits.max_file_bytes,
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
