"""Reads every PDF and DOCX in a process of its own (EXAMCRAFT-468).

How much memory and time a document takes cannot be told from its size. The
process is watched and stopped at a limit, so that one document neither takes
down the worker nor blocks the API.

The memory is not limited with ``setrlimit``: MuPDF then fails on single pages,
which are skipped, and the document would read as processed with text missing.
macOS does not support it at all.
"""

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, Iterator, Optional, Tuple

from celery import current_task
from celery.exceptions import SoftTimeLimitExceeded

from services.docling_service import DocumentChunk, ProcessedDocument
from services.document_errors import (
    DOCX_TOO_COMPLEX,
    PDF_TOO_COMPLEX,
    DocumentProcessingError,
    DocumentProcessInterrupted,
)

from .image_text import OCR_TIMEOUT_SECONDS

if TYPE_CHECKING:
    from .pymupdf_processor import PyMuPDFProcessor

logger = logging.getLogger(__name__)

# MIME types read in a process of their own, with the error code for a document
# that goes over a limit.
TOO_COMPLEX_CODES = {
    "application/pdf": PDF_TOO_COMPLEX,
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": DOCX_TOO_COMPLEX,
}

# Of the process and the Tesseract it runs. Measured: 120 MB for 1000 pages of
# text, 300 MB for scanned A4 pages. As DOCX 180 MB and 340 MB.
MAX_MEMORY_BYTES = 400 * 1024 * 1024
# 1000 pages of text take about a second.
TEXT_SECONDS = 120
# Well below ``task_soft_time_limit`` (celery_app.py).
OCR_SECONDS = 1800
# The result is loaded into the worker, which has no limit. 1000 pages of text
# give about 6 MB.
MAX_RESULT_BYTES = 20_000_000

REQUEST_FILE = "request.json"
RESULT_FILE = "result.json"

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_HAS_PROC = os.path.isdir("/proc/self")
# Without /proc every look starts a ``ps``.
_POLL_SECONDS = 0.02 if _HAS_PROC else 0.2

# One document at a time in the API, which has no more memory than a worker.
_api_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="document")


async def process_in_own_process(
    processor: "PyMuPDFProcessor", **document: Any
) -> ProcessedDocument:
    if current_task:
        # Blocking on purpose: while the event loop waits, the soft time limit of
        # Celery would be raised outside of this coroutine, and nobody would stop
        # the process.
        try:
            return _read(processor, document)
        except SoftTimeLimitExceeded:
            if processor.image_reader:
                processor.image_reader.time_limit_exceeded = True
            raise
    return await asyncio.get_running_loop().run_in_executor(
        _api_executor, partial(_read, processor, document)
    )


def _read(processor: "PyMuPDFProcessor", document: Dict[str, Any]) -> ProcessedDocument:
    end = time.monotonic() + _time_limit(processor)
    try:
        return _run(processor, document, _time_limit(processor))
    except DocumentProcessingError as exc:
        reader = processor.image_reader
        if exc.code != DOCX_TOO_COMPLEX or not (reader and reader.ocr_available):
            raise
        # Both attempts together stay within the limit: callers rely on it.
        seconds_left = end - time.monotonic()
        if seconds_left <= 0:
            raise
    # The images may be the reason. Without them the text is not lost, and the
    # report says that they were not read.
    logger.warning("Reading document %s without images", document["document_id"])
    reader.ocr_available = False
    return _run(processor, document, min(seconds_left, _time_limit(processor)))


def _time_limit(processor: "PyMuPDFProcessor") -> float:
    reader = processor.image_reader
    if not (reader.ocr_available if reader else processor.enable_ocr):
        return TEXT_SECONDS
    if reader is None or reader.deadline is None:
        return OCR_SECONDS
    # No OCR starts after the deadline, but the last one may still run.
    left = max(0.0, reader.deadline - time.monotonic())
    return min(OCR_SECONDS, left + OCR_TIMEOUT_SECONDS + TEXT_SECONDS)


def _run(
    processor: "PyMuPDFProcessor", document: Dict[str, Any], seconds: float
) -> ProcessedDocument:
    reader = processor.image_reader
    request = {
        "document": document,
        "processor": {
            "chunk_size": processor.chunk_size,
            "chunk_overlap": processor.chunk_overlap,
            "enable_ocr": processor.enable_ocr,
            "max_chars_per_chunk": processor.max_chars_per_chunk,
        },
        "image_reader": reader
        and {
            "ocr_available": reader.ocr_available,
            "seconds_left": None
            if reader.deadline is None
            else reader.deadline - time.monotonic(),
            "document_id": reader.document_id,
        },
        "cpu_seconds": int(seconds) + 1,
    }
    with tempfile.TemporaryDirectory(prefix="examcraft_document_") as directory:
        Path(directory, REQUEST_FILE).write_text(json.dumps(request))
        python_path = [str(_BACKEND_DIR), os.environ.get("PYTHONPATH", "")]
        try:
            child = subprocess.Popen(
                # -P: no modules from the current directory.
                [
                    sys.executable,
                    "-P",
                    "-m",
                    f"{__package__}.document_child",
                    directory,
                ],
                env={
                    **os.environ,
                    "PYTHONPATH": os.pathsep.join(filter(None, python_path)),
                },
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as exc:  # no memory or no process left on the machine
            raise DocumentProcessInterrupted(
                f"Document process not started: {exc}"
            ) from exc
        try:
            exceeded = _watch(child, seconds)
        finally:
            _stop(child)
        if exceeded is None and child.returncode == -signal.SIGKILL:
            # Not by ``_stop``: the machine ran out of memory, which need not be
            # due to this document.
            raise DocumentProcessInterrupted(
                "Document process was killed by the system"
            )
        if exceeded is None and child.returncode < 0:
            # Crashed, or over its CPU limit.
            exceeded = signal.Signals(-child.returncode).name
        result = Path(directory, RESULT_FILE)
        if exceeded is None and child.returncode == 0:
            if result.stat().st_size > MAX_RESULT_BYTES:
                exceeded = "amount of text"
        if exceeded is not None:
            logger.warning(
                "Document processing stopped (document %s): %s",
                document["document_id"],
                exceeded,
            )
            raise DocumentProcessingError(
                TOO_COMPLEX_CODES[document["mime_type"]],
                f"Document is too complex to process ({exceeded})",
                filename=document["filename"],
            )
        if child.returncode != 0:
            # Its traceback is in the output of this process.
            logger.error(
                "Document process failed with exit code %s (document %s)",
                child.returncode,
                document["document_id"],
            )
            raise DocumentProcessInterrupted(
                f"Document process failed with exit code {child.returncode}"
            )
        answer = json.loads(result.read_bytes().decode("utf-8", "surrogatepass"))

    if reader:
        for name, value in answer["images"].items():
            setattr(reader.report, name, value)
    if error := answer.get("error"):
        if error["code"]:
            raise DocumentProcessingError(
                error["code"], error["message"], **error["details"]
            )
        raise RuntimeError(error["message"])
    fields = answer["document"]
    fields["chunks"] = [DocumentChunk(**chunk) for chunk in fields["chunks"]]
    return ProcessedDocument(**fields)


def _watch(child: subprocess.Popen, seconds: float) -> Optional[str]:
    """Waits for the process. Returns the limit it went over, if it did."""
    end = time.monotonic() + seconds
    while child.poll() is None:
        if _memory_bytes(child.pid) > MAX_MEMORY_BYTES:
            return "memory"
        if time.monotonic() > end:
            return "time"
        time.sleep(_POLL_SECONDS)
    return None


def _stop(child: subprocess.Popen) -> None:
    try:
        # Also if it has ended: a Tesseract it started may still run.
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # nothing left
        pass
    child.wait()


def _memory_bytes(leader: int) -> int:
    """Memory of the process and the ones it started."""
    group = {
        pid: (name, size) for pid, pgid, name, size in _processes() if pgid == leader
    }
    own_name = group.get(leader, ("", 0))[0]
    # A process about to start Tesseract still has the name, and shares the
    # memory, of the one that starts it: do not count that twice.
    return sum(
        size for pid, (name, size) in group.items() if pid == leader or name != own_name
    )


def _processes() -> Iterator[Tuple[int, int, str, int]]:
    """``(pid, process group, name, memory in bytes)`` of all processes."""
    if not _HAS_PROC:
        listing = subprocess.run(
            ["ps", "-axo", "pid=,pgid=,rss=,comm="], capture_output=True, text=True
        )
        for line in listing.stdout.splitlines():
            pid, pgid, kilobytes, name = line.split(None, 3)
            yield int(pid), int(pgid), name, int(kilobytes) * 1024
        return
    page_size = os.sysconf("SC_PAGE_SIZE")
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            stat = Path("/proc", pid, "stat").read_text(errors="replace")
        except OSError:  # ended meanwhile
            continue
        # "pid (name) state ppid pgrp ... rss": the name may hold spaces and ")".
        head, _, tail = stat.rpartition(")")
        fields = tail.split()
        yield (
            int(pid),
            int(fields[2]),
            head.partition("(")[2],
            (int(fields[21]) * page_size),
        )
