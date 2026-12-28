"""Screenshot references in the README and the docs site (EXAMCRAFT-87).

In CI, ``mkdocs build --strict`` runs only after a merge (deploy-docs.yml) and
never reads the README. On a PR that touches only the README or ``docs-site/``,
"Core Backend" is skipped; these tests then run in "Core Mirror Layout", which
is triggered by any change in ``core/``.
"""

import re
from collections import defaultdict
from pathlib import Path

import pytest

# Private repo: ``core/``. Public mirror: the repository root.
CORE_ROOT = Path(__file__).resolve().parents[2]
if not (CORE_ROOT / "backend").is_dir():
    pytest.skip(
        "EXAMCRAFT-87: Checkout without backend/ and docs-site/ (api container)",
        allow_module_level=True,
    )

README = CORE_ROOT / "README.md"
DOCS_DIR = CORE_ROOT / "docs-site" / "docs"
SCREENSHOTS_DIR = DOCS_DIR / "screenshots"

# Target of a Markdown link or image, or of an HTML src/href attribute.
SCREENSHOT_REF = re.compile(
    r"""(?:\]\(|(?:src|href)=["'])([^)\s"'#]*screenshots/[^)\s"'#]*)"""
)


def _screenshot_refs(markdown_file: Path) -> list[str]:
    refs = SCREENSHOT_REF.findall(markdown_file.read_text(encoding="utf-8"))
    return [ref for ref in refs if "://" not in ref]


def test_referenced_screenshots_exist():
    refs = {path: _screenshot_refs(path) for path in [README, *DOCS_DIR.rglob("*.md")]}
    # Without these a broken pattern or a moved directory would pass silently.
    # The README also links to the folder itself, so look for an image there.
    assert any(ref.endswith(".png") for ref in refs[README]), (
        "no screenshot reference found in README.md"
    )
    assert any(found for path, found in refs.items() if path != README), (
        "no screenshot reference found in docs-site/docs"
    )

    missing = [
        f"{path.relative_to(CORE_ROOT)}: {ref}"
        for path, found in refs.items()
        for ref in found
        if not (path.parent / ref).exists()
    ]
    assert not missing, "Referenced screenshots do not exist:\n" + "\n".join(missing)


def test_screenshot_file_names_are_unique():
    """Equal names in two folders once led to a wrong image in a README draft."""
    by_name: dict[str, list[str]] = defaultdict(list)
    for path in SCREENSHOTS_DIR.rglob("*"):
        if path.is_file() and not path.name.startswith("."):
            by_name[path.name].append(str(path.relative_to(SCREENSHOTS_DIR)))
    assert by_name, f"no screenshots found in {SCREENSHOTS_DIR}"

    duplicates = {name: paths for name, paths in by_name.items() if len(paths) > 1}
    assert not duplicates, f"Screenshot names used more than once: {duplicates}"
