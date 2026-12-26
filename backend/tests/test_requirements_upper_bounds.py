"""Every dependency in requirements.txt has an upper bound (EXAMCRAFT-76).

Image builds resolve requirements.txt from scratch. An unbounded
``sqlalchemy>=2.0.43`` pulled in 2.1 unreviewed: its new default driver broke CI
(TF-938), and it reached production with v1.13.1, where it was suspected of
causing the PGRES_TUPLES_OK errors and was rolled back (TF-963).
"""

import pathlib

import pytest
from packaging.requirements import Requirement

REQUIREMENTS = pathlib.Path(__file__).resolve().parents[1] / "requirements.txt"
BOUNDING_OPERATORS = {"==", "<", "<=", "~="}


def _requirements() -> list[Requirement]:
    lines = REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    stripped = (line.split("#", 1)[0].strip() for line in lines)
    return [Requirement(line) for line in stripped if line]


def _has_upper_bound(requirement: Requirement) -> bool:
    return any(spec.operator in BOUNDING_OPERATORS for spec in requirement.specifier)


def test_every_requirement_has_an_upper_bound():
    requirements = _requirements()
    assert requirements, "requirements.txt enthält keine Abhängigkeiten"
    unbounded = [str(r) for r in requirements if not _has_upper_bound(r)]
    assert not unbounded, f"Ohne Obergrenze in requirements.txt: {unbounded}"


@pytest.mark.parametrize(
    ("line", "bounded"),
    [
        ("sqlalchemy>=2.1.10,<2.2", True),
        ("redis==7.4.0", True),
        ("sqlalchemy>=2.0.43", False),
        ("sqlalchemy", False),
        ("sqlalchemy!=2.1.0", False),
    ],
)
def test_upper_bound_detection(line, bounded):
    assert _has_upper_bound(Requirement(line)) is bounded
