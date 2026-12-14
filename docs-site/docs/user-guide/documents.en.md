# Upload and Manage Documents

![Documents Overview](../screenshots/documents/documents-overview.png)

## Supported File Formats

| Format | Extension | Max. Size | Special Features |
|--------|-----------|-----------|-----------------|
| PDF | `.pdf` | 50 MB | Tables, formulas, images |
| Word | `.doc`, `.docx` | 25 MB | Formatting preserved |
| Markdown | `.md` | 10 MB | Code blocks, LaTeX |
| Text | `.txt` | 5 MB | Plain text |

## Upload Documents

### 1. Open "Upload Documents" Tab

Click the **Upload Documents** tab in the navigation.

### 2. Select Files

You have two options:

- **Drag & Drop**: Drag files into the upload area
- **File Browser**: Click **Select Files**

### 3. Monitor Upload Progress

During upload you will see:

- Filename and size
- Progress bar (0–100%)
- Status: "Processing..." then "Processed"

### 4. Wait for Processing

After upload, documents are automatically:

1. Text extracted
2. Split into semantic chunks
3. Indexed in the vector database
4. Prepared for RAG search

| Document Type | Typical Processing Time |
|--------------|------------------------|
| PDF (10 pages) | ~30 seconds |
| Word (20 pages) | ~45 seconds |
| Markdown (5 pages) | ~15 seconds |

!!! tip "Best Practices for Uploads"
    - Use clear filenames (e.g., `Algorithms_Chapter_3.pdf`)
    - Structured documents with headings provide better results
    - Upload related documents in batch

!!! warning "Avoid"
    - Scanned PDFs without OCR
    - Password-protected files
    - Files larger than 50 MB
    - Duplicates

## Import from a Git Repository

Below the upload area you will find the **Import from Git repository** block. It lets you take course material and sample code from a public GitHub repository without downloading the files one by one.

### Steps

1. Enter the repository URL, e.g. `https://github.com/owner/repository`, and click **Check**.
2. ExamCraft reads the repository's file list. Documents and source code are pre-selected; you can deselect single files or use **Select all** / **Select none**.
3. Choose the **visibility** (private, team or institution), just like for an upload.
4. Click **Import selected files**. The import runs in the background; a progress bar shows how many files are done. Failed files are listed with the reason, the others are imported anyway.
5. Each file appears as a regular document in the library and can be used for question generation like an uploaded document.

### Supported file types

| Kind | Extensions |
|----|-------------|
| Documents | `.pdf`, `.doc`, `.docx`, `.txt`, `.md` |
| Source code | `.py`, `.java`, `.kt`, `.js`, `.jsx`, `.ts`, `.tsx`, `.c`, `.h`, `.cpp`, `.hpp`, `.cs`, `.go`, `.rs`, `.rb`, `.php`, `.sql`, `.sh`, `.html`, `.css`, `.json`, `.yml`, `.yaml`, `.toml` |
| Notebooks | `.ipynb` (code and markdown cells) |

Symbolic links and submodules are skipped.

### Limits

| Limit | Default |
|----|-------|
| Files in the repository | 2000 (larger repositories cannot be checked) |
| Size of one file | 10 MB (larger files cannot be selected) |
| Size of the repository | 100 MB |
| Time limit for reading | 60 seconds |

These are default values and can be adjusted by your administration.

!!! info "Good to know"
    - Only **public** repositories on `github.com` are supported. Private repositories and other providers are not possible.
    - The import is a **one-time snapshot**: after the import, ExamCraft shows the branch and commit. Later changes in the repository are not picked up automatically; import the files again if needed.
    - The origin (repository, commit, file path) is shown in the document list and in the source reference of questions.
    - When you **delete** an imported document, its file path is also removed from the import history (not while the import is still running; the audit log entry of the action remains).
    - Before importing, check that you are allowed to use the content (licence of the repository).

## Document Library

The document library displays all uploaded documents in a clear list with filename, upload date, file size, page count, and processing status.

### Search Documents

Enter search terms in the search field. Results are filtered in real-time (filename, tags, content).

**Filters:**

- All formats
- PDF only
- Word only
- Markdown only

### Select Documents for Exams

1. Check the boxes next to the desired documents
2. Click **Create Exam from Selection**
3. You will be redirected to the RAG Exam Creator

### Delete Documents

1. Click the delete icon
2. Confirm the security prompt
3. Document is removed from library and vector database

!!! warning "Attention"
    Deleted documents cannot be recovered.

## Document Preview

Click on the filename of a document in the library to open the preview dialog. It consists of three tabs:

| Tab | Content |
|-----|---------|
| **Metadata** | Filename, upload date, file size, processing status, tags |
| **Original** (default) | The original document depending on type: PDF rendered directly in the browser, Markdown and chat exports as formatted text, plain text in monospace |
| **Chunks** | Internal processing chunks for technical diagnostics |

![Document Preview — Metadata Tab](../screenshots/documents/documents-preview-dialog.png)

![Document Preview — Tab Original (PDF)](../screenshots/documents/documents-preview-original-pdf.png)

![Document Preview — Tab Original (Markdown)](../screenshots/documents/documents-preview-original-md.png)

### Error States

| Error | Cause | Resolution |
|-------|-------|-----------|
| Network Error | Connection interrupted | Reload the page |
| 403 Forbidden | No access to this document | Contact administrator |
| 404 Not Found | Document has been deleted | Remove from library |
| 429 Too Many Requests | Rate limit reached | Wait briefly and try again |
| 500 Server Error | Internal error | Contact administrator |

## Next Steps

After uploading, you can start generating questions directly:

- **[Generate Questions from Documents (RAG)](rag-exam.md)**: Use your documents
  as a knowledge source for AI-powered exam questions.
- **[Review Questions (Review Queue)](review-queue.md)**: Check and approve
  generated questions before they are used in exams.
- **[Document Chat](chatbot.md)**: Ask direct questions to your documents
  (Premium feature).
