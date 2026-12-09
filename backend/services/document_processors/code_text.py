"""Source code and Jupyter notebooks as plain text (EXAMCRAFT-276).

Decision: code is processed as text, there is no code parser. This module holds
what both document processors share for it:

* the extension → language table, which is also the upload allowlist for code;
* the notebook → text conversion (Markdown and code cells only, no outputs);
* line-based chunking that keeps indentation, unlike the word-window chunking
  of prose, which normalises whitespace and would destroy Python code.

Every chunk carries ``language`` and the line range; the file path is added by
``DocumentService`` (it is not known to the processors, which only see the
stored upload).
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any, Dict, List, Tuple

from services.docling_service import DocumentChunk
from services.document_errors import (
    BINARY_CONTENT,
    CONTENT_TOO_LARGE,
    FILE_CORRUPT,
    DocumentProcessingError,
)
from .chunking import DEFAULT_MAX_CHARS_PER_CHUNK

logger = logging.getLogger(__name__)

NOTEBOOK_EXTENSION = ".ipynb"
NOTEBOOK_MIME = "application/x-ipynb+json"

# Extension -> language label used in chunk metadata and the prompt.
CODE_LANGUAGES: Dict[str, str] = {
    ".py": "python",
    ".ipynb": "python",
    ".java": "java",
    ".kt": "kotlin",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".sql": "sql",
    ".sh": "bash",
    ".html": "html",
    ".css": "css",
    ".json": "json",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".toml": "toml",
}

# Code files get one synthetic MIME type per extension; it only routes the
# file to the right processor, the real content type is plain text.
CODE_MIME_BY_EXTENSION: Dict[str, str] = {
    ext: (NOTEBOOK_MIME if ext == NOTEBOOK_EXTENSION else f"text/x-code{ext}")
    for ext in CODE_LANGUAGES
}
CODE_MIME_TYPES = frozenset(CODE_MIME_BY_EXTENSION.values())
_EXTENSION_BY_MIME = {mime: ext for ext, mime in CODE_MIME_BY_EXTENSION.items()}

# Target size of a code chunk; well below the hard character bound.
CODE_CHUNK_TARGET_CHARS = 3_000
CODE_CHUNK_OVERLAP_CHARS = 300
# Structural limits: refused with a clear error instead of silently truncated,
# and checked before the expensive parsing/splitting.
MAX_NOTEBOOK_BYTES = 20 * 1024 * 1024
MAX_NOTEBOOK_CELLS = 5_000
MAX_CODE_LINES = 200_000
_LANGUAGE_RE = re.compile(r"[^a-z0-9+#_-]")


def language_for(filename: str) -> str | None:
    return CODE_LANGUAGES.get(os.path.splitext(filename or "")[1].lower())


def is_code_mime(mime_type: str) -> bool:
    return mime_type in CODE_MIME_TYPES


def extension_for_mime(mime_type: str) -> str | None:
    return _EXTENSION_BY_MIME.get(mime_type)


def reject_nul_bytes(content: str, filename: str) -> None:
    """Binary data can be valid UTF-8; NUL bytes never occur in source code."""
    if "\x00" in content:
        raise DocumentProcessingError(
            BINARY_CONTENT,
            f"File '{filename}' contains NUL bytes and is not a text file.",
            filename=filename,
        )


def _cell_source(cell: Dict[str, Any]) -> str:
    source = cell.get("source", "")
    if isinstance(source, list):
        source = "".join(part for part in source if isinstance(part, str))
    return source if isinstance(source, str) else ""


def notebook_to_text(raw: str, filename: str = "") -> Tuple[str, str]:
    """Return ``(text, language)`` of a notebook: Markdown and code cells only.

    Outputs (which carry base64 images and large dumps), raw cells and cell
    metadata are dropped. Code cells are fenced so the boundary between prose
    and code survives the chunking. A notebook that is not valid JSON or has
    no cell list raises ``DocumentProcessingError(FILE_CORRUPT)``.
    """
    raw = raw.lstrip("\ufeff")  # some Windows editors write a BOM
    if len(raw) > MAX_NOTEBOOK_BYTES:
        raise DocumentProcessingError(
            CONTENT_TOO_LARGE,
            f"Notebook '{filename}' exceeds {MAX_NOTEBOOK_BYTES // (1024 * 1024)} MB.",
            filename=filename,
        )
    try:
        notebook = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise DocumentProcessingError(
            FILE_CORRUPT,
            f"Notebook '{filename}' is not valid JSON: {exc}",
            filename=filename,
        ) from exc
    cells = notebook.get("cells") if isinstance(notebook, dict) else None
    if not isinstance(cells, list):
        raise DocumentProcessingError(
            FILE_CORRUPT,
            f"Notebook '{filename}' has no cell list "
            "(nbformat 4 or newer is required).",
            filename=filename,
        )
    if len(cells) > MAX_NOTEBOOK_CELLS:
        raise DocumentProcessingError(
            CONTENT_TOO_LARGE,
            f"Notebook '{filename}' has more than {MAX_NOTEBOOK_CELLS} cells.",
            filename=filename,
        )

    meta = notebook.get("metadata")
    meta = meta if isinstance(meta, dict) else {}
    lang_info = meta.get("language_info")
    kernel = meta.get("kernelspec")
    language = "text"  # no metadata: do not claim a language
    for candidate in (
        lang_info.get("name") if isinstance(lang_info, dict) else None,
        kernel.get("language") if isinstance(kernel, dict) else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            cleaned = _LANGUAGE_RE.sub("", candidate.strip().lower())[:30]
            if cleaned:
                language = cleaned
                break

    parts: List[str] = []
    for cell in cells:
        if not isinstance(cell, dict):
            continue
        source = _cell_source(cell).strip("\n")
        if not source.strip():
            continue
        kind = cell.get("cell_type")
        if kind == "markdown":
            parts.append(source)
        elif kind == "code":
            # A longer fence than any backtick run in the cell keeps the
            # code/prose boundary intact.
            runs = re.findall(r"`+", source)
            fence = "`" * max(3, max((len(r) for r in runs), default=0) + 1)
            parts.append(f"{fence}{language}\n{source}\n{fence}")
    return "\n\n".join(parts), language


def _split_long_line(line: str, limit: int) -> List[str]:
    return [line[i : i + limit] for i in range(0, len(line), limit)] or [""]


def create_code_chunks(
    text: str,
    language: str,
    max_chars: int = DEFAULT_MAX_CHARS_PER_CHUNK,
    target_chars: int = CODE_CHUNK_TARGET_CHARS,
    overlap_chars: int = CODE_CHUNK_OVERLAP_CHARS,
    line_numbers: bool = True,
) -> List[DocumentChunk]:
    """Chunk ``text`` along line boundaries, keeping indentation intact.

    Lines longer than the chunk limit (minified code, embedded data) are cut
    by character. A few trailing lines are repeated at the start of the next
    chunk for context. ``line_start``/``line_end`` are 1-based and refer to
    the original text; notebooks pass ``line_numbers=False`` because lines of
    the converted text do not exist in the .ipynb file.
    """
    if not text or not text.strip():
        return []
    if text.count("\n") >= MAX_CODE_LINES:
        raise DocumentProcessingError(
            CONTENT_TOO_LARGE,
            f"File has more than {MAX_CODE_LINES} lines.",
        )
    limit = max(1, min(target_chars, max_chars))
    overlap = min(overlap_chars, limit // 4)

    # (line number, text) with over-long lines cut into pieces.
    lines: List[Tuple[int, str]] = []
    for number, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        for piece in _split_long_line(line, limit):
            lines.append((number, piece))

    chunks: List[DocumentChunk] = []
    start = 0
    while start < len(lines):
        end = start
        size = 0
        while end < len(lines) and (
            end == start or size + len(lines[end][1]) + 1 <= limit
        ):
            size += len(lines[end][1]) + 1
            end += 1
        content = "\n".join(piece for _, piece in lines[start:end]).strip("\n")
        if content.strip():
            metadata: Dict[str, Any] = {
                "language": language,
                "char_count": len(content),
                "word_count": len(content.split()),
            }
            if line_numbers:
                metadata["line_start"] = lines[start][0]
                metadata["line_end"] = lines[end - 1][0]
            chunks.append(
                DocumentChunk(
                    content=content, chunk_index=len(chunks), metadata=metadata
                )
            )
        if end >= len(lines):
            break
        if len(lines[end][1]) + 1 + overlap > limit:
            # The next line cannot share a chunk with overlap lines; an
            # overlap-only chunk would just duplicate the previous one.
            start = end
            continue
        # Step back over a few lines for overlap, but always make progress.
        back = end
        carried = 0
        while back > start + 1 and carried + len(lines[back - 1][1]) + 1 <= overlap:
            back -= 1
            carried += len(lines[back][1]) + 1
        start = back if back > start else end
    return chunks
