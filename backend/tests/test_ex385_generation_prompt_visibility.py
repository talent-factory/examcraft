"""EXAMCRAFT-385: question generation only accepts prompts the user may use.

The decision itself belongs to the edition behind the ``rag_service``
singleton. These tests cover the Core side: both routes into the generation
ask it before a job exists, and without a working check nothing starts.
"""

import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import create_autospec

import pytest

import services.rag_service as rag_service_module
from api.rag_exams import (
    PromptConfig,
    RAGExamRequestModel,
    generate_rag_exam,
    retry_generation,
)
from errors import AppHTTPException
from models.auth import Institution, User, UserStatus
from models.document import Document, DocumentStatus, DocumentVisibility
from models.question_generation_job import QuestionGenerationJob
from services.rag_service import RAGServicePlaceholder

PROMPT_ID = str(uuid.uuid4())


def fake_service(usable: bool):
    """Service with the placeholder's signatures and a fixed answer."""
    service = create_autospec(RAGServicePlaceholder, instance=True)
    service.prompts_usable_by.return_value = usable
    return service


@pytest.fixture
def stage(test_db, mocker):
    suffix = uuid.uuid4().hex[:8]
    inst = Institution(
        name=f"EX385 {suffix}",
        slug=f"ex385-{suffix}",
        subscription_tier="professional",
        max_users=10,
        max_documents=100,
        max_questions_per_month=1000,
    )
    test_db.add(inst)
    test_db.flush()
    owner, admin = (
        User(
            email=f"{role}-{suffix}@ex385.ch",
            first_name="T",
            last_name="U",
            institution_id=inst.id,
            status=UserStatus.ACTIVE.value,
            is_superuser=role == "admin",
        )
        for role in ("owner", "admin")
    )
    test_db.add_all([owner, admin])
    test_db.flush()
    doc = Document(
        filename="ex385.pdf",
        original_filename="ex385.pdf",
        file_path="/tmp/ex385.pdf",
        file_size=10,
        mime_type="application/pdf",
        status=DocumentStatus.PROCESSED,
        institution_id=inst.id,
        user_id=owner.id,
        visibility=DocumentVisibility.PRIVATE,
    )
    test_db.add(doc)
    test_db.commit()
    task = mocker.patch("api.rag_exams.generate_questions_task")
    return SimpleNamespace(
        db=test_db, owner=owner, admin=admin, doc=doc, task=task, suffix=suffix
    )


@pytest.fixture
def use_service(monkeypatch):
    def _use(service):
        monkeypatch.setattr(rag_service_module, "rag_service", service)
        return service

    return _use


def _generate(s, prompt_config):
    request = RAGExamRequestModel(
        topic="Topic",
        document_ids=[s.doc.id],
        question_types=["open_ended"],
        prompt_config=prompt_config,
    )
    return asyncio.run(
        generate_rag_exam(
            request=request, http_request=None, current_user=s.owner, db=s.db
        )
    )


def _retry(s, prompt_config, user=None, question_types=None):
    job = QuestionGenerationJob(
        task_id=f"ex385-{s.suffix}",
        user_id=s.owner.id,
        topic="Topic",
        question_count=5,
        status="FAILURE",
        request_data={
            "question_count": 5,
            "document_ids": [s.doc.id],
            "prompt_config": prompt_config,
            "question_types": question_types,
        },
    )
    s.db.add(job)
    s.db.commit()
    return asyncio.run(
        retry_generation(
            task_id=job.task_id,
            http_request=None,
            current_user=user or s.owner,
            db=s.db,
        )
    )


def _jobs(s):
    return s.db.query(QuestionGenerationJob).filter_by(user_id=s.owner.id).count()


def _assert_rejected(exc, s, jobs, answer=(404, "rag_prompt_unavailable")):
    assert (exc.value.status_code, exc.value.error_code) == answer
    assert _jobs(s) == jobs
    s.task.apply_async.assert_not_called()


def test_generate_rejects_unusable_prompt(stage, use_service):
    use_service(fake_service(False))
    with pytest.raises(AppHTTPException) as exc:
        _generate(stage, {"open_ended": PromptConfig(prompt_id=PROMPT_ID)})
    _assert_rejected(exc, stage, jobs=0)


def test_retry_rejects_unusable_stored_prompt(stage, use_service):
    use_service(fake_service(False))
    with pytest.raises(AppHTTPException) as exc:
        _retry(stage, {"open_ended": {"prompt_id": PROMPT_ID, "variables": None}})
    _assert_rejected(exc, stage, jobs=1)


@pytest.mark.parametrize("run, jobs", [(_generate, 0), (_retry, 1)])
def test_nothing_starts_when_the_check_is_not_possible(stage, use_service, run, jobs):
    """Core edition, or the Premium package failed to load."""
    use_service(RAGServicePlaceholder())
    with pytest.raises(AppHTTPException) as exc:
        run(stage, {"open_ended": {"prompt_id": PROMPT_ID}})
    _assert_rejected(exc, stage, jobs, answer=(500, "rag_generation_failed"))


def test_generate_checks_every_configured_prompt(stage, use_service):
    """Also the ones for question types that are not requested."""
    service = use_service(fake_service(True))
    other_id = str(uuid.uuid4())
    _generate(
        stage,
        {
            "open_ended": PromptConfig(prompt_id=PROMPT_ID),
            "true_false": PromptConfig(prompt_id=other_id),
        },
    )
    service.prompts_usable_by.assert_called_once_with(
        [PROMPT_ID, other_id], stage.owner, stage.db
    )
    stage.task.apply_async.assert_called_once()


def test_retry_by_superuser_checks_every_prompt_for_the_job_owner(stage, use_service):
    service = use_service(fake_service(True))
    other_id = str(uuid.uuid4())
    stored = {
        "open_ended": {"prompt_id": PROMPT_ID},
        "true_false": {"prompt_id": other_id},
    }
    _retry(stage, stored, user=stage.admin)
    service.prompts_usable_by.assert_called_once_with(
        [PROMPT_ID, other_id], stage.owner, stage.db
    )
    stage.task.apply_async.assert_called_once()


def test_retry_drops_prompts_of_types_it_does_not_generate(stage, use_service):
    """The form used to store the prompt of a deselected type, too."""
    service = use_service(fake_service(True))
    used = {"prompt_id": PROMPT_ID, "variables": None}
    response = _retry(
        stage,
        {"single_choice": {"prompt_id": str(uuid.uuid4())}, "open_ended": used},
        question_types=["open_ended"],
    )
    service.prompts_usable_by.assert_called_once_with(
        [PROMPT_ID], stage.owner, stage.db
    )
    # The unchecked prompt must not reach the worker or the new job either.
    sent = stage.task.apply_async.call_args.kwargs["args"][0]
    job = stage.db.query(QuestionGenerationJob).filter_by(task_id=response.task_id)
    assert sent["prompt_config"] == {"open_ended": used}
    assert job.one().request_data["prompt_config"] == {"open_ended": used}


@pytest.mark.parametrize("run", [_generate, _retry])
@pytest.mark.parametrize("prompt_config", [None, {}])
def test_without_prompt_the_generation_starts(stage, use_service, run, prompt_config):
    use_service(RAGServicePlaceholder())
    run(stage, prompt_config)
    stage.task.apply_async.assert_called_once()
