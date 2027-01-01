import React, { useState, useEffect, useCallback } from 'react';
import GitSourceInfo from './documents/GitSourceInfo';
import {
  Box,
  Typography,
  Card,
  CardContent,
  Button,
  Chip,
  Grid,
  IconButton,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  Alert,
  CircularProgress,
  LinearProgress,
  Tooltip,
  Menu,
  MenuItem,
  ListItemIcon,
  ListItemText,
  Divider,
  Tabs,
  Tab,
  Paper,
  TextField,
  Stack,
  Snackbar
} from '@mui/material';
import {
  Description,
  PictureAsPdf,
  TextSnippet,
  Code,
  MoreVert,
  Visibility,
  Delete,
  Download,
  Timeline,
  CheckCircle,
  Error as ErrorIcon,
  Schedule,
  CloudUpload,
  PlayArrow,
  Edit,
  Check,
  Close,
  LockOutlined,
  Groups,
  Business,
  SearchOff,
  FilterAltOff,
  LocalOffer
} from '@mui/icons-material';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { useTranslation } from 'react-i18next';
import { getDateLocale } from '../utils/dateLocale';
import { useAuth } from '../contexts/AuthContext';
import { DocumentService } from '../services/DocumentService';
import { translateError } from '../errors';
import { OrgUnitsService } from '../services/orgUnitsService';
import { OrgUnitOut } from '../types/orgUnit';
import { Document, DocumentStatus, DocumentVisibility, DocumentStats, DocumentTag, DocumentListParams } from '../types/document';
import DocumentVisibilityDialog from './DocumentVisibilityDialog';
import { useDocumentLibraryParams } from './documents/useDocumentLibraryParams';
import DocumentLibraryToolbar from './documents/DocumentLibraryToolbar';
import DocumentPagination from './documents/DocumentPagination';
import DocumentTagEditor from './documents/DocumentTagEditor';
import DocumentList from './documents/DocumentList';
import BulkActionsBar from './documents/BulkActionsBar';
import BulkTagsDialog from './documents/BulkTagsDialog';
import DocumentOcrQualityBadges from './documents/DocumentOcrQualityBadges';

const READY_STATUSES: ReadonlyArray<string> = ['processed', 'completed'];
const isInProgress = (doc: Document): boolean =>
  doc.status === DocumentStatus.QUEUED || doc.status === DocumentStatus.PROCESSING;
const isDocumentReady = (status: string | undefined | null): boolean =>
  status != null && READY_STATUSES.includes(status);

/**
 * Pick a localized error key for the ORIGINAL preview based on the HTTP
 * status of a `DocumentFetchError`, falling back to the generic
 * `originalError` key for unmapped statuses.
 *
 * Kept in preference to the error's own `code` (TF-772) because these six
 * sentences are written for this one surface and say more than the backend's
 * generic equivalents: a 401 becomes "session expired — please sign in again",
 * where `documents_preview_failed` could only say the preview failed. The
 * statuses it maps are also mostly ones the backend cannot attach a code to at
 * all — 0 (no HTTP response), 401 (the auth layer), 429/503 (a proxy).
 */
const errorKeyForStatus = (status: number): string => {
  if (status === 0) return 'components.documentLibrary.originalErrorNetwork';
  if (status === 401) return 'components.documentLibrary.originalErrorAuth';
  if (status === 403) return 'components.documentLibrary.originalErrorPermission';
  if (status === 404) return 'components.documentLibrary.originalErrorMissing';
  if (status === 429 || status === 503) return 'components.documentLibrary.originalErrorThrottled';
  if (status >= 500) return 'components.documentLibrary.originalErrorServer';
  return 'components.documentLibrary.originalError';
};

interface DocumentLibraryProps {
  onCreateRAGExam?: (documentIds: number[]) => void;
  refreshTrigger?: number;
}

/**
 * Renders the ORIGINAL preview tab. Dispatches on MIME type / source:
 *   - PDF        -> <object> with blob URL + anchor fallback (Safari)
 *   - Markdown   -> react-markdown + remark-gfm (also chat exports)
 *   - Plain text -> monospace <Paper>
 *   - DOCX       -> info alert; extracted text lives in the CHUNKS tab
 *   - Unknown    -> info alert
 *
 * Bytes come from GET /api/v1/documents/{id}/raw (Content-Disposition: inline).
 * Prop is named `doc` to avoid shadowing the DOM `document` global.
 */
interface OriginalDocumentContentProps {
  doc: Document;
}

// Duck-type DocumentFetchError so the check survives jest auto-mocks
// (where the module-scope class identity may diverge between component
// and test imports).
const isDocumentFetchError = (err: unknown): err is { status: number } => {
  const candidate = err as { name?: string; status?: number } | null | undefined;
  return candidate?.name === 'DocumentFetchError' && typeof candidate.status === 'number';
};

// Source files (`text/x-code.<ext>`) and Jupyter notebooks. Their stored MIME
// type is a routing label of the text pipeline; the content is plain text/JSON.
const isCodeMime = (mime: string): boolean =>
  mime.startsWith('text/x-code.') || mime === 'application/x-ipynb+json';

const OriginalDocumentContent: React.FC<OriginalDocumentContentProps> = ({ doc }) => {
  const { t } = useTranslation();
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  const [textContent, setTextContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  // The error itself, not a rendered message: translating inside the effect
  // would put `t` in its dependency array and re-fetch the document on every
  // language switch. Resolved at render instead, which also means the message
  // follows a language change without a refetch.
  const [failure, setFailure] = useState<{ error: unknown } | null>(null);

  const mime = doc.mime_type || '';
  const isChatExport = doc.metadata?.source === 'chat_export';
  const isPdf = mime === 'application/pdf';
  const isMarkdown =
    mime === 'text/markdown' || mime === 'text/x-markdown' || isChatExport;
  const isPlainText = mime === 'text/plain' || isCodeMime(mime);
  // Match all Word-family MIMEs: classic .doc, .docx, .docm (macro-enabled),
  // .dotx (template). Anything containing 'wordprocessingml' is a Word doc.
  const isDocx = mime.includes('wordprocessingml') || mime === 'application/msword';

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    let createdBlobUrl: string | null = null;

    if (isDocx) {
      setLoading(false);
      return () => {
        controller.abort();
      };
    }

    setLoading(true);
    setFailure(null);

    (async () => {
      try {
        const response = await DocumentService.getDocumentRaw(doc.id);
        if (cancelled) return;

        if (isPdf) {
          const blob = await response.blob();
          if (cancelled) return;
          const url = URL.createObjectURL(blob);
          createdBlobUrl = url;
          setBlobUrl(url);
        } else {
          const text = await response.text();
          if (cancelled) return;
          setTextContent(text);
        }
      } catch (e) {
        if (cancelled) return;
        // AbortError is the expected outcome of unmount/document switch —
        // never surface it as an error to the user.
        if (e instanceof DOMException && e.name === 'AbortError') return;
        setFailure({ error: e });
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
      if (createdBlobUrl) {
        URL.revokeObjectURL(createdBlobUrl);
      }
    };
  }, [doc.id, isPdf, isDocx]);

  if (isDocx) {
    return (
      <Alert severity="info">
        {t('components.documentLibrary.originalDocxPending')}
      </Alert>
    );
  }

  if (loading) {
    return (
      <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'center', py: 4, gap: 1 }}>
        <CircularProgress />
        <Typography variant="caption" color="text.secondary">
          {t('components.documentLibrary.originalLoading')}
        </Typography>
      </Box>
    );
  }

  if (failure) {
    const message =
      isDocumentFetchError(failure.error)
        ? t(errorKeyForStatus(failure.error.status))
        : translateError(failure.error, t, 'components.documentLibrary.originalError');
    return <Alert severity="error">{message}</Alert>;
  }

  if (isPdf && blobUrl) {
    // <object> renders PDFs in Chrome/Firefox/Edge and degrades to the
    // fallback <a> on Safari (which refuses to render `blob:` PDFs in an
    // embedded viewer). `sandbox` is intentionally omitted: an empty
    // sandbox blocks PDF.js scripts in Firefox and blanks the viewer.
    return (
      <Box
        sx={{
          height: 600,
          border: 1,
          borderColor: 'divider',
          borderRadius: 1,
          overflow: 'hidden',
          display: 'flex',
          flexDirection: 'column',
        }}
      >
        <object
          data={blobUrl}
          type="application/pdf"
          aria-label={doc.original_filename}
          style={{ width: '100%', flex: 1 }}
        >
          <Box sx={{ p: 3, textAlign: 'center' }}>
            <Typography variant="body2" gutterBottom>
              {t('components.documentLibrary.originalPdfFallback')}
            </Typography>
            <Button
              variant="outlined"
              component="a"
              href={blobUrl}
              target="_blank"
              rel="noopener noreferrer"
              download={doc.original_filename}
            >
              {t('components.documentLibrary.originalOpenInNewTab')}
            </Button>
          </Box>
        </object>
      </Box>
    );
  }

  if (isMarkdown && textContent !== null) {
    return (
      <Paper
        variant="outlined"
        sx={{
          p: 3,
          maxHeight: 600,
          overflow: 'auto',
          '& pre': {
            bgcolor: 'grey.100',
            p: 1,
            borderRadius: 1,
            overflow: 'auto',
          },
          '& code': {
            bgcolor: 'grey.100',
            px: 0.5,
            borderRadius: 0.5,
            fontSize: '0.875em',
          },
        }}
      >
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{textContent}</ReactMarkdown>
      </Paper>
    );
  }

  if (isPlainText && textContent !== null) {
    return (
      <Paper
        variant="outlined"
        sx={{
          p: 3,
          maxHeight: 600,
          overflow: 'auto',
          fontFamily: 'monospace',
          fontSize: '0.875rem',
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
        }}
      >
        {textContent}
      </Paper>
    );
  }

  return (
    <Alert severity="info">
      {t('components.documentLibrary.originalUnsupported')}
    </Alert>
  );
};

/**
 * True for a 403 from the API (DocumentFetchError). Duck-typed rather than
 * `instanceof` so it also holds for errors crossing a module mock boundary.
 * Checks both `name` and `status` — same stricter pattern already used for
 * OriginalDocumentContent's fetch errors above — so an unrelated object that
 * merely happens to carry a `.status === 403` isn't misread as a permission
 * failure.
 */
const isPermissionDenied = (err: unknown): boolean => {
  const maybeFetchErr = err as { name?: string; status?: number } | null;
  return (
    maybeFetchErr != null &&
    typeof maybeFetchErr === 'object' &&
    maybeFetchErr.name === 'DocumentFetchError' &&
    maybeFetchErr.status === 403
  );
};

// Icon per visibility tier, shared by the card indicator and the context menu.
const VISIBILITY_ICONS: Record<DocumentVisibility, typeof LockOutlined> = {
  [DocumentVisibility.PRIVATE]: LockOutlined,
  [DocumentVisibility.TEAM]: Groups,
  [DocumentVisibility.INSTITUTION]: Business,
};

const DocumentLibrary: React.FC<DocumentLibraryProps> = ({
  onCreateRAGExam,
  refreshTrigger
}) => {
  const { t, i18n } = useTranslation();
  const { user } = useAuth();
  const hasInstitution = Boolean(user?.institution_id);
  const institutionName = user?.institution?.name ?? '';
  const isOwner = (document: Document): boolean =>
    user != null && document.user_id != null && document.user_id === user.id;

  // TF-620: caller's own Org-Unit memberships, for the 'team' visibility
  // option in DocumentVisibilityDialog. Fetched once, not per dialog open.
  const [myOrgUnits, setMyOrgUnits] = useState<OrgUnitOut[]>([]);
  const [orgUnitsLoadError, setOrgUnitsLoadError] = useState(false);
  useEffect(() => {
    OrgUnitsService.mine()
      .then(res => { setMyOrgUnits(res.items); setOrgUnitsLoadError(false); })
      .catch((err) => {
        console.error('Failed to load Org-Unit memberships:', err);
        setMyOrgUnits([]);
        setOrgUnitsLoadError(true);
      });
  }, []);

  // --- TF-355: server-side pagination + filtering ---
  // `view` drives the toolbar toggle; card-vs-list rendering is Phase 3
  const { params, view, setParam, resetFilters } = useDocumentLibraryParams();

  const [documents, setDocuments] = useState<Document[]>([]);
  const [loading, setLoading] = useState(true);
  const [hasLoadedOnce, setHasLoadedOnce] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedDocuments, setSelectedDocuments] = useState<number[]>([]);

  // Server-side stats, total count and page count
  const [stats, setStats] = useState<DocumentStats | null>(null);
  const [total, setTotal] = useState(0);
  const [libTotalPages, setLibTotalPages] = useState(0);

  // Available tags for the toolbar autocomplete
  const [availableTags, setAvailableTags] = useState<DocumentTag[]>([]);

  const [menuAnchor, setMenuAnchor] = useState<{ element: HTMLElement; documentId: number } | null>(null);
  const [deleteDialog, setDeleteDialog] = useState<{ open: boolean; document: Document | null }>({
    open: false,
    document: null
  });
  const [previewDialog, setPreviewDialog] = useState<{ open: boolean; document: Document | null }>({
    open: false,
    document: null
  });
  const [previewTab, setPreviewTab] = useState(0);
  // TF-381: when the preview is opened via the «Tags bearbeiten» menu entry we
  // land on the Metadata tab and scroll straight to the tag editor.
  const [scrollToTagEditor, setScrollToTagEditor] = useState(false);
  const tagEditorRef = React.useRef<HTMLDivElement>(null);
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const [documentContent, setDocumentContent] = useState<string | null>(null);
  const [processingDocumentId, setProcessingDocumentId] = useState<number | null>(null);

  // Inline title rename state
  const [editingDocumentId, setEditingDocumentId] = useState<number | null>(null);
  const [editingValue, setEditingValue] = useState('');
  const [renaming, setRenaming] = useState(false);

  // Visibility quick-edit state (TF-354)
  const [visibilityDialog, setVisibilityDialog] = useState<{ open: boolean; document: Document | null }>({
    open: false,
    document: null,
  });
  const [savingVisibility, setSavingVisibility] = useState(false);
  const [visibilityError, setVisibilityError] = useState<string | null>(null);

  // --- Bulk action state (TF-355 Phase 3, Task 4) ---
  const [bulkVisibilityDialog, setBulkVisibilityDialog] = useState<{ open: boolean }>({ open: false });
  const [bulkVisibilitySaving, setBulkVisibilitySaving] = useState(false);
  const [bulkTagsDialog, setBulkTagsDialog] = useState<{ open: boolean }>({ open: false });
  const [bulkTagsSaving, setBulkTagsSaving] = useState(false);
  const [bulkDeleteDialog, setBulkDeleteDialog] = useState<{ open: boolean }>({ open: false });
  const [bulkDeleteSaving, setBulkDeleteSaving] = useState(false); // double-submit guard
  const [bulkMessage, setBulkMessage] = useState<{
    text: string;
    severity: 'success' | 'warning' | 'info' | 'error';
  } | null>(null);

  // Pagination state for large documents
  const [documentChunks, setDocumentChunks] = useState<any[]>([]);
  const [currentPage, setCurrentPage] = useState(1);
  const [totalPages, setTotalPages] = useState(0);
  const [totalChunks, setTotalChunks] = useState(0);
  const [chunksPageSize] = useState(10); // Chunks per page
  const [chunksLoading, setChunksLoading] = useState(false);
  const [chunksError, setChunksError] = useState<string | null>(null);

  // paramsRef keeps loadDocuments stable across params changes while still
  // accessing the latest params at call time.
  const paramsRef = React.useRef(params);
  paramsRef.current = params;

  // Monotonic request token guarding against stale-response races (TF-366):
  // every loadDocuments call claims the next id, and only the most recent
  // request may apply its result. A slow earlier request (e.g. page N) that
  // resolves after a newer filter/page request is discarded, so it can never
  // overwrite fresh documents/total/stats with outdated ones.
  const requestIdRef = React.useRef(0);

  // Define loadDocuments before useEffect hooks that use it
  const loadDocuments = useCallback(async (showLoading: boolean = true) => {
    const requestId = ++requestIdRef.current;
    try {
      if (showLoading && !hasLoadedOnce) {
        setLoading(true);
      }
      setError(null);
      const res = await DocumentService.listDocuments(paramsRef.current);
      // Discard the response if a newer request has superseded this one.
      if (requestId !== requestIdRef.current) {
        return;
      }
      setDocuments(res.documents);
      setStats(res.stats);
      setTotal(res.total);
      setLibTotalPages(res.total_pages);
    } catch (err) {
      // Only surface errors from the most recent request; a stale failure
      // must not replace fresh data with an error banner.
      if (requestId !== requestIdRef.current) {
        return;
      }
      setError(translateError(err, t, 'components.documentLibrary.loadError'));
    } finally {
      // Only the most recent request controls the loading / initial-load flags.
      if (requestId === requestIdRef.current) {
        setLoading(false);
        // Mark that we've loaded at least once
        if (!hasLoadedOnce) {
          setHasLoadedOnce(true);
        }
      }
    }
  }, [hasLoadedOnce, t]);

  // Re-fetch whenever params change (search, filters, page, page_size) or refresh is triggered.
  // JSON.stringify(params) is used as dependency for stable deep comparison of the params object.
  useEffect(() => {
    loadDocuments(true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [JSON.stringify(params), refreshTrigger]); // eslint-disable-line react-hooks/exhaustive-deps

  // Auto-refresh while documents are waiting or being processed
  useEffect(() => {
    const hasProcessingDocs = documents.some(isInProgress);

    if (!hasProcessingDocs) {
      return; // No processing documents, no need to refresh
    }

    // Refresh every 5 seconds while there are processing documents
    const intervalId = setInterval(() => {
      loadDocuments(false); // Background refresh without loading state
    }, 5000);

    // Cleanup: Stop interval when component unmounts or no more processing docs
    return () => {
      clearInterval(intervalId);
    };
  }, [documents, loadDocuments]); // Re-run when documents change

  // Fetch available tags once on mount for toolbar autocomplete
  useEffect(() => {
    DocumentService.listDocumentTags()
      .then(setAvailableTags)
      // eslint-disable-next-line no-console
      .catch((err) => { console.error('Failed to load document tags:', err); setAvailableTags([]); });
  }, []);

  const getFileIcon = (mimeType: string) => {
    if (mimeType.includes('pdf')) return <PictureAsPdf color="error" />;
    if (isCodeMime(mimeType)) return <Code color="secondary" />;
    if (mimeType.includes('text')) return <TextSnippet color="info" />;
    if (mimeType.includes('word') || mimeType.includes('document')) return <Description color="primary" />;
    if (mimeType.includes('markdown')) return <Code color="success" />;
    return <Description />;
  };

  /**
   * Resolve a localised error message for a failed document.
   * Looks up `metadata.error_code` in i18n; falls back to the raw English
   * `error` string when the code is unknown to keep the user informed.
   */
  const resolveErrorMessage = (document: Document): string => {
    const code = document.metadata?.error_code;
    if (code) {
      const i18nKey = `components.documentLibrary.errorMessages.${code}`;
      const localised = t(i18nKey);
      if (localised && localised !== i18nKey) {
        return localised;
      }
    }
    return document.metadata?.error
      || document.metadata?.vector_embedding_error
      || t('components.documentLibrary.errorMessages.unknown_error');
  };

  const getStatusChip = (status: DocumentStatus, document?: Document) => {
    switch (status) {
      case DocumentStatus.UPLOADED:
        return <Chip icon={<CloudUpload />} label={t('components.documentLibrary.statusUploaded')} color="default" size="small" />;
      case DocumentStatus.QUEUED:
        return <Chip icon={<Schedule />} label={t('components.documentLibrary.statusQueued')} color="default" size="small" />;
      case DocumentStatus.PROCESSING:
        return <Chip icon={<Schedule />} label={t('components.documentLibrary.statusProcessing')} color="warning" size="small" />;
      case DocumentStatus.PROCESSED:
        return <Chip icon={<CheckCircle />} label={t('components.documentLibrary.statusProcessed')} color="success" size="small" />;
      case DocumentStatus.ERROR: {
        const errorChip = (
          <Chip icon={<ErrorIcon />} label={t('components.documentLibrary.statusError')} color="error" size="small" />
        );
        if (!document) return errorChip;
        const tooltipText = t('components.documentLibrary.errorTooltip', {
          code: document.metadata?.error_code || 'unknown_error',
          filename: document.metadata?.error_details?.filename || document.original_filename,
        });
        return <Tooltip title={tooltipText}>{errorChip}</Tooltip>;
      }
      default:
        return <Chip label={t('components.documentLibrary.statusUnknown')} color="default" size="small" />;
    }
  };

  const formatFileSize = (bytes: number): string => {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
  };

  const formatDate = (dateString: string): string => {
    return new Date(dateString).toLocaleDateString(getDateLocale(i18n.language), {
      year: 'numeric',
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit'
    });
  };

  const handleDocumentSelect = (documentId: number) => {
    setSelectedDocuments(prev =>
      prev.includes(documentId)
        ? prev.filter(id => id !== documentId)
        : [...prev, documentId]
    );
  };

  // TF-355 Phase 3: select-all for list view
  const handleToggleSelectAll = () => {
    setSelectedDocuments(prev =>
      documents.length > 0 && documents.every(d => prev.includes(d.id))
        ? prev.filter(id => !documents.some(d => d.id === id))
        : Array.from(new Set([...prev, ...documents.map(d => d.id)]))
    );
  };

  // Prefer the backend's error code — for a 403 that is
  // `documents_rename_owner_only`, which explains the restriction the generic
  // fallback cannot (TF-606). Until TF-772 this read the backend's `detail`
  // text directly; the code resolves to the same sentence from the frontend
  // locales, but in the UI language rather than the request's, and an
  // unrecognised or missing code falls through to the localized default
  // instead of leaking an empty string.
  const renameErrorMessage = (err: unknown): string =>
    translateError(err, t, 'components.documentLibrary.renameError');

  // TF-355 Phase 3: rename handler for list view (independent of card-view state).
  //
  // Contract with DocumentList's handleSaveRename (TF-606): this resolves
  // normally for both a successful rename AND a 403 (owner-only, never
  // retryable — the error is already surfaced via setError, and the caller
  // should close its inline editor same as on success). It rejects for any
  // other failure so the caller can keep its editor open with the typed
  // value intact, mirroring the card-view's handleSaveRename below.
  const handleRenameDocument = async (id: number, name: string) => {
    const trimmed = name.trim();
    const payload = trimmed.length === 0 ? null : trimmed;
    try {
      const updated = await DocumentService.renameDocument(id, payload);
      setDocuments(prev => prev.map(d => (d.id === updated.id ? { ...d, ...updated } : d)));
      setError(null);
    } catch (err) {
      setError(renameErrorMessage(err));
      if (!isPermissionDenied(err)) {
        throw err;
      }
    }
  };

  const handleMenuOpen = (event: React.MouseEvent<HTMLElement>, documentId: number) => {
    setMenuAnchor({ element: event.currentTarget, documentId });
  };

  const handleMenuClose = () => {
    setMenuAnchor(null);
  };

  const handlePreview = async (document: Document) => {
    setPreviewDialog({ open: true, document });
    // Open ORIGINAL by default when the document is ready; the tab itself
    // is disabled (and METADATEN is opened) until processing finishes.
    setPreviewTab(isDocumentReady(document.status) ? 1 : 0);
    setDocumentContent(null);
    setDocumentChunks([]);
    setChunksError(null);
    setCurrentPage(1);
    handleMenuClose();

    // Pre-fetch chunks so switching to the CHUNKS tab feels instant.
    if (isDocumentReady(document.status)) {
      await loadDocumentChunksPaginated(document.id, 1);
    }
  };

  // TF-381: direct, discoverable jump to the tag editor. Opens the preview on
  // the Metadata tab (index 0, where DocumentTagEditor lives) instead of the
  // ORIGINAL default, and flags the editor to be scrolled into view. Mirrors
  // handlePreview's chunk pre-fetch so the CHUNKS tab still works from here.
  const handleEditTags = async (document: Document) => {
    setPreviewDialog({ open: true, document });
    setPreviewTab(0);
    setDocumentContent(null);
    setDocumentChunks([]);
    setChunksError(null);
    setCurrentPage(1);
    setScrollToTagEditor(true);
    handleMenuClose();

    if (isDocumentReady(document.status)) {
      await loadDocumentChunksPaginated(document.id, 1);
    }
  };

  // TF-381: once the Metadata tab is rendered, bring the tag editor into view.
  // The Dialog mounts its portal content a frame after `open` flips, so the ref
  // is briefly null — retry on the next frame(s) until it attaches. Guarded for
  // environments (e.g. jsdom) where scrollIntoView is unavailable.
  useEffect(() => {
    if (!scrollToTagEditor || !previewDialog.open || previewTab !== 0) return;
    let raf = 0;
    let attempts = 0;
    const scrollWhenReady = () => {
      const el = tagEditorRef.current;
      if (el && typeof el.scrollIntoView === 'function') {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        setScrollToTagEditor(false);
      } else if (attempts < 10) {
        attempts += 1;
        raf = window.requestAnimationFrame(scrollWhenReady);
      } else {
        setScrollToTagEditor(false);
      }
    };
    raf = window.requestAnimationFrame(scrollWhenReady);
    return () => window.cancelAnimationFrame(raf);
  }, [scrollToTagEditor, previewDialog.open, previewTab]);

  const loadDocumentChunksPaginated = async (documentId: number, page: number) => {
    try {
      setChunksLoading(true);
      setChunksError(null);
      const response = await DocumentService.getDocumentChunksPaginated(
        documentId,
        page,
        chunksPageSize
      );

      setDocumentChunks(response.chunks);
      setCurrentPage(response.current_page);
      setTotalPages(response.total_pages);
      setTotalChunks(response.total_chunks);
    } catch (err) {
      // Default tab is ORIGINAL, so a chunk-load failure would otherwise be
      // invisible until the user clicks CHUNKS. Surface it via state so the
      // CHUNKS tab can show an Alert instead of an empty list.
      // eslint-disable-next-line no-console
      console.error('Failed to load document chunks:', err);
      setDocumentChunks([]);
      setChunksError(translateError(err, t, 'components.documentLibrary.chunksLoadError'));
    } finally {
      setChunksLoading(false);
    }
  };

  const handleDelete = (document: Document) => {
    setDeleteDialog({ open: true, document });
    handleMenuClose();
  };

  const confirmDelete = async () => {
    if (!deleteDialog.document) return;

    try {
      await DocumentService.deleteDocument(deleteDialog.document.id);
      setDocuments(prev => prev.filter(doc => doc.id !== deleteDialog.document!.id));
      setSelectedDocuments(prev => prev.filter(id => id !== deleteDialog.document!.id));
      setDeleteDialog({ open: false, document: null });
    } catch (err) {
      setError(translateError(err, t, 'components.documentLibrary.deleteError'));
    }
  };

  const handleDownload = async (document: Document) => {
    try {
      // Use original_filename for user-friendly download name
      await DocumentService.downloadDocument(document.id, document.original_filename);
      handleMenuClose();
    } catch (err) {
      setError(translateError(err, t, 'components.documentLibrary.downloadError'));
    }
  };

  const handleStartRename = (document: Document) => {
    setEditingDocumentId(document.id);
    setEditingValue(document.display_name ?? document.title);
  };

  const handleCancelRename = () => {
    setEditingDocumentId(null);
    setEditingValue('');
  };

  const handleSaveRename = async () => {
    // Guard against double-fire from rapid Enter keypresses or
    // simultaneous Save-button clicks while a request is in flight.
    if (renaming || editingDocumentId === null) return;
    const trimmed = editingValue.trim();
    // Empty value clears the override and falls back to the resolver chain
    const payload = trimmed.length === 0 ? null : trimmed;
    try {
      setRenaming(true);
      const updated = await DocumentService.renameDocument(editingDocumentId, payload);
      setDocuments(prev =>
        prev.map(d => (d.id === updated.id ? { ...d, ...updated } : d))
      );
      setEditingDocumentId(null);
      setEditingValue('');
      setError(null);
    } catch (err) {
      setError(renameErrorMessage(err));
      // A 403 means the rename was never permitted (owner-only) — e.g. the
      // caller lost ownership while the field was open. Retrying can't
      // succeed, so close the editor instead of inviting another attempt.
      // Any other failure keeps the field (and the typed value) alive.
      if (isPermissionDenied(err)) {
        setEditingDocumentId(null);
        setEditingValue('');
      }
    } finally {
      setRenaming(false);
    }
  };

  const handleOpenVisibility = (document: Document) => {
    setVisibilityError(null);
    setVisibilityDialog({ open: true, document });
    handleMenuClose();
  };

  const handleCloseVisibility = () => {
    if (savingVisibility) return;
    setVisibilityDialog({ open: false, document: null });
    setVisibilityError(null);
  };

  const handleSaveVisibility = async (
    newVisibility: DocumentVisibility,
    orgUnitId?: number | null,
  ) => {
    const target = visibilityDialog.document;
    if (!target) return;
    try {
      setSavingVisibility(true);
      setVisibilityError(null);
      const updated = await DocumentService.updateVisibility(target.id, newVisibility, orgUnitId);
      setDocuments(prev =>
        prev.map(d => (d.id === updated.id ? { ...d, ...updated } : d)),
      );
      setVisibilityDialog({ open: false, document: null });
    } catch (err) {
      setVisibilityError(
        translateError(err, t, 'components.documentVisibility.saveError'),
      );
    } finally {
      setSavingVisibility(false);
    }
  };

  const handleProcess = async (document: Document) => {
    try {
      setProcessingDocumentId(document.id);
      handleMenuClose();

      // Start processing (async in the backend) - DO NOT WAIT!
      await DocumentService.processDocument(document.id, true);

      // Reload documents IMMEDIATELY - processing runs in the background!
      await loadDocuments();

      setError(null);

    } catch (err) {
      setError(translateError(err, t, 'components.documentLibrary.processError'));
    } finally {
      setProcessingDocumentId(null);
    }
  };

  const handleCreateRAGExam = () => {
    if (onCreateRAGExam && selectedDocuments.length > 0) {
      onCreateRAGExam(selectedDocuments);
    }
  };

  // --- Bulk helpers (TF-355 Phase 3, Task 4) ---
  // selectedDocs: docs on the current page that are in the selection set.
  // bulk visibility/tags act on the current page only (cross-page is out of scope).
  const selectedDocs = () => documents.filter((d) => selectedDocuments.includes(d.id));

  // Bulk Visibility
  const openBulkVisibility = () => setBulkVisibilityDialog({ open: true });
  const handleCloseBulkVisibility = () => {
    if (bulkVisibilitySaving) return;
    setBulkVisibilityDialog({ open: false });
  };
  const handleBulkVisibilitySave = async (v: DocumentVisibility, orgUnitId?: number | null) => {
    // base counts on current page's selection only — cross-page bulk is out of scope
    const onPageSelected = selectedDocs();
    const owned = onPageSelected.filter(isOwner);
    const total = onPageSelected.length;
    const skipped = total - owned.length;
    let changed = 0;
    let failed = 0; // track real API failures separately from owner-skips
    setBulkVisibilitySaving(true);
    for (const d of owned) {
      try {
        await DocumentService.updateVisibility(d.id, v, orgUnitId);
        changed++;
      } catch (err) {
        failed++;
        console.error(`[BulkVisibility] failed for doc ${d.id}:`, err);
      }
    }
    setBulkVisibilityDialog({ open: false });
    setBulkVisibilitySaving(false);
    await loadDocuments(false);
    setSelectedDocuments([]); // clear selection once the bulk run finishes (including partial failures)
    const summaryText = failed > 0
      ? t(
          'components.documentLibrary.bulk.visibilitySummaryWithErrors',
          `${changed} von ${total} geändert, ${skipped} übersprungen, ${failed} Fehler`,
          { changed, total, skipped, failed },
        )
      : t(
          'components.documentLibrary.bulk.visibilitySummary',
          `${changed} von ${total} geändert, ${skipped} übersprungen`,
          { changed, total, skipped },
        );
    setBulkMessage({
      text: summaryText,
      severity: failed > 0 ? 'error' : skipped > 0 && changed === 0 ? 'warning' : 'success',
    });
  };

  // Bulk Tags
  const openBulkTags = () => setBulkTagsDialog({ open: true });
  const handleCloseBulkTags = () => {
    if (bulkTagsSaving) return;
    setBulkTagsDialog({ open: false });
  };
  const handleBulkTagsApply = async (mode: 'add' | 'remove', tagIds: number[]) => {
    // base counts on current page's selection only — cross-page bulk is out of scope
    const onPageSelected = selectedDocs();
    const owned = onPageSelected.filter(isOwner);
    const skipped = onPageSelected.length - owned.length;
    let changed = 0;
    let failed = 0; // track real API failures separately from owner-skips
    setBulkTagsSaving(true);
    for (const d of owned) {
      try {
        if (mode === 'add') {
          // Filter out tagIds the doc already has to avoid redundant calls
          const idsToAdd = tagIds.filter(
            (tid) => !(d.tags ?? []).some((t) => t.id === tid),
          );
          if (idsToAdd.length > 0) {
            await DocumentService.attachDocumentTags(d.id, idsToAdd);
            changed++; // only count doc if at least one tag operation ran
          }
          // else: no-op (all tags already present) — do NOT increment changed
        } else {
          // Remove only tags the doc actually has
          const idsToRemove = tagIds.filter((tid) =>
            (d.tags ?? []).some((t) => t.id === tid),
          );
          if (idsToRemove.length > 0) {
            for (const tid of idsToRemove) {
              await DocumentService.detachDocumentTag(d.id, tid);
            }
            changed++; // only count doc if at least one tag operation ran
          }
          // else: no-op (none of the tags present) — do NOT increment changed
        }
      } catch (err) {
        failed++;
        console.error(`[BulkTags] failed for doc ${d.id}:`, err);
      }
    }
    setBulkTagsDialog({ open: false });
    setBulkTagsSaving(false);
    await loadDocuments(false);
    setSelectedDocuments([]); // clear selection once the bulk run finishes (including partial failures)
    const summaryText = failed > 0
      ? t(
          'components.documentLibrary.bulk.tagsSummaryWithErrors',
          `Tags aktualisiert für ${changed} Dokumente, ${skipped} übersprungen, ${failed} Fehler`,
          { changed, skipped, failed },
        )
      : t(
          'components.documentLibrary.bulk.tagsSummary',
          `Tags aktualisiert für ${changed} Dokumente, ${skipped} übersprungen`,
          { changed, skipped },
        );
    setBulkMessage({
      text: summaryText,
      severity: failed > 0 ? 'error' : skipped > 0 && changed === 0 ? 'warning' : 'success',
    });
  };

  // Bulk Delete
  const openBulkDelete = () => setBulkDeleteDialog({ open: true });
  // prevent closing while delete is in-flight (mirrors handleCloseVisibility pattern)
  const handleCloseBulkDelete = () => {
    if (bulkDeleteSaving) return;
    setBulkDeleteDialog({ open: false });
  };
  const handleBulkDeleteConfirm = async () => {
    if (bulkDeleteSaving) return; // double-submit guard
    // Delete genuinely handles cross-page: deleteDocument only needs the id,
    // not the full doc object, so selectedDocuments (all pages) is correct here.
    const ids = [...selectedDocuments];
    let deleted = 0;
    let failed = 0;
    setBulkDeleteSaving(true);
    try {
      for (const id of ids) {
        try {
          await DocumentService.deleteDocument(id);
          deleted++;
        } catch (err) {
          failed++;
          // eslint-disable-next-line no-console
          console.error(`[BulkDelete] failed for doc ${id}:`, err);
        }
      }
    } finally {
      setBulkDeleteSaving(false);
    }
    setSelectedDocuments([]);
    setBulkDeleteDialog({ open: false });
    await loadDocuments(false);
    const deleteText = failed > 0
      ? t(
          'components.documentLibrary.bulk.deleteSummaryWithErrors',
          `${deleted} Dokument(e) gelöscht, ${failed} fehlgeschlagen`,
          { deleted, failed },
        )
      : t(
          'components.documentLibrary.bulk.deleteSummary',
          `${deleted} Dokument(e) gelöscht`,
          { deleted },
        );
    setBulkMessage({
      text: deleteText,
      severity: failed > 0 ? 'error' : 'success',
    });
  };

  // Visibility indicator next to the title (TF-354).
  // Owners get a clickable button that opens the quick-edit dialog; everyone
  // else sees a static informational icon.
  const renderVisibilityIcon = (document: Document) => {
    const isTeam = document.visibility === DocumentVisibility.TEAM;
    const isInstitution = document.visibility === DocumentVisibility.INSTITUTION;
    const VisIcon = VISIBILITY_ICONS[document.visibility ?? DocumentVisibility.PRIVATE] ?? LockOutlined;
    const label = isTeam
      ? document.org_unit_name
        ? t('components.documentLibrary.visibilityTeam', { orgUnit: document.org_unit_name })
        : t('components.documentLibrary.visibilityTeamGeneric')
      : isInstitution
        ? t('components.documentLibrary.visibilityInstitution')
        : t('components.documentLibrary.visibilityPrivate');
    const owner = isOwner(document);
    const tooltip = owner
      ? `${label} — ${t('components.documentLibrary.visibilityClickToChange')}`
      : label;
    const icon = <VisIcon fontSize="small" color={isTeam || isInstitution ? 'primary' : 'action'} />;
    return (
      <Tooltip title={tooltip}>
        {owner ? (
          <IconButton
            size="small"
            aria-label={t('components.documentLibrary.visibilityEditAria')}
            onClick={(e) => {
              e.stopPropagation();
              handleOpenVisibility(document);
            }}
            sx={{ p: 0.25 }}
          >
            {icon}
          </IconButton>
        ) : (
          <Box component="span" sx={{ display: 'inline-flex', p: 0.25 }}>
            {icon}
          </Box>
        )}
      </Tooltip>
    );
  };

  const canCreateRAGExam = selectedDocuments.length > 0 &&
    selectedDocuments.every(id => {
      const doc = documents?.find(d => d.id === id);
      return doc?.status === DocumentStatus.PROCESSED && doc?.has_vectors;
    });

  // Only show loading spinner on initial load, not on background refreshes
  // Use hasLoadedOnce to persist the state even if component remounts
  if (loading && !hasLoadedOnce) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', alignItems: 'center', minHeight: 200 }}>
        <CircularProgress />
      </Box>
    );
  }

  // TF-355 Phase 6: Page-aware auto-refresh helpers.
  // pageHasProcessing: true only when a QUEUED or PROCESSING doc exists on the *current* page —
  // the polling effect (above) uses the same condition, so polls only when this is true.
  // processingOnOtherPages: in_progress > 0 but none on this page → show hint badge,
  // do NOT poll (polling an unchanged page would be futile).
  const pageHasProcessing = documents.some(isInProgress);
  const processingOnOtherPages = !!stats && stats.in_progress > 0 && !pageHasProcessing;

  // TF-355 Phase 3: Three-way empty state (hoisted for readability)
  const hasFiltersOrSearch = !!(
    params.q ||
    params.status.length ||
    params.mime_family.length ||
    params.tag_ids.length ||
    params.visibility
  );
  const emptyState = (() => {
    if (!hasFiltersOrSearch && total === 0) {
      // No-upload state: genuinely empty library
      return (
        <Card>
          <CardContent sx={{ textAlign: 'center', py: 6 }}>
            <Description sx={{ fontSize: 64, color: 'text.secondary', mb: 2 }} />
            <Typography variant="h6" color="text.secondary" gutterBottom>
              {t('components.documentLibrary.noDocuments')}
            </Typography>
            <Typography variant="body2" color="text.secondary">
              {t('components.documentLibrary.noDocumentsHint')}
            </Typography>
          </CardContent>
        </Card>
      );
    }
    if (params.q) {
      // Search-no-hits state: search term active but no results
      return (
        <Card>
          <CardContent sx={{ textAlign: 'center', py: 6 }}>
            <SearchOff sx={{ fontSize: 64, color: 'text.secondary', mb: 2 }} />
            <Typography variant="h6" color="text.secondary" gutterBottom>
              {t('components.documentLibrary.empty.searchNoHits', { query: params.q })}
            </Typography>
            <Button
              variant="outlined"
              onClick={() => setParam('q', undefined)}
              sx={{ mt: 1 }}
            >
              {t('components.documentLibrary.empty.clearSearch')}
            </Button>
          </CardContent>
        </Card>
      );
    }
    // Filter-no-hits state: active filters (or stale high page) but no results
    return (
      <Card>
        <CardContent sx={{ textAlign: 'center', py: 6 }}>
          <FilterAltOff sx={{ fontSize: 64, color: 'text.secondary', mb: 2 }} />
          <Typography variant="h6" color="text.secondary" gutterBottom>
            {t('components.documentLibrary.empty.filterNoHits')}
          </Typography>
          <Button
            variant="outlined"
            onClick={resetFilters}
            sx={{ mt: 1 }}
          >
            {t('components.documentLibrary.empty.resetFilters')}
          </Button>
        </CardContent>
      </Card>
    );
  })();

  return (
    <Box>
      {/* Header */}
      <Box sx={{ mb: 3 }}>
        <Typography variant="h6">
          {t('components.documentLibrary.title', { count: documents.length })}
        </Typography>
      </Box>

      {/* Error Alert */}
      {error && (
        <Alert severity="error" sx={{ mb: 3 }} onClose={() => setError(null)}>
          {error}
        </Alert>
      )}

      {/* TF-355: Toolbar (search, filters, view toggle) */}
      <Box sx={{ mb: 3 }}>
        <DocumentLibraryToolbar
          params={params}
          view={view}
          availableTags={availableTags}
          onChange={(k, v) => setParam(k as keyof DocumentListParams | 'view', v)}
          onReset={resetFilters}
        />
      </Box>

      {/* Statistics — driven from server-side stats (TF-355) */}
      <Box sx={{ mb: 3 }}>
        <Grid container spacing={2}>
          <Grid item xs={6} sm={3}>
            <Card
              variant="outlined"
              onClick={resetFilters}
              sx={{ cursor: 'pointer', '&:hover': { boxShadow: 2 } }}
            >
              <CardContent sx={{ textAlign: 'center', py: 2 }}>
                <Typography variant="h4" color="primary">
                  {stats?.total ?? 0}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  {t('components.documentLibrary.statsTotal')}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
          <Grid item xs={6} sm={3}>
            <Card
              variant="outlined"
              onClick={() => setParam('status', ['processed'])}
              sx={{
                cursor: 'pointer',
                '&:hover': { boxShadow: 2 },
                ...(params.status?.includes('processed') && {
                  borderColor: 'success.main',
                  borderWidth: 2,
                }),
              }}
            >
              <CardContent sx={{ textAlign: 'center', py: 2 }}>
                <Typography variant="h4" color="success.main">
                  {stats?.processed ?? 0}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  {t('components.documentLibrary.statsProcessed')}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
          <Grid item xs={6} sm={3}>
            <Card variant="outlined">
              <CardContent sx={{ textAlign: 'center', py: 2 }}>
                <Typography variant="h4" color="info.main">
                  {stats?.with_vectors ?? 0}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  {t('components.documentLibrary.statsWithVectors')}
                </Typography>
              </CardContent>
            </Card>
          </Grid>
          <Grid item xs={6} sm={3}>
            <Card
              variant="outlined"
              onClick={() => setParam('status', ['processing'])}
              sx={{
                cursor: 'pointer',
                '&:hover': { boxShadow: 2 },
                ...(params.status?.includes('processing') && {
                  borderColor: 'warning.main',
                  borderWidth: 2,
                }),
              }}
            >
              <CardContent sx={{ textAlign: 'center', py: 2 }}>
                <Typography variant="h4" color="warning.main">
                  {stats?.in_progress ?? 0}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  {t('components.documentLibrary.statsInProgress')}
                </Typography>
                {processingOnOtherPages && (
                  <Typography variant="caption" color="warning.main" sx={{ display: 'block', mt: 0.5 }}>
                    {t('components.documentLibrary.autoRefresh.processingOnOtherPages', { count: stats!.in_progress })}
                  </Typography>
                )}
              </CardContent>
            </Card>
          </Grid>
        </Grid>
      </Box>

      {/* TF-355 Phase 3: Bulk Actions Bar */}
      <BulkActionsBar
        count={selectedDocuments.length}
        canRag={canCreateRAGExam}
        onRagExam={handleCreateRAGExam}
        onTags={openBulkTags}
        onVisibility={openBulkVisibility}
        onDelete={openBulkDelete}
      />

      {/* Document Grid */}
      {documents.length === 0 ? (
        emptyState
      ) : view === 'list' ? (
        <DocumentList
          documents={documents}
          selectedDocuments={selectedDocuments}
          sort={params.sort}
          onToggleSelect={handleDocumentSelect}
          onToggleSelectAll={handleToggleSelectAll}
          onSortChange={(s) => setParam('sort', s)}
          onPreview={handlePreview}
          onRename={handleRenameDocument}
          onMenu={handleMenuOpen}
          isOwner={isOwner}
        />
      ) : (
        <Grid container spacing={2}>
          {documents.map((document) => (
            <Grid item xs={12} sm={6} md={4} key={document.id}>
              <Card
                sx={{
                  height: '100%',
                  cursor: 'pointer',
                  border: selectedDocuments.includes(document.id) ? 2 : 1,
                  borderColor: selectedDocuments.includes(document.id) ? 'primary.main' : 'divider',
                  '&:hover': {
                    boxShadow: 4
                  }
                }}
                onClick={() => handleDocumentSelect(document.id)}
              >
                <CardContent>
                  {/* File Icon and Status */}
                  <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', mb: 2 }}>
                    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                      {getFileIcon(document.mime_type)}
                      {document.has_vectors && (
                        <Tooltip title={t('components.documentLibrary.vectorsAvailable')}>
                          <Timeline color="success" fontSize="small" />
                        </Tooltip>
                      )}
                      {document.source?.type === 'git' && (
                        <Chip
                          label={t('components.documentLibrary.gitSource.chip')}
                          size="small"
                          color="info"
                          sx={{ height: 20, fontSize: '0.7rem' }}
                        />
                      )}
                      {document.metadata?.source === 'chat_export' && (
                        <Chip
                          label={t('components.documentLibrary.chatExportChip')}
                          size="small"
                          color="info"
                          sx={{ height: 20, fontSize: '0.7rem' }}
                        />
                      )}
                    </Box>
                    <IconButton
                      size="small"
                      onClick={(e) => {
                        e.stopPropagation();
                        handleMenuOpen(e, document.id);
                      }}
                    >
                      <MoreVert />
                    </IconButton>
                  </Box>

                  {/* Document Title — inline-editable */}
                  {editingDocumentId === document.id ? (
                    <Stack direction="row" spacing={0.5} alignItems="center" sx={{ mb: 0.5 }}>
                      <TextField
                        size="small"
                        value={editingValue}
                        onChange={(e) => setEditingValue(e.target.value)}
                        onClick={(e) => e.stopPropagation()}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') {
                            e.preventDefault();
                            handleSaveRename();
                          } else if (e.key === 'Escape') {
                            e.preventDefault();
                            handleCancelRename();
                          }
                        }}
                        autoFocus
                        fullWidth
                        disabled={renaming}
                        placeholder={document.original_filename}
                        inputProps={{ maxLength: 255 }}
                      />
                      <Tooltip title={t('components.documentLibrary.renameSave', 'Speichern')}>
                        <IconButton
                          size="small"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleSaveRename();
                          }}
                          disabled={renaming}
                        >
                          {renaming ? <CircularProgress size={16} /> : <Check fontSize="small" />}
                        </IconButton>
                      </Tooltip>
                      <Tooltip title={t('components.documentLibrary.renameCancel', 'Abbrechen')}>
                        <IconButton
                          size="small"
                          onClick={(e) => {
                            e.stopPropagation();
                            handleCancelRename();
                          }}
                          disabled={renaming}
                        >
                          <Close fontSize="small" />
                        </IconButton>
                      </Tooltip>
                    </Stack>
                  ) : (
                    <Stack direction="row" spacing={0.5} alignItems="center" sx={{ mb: 0.5 }}>
                      {renderVisibilityIcon(document)}
                      <Typography
                        variant="subtitle1"
                        noWrap
                        title={document.title}
                        sx={{ flex: 1, minWidth: 0 }}
                      >
                        {document.title}
                      </Typography>
                      {/* Renaming is owner-only on the backend (403,
                          documents_rename_owner_only). Gate the pencil the
                          same way the list view does — without it, every
                          viewer of a shared document could open the inline
                          editor and only hit the wall on save (TF-606). */}
                      {isOwner(document) && (
                        <Tooltip title={t('components.documentLibrary.renameTooltip', 'Umbenennen')}>
                          <IconButton
                            size="small"
                            aria-label={t('components.documentLibrary.renameTooltip', 'Umbenennen')}
                            onClick={(e) => {
                              e.stopPropagation();
                              handleStartRename(document);
                            }}
                            sx={{ opacity: 0.6, '&:hover': { opacity: 1 } }}
                          >
                            <Edit fontSize="small" />
                          </IconButton>
                        </Tooltip>
                      )}
                    </Stack>
                  )}

                  <GitSourceInfo source={document.source} />

                  {/* Status + OCR/quality badges (TF-361) */}
                  <Box sx={{ mb: 2, display: 'flex', flexWrap: 'wrap', gap: 0.5, alignItems: 'center' }}>
                    {getStatusChip(document.status, document)}
                    <DocumentOcrQualityBadges document={document} />
                  </Box>

                  {/* Tag chips (read-only, TF-355 Phase 3) */}
                  {document.tags && document.tags.length > 0 && (
                    <Box sx={{ display: 'flex', flexWrap: 'wrap', gap: 0.5, mt: 1 }}>
                      {document.tags.slice(0, 3).map((tag) => (
                        <Chip key={tag.id} label={tag.name} size="small" variant="outlined" />
                      ))}
                      {document.tags.length > 3 && (
                        <Chip
                          label={`+${document.tags.length - 3}`}
                          size="small"
                          variant="outlined"
                          title={document.tags.slice(3).map((t) => t.name).join(', ')}
                        />
                      )}
                    </Box>
                  )}

                  {/* Localised error detail — only when status === ERROR.
                      Tooltip on the chip shows the machine-readable code +
                      filename for support diagnostics; the inline Alert
                      shows the actionable message every user can read. */}
                  {document.status === DocumentStatus.ERROR && (
                    <Alert
                      severity="error"
                      icon={false}
                      sx={{
                        mb: 2,
                        py: 0.5,
                        '& .MuiAlert-message': { fontSize: '0.85rem' },
                      }}
                    >
                      {resolveErrorMessage(document)}
                    </Alert>
                  )}

                  {/* Processing Progress */}
                  {document.status === DocumentStatus.PROCESSING && (
                    <Box sx={{ mb: 2 }}>
                      <LinearProgress />
                      <Typography variant="caption" color="text.secondary">
                        {t('components.documentLibrary.processingRunning')}
                      </Typography>
                    </Box>
                  )}

                  {/* Metadata */}
                  <Box sx={{ display: 'flex', flexDirection: 'column', gap: 0.5 }}>
                    <Typography variant="caption" color="text.secondary">
                      {t('components.documentLibrary.sizeLabel', { size: formatFileSize(document.file_size || 0) })}
                    </Typography>
                    <Typography variant="caption" color="text.secondary">
                      {t('components.documentLibrary.uploadedLabel', { date: formatDate(document.created_at) })}
                    </Typography>
                    {document.processed_at && (
                      <Typography variant="caption" color="text.secondary">
                        {t('components.documentLibrary.processedLabel', { date: formatDate(document.processed_at) })}
                      </Typography>
                    )}
                    {document.metadata?.total_chunks && (
                      <Typography variant="caption" color="text.secondary">
                        {t('components.documentLibrary.chunksLabel', { count: document.metadata.total_chunks })}
                      </Typography>
                    )}
                  </Box>
                </CardContent>
              </Card>
            </Grid>
          ))}
        </Grid>
      )}

      {/* TF-355: Server-side pagination */}
      {libTotalPages > 0 && (
        <Box sx={{ mt: 3 }}>
          <DocumentPagination
            page={params.page}
            totalPages={libTotalPages}
            pageSize={params.page_size}
            total={total}
            onPageChange={(p) => setParam('page', p)}
            onPageSizeChange={(s) => setParam('page_size', s)}
          />
        </Box>
      )}

      {/* Context Menu */}
      <Menu
        anchorEl={menuAnchor?.element}
        open={Boolean(menuAnchor)}
        onClose={handleMenuClose}
      >
        <MenuItem onClick={() => {
          const doc = documents.find(d => d.id === menuAnchor?.documentId);
          if (doc) handlePreview(doc);
        }}>
          <ListItemIcon>
            <Visibility fontSize="small" />
          </ListItemIcon>
          <ListItemText>{t('components.documentLibrary.menuPreview')}</ListItemText>
        </MenuItem>

        <MenuItem onClick={() => {
          const doc = documents.find(d => d.id === menuAnchor?.documentId);
          if (doc) handleDownload(doc);
        }}>
          <ListItemIcon>
            <Download fontSize="small" />
          </ListItemIcon>
          <ListItemText>{t('components.documentLibrary.menuDownload')}</ListItemText>
        </MenuItem>

        {/* Change visibility — owner-only (TF-354), redundant with the
            clickable card icon for discoverability. */}
        {(() => {
          const doc = menuAnchor
            ? documents.find(d => d.id === menuAnchor.documentId)
            : undefined;
          if (!doc || !isOwner(doc)) return null;
          const MenuVisIcon = VISIBILITY_ICONS[doc.visibility ?? DocumentVisibility.PRIVATE] ?? LockOutlined;
          return (
            <MenuItem onClick={() => handleOpenVisibility(doc)}>
              <ListItemIcon>
                <MenuVisIcon fontSize="small" />
              </ListItemIcon>
              <ListItemText>{t('components.documentLibrary.menuChangeVisibility')}</ListItemText>
            </MenuItem>
          );
        })()}

        {/* Edit tags — owner-only (TF-381). Opens the preview on the Metadata
            tab and scrolls to the tag editor, the previously hard-to-find
            entry point for assigning tags. */}
        {(() => {
          const doc = menuAnchor
            ? documents.find(d => d.id === menuAnchor.documentId)
            : undefined;
          if (!doc || !isOwner(doc)) return null;
          return (
            <MenuItem onClick={() => handleEditTags(doc)}>
              <ListItemIcon>
                <LocalOffer fontSize="small" />
              </ListItemIcon>
              <ListItemText>{t('components.documentLibrary.menuEditTags')}</ListItemText>
            </MenuItem>
          );
        })()}

        {/* Process button - only show for UPLOADED documents */}
        {menuAnchor && documents.find(d => d.id === menuAnchor.documentId)?.status === DocumentStatus.UPLOADED && (
          <>
            <Divider />
            <MenuItem
              onClick={() => {
                const doc = documents.find(d => d.id === menuAnchor?.documentId);
                if (doc) handleProcess(doc);
              }}
              disabled={processingDocumentId === menuAnchor.documentId}
            >
              <ListItemIcon>
                {processingDocumentId === menuAnchor.documentId ? (
                  <CircularProgress size={20} />
                ) : (
                  <PlayArrow fontSize="small" />
                )}
              </ListItemIcon>
              <ListItemText>
                {processingDocumentId === menuAnchor.documentId
                  ? t('components.documentLibrary.menuProcessing')
                  : t('components.documentLibrary.menuProcess')}
              </ListItemText>
            </MenuItem>
          </>
        )}

        <Divider />

        <MenuItem
          onClick={() => {
            const doc = documents.find(d => d.id === menuAnchor?.documentId);
            if (doc) handleDelete(doc);
          }}
          sx={{ color: 'error.main' }}
        >
          <ListItemIcon>
            <Delete fontSize="small" color="error" />
          </ListItemIcon>
          <ListItemText>{t('components.documentLibrary.menuDelete')}</ListItemText>
        </MenuItem>
      </Menu>

      {/* Delete Confirmation Dialog */}
      <Dialog
        open={deleteDialog.open}
        onClose={() => setDeleteDialog({ open: false, document: null })}
      >
        <DialogTitle>{t('components.documentLibrary.deleteTitle')}</DialogTitle>
        <DialogContent>
          <Typography>
            {t('components.documentLibrary.deleteConfirm', { title: deleteDialog.document?.title })}
          </Typography>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDeleteDialog({ open: false, document: null })}>
            {t('components.documentLibrary.cancel')}
          </Button>
          <Button onClick={confirmDelete} color="error" variant="contained">
            {t('components.documentLibrary.delete')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Preview Dialog */}
      <Dialog
        open={previewDialog.open}
        onClose={() => setPreviewDialog({ open: false, document: null })}
        maxWidth="lg"
        fullWidth
      >
        <DialogTitle>
          {t('components.documentLibrary.previewTitle', { title: previewDialog.document?.title })}
        </DialogTitle>
        <DialogContent sx={{ p: 0 }}>
          {previewDialog.document && (
            <Box sx={{ width: '100%' }}>
              {/* Tabs */}
              <Tabs
                value={previewTab}
                onChange={(_, newValue) => setPreviewTab(newValue)}
                sx={{ borderBottom: 1, borderColor: 'divider', px: 3 }}
              >
                <Tab label={t('components.documentLibrary.tabMetadata')} />
                <Tab
                  label={t('components.documentLibrary.tabOriginal')}
                  disabled={!isDocumentReady(previewDialog.document.status)}
                />
                <Tab
                  label={t('components.documentLibrary.tabChunks')}
                  disabled={!isDocumentReady(previewDialog.document.status)}
                />
              </Tabs>

              {/* Tab Content */}
              <Box sx={{ p: 3 }}>
                {previewTab === 0 && (
                  <Box>
                    <Typography variant="h6" gutterBottom>
                      {t('components.documentLibrary.docInfo')}
                    </Typography>
                    <Grid container spacing={2} sx={{ mb: 3 }}>
                      <Grid item xs={6}>
                        <Typography variant="body2">
                          <strong>{t('components.documentLibrary.originalFile')}</strong> {previewDialog.document.original_filename}
                        </Typography>
                      </Grid>
                      <Grid item xs={6}>
                        <Typography variant="body2">
                          <strong>{t('components.documentLibrary.fileSize')}</strong> {formatFileSize(previewDialog.document.file_size || 0)}
                        </Typography>
                      </Grid>
                      <Grid item xs={6}>
                        <Typography variant="body2">
                          <strong>{t('components.documentLibrary.mimeType')}</strong> {previewDialog.document.mime_type}
                        </Typography>
                      </Grid>
                      <Grid item xs={6}>
                        <Typography variant="body2">
                          <strong>{t('components.documentLibrary.status')}</strong> {previewDialog.document.status}
                        </Typography>
                      </Grid>
                      <Grid item xs={6}>
                        <Typography variant="body2">
                          <strong>{t('components.documentLibrary.vectors')}</strong> {previewDialog.document.has_vectors ? t('components.documentLibrary.yes') : t('components.documentLibrary.no')}
                        </Typography>
                      </Grid>
                      <Grid item xs={6}>
                        <Typography variant="body2">
                          <strong>{t('components.documentLibrary.uploaded')}</strong> {formatDate(previewDialog.document.created_at)}
                        </Typography>
                      </Grid>
                      {previewDialog.document.processed_at && (
                        <Grid item xs={6}>
                          <Typography variant="body2">
                            <strong>{t('components.documentLibrary.processed')}</strong> {formatDate(previewDialog.document.processed_at)}
                          </Typography>
                        </Grid>
                      )}
                    </Grid>

                    {previewDialog.document && (
                      <Box ref={tagEditorRef} sx={{ mt: 2 }}>
                        <Typography variant="subtitle2" gutterBottom>
                          {t('components.documentLibrary.tagEditor.heading', 'Tags')}
                        </Typography>
                        <DocumentTagEditor
                          document={previewDialog.document}
                          availableTags={availableTags}
                          // TF-399: any user who can see the document may manage
                          // their own personal (`user`-scope) tags on it; the
                          // editor restricts shared-tag actions to the owner.
                          canEdit
                          isOwner={isOwner(previewDialog.document)}
                          onChanged={(updated) => {
                            setPreviewDialog({ open: true, document: updated });
                            setDocuments((docs) => docs.map((d) => (d.id === updated.id ? updated : d)));
                          }}
                        />
                      </Box>
                    )}

                    {previewDialog.document.content_preview && (
                      <Box sx={{ mb: 3 }}>
                        <Typography variant="h6" gutterBottom>
                          {t('components.documentLibrary.contentPreview')}
                        </Typography>
                        <Paper variant="outlined" sx={{ p: 2, bgcolor: 'grey.50' }}>
                          <Typography variant="body2" sx={{ fontFamily: 'monospace', whiteSpace: 'pre-wrap' }}>
                            {previewDialog.document.content_preview}
                          </Typography>
                        </Paper>
                      </Box>
                    )}

                    {previewDialog.document.metadata && (
                      <Box>
                        <Typography variant="h6" gutterBottom>
                          {t('components.documentLibrary.processingDetails')}
                        </Typography>

                        {/* Sections with hierarchy */}
                        {previewDialog.document.metadata.sections_hierarchy && previewDialog.document.metadata.sections_hierarchy.length > 0 && (
                          <Box sx={{ mb: 3 }}>
                            <Typography variant="subtitle2" gutterBottom sx={{ fontWeight: 600 }}>
                              {t('components.documentLibrary.documentStructure', { count: previewDialog.document.metadata.section_count })}
                            </Typography>
                            <Paper variant="outlined" sx={{ p: 2, bgcolor: 'grey.50', maxHeight: 300, overflow: 'auto' }}>
                              <Box sx={{ fontFamily: 'monospace', fontSize: '0.85rem' }}>
                                {previewDialog.document.metadata.sections_hierarchy.map((section: any, idx: number) => (
                                  <Box
                                    key={idx}
                                    sx={{
                                      pl: `${(section.level - 1) * 1.5}rem`,
                                      py: 0.5,
                                      borderLeft: section.level > 1 ? '1px solid #ddd' : 'none',
                                      ml: section.level > 1 ? 1 : 0
                                    }}
                                  >
                                    <Typography
                                      variant="body2"
                                      sx={{
                                        fontSize: `${1 - (section.level - 1) * 0.05}rem`,
                                        fontWeight: section.level === 1 ? 600 : 500,
                                        color: section.level === 1 ? 'primary.main' : 'text.primary'
                                      }}
                                    >
                                      {section.title}
                                    </Typography>
                                  </Box>
                                ))}
                              </Box>
                            </Paper>
                          </Box>
                        )}

                        {/* Fallback: Alle Metadaten als JSON */}
                        <Typography variant="subtitle2" gutterBottom sx={{ fontWeight: 600, mt: 2 }}>
                          {t('components.documentLibrary.allMetadata')}
                        </Typography>
                        <Paper variant="outlined" sx={{ p: 2, bgcolor: 'grey.50', maxHeight: 300, overflow: 'auto' }}>
                          <pre style={{ fontSize: '0.75rem', margin: 0, fontFamily: 'monospace' }}>
                            {JSON.stringify(previewDialog.document.metadata, null, 2)}
                          </pre>
                        </Paper>
                      </Box>
                    )}
                  </Box>
                )}

                {previewTab === 1 && (
                  <Box>
                    <OriginalDocumentContent doc={previewDialog.document} />
                  </Box>
                )}

                {previewTab === 2 && (
                  <Box>
                    {chunksError && (
                      <Alert severity="error" sx={{ mb: 2 }} onClose={() => setChunksError(null)}>
                        {chunksError}
                      </Alert>
                    )}
                    {/* Fallback for non-chat-export documents that happen to
                        populate metadata.full_content. Chat exports are
                        rendered in the ORIGINAL tab. */}
                    {previewDialog.document.metadata?.full_content ? (
                      <Box>
                        <Typography variant="h6" gutterBottom>
                          {t('components.documentLibrary.documentContent')}
                        </Typography>
                        <Paper
                          variant="outlined"
                          sx={{
                            p: 3,
                            bgcolor: 'grey.50',
                            maxHeight: 600,
                            overflow: 'auto',
                            fontFamily: 'monospace',
                            fontSize: '0.875rem',
                            lineHeight: 1.6,
                            whiteSpace: 'pre-wrap',
                            wordBreak: 'break-word'
                          }}
                        >
                          {previewDialog.document.metadata.full_content}
                        </Paper>
                      </Box>
                    ) : (
                      <>
                        <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', mb: 2 }}>
                          <Typography variant="h6">
                            {t('components.documentLibrary.documentContentChunks', { count: totalChunks })}
                          </Typography>
                          {totalPages > 1 && (
                            <Typography variant="body2" color="text.secondary">
                              {t('components.documentLibrary.pageOf', { current: currentPage, total: totalPages })}
                            </Typography>
                          )}
                        </Box>

                        {chunksLoading ? (
                          <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
                            <CircularProgress />
                          </Box>
                        ) : documentChunks.length > 0 ? (
                      <Box>
                        {/* Chunks Display */}
                        <Box sx={{ mb: 3 }}>
                          {documentChunks.map((chunk, index) => (
                            <Paper
                              key={`${currentPage}-${index}`}
                              variant="outlined"
                              sx={{
                                p: 2,
                                mb: 2,
                                bgcolor: 'grey.50',
                                borderLeft: 4,
                                borderLeftColor: 'primary.main'
                              }}
                            >
                              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mb: 1 }}>
                                {t('components.documentLibrary.chunkLabel', { number: chunk.chunk_index + 1 })}
                                {chunk.page_number && ` • ${t('components.documentLibrary.chunkPage', { number: chunk.page_number })}`}
                              </Typography>
                              <Typography
                                variant="body2"
                                sx={{
                                  fontFamily: 'monospace',
                                  fontSize: '0.875rem',
                                  lineHeight: 1.6,
                                  whiteSpace: 'pre-wrap',
                                  wordBreak: 'break-word'
                                }}
                              >
                                {chunk.content}
                              </Typography>
                            </Paper>
                          ))}
                        </Box>

                        {/* Pagination Controls */}
                        {totalPages > 1 && (
                          <Box sx={{ display: 'flex', justifyContent: 'center', gap: 1, mt: 3 }}>
                            <Button
                              variant="outlined"
                              size="small"
                              disabled={currentPage === 1 || chunksLoading}
                              onClick={() => loadDocumentChunksPaginated(previewDialog.document!.id, currentPage - 1)}
                            >
                              {t('components.documentLibrary.prevPage')}
                            </Button>

                            {/* Page numbers */}
                            <Box sx={{ display: 'flex', gap: 0.5, alignItems: 'center' }}>
                              {Array.from({ length: Math.min(5, totalPages) }, (_, i): number => {
                                if (totalPages <= 5) {
                                  return i + 1;
                                } else if (currentPage <= 3) {
                                  return i + 1;
                                } else if (currentPage >= totalPages - 2) {
                                  return totalPages - 4 + i;
                                } else {
                                  return currentPage - 2 + i;
                                }
                              }).map((pageNum) => (
                                <Button
                                  key={pageNum}
                                  variant={currentPage === pageNum ? 'contained' : 'outlined'}
                                  size="small"
                                  onClick={() => loadDocumentChunksPaginated(previewDialog.document!.id, pageNum)}
                                  disabled={chunksLoading}
                                >
                                  {pageNum}
                                </Button>
                              ))}
                            </Box>

                            <Button
                              variant="outlined"
                              size="small"
                              disabled={currentPage === totalPages || chunksLoading}
                              onClick={() => loadDocumentChunksPaginated(previewDialog.document!.id, currentPage + 1)}
                            >
                              {t('components.documentLibrary.nextPage')}
                            </Button>
                          </Box>
                        )}
                      </Box>
                    ) : (
                      <Alert severity="info">
                        {!isDocumentReady(previewDialog.document.status)
                          ? t('components.documentLibrary.needsProcessing')
                          : t('components.documentLibrary.noContent')
                        }
                      </Alert>
                    )}
                      </>
                    )}
                  </Box>
                )}
              </Box>
            </Box>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setPreviewDialog({ open: false, document: null })}>
            {t('components.documentLibrary.close')}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Visibility quick-edit dialog (TF-354/TF-620) */}
      <DocumentVisibilityDialog
        open={visibilityDialog.open}
        current={visibilityDialog.document?.visibility ?? DocumentVisibility.PRIVATE}
        currentOrgUnitId={visibilityDialog.document?.org_unit_id ?? null}
        institutionName={institutionName}
        hasInstitution={hasInstitution}
        orgUnits={myOrgUnits}
        orgUnitsLoadError={orgUnitsLoadError}
        saving={savingVisibility}
        error={visibilityError}
        onClose={handleCloseVisibility}
        onSave={handleSaveVisibility}
      />

      {/* Bulk Visibility Dialog (TF-355 Phase 3) */}
      {/* Null so no radio is pre-selected, enabling Save once the user picks any option.
          Without this, current=PRIVATE would disable Save when the user picks PRIVATE
          (value === current). */}
      <DocumentVisibilityDialog
        open={bulkVisibilityDialog.open}
        current={null}
        institutionName={institutionName}
        hasInstitution={hasInstitution}
        orgUnits={myOrgUnits}
        orgUnitsLoadError={orgUnitsLoadError}
        saving={bulkVisibilitySaving}
        onClose={handleCloseBulkVisibility}
        onSave={handleBulkVisibilitySave}
      />

      {/* Bulk Tags Dialog (TF-355 Phase 3) */}
      <BulkTagsDialog
        open={bulkTagsDialog.open}
        availableTags={availableTags}
        saving={bulkTagsSaving}
        onClose={handleCloseBulkTags}
        onApply={handleBulkTagsApply}
      />

      {/* Bulk Delete Confirm Dialog (TF-355 Phase 3) */}
      {/* onClose=undefined while saving prevents backdrop/ESC from closing */}
      <Dialog
        open={bulkDeleteDialog.open}
        onClose={bulkDeleteSaving ? undefined : handleCloseBulkDelete}
      >
        <DialogTitle>
          {t('components.documentLibrary.bulk.deleteTitle', 'Dokumente löschen')}
        </DialogTitle>
        <DialogContent>
          <Typography>
            {t(
              'components.documentLibrary.bulk.deleteConfirm',
              `Möchtest du ${selectedDocuments.length} Dokument(e) wirklich löschen?`,
              { count: selectedDocuments.length },
            )}
          </Typography>
        </DialogContent>
        <DialogActions>
          {/* cancel disabled while save in-flight */}
          <Button onClick={handleCloseBulkDelete} disabled={bulkDeleteSaving}>
            {t('components.documentLibrary.cancel', 'Abbrechen')}
          </Button>
          {/* own key so bar's 'bulk.delete' and this button can diverge later */}
          <Button
            onClick={handleBulkDeleteConfirm}
            color="error"
            variant="contained"
            disabled={bulkDeleteSaving}
          >
            {/* show spinner while in-flight */}
            {bulkDeleteSaving ? (
              <CircularProgress size={20} />
            ) : (
              t('components.documentLibrary.bulk.deleteConfirmButton', 'Löschen')
            )}
          </Button>
        </DialogActions>
      </Dialog>

      {/* Bulk feedback snackbar (TF-355 Phase 3) */}
      <Snackbar
        open={!!bulkMessage}
        autoHideDuration={6000}
        onClose={() => setBulkMessage(null)}
        anchorOrigin={{ vertical: 'bottom', horizontal: 'center' }}
      >
        <Alert
          onClose={() => setBulkMessage(null)}
          severity={bulkMessage?.severity ?? 'info'}
          sx={{ width: '100%' }}
        >
          {bulkMessage?.text}
        </Alert>
      </Snackbar>
    </Box>
  );
};

export default DocumentLibrary;
