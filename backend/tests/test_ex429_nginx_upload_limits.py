"""EXAMCRAFT-429: every upload passes through the nginx of the frontend.

nginx rejects a body above ``client_max_body_size`` (1 MB by default) before the API
sees it. These tests compare its limits with the limits of the backend.
"""

import re
from pathlib import Path

import pytest

from api import auth, documents, monitoring, submissions
from api.monitoring import _MAX_REPLAY_BATCH_BYTES
from api.submissions import MAX_UPLOAD_BYTES
from services.avatar_service import AVATAR_MAX_UPLOAD_BYTES
from services.document_service import document_service

# Same relative position in the private repository and in the public mirror.
FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
NGINX_CONF = FRONTEND / "nginx.conf"
if not NGINX_CONF.is_file():
    pytest.skip(
        "EXAMCRAFT-429: checkout without frontend/ (api container)",
        allow_module_level=True,
    )

MB = 1024 * 1024
# client_max_body_size counts the whole body: file, multipart frame, form fields.
RESERVE = 1 * MB


def _api_block() -> str:
    """Body of ``location /api/`` without comments, nested locations included."""
    conf = re.sub(r"(?m)^\s*#.*$", "", NGINX_CONF.read_text(encoding="utf-8"))
    start = conf.index("location /api/ {") + len("location /api/ {")
    depth = 1
    for match in re.finditer(r"[{}]", conf[start:]):
        depth += 1 if match.group() == "{" else -1
        # "${CLIENT_IP_PROXY_SECRET}" is balanced and does not disturb the count.
        if depth == 0:
            return conf[start : start + match.start()]
    raise AssertionError("location /api/ is not closed")


NESTED = re.compile(r"location\s+([^{]*?)\s*\{([^{}]*)\}")


def _split() -> tuple[str, list[str]]:
    """Directives of ``/api/`` itself and the bodies of its nested locations."""
    block = _api_block()
    return NESTED.sub("", block), [body for _, body in NESTED.findall(block)]


def _limit(directives: str) -> int:
    values = re.findall(r"client_max_body_size\s+(\d+)m;", directives)
    assert len(values) == 1, f"expected one client_max_body_size, found {values}"
    return int(values[0]) * MB


@pytest.mark.parametrize(
    "backend_limit",
    [
        pytest.param(document_service.max_file_size, id="document"),
        pytest.param(MAX_UPLOAD_BYTES, id="result import"),
        pytest.param(AVATAR_MAX_UPLOAD_BYTES, id="avatar"),
        pytest.param(_MAX_REPLAY_BATCH_BYTES, id="session replay"),
    ],
)
def test_nginx_lets_the_largest_allowed_upload_through(backend_limit):
    own, _ = _split()
    assert _limit(own) >= backend_limit + RESERVE


def test_only_nested_locations_have_a_high_limit():
    own, nested = _split()
    assert _limit(own) < 100 * MB
    assert nested
    for body in nested:
        assert _limit(body) > _limit(own)
        # Large bodies must not be written to the disk of the small nginx machine, and
        # the API needs time to store them.
        assert "proxy_request_buffering off;" in body
        assert "proxy_read_timeout 600s;" in body


def test_high_limit_does_not_reach_the_other_upload_paths():
    matchers = [matcher for matcher, _ in NESTED.findall(_api_block())]
    paths = [
        re.sub(r"\{[^}]+\}", "1", route.path)
        for module in (auth, documents, monitoring, submissions)
        for route in module.router.routes
    ]
    assert "/api/v1/documents/upload" in paths
    for matcher in matchers:
        # Only anchored regexes: they are easy to check and match a single route.
        assert re.fullmatch(r"~ \^/api/\S+\$", matcher), matcher
        pattern = matcher.removeprefix("~ ")
        assert not [path for path in paths if re.search(pattern, path)]


def test_nested_locations_keep_the_proxy_headers():
    """One proxy_set_header in a nested location drops all inherited ones: session
    cookie, client address and proxy secret."""
    own, nested = _split()
    assert "X-Examcraft-Proxy-Secret" in own
    for body in nested:
        assert "proxy_set_header" not in body
        assert "proxy_ssl_" not in body
        assert re.search(r"proxy_pass\s+\$backend;", body)
        backend = r'set\s+\$backend\s+"([^"]+)";'
        assert re.findall(backend, body) == re.findall(backend, own)


@pytest.mark.parametrize(
    "source,constant,backend_limit",
    [
        (
            "services/DocumentService.ts",
            "DOCUMENT_MAX_FILE_MB",
            document_service.max_file_size,
        ),
        ("services/AuthService.ts", "AVATAR_MAX_FILE_MB", AVATAR_MAX_UPLOAD_BYTES),
    ],
)
def test_browser_check_uses_the_backend_limit(source, constant, backend_limit):
    text = (FRONTEND / "src" / source).read_text(encoding="utf-8")
    match = re.search(rf"\b{constant} = (\d+);", text)
    assert match, f"{constant} not found in {source}"
    assert int(match.group(1)) * MB == backend_limit
