"""The process that reads one document, for ``document_process`` (EXAMCRAFT-468)."""

import asyncio
import dataclasses
import json
import logging
import resource
import sys
import time
from pathlib import Path
from typing import Any, Dict

from services.document_errors import DocumentProcessingError

from .document_process import REQUEST_FILE, RESULT_FILE
from .image_text import ImageTextReader
from .pymupdf_processor import PyMuPDFProcessor


def _protect_the_others(cpu_seconds: int) -> None:
    # Ends the process by itself if the worker that watches it was killed.
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds + 5))
    try:
        # If the machine runs out of memory, end this process, not the worker.
        Path("/proc/self/oom_score_adj").write_text("1000")
    except OSError:  # not on Linux
        pass


def main(directory: str) -> None:
    request = json.loads(Path(directory, REQUEST_FILE).read_text())
    _protect_the_others(request["cpu_seconds"])
    reader = None
    if options := request["image_reader"]:
        seconds_left = options.pop("seconds_left")
        reader = ImageTextReader(
            **options,
            deadline=None if seconds_left is None else time.monotonic() + seconds_left,
        )
    processor = PyMuPDFProcessor(**request["processor"], image_reader=reader)
    answer: Dict[str, Any] = {}
    try:
        processed = asyncio.run(
            processor.process_in_this_process(**request["document"])
        )
        answer["document"] = dataclasses.asdict(processed)
    except Exception as exc:
        known = isinstance(exc, DocumentProcessingError)
        answer["error"] = {
            "code": exc.code if known else None,
            "message": str(exc) or type(exc).__name__,
            "details": exc.details if known else {},
        }
    answer["images"] = reader and reader.report.to_dict()
    # A PDF can hold text that is not valid Unicode.
    Path(directory, RESULT_FILE).write_bytes(
        json.dumps(answer, ensure_ascii=False).encode("utf-8", "surrogatepass")
    )


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main(sys.argv[1])
