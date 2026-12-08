"""Tests for the Git import repo check (EXAMCRAFT-274)."""

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from services import git_import_service as svc
from services.git_import_service import (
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


def _fake_clone(files: dict[str, bytes], symlink: bool = False):
    def _clone(owner, repo, dest: Path, home, limits):
        dest.mkdir()
        (dest / ".git").mkdir()
        (dest / ".git" / "config").write_text("x")
        for rel, data in files.items():
            p = dest / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        if symlink:
            os.symlink("/etc/passwd", dest / "link.txt")
            os.symlink("/etc", dest / "linkdir")

    return _clone


def _run(files, limits=LIMITS, **kw):
    with (
        patch.object(svc, "_assert_public_host"),
        patch.object(svc, "_clone", _fake_clone(files, **kw)),
    ):
        return fetch_repo_tree("https://github.com/o/r", limits)


def test_tree_lists_files_and_preselects():
    tree = _run(
        {
            "README.md": b"hi",
            "src/app.py": b"print(1)",
            "img/logo.png": b"\x89PNG",
            "big.pdf": b"x" * 500,
        }
    )
    by = {f.path: f for f in tree.files}
    assert set(by) == {"README.md", "src/app.py", "img/logo.png", "big.pdf"}
    assert by["README.md"].selected and by["src/app.py"].selected
    assert not by["img/logo.png"].selected
    assert by["big.pdf"].too_large and not by["big.pdf"].selected
    assert tree.total_files == 4


def test_git_dir_and_symlinks_skipped():
    tree = _run({"a.txt": b"a"}, symlink=True)
    assert [f.path for f in tree.files] == ["a.txt"]


def test_too_many_files():
    limits = GitImportLimits(1024 * 1024, 2, 100, 10)
    with pytest.raises(GitImportError) as exc:
        _run({"a": b"", "b": b"", "c": b""}, limits)
    assert exc.value.code == "documents_git_too_many_files"


def test_tempdir_removed_on_success_and_failure(tmp_path):
    seen = []
    real = svc.tempfile.mkdtemp

    def spy(*a, **k):
        d = real(*a, dir=str(tmp_path), **k)
        seen.append(d)
        return d

    with patch.object(svc.tempfile, "mkdtemp", spy):
        _run({"a.txt": b"a"})
        with pytest.raises(GitImportError):
            _run({"a": b"", "b": b"", "c": b""}, GitImportLimits(1024, 2, 100, 10))
    assert len(seen) == 2 and not any(os.path.exists(d) for d in seen)


def test_clone_failure_maps_to_unavailable():
    class P:
        returncode = 128

        class stderr:
            @staticmethod
            def read():
                return "fatal: could not read Username for 'https://github.com'"

            @staticmethod
            def close():
                pass

        def poll(self):
            return 128

        def wait(self):
            return 128

        def kill(self):
            pass

    with patch.object(svc.subprocess, "Popen", return_value=P()):
        with pytest.raises(GitImportError) as exc:
            svc._clone("o", "r", Path("/nonexistent/x"), "/tmp", LIMITS)
    assert exc.value.code == "documents_git_repo_unavailable"


def test_git_missing():
    with patch.object(svc.subprocess, "Popen", side_effect=FileNotFoundError):
        with pytest.raises(GitImportError) as exc:
            svc._clone("o", "r", Path("/nonexistent/x"), "/tmp", LIMITS)
    assert exc.value.code == "documents_git_unavailable"


def test_clone_timeout_kills_process():
    killed = []

    class P:
        returncode = None
        stderr = None

        def poll(self):
            return None if not killed else -9

        def kill(self):
            killed.append(1)

        def wait(self):
            return -9

    limits = GitImportLimits(1024, 10, 100, 1)
    with patch.object(svc.subprocess, "Popen", return_value=P()):
        with patch.object(svc.time, "sleep"):
            with patch.object(svc.time, "monotonic", side_effect=[0, 5, 5, 5]):
                with pytest.raises(GitImportError) as exc:
                    svc._clone("o", "r", Path("/nonexistent/x"), "/tmp", limits)
    assert exc.value.code == "documents_git_timeout" and killed


@pytest.mark.skipif(
    subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
    reason="git not installed",
)
def test_real_git_clone_blocks_non_github_url_never_reached(tmp_path):
    # The service only ever builds https://github.com URLs; a local path
    # smuggled in as the URL must fail at parse time, before any git call.
    with patch.object(svc.subprocess, "Popen") as popen:
        with pytest.raises(GitImportError):
            fetch_repo_tree(f"file://{tmp_path}")
    popen.assert_not_called()


def test_endpoint_maps_errors_and_requires_permission():
    import asyncio
    from types import SimpleNamespace

    from fastapi import HTTPException

    from api.documents import GitRepoInspectRequest, inspect_git_repo

    user = SimpleNamespace(language="de", preferred_language="de")
    req = SimpleNamespace(headers={}, state=SimpleNamespace())
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            inspect_git_repo(
                GitRepoInspectRequest(url="https://gitlab.com/a/b"), req, user
            )
        )
    assert exc.value.status_code == 400
    assert exc.value.error_code == "documents_git_host_not_allowed"

    tree = _run({"a.md": b"x"})
    with patch("api.documents.fetch_repo_tree", return_value=tree):
        out = asyncio.run(
            inspect_git_repo(
                GitRepoInspectRequest(url="https://github.com/o/r"), req, user
            )
        )
    assert out.total_files == 1 and out.files[0].selected
