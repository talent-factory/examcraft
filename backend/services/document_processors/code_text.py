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
from typing import Any, Dict, List, Tuple

from services.docling_service import DocumentChunk
from services.document_errors import FILE_CORRUPT, DocumentProcessingError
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
# Notebooks are JSON; refuse absurdly nested input before parsing is attempted.
_MAX_NOTEBOOK_CELLS = 5_000


def language_for(filename: str) -> str | None:
    return CODE_LANGUAGES.get(os.path.splitext(filename or "")[1].lower())


def is_code_mime(mime_type: str) -> bool:
    return mime_type in CODE_MIME_TYPES


def extension_for_mime(mime_type: str) -> str | None:
    return _EXTENSION_BY_MIME.get(mime_type)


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
            f"Notebook '{filename}' has no cell list.",
            filename=filename,
        )

    meta = notebook.get("metadata")
    meta = meta if isinstance(meta, dict) else {}
    lang_info = meta.get("language_info")
    kernel = meta.get("kernelspec")
    language = "python"
    for candidate in (
        lang_info.get("name") if isinstance(lang_info, dict) else None,
        kernel.get("language") if isinstance(kernel, dict) else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            language = candidate.strip().lower()[:30]
            break

    parts: List[str] = []
    for cell in cells[:_MAX_NOTEBOOK_CELLS]:
        if not isinstance(cell, dict):
            continue
        source = _cell_source(cell).strip("\n")
        if not source.strip():
            continue
        kind = cell.get("cell_type")
        if kind == "markdown":
            parts.append(source)
        elif kind == "code":
            parts.append(f"```{language}\n{source}\n```")
    return "\n\n".join(parts), language


def _split_long_line(line: str, limit: int) -> List[str]:
    return [line[i : i + limit] for i in range(0, len(line), limit)] or [""]


def create_code_chunks(
    text: str,
    language: str,
    max_chars: int = DEFAULT_MAX_CHARS_PER_CHUNK,
    target_chars: int = CODE_CHUNK_TARGET_CHARS,
    overlap_chars: int = CODE_CHUNK_OVERLAP_CHARS,
) -> List[DocumentChunk]:
    """Chunk ``text`` along line boundaries, keeping indentation intact.

    Lines longer than the chunk limit (minified code, embedded data) are cut
    by character. A few trailing lines are repeated at the start of the next
    chunk for context. ``line_start``/``line_end`` are 1-based and refer to
    the original text.
    """
    if not text or not text.strip():
        return []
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
            chunks.append(
                DocumentChunk(
                    content=content,
                    chunk_index=len(chunks),
                    metadata={
                        "language": language,
                        "line_start": lines[start][0],
                        "line_end": lines[end - 1][0],
                        "char_count": len(content),
                        "word_count": len(content.split()),
                    },
                )
            )
        if end >= len(lines):
            break
        # Step back over a few lines for overlap, but always make progress.
        back = end
        carried = 0
        while back > start + 1 and carried + len(lines[back - 1][1]) + 1 <= overlap:
            back -= 1
            carried += len(lines[back][1]) + 1
        start = back if back > start else end
    return chunks
