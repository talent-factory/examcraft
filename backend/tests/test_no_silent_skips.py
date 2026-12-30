"""Guard: a skipped test must say why, with a ticket (EXAMCRAFT-13).

Skips used to pile up unnoticed until whole suites had been dead for months
(TF-1056, TF-1057). The skips listed below therefore need a ticket reference
(``TF-n`` or ``EXAMCRAFT-n``). The check is static on purpose: the number of
skipped tests depends on the environment and does not tell where a skip sits.

Checked in ``conftest.py``, ``tests/`` and ``mcp/tests/`` of every backend tier
present in the checkout (the public core/ mirror has only one):

* ``pytest.mark.skip`` / ``skipif``, ``pytest.skip``, ``pytest.mark.xfail``
  with ``run=False`` and the ``unittest`` equivalents: the reason must contain a
  ticket. A reason the scan cannot read counts as missing.
* ``collect_ignore`` / ``collect_ignore_glob``: every entry needs a ticket in a
  comment on the same line or directly above.
* ``pytest.importorskip("premium…" / "enterprise…")`` in core/: never allowed,
  not even with a ticket (TF-974). ``importorskip`` on a third-party package
  is not checked.

Pure filesystem + AST, no DB required.
"""

import ast
import io
import re
import tokenize
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
# ``.parent`` instead of ``parents[n]``: in the api container the backend is
# /app, where a fixed index would be out of range.
_REPO_ROOT = _BACKEND.parent.parent
# Fixed labels, because core/ is the checkout root in the public mirror.
_TIERS = {
    "core/backend": _BACKEND,
    "premium/backend": _REPO_ROOT / "premium" / "backend",
    "enterprise/backend": _REPO_ROOT / "enterprise" / "backend",
}
_SCAN_PATHS = ("conftest.py", "tests", "mcp/tests")

_TICKET = re.compile(r"\b(?:TF|EXAMCRAFT)-\d+\b")
# Skip -> position of its reason; None: keyword only.
_SKIPS = {
    "pytest.skip": 0,
    "pytest.mark.skip": 0,
    "pytest.mark.skipif": None,
    "pytest.mark.xfail": None,
    "unittest.skip": 0,
    "unittest.skipIf": 1,
    "unittest.skipUnless": 1,
    "unittest.SkipTest": 0,
}
_FRAMEWORKS = {"pytest", "unittest"}
_COLLECT_IGNORE = {"collect_ignore", "collect_ignore_glob"}
_FORBIDDEN_IN_CORE = ("premium", "enterprise")

# Skips no ticket explains: "<file>::<scope>" -> why the skip is fine.
# Each entry excuses exactly one skip. Prefer a ticket in the reason.
_EXCEPTIONS = {
    "core/backend/tests/test_imports.py"
    "::TestCriticalImports.test_qdrant_client_import": (
        "Only without qdrant-client, which requirements.txt installs in CI."
    ),
}


class Finding(NamedTuple):
    scope: str
    line: int
    problem: str
    # False for rules without exceptions.
    excusable: bool = True


class _Scan:
    def __init__(self, source: str, *, is_core: bool) -> None:
        self._tree = ast.parse(source)
        self._is_core = is_core
        self._parents = {
            child: node
            for node in ast.walk(self._tree)
            for child in ast.iter_child_nodes(node)
        }
        self._aliases = self._framework_aliases()
        self._comments: dict[int, str] = {}
        self._comment_only_lines: set[int] = set()
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                line, column = token.start
                self._comments[line] = token.string
                if not token.line[:column].strip():
                    self._comment_only_lines.add(line)

    def _framework_aliases(self) -> dict[str, str]:
        """Local name -> dotted name, e.g. ``mark`` -> ``pytest.mark``."""
        aliases = {}
        for node in ast.walk(self._tree):
            if isinstance(node, ast.Import):
                for name in node.names:
                    if name.name in _FRAMEWORKS:
                        aliases[name.asname or name.name] = name.name
            elif isinstance(node, ast.ImportFrom) and node.module in _FRAMEWORKS:
                for name in node.names:
                    aliases[name.asname or name.name] = f"{node.module}.{name.name}"
            elif isinstance(node, ast.Assign) and ast.unparse(node.value) == (
                "pytest.mark"
            ):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        aliases[target.id] = "pytest.mark"
        return aliases

    def _dotted(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return self._aliases.get(node.id, "")
        if isinstance(node, ast.Attribute):
            base = self._dotted(node.value)
            return f"{base}.{node.attr}" if base else ""
        return ""

    def _ancestors(self, node: ast.AST) -> Iterator[ast.AST]:
        while node in self._parents:
            node = self._parents[node]
            yield node

    def _scope(self, node: ast.AST) -> str:
        """Enclosing class/function path, else the assigned module variable."""
        chain = [node, *self._ancestors(node)]
        names = [
            n.name
            for n in chain
            if isinstance(n, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        ]
        if not names:
            names = [
                target.id
                for n in chain
                if isinstance(n, ast.Assign)
                for target in n.targets
                if isinstance(target, ast.Name)
            ]
        return ".".join(reversed(names)) or "<module>"

    def _texts(self, node: ast.AST | None, depth: int = 0) -> list[str]:
        """Every text ``node`` can evaluate to; unreadable parts become ""."""
        if node is None or depth > 5:
            return [""]
        if isinstance(node, ast.Constant):
            return [node.value if isinstance(node.value, str) else ""]
        if isinstance(node, ast.JoinedStr):
            # Literal parts only: a placeholder's value is not known here.
            literals = (p.value for p in node.values if isinstance(p, ast.Constant))
            return ["".join(literals)]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return [
                left + right
                for left in self._texts(node.left, depth + 1)
                for right in self._texts(node.right, depth + 1)
            ]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return self._texts(node.left, depth + 1)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"
        ):
            return self._texts(node.func.value, depth + 1)
        if isinstance(node, ast.IfExp):
            return self._texts(node.body, depth + 1) + self._texts(
                node.orelse, depth + 1
            )
        if isinstance(node, ast.Name):
            values = self._assigned_values(node)
            return [t for v in values for t in self._texts(v, depth + 1)] or [""]
        return [""]

    def _assigned_values(self, name: ast.Name) -> list[ast.expr | None]:
        """Values bound to ``name`` in the innermost scope that binds it.

        None stands for a binding whose value is not known here: a parameter,
        a loop variable, an augmented assignment and the like.
        """
        functions = (ast.FunctionDef, ast.AsyncFunctionDef)
        scopes = [n for n in self._ancestors(name) if isinstance(n, functions)]
        for scope in [*scopes, self._tree]:
            values: list[ast.expr | None] = []
            for node in ast.walk(scope):
                is_binding = (isinstance(node, ast.arg) and node.arg == name.id) or (
                    isinstance(node, ast.Name)
                    and node.id == name.id
                    and isinstance(node.ctx, ast.Store)
                )
                owner = next(
                    (a for a in self._ancestors(node) if isinstance(a, functions)),
                    self._tree,
                )
                if not is_binding or owner is not scope:
                    continue
                parent = self._parents[node]
                is_assignment = isinstance(parent, ast.Assign | ast.AnnAssign)
                values.append(parent.value if is_assignment else None)
            if values:
                return values
        return []

    def _has_ticket_comment(self, node: ast.AST) -> bool:
        """Comment on the node's own lines or in the block directly above."""
        lines = list(range(node.lineno, node.end_lineno + 1))
        above = node.lineno - 1
        while above in self._comment_only_lines:
            lines.append(above)
            above -= 1
        return any(_TICKET.search(self._comments.get(line, "")) for line in lines)

    def findings(self) -> list[Finding]:
        found = []
        for node in ast.walk(self._tree):
            found.extend(self._skip_findings(node))
            found.extend(self._collect_ignore_findings(node))
            found.extend(self._importorskip_findings(node))
        return sorted(found, key=lambda f: f.line)

    def _skip_findings(self, node: ast.AST) -> Iterator[Finding]:
        if not isinstance(node, ast.Name | ast.Attribute):
            return
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            return
        name = self._dotted(node)
        if isinstance(node, ast.Attribute) and node.attr == "skipTest":
            name = "unittest.skip"
        parent = self._parents.get(node)
        # ``pytest.skip.Exception`` skips nothing.
        if name not in _SKIPS or isinstance(parent, ast.Attribute):
            return
        call = parent if isinstance(parent, ast.Call) and parent.func is node else None
        keywords = {k.arg: k.value for k in call.keywords} if call else {}
        if name == "pytest.mark.xfail":
            run = keywords.get("run")
            # Without run=False the test still runs.
            if run is None or (isinstance(run, ast.Constant) and run.value):
                return
        reason = keywords.get("reason")
        position = _SKIPS[name]
        if call and reason is None and position is not None:
            reason = next(iter(call.args[position:]), None)
        if not all(_TICKET.search(text) for text in self._texts(reason)):
            yield Finding(
                self._scope(node), node.lineno, f"{name}: no ticket in the reason"
            )

    def _collect_ignore_findings(self, node: ast.AST) -> Iterator[Finding]:
        values: list[ast.expr] = []
        if isinstance(node, ast.Assign | ast.AnnAssign | ast.AugAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if node.value and any(
                isinstance(t, ast.Name) and t.id in _COLLECT_IGNORE for t in targets
            ):
                values = [node.value]
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in {"append", "extend", "insert"}
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id in _COLLECT_IGNORE
        ):
            values = node.args[-1:]
        while values:
            value = values.pop()
            if isinstance(value, ast.List | ast.Tuple | ast.Set):
                values.extend(value.elts)
            elif isinstance(value, ast.BinOp):
                values.extend([value.left, value.right])
            elif not self._has_ticket_comment(value):
                yield Finding(
                    self._scope(node),
                    value.lineno,
                    "collect_ignore entry without a ticket comment",
                )

    def _importorskip_findings(self, node: ast.AST) -> Iterator[Finding]:
        if not (
            self._is_core
            and isinstance(node, ast.Call)
            and self._dotted(node.func) == "pytest.importorskip"
        ):
            return
        keywords = {k.arg: k.value for k in node.keywords}
        module = node.args[0] if node.args else keywords.get("modname")
        if any(t.startswith(_FORBIDDEN_IN_CORE) for t in self._texts(module)):
            yield Finding(
                self._scope(node),
                node.lineno,
                "core/ must not skip on a premium/enterprise module",
                excusable=False,
            )


def _scanned_files() -> dict[str, Path]:
    """Label (``core/backend/tests/…``) -> file, for every tier present."""
    files = {}
    for tier, root in _TIERS.items():
        for scan_path in _SCAN_PATHS:
            path = root / scan_path
            for file in [path] if path.is_file() else sorted(path.rglob("*.py")):
                files[f"{tier}/{file.relative_to(root).as_posix()}"] = file
    return files


def _findings_in(label: str, source: str) -> list[tuple[str, Finding]]:
    scan = _Scan(source, is_core=label.startswith("core/"))
    return [(f"{label}::{finding.scope}", finding) for finding in scan.findings()]


def _all_findings() -> list[tuple[str, Finding]]:
    return [
        found
        for label, path in _scanned_files().items()
        for found in _findings_in(label, path.read_text(encoding="utf-8"))
    ]


def _offenders(
    findings: list[tuple[str, Finding]], exceptions: Iterable[str]
) -> list[str]:
    return [
        f"{key} (line {finding.line}): {finding.problem}"
        for key, finding in findings
        if not (finding.excusable and key in exceptions)
    ]


def _miscounted(
    findings: list[tuple[str, Finding]], exceptions: Iterable[str]
) -> dict[str, int]:
    """Exceptions that do not excuse exactly one skip, with their count."""
    used = Counter(key for key, finding in findings if finding.excusable)
    return {key: used[key] for key in exceptions if used[key] != 1}


def _problems(source: str, *, is_core: bool = True) -> list[str]:
    return [f.problem for f in _Scan(source, is_core=is_core).findings()]


def test_scan_sees_the_known_files() -> None:
    """A wrong root would make the guard pass without looking at anything."""
    files = _scanned_files()
    assert "core/backend/conftest.py" in files
    assert "core/backend/tests/test_no_silent_skips.py" in files
    assert len([f for f in files if f.startswith("core/backend/tests/")]) > 100

    # Located independently of _TIERS: a wrong path there must not go unnoticed.
    # Nothing to check in the public mirror, which has no sibling tiers.
    repo = Path(__file__).resolve().parent.parent.parent.parent
    if (repo / "premium" / "backend").is_dir():
        assert "premium/backend/conftest.py" in files
        for folder in ("tests/repro", "mcp/tests"):
            assert any(f.startswith(f"premium/backend/{folder}/") for f in files)
    if (repo / "enterprise" / "backend").is_dir():
        assert "enterprise/backend/conftest.py" in files


def test_every_skip_names_a_ticket() -> None:
    offenders = _offenders(_all_findings(), _EXCEPTIONS)
    assert not offenders, (
        "Silently skipped tests:\n  " + "\n  ".join(offenders) + "\n"
        "Fix the test instead of skipping it. If the skip is intended, name the "
        "ticket (TF-n or EXAMCRAFT-n) in the reason, for collect_ignore in a "
        "comment next to the entry."
    )


def test_every_exception_excuses_exactly_one_skip() -> None:
    """No stale entries, and no second skip hiding behind an existing entry."""
    present = tuple(f"{tier}/" for tier, root in _TIERS.items() if root.is_dir())
    exceptions = [key for key in _EXCEPTIONS if key.startswith(present)]
    wrong = _miscounted(_all_findings(), exceptions)
    assert not wrong, f"_EXCEPTIONS entries that do not match exactly 1 skip: {wrong}"


def test_exception_covers_one_skip_and_never_a_sibling_import() -> None:
    label = "core/backend/tests/test_x.py"
    key = f"{label}::test_x"
    head = "import pytest\ndef test_x():\n"
    skip = '    pytest.skip("tbd")\n'
    sibling = '    pytest.importorskip("premium.x")\n'

    one = _findings_in(label, head + skip)
    assert len(_offenders(one, [])) == 1
    assert _offenders(one, [key]) == []
    assert _miscounted(one, [key]) == {}
    assert _miscounted(_findings_in(label, head + skip * 2), [key]) == {key: 2}
    assert _miscounted([], [key]) == {key: 0}

    assert len(_offenders(_findings_in(label, head + sibling), [key])) == 1
    premium = label.replace("core/", "premium/")
    assert _findings_in(premium, head + sibling) == []


@pytest.mark.parametrize(
    "source",
    [
        '@pytest.mark.skip(reason="tbd")\ndef test_x(): ...',
        '@pytest.mark.skip("tbd")\ndef test_x(): ...',
        "@pytest.mark.skip\ndef test_x(): ...",
        "@pytest.mark.skip()\ndef test_x(): ...",
        'pytestmark = pytest.mark.skipif(True, reason="tbd")',
        # A ticket in the condition or in a comment is not a reason.
        'x = pytest.mark.skipif("TF-1" in y, reason="tbd")',
        'pytest.skip("tbd")  # TF-1',
        'pytest.skip("tbd", allow_module_level=True)',
        "pytest.skip(unknown)",
        "pytest.skip(build_reason())",
        'pytest.skip(f"missing: {ticket}")',
        'pytest.skip("TF-1" if x else "tbd")',
        'pytest.skip("OTF-1")',
        'pytest.skip("TF-x")',
        'mark = pytest.mark\n@mark.skip(reason="tbd")\ndef test_x(): ...',
        '@pytest.mark.xfail(run=False, reason="tbd")\ndef test_x(): ...',
        'import unittest\n@unittest.skip("tbd")\nclass T: ...',
        'import unittest\n@unittest.skipIf("TF-1" in y, "tbd")\nclass T: ...',
        'from unittest import skipUnless\n@skipUnless(x, "tbd")\nclass T: ...',
        'import unittest\nraise unittest.SkipTest("tbd")',
        'class T:\n    def test_x(self):\n        self.skipTest("tbd")',
        "alias = pytest.skip",
        'import pytest as pt\npt.skip("tbd")',
        'from pytest import skip\nskip("tbd")',
        'from pytest import mark as m\n@m.skip(reason="tbd")\ndef test_x(): ...',
        # The innermost assignment counts, not a ticket elsewhere in the file.
        'r = "TF-1"\ndef f():\n    r = "tbd"\n    pytest.skip(r)',
        'r = "TF-1"\ndef f(r):\n    pytest.skip(r)',
        'r = "TF-1"\ndef f():\n    for r in x:\n        pytest.skip(r)',
        # Every possible value needs the ticket.
        'r = "tbd"\nif x:\n    r = "TF-1"\npytest.skip(r)',
        'collect_ignore = ["a.py"]',
        'collect_ignore_glob = [\n    "a*.py",  # TF-1\n    "b*.py",\n]',
        'collect_ignore += ["a.py"]',
        'collect_ignore.append("a.py")',
        'collect_ignore.extend(["a.py"])',
        'collect_ignore.insert(0, "a.py")',
        'collect_ignore: list[str] = ["a.py"]',
        'collect_ignore = [\n    "a.py",  # TF-1\n] + [\n    "b.py",\n]',
        "collect_ignore = build()",
        # A trailing comment belongs to its own line, not to the next entry.
        'x = 1  # TF-1\ncollect_ignore = ["a.py"]',
    ],
)
def test_guard_reports(source: str) -> None:
    assert len(_problems("import pytest\n" + source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        '@pytest.mark.skip(reason="TF-1: tbd")\ndef test_x(): ...',
        '@pytest.mark.skip("EXAMCRAFT-1: tbd")\ndef test_x(): ...',
        'x = pytest.mark.skipif(True, reason="tbd " "(TF-1)")',
        'pytest.skip(f"TF-1: {path} missing")',
        'REASON = "TF-1: tbd"\ndef f():\n    pytest.skip(REASON)',
        'pytest.skip("TF-1: " + detail)',
        'pytest.skip("TF-1: %s" % detail)',
        'pytest.skip("TF-1: {}".format(detail))',
        'REASON: str = "TF-1: tbd"\npytest.skip(REASON)',
        'import unittest\n@unittest.skipIf(x, "TF-1: tbd")\nclass T: ...',
        '@pytest.mark.xfail(run=False, reason="TF-1: tbd")\ndef test_x(): ...',
        '@pytest.mark.xfail(reason="tbd")\ndef test_x(): ...',
        "with pytest.raises(pytest.skip.Exception): ...",
        "collect_ignore = []",
        'collect_ignore = ["a.py"]  # TF-1',
        '# TF-1: needs\n# a server\ncollect_ignore = ["a.py"]',
        'collect_ignore = [\n    # TF-1\n    "a.py",\n]',
        'pytest.importorskip("reportlab")',
        # Not pytest's skip.
        "parser.skip()",
        "skip()",
        '"""pytest.mark.skip in prose"""',
    ],
)
def test_guard_accepts(source: str) -> None:
    assert _problems("import pytest\n" + source) == []


@pytest.mark.parametrize(
    "call",
    [
        'pytest.importorskip("premium.services.x")',
        'pytest.importorskip("enterprise.services.x", reason="TF-1: tbd")',
        'pytest.importorskip(modname="premium")  # TF-1',
        'pytest.importorskip(f"premium.{name}")',
    ],
)
def test_importorskip_on_a_sibling_tier_is_never_allowed_in_core(call: str) -> None:
    source = f"import pytest\n{call}"
    findings = _Scan(source, is_core=True).findings()
    assert [f.excusable for f in findings] == [False]
    assert _problems(source, is_core=False) == []
