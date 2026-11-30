"""EXAMCRAFT-214: run the re-grade Celery task inline in API tests."""

import pytest
from celery.exceptions import Retry


class _KeepOpen:
    """Session proxy: the task closes its session, the test session must live on."""

    def __init__(self, session):
        self._session = session

    def close(self):  # noqa: D401 — deliberately a no-op
        pass

    def __getattr__(self, name):
        return getattr(self._session, name)


@pytest.fixture()
def inline_regrade(monkeypatch, wf_db):
    """``apply_async`` of the re-grade task runs the task body at once.

    Returns the list of dispatched kwargs so a test can inspect the dispatch.
    """
    from tasks import regrade_task

    monkeypatch.setattr(regrade_task, "SessionLocal", lambda: _KeepOpen(wf_db))
    dispatched: list[dict] = []

    def _apply_async(*, kwargs, **_):
        dispatched.append(kwargs)
        # ``retry`` needs a worker request context; call the plain function.
        # A ``Retry`` (LLM outage) just ends this inline run, like a requeue.
        try:
            regrade_task.regrade_exam_question.run(**kwargs)
        except Retry:
            pass

    monkeypatch.setattr(regrade_task.regrade_exam_question, "apply_async", _apply_async)
    # Outside a worker ``retry`` would re-raise the caller's exception.
    monkeypatch.setattr(
        regrade_task.regrade_exam_question,
        "retry",
        lambda **kw: Retry(message="requeued"),
    )
    return dispatched
