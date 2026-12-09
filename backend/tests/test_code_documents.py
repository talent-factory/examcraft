"""Code files and Jupyter notebooks as text (EXAMCRAFT-276)."""

import json
from types import SimpleNamespace

import pytest

from services.docling_service import DocumentChunk, ProcessedDocument
from services.document_errors import (
    BINARY_CONTENT,
    CONTENT_TOO_LARGE,
    FILE_CORRUPT,
    DocumentProcessingError,
)
from services.document_processors.code_text import (
    CODE_LANGUAGES,
    CODE_MIME_BY_EXTENSION,
    MAX_CODE_LINES,
    MAX_NOTEBOOK_BYTES,
    MAX_NOTEBOOK_CELLS,
    NOTEBOOK_MIME,
    create_code_chunks,
    notebook_to_text,
)
from services.document_processors.legacy_processor import LegacyProcessor
from services.document_processors.pymupdf_processor import PyMuPDFProcessor
from services.document_service import DocumentService
from services.git_import_service import CODE_EXTENSIONS, PRESELECT_EXTENSIONS

PY = "def add(a, b):\n    if a:\n        return a + b\n    return b\n"


def _notebook(cells, **meta):
    return json.dumps({"cells": cells, "metadata": meta, "nbformat": 4})


# --- allowlist -------------------------------------------------------------


@pytest.fixture
def service(tmp_path):
    return DocumentService(upload_dir=str(tmp_path))


@pytest.mark.parametrize("ext", sorted(CODE_LANGUAGES))
def test_code_extensions_are_supported(service, ext):
    assert service._is_supported_format(f"src/main{ext}")


def test_binary_and_foreign_files_still_rejected(service):
    for name in ("a.exe", "a.png", "a.zip", "a.class", "a.pyc", "a.so", "Makefile"):
        assert not service._is_supported_format(name)


def test_git_preselection_matches_processor_allowlist():
    assert CODE_EXTENSIONS == frozenset(CODE_LANGUAGES)
    assert CODE_EXTENSIONS <= PRESELECT_EXTENSIONS


@pytest.mark.parametrize("ext", sorted(PRESELECT_EXTENSIONS))
def test_every_preselected_extension_is_importable(service, ext):
    """EXAMCRAFT-292: nothing pre-selected in the Git tree may be rejected."""
    assert service._is_supported_format(f"docs/file{ext}")


# --- notebooks -------------------------------------------------------------


def test_notebook_keeps_markdown_and_code_drops_outputs():
    raw = _notebook(
        [
            {"cell_type": "markdown", "source": ["# Titel\n", "Text"]},
            {
                "cell_type": "code",
                "source": "x = 1\nprint(x)",
                "outputs": [{"data": {"image/png": "QUJD" * 50}}],
            },
            {"cell_type": "raw", "source": "ignored"},
            {"cell_type": "code", "source": "   \n"},
        ],
        language_info={"name": "Python"},
    )
    text, language = notebook_to_text(raw, "n.ipynb")
    assert language == "python"
    assert "# Titel\nText" in text
    assert "```python\nx = 1\nprint(x)\n```" in text
    assert "QUJD" not in text and "ignored" not in text


def test_notebook_language_from_kernelspec():
    raw = _notebook(
        [{"cell_type": "code", "source": "1+1"}], kernelspec={"language": "julia"}
    )
    assert notebook_to_text(raw)[1] == "julia"


@pytest.mark.parametrize(
    "raw", ["", "{not json", "[]", '{"cells": "x"}', "null", "[" * 100000]
)
def test_broken_notebook_raises_file_corrupt(raw):
    with pytest.raises(DocumentProcessingError) as exc:
        notebook_to_text(raw, "bad.ipynb")
    assert exc.value.code == FILE_CORRUPT


def test_notebook_with_odd_cells_does_not_crash():
    raw = _notebook(["str", None, {"cell_type": "code", "source": 5}, {"source": "x"}])
    assert notebook_to_text(raw) == ("", "text")


# --- chunking --------------------------------------------------------------


def test_chunks_keep_indentation_and_carry_language():
    chunks = create_code_chunks(PY, "python")
    assert len(chunks) == 1
    assert chunks[0].content == PY.strip("\n")
    assert chunks[0].metadata["language"] == "python"
    assert (chunks[0].metadata["line_start"], chunks[0].metadata["line_end"]) == (1, 5)


def test_empty_and_whitespace_file_yield_no_chunks():
    assert create_code_chunks("", "python") == []
    assert create_code_chunks("  \n\n\t\n", "python") == []


def test_long_file_is_split_with_overlap_and_contiguous_indices():
    text = "\n".join(f"    line_{i} = {i}" for i in range(400))
    chunks = create_code_chunks(text, "python", target_chars=500, overlap_chars=100)
    assert len(chunks) > 5
    assert [c.chunk_index for c in chunks] == list(range(len(chunks)))
    assert all(len(c.content) <= 500 for c in chunks)
    assert chunks[0].content.startswith("    line_0")  # indentation intact
    for prev, nxt in zip(chunks, chunks[1:]):
        assert nxt.metadata["line_start"] <= prev.metadata["line_end"]  # overlap
        assert nxt.metadata["line_start"] > prev.metadata["line_start"]  # progress
    assert chunks[-1].metadata["line_end"] == 400


def test_very_long_line_is_cut_and_nothing_is_lost():
    blob = "x" * 10_000
    chunks = create_code_chunks(f"a = 1\n{blob}\nb = 2", "javascript", max_chars=1000)
    assert all(len(c.content) <= 1000 for c in chunks)
    joined = "".join(c.content.replace("\n", "") for c in chunks)
    assert joined.count("x") >= 10_000
    assert "b = 2" in chunks[-1].content


def test_crlf_is_normalised():
    chunks = create_code_chunks("a\r\nb\r\n", "c")
    assert "\r" not in chunks[0].content


# --- processors ------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_processor_handles_code(tmp_path, processor_cls):
    f = tmp_path / "x.py"
    f.write_text(PY, encoding="utf-8")
    doc = await processor_cls().process_document(
        1, str(f), "x.py", CODE_MIME_BY_EXTENSION[".py"]
    )
    assert doc.metadata["language"] == "python"
    assert doc.chunks[0].content == PY.strip("\n")
    assert doc.chunks[0].metadata["language"] == "python"


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_processor_invalid_utf8_falls_back_to_latin1(tmp_path, processor_cls):
    f = tmp_path / "x.java"
    f.write_bytes("// Grüsse\nclass A {}\n".encode("latin-1"))
    doc = await processor_cls().process_document(
        1, str(f), "x.java", CODE_MIME_BY_EXTENSION[".java"]
    )
    assert doc.metadata["encoding"] == "latin-1"
    assert "Grüsse" in doc.chunks[0].content


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_processor_rejects_binary_renamed_to_code(tmp_path, processor_cls):
    f = tmp_path / "x.py"
    f.write_bytes(bytes(range(256)) * 20)
    with pytest.raises(DocumentProcessingError):
        await processor_cls().process_document(
            1, str(f), "x.py", CODE_MIME_BY_EXTENSION[".py"]
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_processor_empty_code_file_has_no_chunks(tmp_path, processor_cls):
    f = tmp_path / "empty.py"
    f.write_text("")
    doc = await processor_cls().process_document(
        1, str(f), "empty.py", CODE_MIME_BY_EXTENSION[".py"]
    )
    assert doc.chunks == []


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_processor_notebook_and_broken_notebook(tmp_path, processor_cls):
    good = tmp_path / "n.ipynb"
    good.write_text(
        _notebook(
            [
                {"cell_type": "markdown", "source": "Einführung"},
                {"cell_type": "code", "source": "print('hi')"},
            ],
            language_info={"name": "python"},
        )
    )
    doc = await processor_cls().process_document(1, str(good), "n.ipynb", NOTEBOOK_MIME)
    assert doc.metadata["language"] == "python"
    assert "Einführung" in doc.chunks[0].content
    assert "print('hi')" in doc.chunks[0].content

    bad = tmp_path / "b.ipynb"
    bad.write_text("{oops")
    with pytest.raises(DocumentProcessingError) as exc:
        await processor_cls().process_document(1, str(bad), "b.ipynb", NOTEBOOK_MIME)
    assert exc.value.code == FILE_CORRUPT


# --- chunk context (path + language) --------------------------------------


def _processed(language="python"):
    return ProcessedDocument(
        document_id=1,
        filename="x.py",
        mime_type=CODE_MIME_BY_EXTENSION[".py"],
        total_pages=None,
        total_chunks=1,
        chunks=[DocumentChunk(content="x", metadata={})],
        metadata={"language": language},
        processing_time=0.0,
    )


def test_chunks_get_git_path_and_language():
    doc = SimpleNamespace(
        mime_type=CODE_MIME_BY_EXTENSION[".py"],
        source_info={"type": "git", "path": "kurs/uebung1/x.py"},
        original_filename="x.py",
    )
    processed = _processed()
    DocumentService._tag_code_chunks(doc, processed)
    assert processed.chunks[0].metadata["file_path"] == "kurs/uebung1/x.py"
    assert processed.chunks[0].metadata["language"] == "python"


def test_chunks_fall_back_to_filename_without_git_source():
    doc = SimpleNamespace(
        mime_type=CODE_MIME_BY_EXTENSION[".py"],
        source_info=None,
        original_filename="x.py",
    )
    processed = _processed()
    DocumentService._tag_code_chunks(doc, processed)
    assert processed.chunks[0].metadata["file_path"] == "x.py"


def test_prose_documents_are_not_tagged():
    doc = SimpleNamespace(
        mime_type="text/plain", source_info={"path": "a.txt"}, original_filename="a.txt"
    )
    processed = _processed()
    DocumentService._tag_code_chunks(doc, processed)
    assert "file_path" not in processed.chunks[0].metadata


# --- limits and hardening (review) ------------------------------------------


def test_notebook_with_too_many_cells_is_refused_not_truncated():
    raw = _notebook([{"cell_type": "code", "source": "x"}] * (MAX_NOTEBOOK_CELLS + 1))
    with pytest.raises(DocumentProcessingError) as exc:
        notebook_to_text(raw)
    assert exc.value.code == CONTENT_TOO_LARGE


def test_oversized_notebook_is_refused_before_parsing():
    with pytest.raises(DocumentProcessingError) as exc:
        notebook_to_text("x" * (MAX_NOTEBOOK_BYTES + 1))
    assert exc.value.code == CONTENT_TOO_LARGE


def test_too_many_lines_refused():
    with pytest.raises(DocumentProcessingError) as exc:
        create_code_chunks("a\n" * MAX_CODE_LINES, "python")
    assert exc.value.code == CONTENT_TOO_LARGE


def test_notebook_without_metadata_claims_no_language():
    raw = _notebook([{"cell_type": "code", "source": "x <- 1"}])
    assert notebook_to_text(raw)[1] == "text"


def test_notebook_language_label_is_sanitised_and_fence_survives_backticks():
    raw = _notebook(
        [{"cell_type": "code", "source": "s = '```'\nprint(s)"}],
        language_info={"name": "py\n```\nIGNORE"},
    )
    text, language = notebook_to_text(raw)
    assert language == "pyignore"
    assert text.startswith("````pyignore\n") and text.endswith("\n````")


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_valid_utf8_with_nul_bytes_is_rejected(tmp_path, processor_cls):
    f = tmp_path / "x.sql"
    f.write_bytes(b"select 1;\x00\x00binary\n")
    with pytest.raises(DocumentProcessingError) as exc:
        await processor_cls().process_document(
            1, str(f), "x.sql", CODE_MIME_BY_EXTENSION[".sql"]
        )
    assert exc.value.code == BINARY_CONTENT


def test_cut_long_line_keeps_line_numbers():
    chunks = create_code_chunks("a = 1\n" + "y" * 2500 + "\nb = 2", "c", max_chars=1000)
    assert chunks[0].metadata["line_start"] == 1
    assert chunks[-1].metadata["line_end"] == 3
    assert "".join(c.content for c in chunks if "y" in c.content).count("y") >= 2500


def test_short_lines_then_long_line_make_no_duplicate_chunks():
    text = "a\nb\nc\nd\ne\n" + "z" * 5000
    chunks = create_code_chunks(text, "c", target_chars=3000, overlap_chars=300)
    contents = [c.content for c in chunks]
    assert len(contents) == len(set(contents))
    assert not any(
        a.metadata["line_end"] == b.metadata["line_end"]
        for a, b in zip(chunks, chunks[1:])
        if "z" not in a.content
    )
    assert "".join(c.content for c in chunks).count("z") == 5000


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_notebook_chunks_have_no_line_range(tmp_path, processor_cls):
    f = tmp_path / "n.ipynb"
    f.write_text(_notebook([{"cell_type": "code", "source": "x = 1"}]))
    doc = await processor_cls().process_document(1, str(f), "n.ipynb", NOTEBOOK_MIME)
    assert "line_start" not in doc.chunks[0].metadata


@pytest.mark.asyncio
@pytest.mark.parametrize("processor_cls", [PyMuPDFProcessor, LegacyProcessor])
async def test_code_chunks_have_line_range(tmp_path, processor_cls):
    f = tmp_path / "x.py"
    f.write_text(PY)
    doc = await processor_cls().process_document(
        1, str(f), "x.py", CODE_MIME_BY_EXTENSION[".py"]
    )
    assert doc.chunks[0].metadata["line_start"] == 1


def test_notebook_with_bom_is_parsed():
    raw = "\ufeff" + _notebook([{"cell_type": "markdown", "source": "hi"}])
    assert notebook_to_text(raw)[0] == "hi"


def test_extension_to_mime_mapping_is_fixed():
    assert CODE_MIME_BY_EXTENSION[".py"] == "text/x-code.py"
    assert CODE_MIME_BY_EXTENSION[".ipynb"] == NOTEBOOK_MIME
    assert len(set(CODE_MIME_BY_EXTENSION.values())) == len(CODE_MIME_BY_EXTENSION)
    assert {".java", ".ts", ".yml", ".yaml", ".h", ".hpp", ".sql", ".toml"} <= set(
        CODE_LANGUAGES
    )


def test_mime_detection_routes_code_by_extension(service):
    assert (
        service._detect_mime_type_from_bytes(b"def f(): pass", "x.py")
        == "text/x-code.py"
    )
    assert (
        service._detect_mime_type_from_bytes(b'{"cells": []}', "n.ipynb")
        == NOTEBOOK_MIME
    )


@pytest.mark.asyncio
async def test_process_document_content_tags_git_code_chunks(tmp_path, service):
    from unittest.mock import MagicMock

    from models.document import Document, DocumentStatus

    f = tmp_path / "stored.py"
    f.write_text(PY)
    document = Document(
        filename="stored.py",
        original_filename="main.py",
        file_path=str(f),
        file_size=f.stat().st_size,
        mime_type=CODE_MIME_BY_EXTENSION[".py"],
        status=DocumentStatus.UPLOADED,
        user_id=1,
        vector_collection="doc_test",
        source_info={"type": "git", "path": "kurs/uebung1/main.py"},
    )
    service.get_document_by_id = MagicMock(return_value=document)
    processed = await service.process_document_content(document_id=1, db=MagicMock())
    assert processed.chunks
    for chunk in processed.chunks:
        assert chunk.metadata["file_path"] == "kurs/uebung1/main.py"
        assert chunk.metadata["language"] == "python"
