"""Wächter (EXAMCRAFT-255): die pytest-Config muss wirklich geladen sein.

Ein falscher Header (``[tool:pytest]`` statt ``[pytest]`` in pytest.ini) wird
still ignoriert: asyncio-Modus fällt auf STRICT, ``--cov-fail-under`` greift
nicht. Der Test prüft die geladene Config, nicht die Datei.
"""

import re


def test_strict_markers_is_active(pytestconfig):
    # Ohne geladenen [pytest]-Header sind unbekannte Marker still erlaubt.
    assert pytestconfig.getoption("strict_markers") or "--strict-markers" in " ".join(
        pytestconfig.getini("addopts")
    )
    assert "postgres" in " ".join(pytestconfig.getini("markers"))


def test_asyncio_mode_is_auto(pytestconfig):
    assert pytestconfig.getini("asyncio_mode") == "auto"


def test_coverage_gate_is_active(pytestconfig):
    addopts = " ".join(pytestconfig.getini("addopts"))
    match = re.search(r"--cov-fail-under[= ](\d+)", addopts)
    assert match, "--cov-fail-under fehlt in den geladenen addopts"
    assert int(match.group(1)) > 0
