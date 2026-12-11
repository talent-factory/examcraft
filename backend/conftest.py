"""Root conftest: registers plugins that must load before ``tests/conftest.py``.

``pytest_plugins`` is only honoured in the top-level conftest.
"""

# EXAMCRAFT-282: opt-in ``--leak-audit`` / ``--leak-audit-strict``
pytest_plugins = ["tests.leak_audit"]
