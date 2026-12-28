"""Tests for the Git import repo check (EXAMCRAFT-274)."""

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services import git_import_service as svc
from services.git_import_service import (
    GitFileEntry,
    GitImportError,
    GitImportLimits,
    fetch_repo_tree,
    parse_github_url,
)

LIMITS = GitImportLimits(
    max_clone_bytes=1024 * 1024, max_files=50, max_file_bytes=100, timeout_seconds=10
)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/octocat/Hello-World", ("octocat", "Hello-World")),
        ("https://github.com/octocat/Hello-World.git", ("octocat", "Hello-World")),
        ("  https://github.com/octocat/Hello-World/ ", ("octocat", "Hello-World")),
        ("https://GitHub.com/octocat/x/tree/main/docs", ("octocat", "x")),
    ],
)
def test_parse_valid(url, expected):
    assert parse_github_url(url) == expected


@pytest.mark.parametrize(
    "url,code",
    [
        ("", "documents_git_url_invalid"),
        ("not a url", "documents_git_url_invalid"),
        ("http://github.com/a/b", "documents_git_url_invalid"),
        ("git@github.com:a/b.git", "documents_git_url_invalid"),
        ("file:///etc/passwd", "documents_git_url_invalid"),
        ("https://github.com/a", "documents_git_url_invalid"),
        ("https://github.com/a/b/issues", "documents_git_url_invalid"),
        ("https://github.com/a/..", "documents_git_url_invalid"),
        ("https://user:pw@github.com/a/b", "documents_git_url_invalid"),
        ("https://github.com:444/a/b", "documents_git_url_invalid"),
        ("https://github.com/a/b?x=1", "documents_git_url_invalid"),
        ("https://github.com/a/b#frag", "documents_git_url_invalid"),
        ("https://gitlab.com/a/b", "documents_git_host_not_allowed"),
        ("https://github.com.evil.example/a/b", "documents_git_host_not_allowed"),
        ("https://localhost/a/b", "documents_git_host_not_allowed"),
        ("https://169.254.169.254/a/b", "documents_git_host_not_allowed"),
    ],
)
def test_parse_invalid(url, code):
    with pytest.raises(GitImportError) as exc:
        parse_github_url(url)
    assert exc.value.code == code


def test_non_public_dns_rejected():
    with patch.object(
        svc.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("10.0.0.5", 443))]
    ):
        with pytest.raises(GitImportError) as exc:
            svc._assert_public_host()
    assert exc.value.code == "documents_git_host_not_allowed"


def test_public_dns_accepted():
    with patch.object(
        svc.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("140.82.121.3", 443))]
    ):
        svc._assert_public_host()


HAS_GIT = subprocess.run(["git", "--version"], capture_output=True).returncode == 0


def _fake_clone(owner, repo, dest: Path, home, limits):
    dest.mkdir()


def _run(entries, limits=LIMITS):
    with (
        patch.object(svc, "_assert_public_host"),
        patch.object(svc, "_clone", _fake_clone),
        patch.object(svc, "_list_tree", return_value=entries),
    ):
        return fetch_repo_tree("https://github.com/o/r", limits)


def _make_repo(path: Path, files: dict[str, bytes], symlink: bool = False):
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }

    def git(*a):
        subprocess.run(["git", *a], cwd=path, env=env, check=True, capture_output=True)

    path.mkdir()
    git("init", "-q")
    for rel, data in files.items():
        f = path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    if symlink:
        os.symlink("/etc/passwd", path / "link.txt")
    git("add", "-A")
    git("commit", "-q", "-m", "x")


@pytest.mark.skipif(not HAS_GIT, reason="EXAMCRAFT-274: git not installed")
def test_list_tree_reads_objects_and_preselects(tmp_path):
    repo = tmp_path / "r"
    _make_repo(
        repo,
        {
            "README.md": b"hi",
            "src/app.py": b"print(1)",
            "img/logo.png": b"\x89PNG",
            "big.pdf": b"x" * 500,
        },
        symlink=True,
    )
    entries = svc._list_tree(repo, str(tmp_path), LIMITS)
    by = {e.path: e for e in entries}
    assert set(by) == {"README.md", "src/app.py", "img/logo.png", "big.pdf"}
    assert by["README.md"].selected and by["src/app.py"].selected
    assert not by["img/logo.png"].selected
    assert by["big.pdf"].too_large and not by["big.pdf"].selected
    assert by["README.md"].size == 2


@pytest.mark.skipif(not HAS_GIT, reason="EXAMCRAFT-274: git not installed")
def test_list_tree_too_many_files(tmp_path):
    repo = tmp_path / "r"
    _make_repo(repo, {"a": b"", "b": b"", "c": b""})
    with pytest.raises(GitImportError) as exc:
        svc._list_tree(repo, str(tmp_path), GitImportLimits(1024, 2, 100, 10))
    assert exc.value.code == "documents_git_too_many_files"


@pytest.mark.skipif(not HAS_GIT, reason="EXAMCRAFT-274: git not installed")
def test_list_tree_empty_repo_is_empty(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    assert svc._list_tree(repo, str(tmp_path), LIMITS) == []


def test_fetch_returns_tree():
    tree = _run([GitFileEntry("a.md", 1, True, False)])
    assert tree.total_files == 1 and tree.owner == "o" and tree.repo == "r"


def test_tempdir_removed_on_success_and_failure(tmp_path):
    seen = []
    real = svc.tempfile.mkdtemp

    def spy(*a, **k):
        d = real(*a, dir=str(tmp_path), **k)
        seen.append(d)
        return d

    def boom(*a, **k):
        raise GitImportError("documents_git_timeout", seconds=1)

    with patch.object(svc.tempfile, "mkdtemp", spy):
        _run([])
        with (
            patch.object(svc, "_assert_public_host"),
            patch.object(svc, "_clone", boom),
        ):
            with pytest.raises(GitImportError):
                fetch_repo_tree("https://github.com/o/r", LIMITS)
    assert len(seen) == 2 and not any(os.path.exists(d) for d in seen)


def test_busy_when_no_slot_free():
    sem = svc.threading.BoundedSemaphore(1)
    sem.acquire()
    with patch.object(svc, "_SLOTS", sem), patch.object(svc, "_assert_public_host"):
        with pytest.raises(GitImportError) as exc:
            fetch_repo_tree("https://github.com/o/r", LIMITS)
    assert exc.value.code == "documents_git_busy"


def test_slot_released_after_failure():
    sem = svc.threading.BoundedSemaphore(1)
    with (
        patch.object(svc, "_SLOTS", sem),
        patch.object(svc, "_assert_public_host"),
        patch.object(svc, "_clone", side_effect=OSError("disk full")),
    ):
        with pytest.raises(GitImportError) as exc:
            fetch_repo_tree("https://github.com/o/r", LIMITS)
    assert exc.value.code == "documents_git_clone_failed"
    assert sem.acquire(blocking=False)


class _FakeProc:
    def __init__(self, rc, stderr_text="", running_polls=0, pid=999999999):
        self.returncode = rc
        self.pid = pid
        self._stderr_text = stderr_text
        self._polls = running_polls
        self.killed = False

    def poll(self):
        if self.killed:
            return -9
        if self._polls > 0:
            self._polls -= 1
            return None
        return self.returncode

    def kill(self):
        self.killed = True

    def wait(self):
        return self.returncode


def _clone_with(proc, home, limits=LIMITS):
    with patch.object(svc.subprocess, "Popen", return_value=proc):
        with patch.object(svc.time, "sleep"):
            svc._clone("o", "r", Path(home) / "repo", str(home), limits)


@pytest.mark.parametrize(
    "stderr,code",
    [
        (
            "fatal: could not read Username for 'https://github.com'",
            "documents_git_repo_unavailable",
        ),
        ("remote: Repository not found.", "documents_git_repo_unavailable"),
        ("fatal: Authentication failed", "documents_git_repo_unavailable"),
        ("fatal: unable to access: SSL connect error", "documents_git_clone_failed"),
        (
            "git: 'remote-https' is not a git command (not found)",
            "documents_git_clone_failed",
        ),
        ("", "documents_git_clone_failed"),
    ],
)
def test_clone_failure_classification(tmp_path, stderr, code):
    def popen(cmd, **kw):
        kw["stderr"].write(stderr.encode())
        kw["stderr"].flush()
        return _FakeProc(128)

    with patch.object(svc.subprocess, "Popen", side_effect=popen):
        with pytest.raises(GitImportError) as exc:
            svc._clone("o", "r", tmp_path / "repo", str(tmp_path), LIMITS)
    assert exc.value.code == code


def test_git_missing(tmp_path):
    with patch.object(svc.subprocess, "Popen", side_effect=FileNotFoundError):
        with pytest.raises(GitImportError) as exc:
            svc._clone("o", "r", tmp_path / "repo", str(tmp_path), LIMITS)
    assert exc.value.code == "documents_git_unavailable"


def test_popen_oserror_maps_to_clone_failed(tmp_path):
    with patch.object(svc.subprocess, "Popen", side_effect=PermissionError):
        with pytest.raises(GitImportError) as exc:
            svc._clone("o", "r", tmp_path / "repo", str(tmp_path), LIMITS)
    assert exc.value.code == "documents_git_clone_failed"


def test_clone_timeout_kills_process_group(tmp_path):
    proc = _FakeProc(0, running_polls=10**6)
    limits = GitImportLimits(1024, 10, 100, 1)
    with (
        patch.object(svc.subprocess, "Popen", return_value=proc),
        patch.object(
            svc,
            "time",
            SimpleNamespace(
                sleep=lambda _s: None, monotonic=iter([0, 5, 5, 5]).__next__
            ),
        ),
        patch.object(svc.os, "killpg") as killpg,
    ):
        with pytest.raises(GitImportError) as exc:
            svc._clone("o", "r", tmp_path / "repo", str(tmp_path), limits)
    assert exc.value.code == "documents_git_timeout"
    assert proc.killed
    killpg.assert_called_once()


def test_clone_too_large_during_download_kills_process(tmp_path):
    dest = tmp_path / "repo"
    dest.mkdir()
    (dest / "pack").write_bytes(b"x" * 5000)
    proc = _FakeProc(0, running_polls=10**6)
    limits = GitImportLimits(1000, 10, 100, 60)
    with (
        patch.object(svc.subprocess, "Popen", return_value=proc),
        patch.object(svc.time, "sleep"),
        patch.object(svc.os, "killpg"),
    ):
        with pytest.raises(GitImportError) as exc:
            svc._clone("o", "r", dest, str(tmp_path), limits)
    assert exc.value.code == "documents_git_repo_too_large"
    assert proc.killed


def test_clone_too_large_after_finish(tmp_path):
    dest = tmp_path / "repo"
    dest.mkdir()
    (dest / "pack").write_bytes(b"x" * 5000)
    with pytest.raises(GitImportError) as exc:
        _clone_with(_FakeProc(0), tmp_path, GitImportLimits(1000, 10, 100, 60))
    assert exc.value.code == "documents_git_repo_too_large"


def test_limits_from_env_invalid_and_zero(monkeypatch):
    monkeypatch.setenv("GIT_IMPORT_MAX_FILES", "abc")
    monkeypatch.setenv("GIT_IMPORT_TIMEOUT_SECONDS", "0")
    monkeypatch.setenv("GIT_IMPORT_MAX_FILE_MB", "3")
    lim = GitImportLimits.from_env()
    assert lim.max_files == 2000
    assert lim.timeout_seconds == 60
    assert lim.max_file_bytes == 3 * 1024 * 1024


def test_dns_failure_and_scope_id():
    with patch.object(svc.socket, "getaddrinfo", side_effect=svc.socket.gaierror):
        with pytest.raises(GitImportError) as exc:
            svc._assert_public_host()
    assert exc.value.code == "documents_git_clone_failed"
    with patch.object(
        svc.socket,
        "getaddrinfo",
        return_value=[(10, 1, 6, "", ("fe80::1%eth0", 443, 0, 2))],
    ):
        with pytest.raises(GitImportError) as exc:
            svc._assert_public_host()
    assert exc.value.code == "documents_git_host_not_allowed"


def test_mixed_public_private_dns_rejected():
    infos = [(2, 1, 6, "", ("140.82.121.3", 443)), (2, 1, 6, "", ("127.0.0.1", 443))]
    with patch.object(svc.socket, "getaddrinfo", return_value=infos):
        with pytest.raises(GitImportError):
            svc._assert_public_host()


def test_non_github_url_never_reaches_git():
    with patch.object(svc.subprocess, "Popen") as popen:
        with pytest.raises(GitImportError):
            fetch_repo_tree("file:///tmp/x")
    popen.assert_not_called()


@pytest.mark.parametrize(
    "code,status",
    [
        ("documents_git_url_invalid", 400),
        ("documents_git_repo_unavailable", 404),
        ("documents_git_repo_too_large", 413),
        ("documents_git_clone_failed", 502),
        ("documents_git_unavailable", 503),
        ("documents_git_busy", 503),
        ("documents_git_timeout", 504),
    ],
)
def test_endpoint_status_mapping(code, status):
    import asyncio
    from types import SimpleNamespace

    from fastapi import HTTPException

    from api.documents import GitRepoInspectRequest, inspect_git_repo

    user = SimpleNamespace(language="de", preferred_language="de")
    req = SimpleNamespace(headers={}, state=SimpleNamespace())
    params = {"limit_mb": 1, "limit": 1, "seconds": 1}
    with patch(
        "api.documents.fetch_repo_tree", side_effect=GitImportError(code, **params)
    ):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(
                inspect_git_repo(
                    GitRepoInspectRequest(url="https://github.com/o/r"), req, user
                )
            )
    assert exc.value.status_code == status
    assert exc.value.error_code == code


def test_endpoint_returns_tree():
    import asyncio
    from types import SimpleNamespace

    from api.documents import GitRepoInspectRequest, inspect_git_repo

    user = SimpleNamespace(language="de", preferred_language="de")
    req = SimpleNamespace(headers={}, state=SimpleNamespace())
    tree = _run([GitFileEntry("a.md", 1, True, False)])
    with patch("api.documents.fetch_repo_tree", return_value=tree):
        out = asyncio.run(
            inspect_git_repo(
                GitRepoInspectRequest(url="https://github.com/o/r"), req, user
            )
        )
    assert out.total_files == 1 and out.files[0].selected


class _FakeStdout:
    def __init__(self, data: bytes):
        self._data = data
        self.closed = False

    def read(self, n):
        out, self._data = self._data[:n], self._data[n:]
        return out

    def close(self):
        self.closed = True


class _LsProc:
    def __init__(self, data: bytes):
        self.stdout = _FakeStdout(data)
        self.returncode = 0
        self.pid = 999999999
        self.killed = False

    def poll(self):
        return None if self.stdout._data and not self.killed else self.returncode

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return self.returncode


def test_list_tree_aborts_on_tree_bomb(tmp_path):
    record = b"100644 blob " + b"a" * 40 + b"       1\tdir/f.txt\0"
    proc = _LsProc(record * 100_000)
    with patch.object(svc.subprocess, "Popen", return_value=proc):
        with pytest.raises(GitImportError) as exc:
            svc._list_tree(tmp_path, str(tmp_path), LIMITS)
    assert exc.value.code == "documents_git_too_many_files"
    # aborted early instead of draining the whole listing
    assert len(proc.stdout._data) > 0


def test_list_tree_rejects_endless_record(tmp_path):
    proc = _LsProc(b"x" * 200_000)
    with patch.object(svc.subprocess, "Popen", return_value=proc):
        with pytest.raises(GitImportError) as exc:
            svc._list_tree(tmp_path, str(tmp_path), LIMITS)
    assert exc.value.code == "documents_git_too_many_files"


def test_slots_env_invalid_does_not_crash(monkeypatch):
    monkeypatch.setenv("GIT_IMPORT_MAX_CONCURRENT", "two")
    assert svc._env_int("GIT_IMPORT_MAX_CONCURRENT", 2) == 2
    monkeypatch.setenv("GIT_IMPORT_MAX_CONCURRENT", "-3")
    assert svc._env_int("GIT_IMPORT_MAX_CONCURRENT", 2) == 2


def test_list_tree_failure_is_not_reported_as_empty(tmp_path):
    proc = _LsProc(b"")
    proc.returncode = -9
    with patch.object(svc.subprocess, "Popen", return_value=proc):
        with pytest.raises(GitImportError) as exc:
            svc._list_tree(tmp_path, str(tmp_path), LIMITS)
    assert exc.value.code == "documents_git_clone_failed"


def test_list_tree_clean_exit_is_not_killed(tmp_path):
    record = b"100644 blob " + b"a" * 40 + b"       1\ta.md\0"
    proc = _LsProc(record)
    with (
        patch.object(svc.subprocess, "Popen", return_value=proc),
        patch.object(svc.os, "killpg") as killpg,
    ):
        entries = svc._list_tree(tmp_path, str(tmp_path), LIMITS)
    assert [e.path for e in entries] == ["a.md"]
    killpg.assert_not_called()


def test_clone_command_is_hardened_and_url_rebuilt(tmp_path):
    captured = {}

    def popen(cmd, **kw):
        captured["cmd"], captured["kw"] = cmd, kw
        return _FakeProc(0)

    with patch.object(svc.subprocess, "Popen", side_effect=popen):
        svc._clone("octo", "repo", tmp_path / "repo", str(tmp_path), LIMITS)
    cmd = captured["cmd"]
    assert cmd[-2] == "https://github.com/octo/repo.git"
    for flag in ("--depth=1", "--no-checkout", "--no-recurse-submodules"):
        assert flag in cmd
    assert "core.hooksPath=/dev/null" in cmd and "protocol.allow=never" in cmd
    assert captured["kw"]["start_new_session"] is True
    assert captured["kw"]["env"]["GIT_ALLOW_PROTOCOL"] == "https"


@pytest.mark.parametrize(
    "url,code",
    [
        ("https://github.com@evil.com/a/b", "documents_git_host_not_allowed"),
        ("https://github.com/-a/b", "documents_git_url_invalid"),
        ("https://github.com/a-/b", "documents_git_url_invalid"),
        ("https://github.com/a/.git", "documents_git_url_invalid"),
        ("https://github.com/a/%2e%2e", "documents_git_url_invalid"),
        ("https://github.com/" + "a" * 40 + "/b", "documents_git_url_invalid"),
    ],
)
def test_parse_more_invalid(url, code):
    with pytest.raises(GitImportError) as exc:
        parse_github_url(url)
    assert exc.value.code == code


def test_endpoint_status_fallback_and_missing_codes():
    from api.documents import _GIT_ERROR_STATUS

    assert _GIT_ERROR_STATUS["documents_git_host_not_allowed"] == 400
    assert _GIT_ERROR_STATUS["documents_git_too_many_files"] == 413
    # every code the service can raise is mapped (no silent 502 fallback)
    import re

    src = Path(svc.__file__).read_text()
    raised = set(re.findall(r'GitImportError\(\s*"(documents_git_\w+)"', src))
    assert raised <= set(_GIT_ERROR_STATUS), raised - set(_GIT_ERROR_STATUS)


def test_endpoint_permission_is_create_documents():
    from fastapi.routing import APIRoute

    from api.documents import router

    route = next(
        r
        for r in router.routes
        if isinstance(r, APIRoute) and r.path.endswith("/git/inspect")
    )
    perms = set()
    for dep in route.dependant.dependencies:
        for cell in dep.call.__closure__ or ():
            if isinstance(cell.cell_contents, str):
                perms.add(cell.cell_contents)
    assert "create_documents" in perms


def test_list_tree_timeout_kills_hanging_process(tmp_path):
    release = svc.threading.Event()

    class _BlockingStdout(_FakeStdout):
        def read(self, n):
            release.wait(5)
            return b""

    proc = _LsProc(b"")
    proc.stdout = _BlockingStdout(b"")
    proc.returncode = -9
    proc.poll = lambda: None if not release.is_set() else -9

    with (
        patch.object(svc.subprocess, "Popen", return_value=proc),
        patch.object(svc.os, "killpg", side_effect=lambda *a: release.set()),
    ):
        with pytest.raises(GitImportError) as exc:
            svc._list_tree(tmp_path, str(tmp_path), LIMITS, timeout=0.05)
    assert exc.value.code == "documents_git_timeout"
    assert release.is_set()


def test_list_tree_gets_only_the_remaining_budget():
    seen = {}

    def spy(dest, home, limits, timeout=None):
        seen["timeout"] = timeout
        return []

    ticks = iter([100.0, 130.0])
    with (
        patch.object(svc, "_assert_public_host"),
        patch.object(svc, "_clone", _fake_clone),
        patch.object(svc, "_list_tree", spy),
        patch.object(svc, "time", SimpleNamespace(monotonic=lambda: next(ticks))),
    ):
        fetch_repo_tree("https://github.com/o/r", GitImportLimits(10**6, 10, 100, 60))
    assert seen["timeout"] == pytest.approx(30.0)


def test_budget_exhausted_by_clone_times_out():
    ticks = iter([100.0, 161.0])
    with (
        patch.object(svc, "_assert_public_host"),
        patch.object(svc, "_clone", _fake_clone),
        patch.object(svc, "_list_tree") as lt,
        patch.object(svc, "time", SimpleNamespace(monotonic=lambda: next(ticks))),
    ):
        with pytest.raises(GitImportError) as exc:
            fetch_repo_tree(
                "https://github.com/o/r", GitImportLimits(10**6, 10, 100, 60)
            )
    assert exc.value.code == "documents_git_timeout"
    lt.assert_not_called()


def _record(mode: bytes, kind: bytes, path: bytes = b"x") -> bytes:
    return mode + b" " + kind + b" " + b"a" * 40 + b"       1\t" + path + b"\0"


@pytest.mark.parametrize(
    "mode,kind", [(b"120000", b"blob"), (b"160000", b"commit"), (b"040000", b"tree")]
)
def test_list_tree_skipped_records_count_against_cap(tmp_path, mode, kind):
    proc = _LsProc(_record(mode, kind) * 20_000)
    with (
        patch.object(svc.subprocess, "Popen", return_value=proc),
        patch.object(svc.os, "killpg") as killpg,
    ):
        with pytest.raises(GitImportError) as exc:
            svc._list_tree(tmp_path, str(tmp_path), LIMITS)
    assert exc.value.code == "documents_git_too_many_files"
    assert proc.stdout._data  # aborted before draining the listing
    killpg.assert_called()  # and git was killed


def test_list_tree_abort_kills_git(tmp_path):
    proc = _LsProc(_record(b"100644", b"blob") * 100_000)
    with (
        patch.object(svc.subprocess, "Popen", return_value=proc),
        patch.object(svc.os, "killpg") as killpg,
    ):
        with pytest.raises(GitImportError):
            svc._list_tree(tmp_path, str(tmp_path), LIMITS)
    killpg.assert_called()


def test_list_tree_rc128_other_error_is_not_empty(tmp_path):
    def popen(cmd, **kw):
        kw["stderr"].write(b"fatal: bad object HEAD")
        kw["stderr"].flush()
        proc = _LsProc(b"")
        proc.returncode = 128
        return proc

    with patch.object(svc.subprocess, "Popen", side_effect=popen):
        with pytest.raises(GitImportError) as exc:
            svc._list_tree(tmp_path, str(tmp_path), LIMITS)
    assert exc.value.code == "documents_git_clone_failed"
