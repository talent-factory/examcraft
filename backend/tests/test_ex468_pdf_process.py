"""Every PDF is read in a process of its own, with limits (EXAMCRAFT-468)."""

import asyncio
import gc
import os
import subprocess
import sys
import threading
import time

import fitz
import pytest
from celery.exceptions import SoftTimeLimitExceeded

from services.document_errors import (
    OCR_ENGINE_FAILURE,
    PDF_TOO_COMPLEX,
    DocumentProcessingError,
    is_transient_error,
)
from services.document_processors import document_process
from services.document_processors.image_text import ImageTextReader
from services.document_processors.pymupdf_processor import PyMuPDFProcessor

MB = 1024 * 1024


def _pdf(tmp_path, *pages, content=b"", name="a.pdf") -> dict:
    """Arguments of ``process_document``; ``content`` is added to page 1."""
    doc = fitz.open()
    for text in pages:
        doc.new_page().insert_text((50, 50), text)
    if content:
        xref = doc[0].get_contents()[0]
        doc.update_stream(xref, doc.xref_stream(xref) + b"\n" + content)
    path = tmp_path / name
    doc.save(path, deflate=True)
    return {
        "document_id": 1,
        "file_path": str(path),
        "filename": name,
        "mime_type": "application/pdf",
    }


def _with_image(document) -> dict:
    with fitz.open(document["file_path"]) as doc:
        image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 400, 400))
        image.clear_with(200)
        doc[0].insert_image(fitz.Rect(50, 300, 450, 700), pixmap=image)
        doc.save(document["file_path"], incremental=True, encryption=0)
    return document


@pytest.fixture
def much_text(tmp_path):
    line = b"BT /helv 11 Tf 50 100 Td (abcdefghij klmnop qrstuv) Tj ET\n"
    return _pdf(tmp_path, "Text", content=line * 300_000, name="much.pdf")


@pytest.fixture
def children(monkeypatch):
    """The processes that were started."""
    started = []
    original = subprocess.Popen

    class Recorded(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            if kwargs.get("start_new_session"):
                started.append(self)

    monkeypatch.setattr(document_process.subprocess, "Popen", Recorded)
    return started


async def _error(document, **options) -> Exception:
    with pytest.raises(Exception) as raised:
        await PyMuPDFProcessor(**options).process_document(**document)
    return raised.value


@pytest.mark.asyncio
async def test_result_is_the_same_as_without_a_process(tmp_path):
    document = _pdf(tmp_path, "Prüfung über Zürich\n" * 30, "Seite zwei")
    processor = PyMuPDFProcessor(chunk_size=20, chunk_overlap=5)
    result = await processor.process_document(**document)
    expected = await processor.process_in_this_process(**document)
    result.processing_time = expected.processing_time = 0
    assert result == expected
    assert result.total_chunks > 1


@pytest.mark.asyncio
async def test_memory_limit_stops_only_this_document(
    tmp_path, much_text, monkeypatch, children
):
    monkeypatch.setattr(document_process, "MAX_MEMORY_BYTES", 200 * MB)
    error = await _error(much_text)
    assert error.code == PDF_TOO_COMPLEX
    assert "memory" in str(error)
    assert error.details == {"filename": "much.pdf"}
    assert not is_transient_error(error)
    assert children[0].returncode == -9

    result = await PyMuPDFProcessor().process_document(**_pdf(tmp_path, "Danach"))
    assert "Danach" in result.raw_text


@pytest.mark.asyncio
async def test_time_limit(much_text, monkeypatch, children):
    monkeypatch.setattr(document_process, "TEXT_SECONDS", 0.1)
    error = await _error(much_text)
    assert error.code == PDF_TOO_COMPLEX
    assert "time" in str(error)
    assert children[0].returncode == -9


@pytest.mark.asyncio
async def test_too_much_text_is_not_loaded(tmp_path, monkeypatch):
    monkeypatch.setattr(document_process, "MAX_RESULT_BYTES", 100)
    error = await _error(_pdf(tmp_path, "Text"))
    assert error.code == PDF_TOO_COMPLEX


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command, transient",
    [("kill -SEGV $$", False), ("kill -KILL $$", True), ("exit 3", True)],
)
async def test_process_that_ends_without_a_result(
    tmp_path, monkeypatch, children, command, transient
):
    """Only a crash is blamed on the PDF; the machine gets another attempt."""
    python = tmp_path / "python"
    python.write_text(f"#!/bin/sh\nsleep 60 &\n{command}\n")
    python.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(python))
    error = await _error(_pdf(tmp_path, "Text"))
    assert is_transient_error(error) is transient
    assert (getattr(error, "code", None) == PDF_TOO_COMPLEX) is not transient
    # What it had started is gone as well.
    for _ in range(100):
        if not document_process._memory_bytes(children[0].pid):
            break
        time.sleep(0.05)
    assert not document_process._memory_bytes(children[0].pid)


@pytest.mark.asyncio
async def test_process_that_cannot_be_started(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "executable", str(tmp_path / "missing"))
    assert is_transient_error(await _error(_pdf(tmp_path, "Text")))


@pytest.mark.asyncio
async def test_errors_of_the_process_reach_the_caller(tmp_path, monkeypatch):
    monkeypatch.delenv("TESSDATA_PREFIX", raising=False)
    doc = fitz.open()
    image = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 200, 200))
    image.clear_with(255)
    doc.new_page().insert_image(fitz.Rect(50, 50, 250, 250), pixmap=image)
    document = _pdf(tmp_path, "x", name="scan.pdf")
    doc.save(document["file_path"])
    error = await _error(document, enable_ocr=True)
    assert error.code == OCR_ENGINE_FAILURE
    assert error.details["filename"] == "scan.pdf"

    (tmp_path / "scan.pdf").write_bytes(b"no pdf")
    error = await _error(document)
    assert not isinstance(error, DocumentProcessingError)
    assert str(error)


@pytest.mark.asyncio
async def test_image_report_reaches_the_reader(tmp_path):
    document = _with_image(_pdf(tmp_path, "Text"))
    reader = ImageTextReader(ocr_available=False)
    await PyMuPDFProcessor(image_reader=reader).process_document(**document)
    assert reader.report.to_dict() == {
        "count": 1,
        "pages": [1],
        "ocr_complete": False,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("seconds_left", [60, -1])
async def test_ocr_in_the_process_keeps_the_deadline(
    tmp_path, monkeypatch, seconds_left
):
    header = "level page_num block_num par_num line_num word_num left top width"
    header += " height conf text"
    word = "5 1 1 1 1 1 0 0 9 9 95 Kundenportal"
    tsv = tmp_path / "tsv"
    tsv.write_text("\n".join("\t".join(r.split()) for r in (header, word)) + "\n")
    tesseract = tmp_path / "tesseract"
    tesseract.write_text(f'#!/bin/sh\ncat > /dev/null\ncat "{tsv}"\n')
    tesseract.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    reader = ImageTextReader(
        ocr_available=True, deadline=time.monotonic() + seconds_left
    )
    result = await PyMuPDFProcessor(
        enable_ocr=True, image_reader=reader
    ).process_document(**_with_image(_pdf(tmp_path, "Textebene")))
    assert "Textebene" in result.raw_text
    assert ("Kundenportal" in result.raw_text) is (seconds_left > 0)
    assert reader.report.ocr_complete is (seconds_left > 0)


def test_soft_time_limit_stops_the_process(much_text, monkeypatch, children):
    from celery import shared_task
    from tasks.document_tasks import run_async

    def interrupted(_):
        raise SoftTimeLimitExceeded()

    monkeypatch.setattr(document_process, "_memory_bytes", interrupted)
    reader = ImageTextReader(ocr_available=False)

    @shared_task
    def read():
        run_async(PyMuPDFProcessor(image_reader=reader).process_document(**much_text))

    with pytest.raises(SoftTimeLimitExceeded):
        read.apply().get()
    assert reader.time_limit_exceeded
    assert children[0].returncode == -9


@pytest.mark.asyncio
async def test_api_reads_one_pdf_at_a_time(monkeypatch):
    running, most = [], []

    def run(*_):
        running.append(1)
        most.append(len(running))
        time.sleep(0.05)
        running.pop()

    monkeypatch.setattr(document_process, "_run", run)
    await asyncio.gather(
        *(document_process.process_in_own_process(PyMuPDFProcessor()) for _ in range(3))
    )
    assert most == [1, 1, 1]


def test_invalid_unicode_is_written(tmp_path, monkeypatch):
    from services.document_processors import document_child

    async def process(*_, **__):
        raise ValueError("\ud800")

    monkeypatch.setattr(document_child, "_protect_the_others", lambda _: None)
    monkeypatch.setattr(PyMuPDFProcessor, "process_in_this_process", process)
    (tmp_path / "request.json").write_text(
        '{"document": {}, "processor": {}, "image_reader": null, "cpu_seconds": 1}'
    )
    document_child.main(str(tmp_path))
    answer = (tmp_path / "result.json").read_bytes().decode("utf-8", "surrogatepass")
    assert "\ud800" in answer


def test_process_limits_itself():
    code = """
import os, resource
from services.document_processors.document_child import _protect_the_others
_protect_the_others(77)
print(resource.getrlimit(resource.RLIMIT_CPU)[0])
path = "/proc/self/oom_score_adj"
print(open(path).read().strip() if os.path.exists(path) else 1000)
"""
    output = subprocess.run(
        [sys.executable, "-c", code],
        cwd=document_process._BACKEND_DIR,
        env={**os.environ, "PYTHONPATH": str(document_process._BACKEND_DIR)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert output.split() == ["77", "1000"]


def test_process_about_to_start_tesseract_counts_once(monkeypatch):
    listing = [
        (1, 1, "python", 300),
        (2, 1, "python", 300),
        (3, 1, "tesseract", 100),
        (4, 4, "other", 999),
    ]
    monkeypatch.setattr(document_process, "_processes", lambda: iter(listing))
    assert document_process._memory_bytes(1) == 400


@pytest.mark.asyncio
async def test_api_keeps_answering_meanwhile(tmp_path):
    task = asyncio.create_task(
        PyMuPDFProcessor().process_document(**_pdf(tmp_path, "Text"))
    )
    longest = 0.0
    while not task.done():
        before = time.monotonic()
        await asyncio.sleep(0.01)
        longest = max(longest, time.monotonic() - before)
    assert "Text" in (await task).raw_text
    # Starting the process alone takes longer.
    assert longest < 0.2


def test_celery_waits_in_the_thread_of_the_task(monkeypatch):
    """Only there its soft time limit is raised."""
    from celery import shared_task
    from tasks.document_tasks import run_async

    threads = []
    monkeypatch.setattr(
        document_process, "_run", lambda *_: threads.append(threading.current_thread())
    )

    @shared_task
    def read():
        run_async(document_process.process_in_own_process(PyMuPDFProcessor()))

    read.apply().get()
    assert threads == [threading.current_thread()]


def test_started_programs_count_towards_the_memory():
    allocate = "x = b'x' * (150 << 20); print(len(x), flush=True); input()"
    with subprocess.Popen(
        ["/bin/sh", "-c", f'{sys.executable} -c "{allocate}"; true'],
        start_new_session=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as shell:
        shell.stdout.readline()
        assert 150 * MB < document_process._memory_bytes(shell.pid) < 250 * MB
        shell.communicate(b"\n")


@pytest.mark.parametrize(
    "ocr_available, seconds_left, expected",
    [
        (False, None, 120),
        (True, None, 1800),
        (True, 600, 840),
        (True, 5000, 1800),
        (True, -5, 240),
    ],
)
def test_time_limit_follows_the_ocr_deadline(ocr_available, seconds_left, expected):
    deadline = None if seconds_left is None else time.monotonic() + seconds_left
    reader = ImageTextReader(ocr_available=ocr_available, deadline=deadline)
    processor = PyMuPDFProcessor(enable_ocr=True, image_reader=reader)
    assert document_process._time_limit(processor) == pytest.approx(expected, abs=1)


def test_time_limit_without_image_reader():
    assert document_process._time_limit(PyMuPDFProcessor()) == 120
    assert document_process._time_limit(PyMuPDFProcessor(enable_ocr=True)) == 1800


def test_worker_memory_is_frozen_before_the_pool_starts():
    from celery.signals import worker_before_create_process

    import celery_app  # noqa: F401

    try:
        worker_before_create_process.send(sender=None)
        assert gc.get_freeze_count() > 0
    finally:
        gc.unfreeze()
