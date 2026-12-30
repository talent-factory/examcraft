/**
 * `/portfolio/templates` — template list with editor (TF-987 scaffold, TF-988).
 *
 * A sub-page of `/portfolio`, not an admin tab: `/admin` is behind
 * `RoleGuard` (admins and holders of `manage_settings`), while the template permissions are opt-in per
 * role. Modelled on `AdminGradingSchemes`.
 *
 * Rights mirror `_assert_owner_or_superuser` in the backend: only the owner
 * (or a SuperUser) with `portfolio_templates:manage` may edit or delete;
 * everybody else opens the editor read-only.
 *
 * Export is open to everyone who sees a template. Import (EXAMCRAFT-415) only
 * prefills the editor for a new template; nothing exists before «Save».
 */
import React, { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { Link as RouterLink } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  IconButton,
  Paper,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Tooltip,
  Typography,
} from '@mui/material';
import {
  Add as AddIcon,
  Delete as DeleteIcon,
  Edit as EditIcon,
  FileDownload as ExportIcon,
  FileUpload as ImportIcon,
  Visibility as ViewIcon,
} from '@mui/icons-material';
import { portfolioApi } from '../../api/portfolioApi';
import { useAuth } from '../../contexts/AuthContext';
import { translateError } from '../../errors';
import { reportHandledError } from '../../utils/errorReporting';
import { PORTFOLIO_MAX_CRITERION_POINTS, type PortfolioTemplate } from '../../types/portfolio';
import { importLocationLabel } from '../../components/portfolio/templates/PortfolioImportNotices';
import PortfolioTemplateEditor from '../../components/portfolio/templates/PortfolioTemplateEditor';
import {
  downloadTemplate,
  ImportedTemplate,
  ImportError,
  MAX_IMPORT_CRITERIA,
  MAX_IMPORT_FILE_MB,
  MAX_IMPORT_PHASES,
  MAX_IMPORT_RUBRIC_SCORES,
  readTemplateFile,
} from '../../components/portfolio/templates/templateTransfer';

export const portfolioTemplatesQueryKey = ['portfolioTemplates'] as const;

const KEY = 'pages.portfolio.templates';

/** `null`: editor closed; `template: null`: creating, prefilled if `imported` is set. */
type EditorState = null | { template: PortfolioTemplate | null; imported?: ImportedTemplate };

function importErrorText(t: TFunction, error: ImportError): string {
  switch (error.kind) {
    case 'tooLarge':
      return t(`${KEY}.import.errorTooLarge`, { max: MAX_IMPORT_FILE_MB });
    case 'unreadable':
      return t(`${KEY}.import.errorUnreadable`);
    case 'invalidJson':
      return t(`${KEY}.import.errorInvalidJson`);
    case 'wrongFormat':
      return t(`${KEY}.import.errorWrongFormat`);
    case 'newerVersion':
      return t(`${KEY}.import.errorNewerVersion`, { version: error.version });
    case 'tooMany':
      return t(`${KEY}.import.errorTooMany`, {
        phases: MAX_IMPORT_PHASES,
        criteria: MAX_IMPORT_CRITERIA,
        scores: MAX_IMPORT_RUBRIC_SCORES,
      });
    case 'missing':
      return t(`${KEY}.import.errorMissing`, { location: importLocationLabel(t, error), field: error.field });
    case 'invalid':
      return t(`${KEY}.import.errorInvalid`, { location: importLocationLabel(t, error), field: error.field });
    case 'maxPoints':
      return t(`${KEY}.import.errorMaxPoints`, {
        location: importLocationLabel(t, error),
        field: error.field,
        max: PORTFOLIO_MAX_CRITERION_POINTS,
      });
  }
}

const PortfolioTemplatesPage: React.FC = () => {
  const { t } = useTranslation();
  const { user, hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const { data, isLoading, error } = useQuery({
    queryKey: portfolioTemplatesQueryKey,
    queryFn: () => portfolioApi.listTemplates(),
  });

  const [editor, setEditor] = useState<EditorState>(null);
  const [deleteTarget, setDeleteTarget] = useState<PortfolioTemplate | null>(null);
  const [deleteError, setDeleteError] = useState<string | null>(null);

  const importInputRef = useRef<HTMLInputElement>(null);
  /** Counts imports and everything the user opens, see `handleImportFile`. */
  const latestAction = useRef(0);
  const [exportWarning, setExportWarning] = useState<{ name: string; error: ImportError } | null>(null);
  const [importError, setImportError] = useState<ImportError | null>(null);

  const canManage = hasPermission('portfolio_templates:manage');
  const isOwn = (template: PortfolioTemplate) => user != null && template.created_by === user.id;
  const canEdit = (template: PortfolioTemplate) =>
    canManage && (Boolean(user?.is_superuser) || isOwn(template));

  const invalidate = () => queryClient.invalidateQueries({ queryKey: portfolioTemplatesQueryKey });

  const remove = useMutation({
    mutationFn: (template: PortfolioTemplate) => portfolioApi.deleteTemplate(template.id),
    onSuccess: () => {
      setDeleteTarget(null);
      invalidate();
    },
    onError: (err) => {
      // Coded errors (e.g. `portfolio_template_delete_blocked`) bring their
      // own message; the fallback covers everything uncoded.
      setDeleteError(translateError(err, t, 'errors.portfolio_template_delete_failed'));
      setDeleteTarget(null);
      // A 404 (deleted elsewhere) or a new blocking assessment: show current data.
      invalidate();
    },
  });

  const openEditor = (template: PortfolioTemplate | null) => {
    latestAction.current += 1;
    setImportError(null);
    setEditor({ template });
  };

  const handleExport = (template: PortfolioTemplate) => {
    const error = downloadTemplate(template);
    setExportWarning(error && { name: template.name, error });
  };

  const handleImportFile = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    // Without the reset, choosing the same file again fires no change event.
    event.target.value = '';
    if (!file) return;
    setImportError(null);
    const action = ++latestAction.current;
    try {
      const result = await readTemplateFile(file);
      // Reading can take a while (network drive). If the user has opened
      // something or chosen another file since, that must not be replaced.
      if (action !== latestAction.current) return;
      if (result.ok) setEditor({ template: null, imported: result.imported });
      else setImportError(result.error);
    } catch (err) {
      reportHandledError(err, { feature: 'portfolio_template_import' });
      if (action === latestAction.current) setImportError({ kind: 'unreadable' });
    }
  };

  const editorTemplate = editor?.template ?? null;

  return (
    <Box sx={{ p: 3 }} data-testid="portfolio-templates-page">
      {hasPermission('portfolio_assessments:read') && (
        <Button component={RouterLink} to="/portfolio" size="small" sx={{ mb: 1 }}>
          {t(`${KEY}.back`)}
        </Button>
      )}
      <Box sx={{ mb: 3, display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 2 }}>
        <Box>
          <Typography variant="h4" component="h1">
            {t(`${KEY}.title`)}
          </Typography>
          <Typography variant="body2" color="textSecondary">
            {t(`${KEY}.subtitle`)}
          </Typography>
        </Box>
        {canManage && (
          <Box sx={{ display: 'flex', gap: 1, flexShrink: 0 }}>
            <input
              ref={importInputRef}
              type="file"
              accept=".json,application/json"
              hidden
              onChange={handleImportFile}
              data-testid="pt-import-input"
            />
            <Button
              variant="outlined"
              startIcon={<ImportIcon />}
              onClick={() => importInputRef.current?.click()}
              data-testid="pt-import"
            >
              {t(`${KEY}.import.button`)}
            </Button>
            <Button
              variant="contained"
              startIcon={<AddIcon />}
              onClick={() => openEditor(null)}
              data-testid="pt-create"
            >
              {t(`${KEY}.create`)}
            </Button>
          </Box>
        )}
      </Box>

      {deleteError && (
        <Alert severity="warning" sx={{ mb: 2 }} onClose={() => setDeleteError(null)} data-testid="pt-delete-error">
          {deleteError}
        </Alert>
      )}

      {importError && (
        <Alert severity="error" sx={{ mb: 2 }} onClose={() => setImportError(null)} data-testid="pt-import-error">
          {importErrorText(t, importError)}
        </Alert>
      )}

      {exportWarning && (
        <Alert severity="warning" sx={{ mb: 2 }} onClose={() => setExportWarning(null)} data-testid="pt-export-warning">
          {t(`${KEY}.exportNotImportable`, { name: exportWarning.name })} {importErrorText(t, exportWarning.error)}
        </Alert>
      )}

      {isLoading && <CircularProgress />}

      {error != null && (
        <Alert severity="error">
          {translateError(error, t, 'errors.portfolio_template_list_failed')}
        </Alert>
      )}

      {data && data.length === 0 && (
        <Typography color="textSecondary">{t(`${KEY}.empty`)}</Typography>
      )}

      {data && data.length > 0 && (
        <TableContainer component={Paper} variant="outlined">
          <Table size="small" data-testid="pt-table">
            <TableHead>
              <TableRow>
                <TableCell>{t(`${KEY}.columns.name`)}</TableCell>
                <TableCell>{t(`${KEY}.columns.visibility`)}</TableCell>
                <TableCell>{t(`${KEY}.columns.phases`)}</TableCell>
                <TableCell>{t(`${KEY}.columns.version`)}</TableCell>
                <TableCell>{t(`${KEY}.columns.status`)}</TableCell>
                <TableCell align="right">{t(`${KEY}.columns.actions`)}</TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {data.map((template) => {
                const editable = canEdit(template);
                return (
                  <TableRow key={template.id} data-testid={`pt-row-${template.id}`}>
                    <TableCell>
                      <Box display="flex" alignItems="center" gap={1}>
                        {template.name}
                        {isOwn(template) && (
                          <Chip label={t(`${KEY}.own`)} size="small" variant="outlined" />
                        )}
                      </Box>
                    </TableCell>
                    <TableCell>{t(`${KEY}.visibility.${template.visibility}`)}</TableCell>
                    <TableCell>{template.phases.length}</TableCell>
                    <TableCell>{template.version}</TableCell>
                    <TableCell>
                      <Chip
                        label={template.is_active ? t(`${KEY}.active`) : t(`${KEY}.inactive`)}
                        size="small"
                        color={template.is_active ? 'success' : 'default'}
                        variant={template.is_active ? 'filled' : 'outlined'}
                      />
                    </TableCell>
                    <TableCell align="right">
                      <Tooltip title={editable ? t(`${KEY}.edit`) : t(`${KEY}.view`)}>
                        <IconButton
                          size="small"
                          aria-label={`${editable ? t(`${KEY}.edit`) : t(`${KEY}.view`)}: ${template.name}`}
                          onClick={() => openEditor(template)}
                          data-testid={`pt-open-${template.id}`}
                        >
                          {editable ? <EditIcon fontSize="small" /> : <ViewIcon fontSize="small" />}
                        </IconButton>
                      </Tooltip>
                      <Tooltip title={t(`${KEY}.export`)}>
                        <IconButton
                          size="small"
                          aria-label={`${t(`${KEY}.export`)}: ${template.name}`}
                          onClick={() => handleExport(template)}
                          data-testid={`pt-export-${template.id}`}
                        >
                          <ExportIcon fontSize="small" />
                        </IconButton>
                      </Tooltip>
                      {editable && (
                        <Tooltip title={t(`${KEY}.delete`)}>
                          <IconButton
                            size="small"
                            color="error"
                            aria-label={`${t(`${KEY}.delete`)}: ${template.name}`}
                            onClick={() => {
                              setDeleteError(null);
                              latestAction.current += 1;
                              setDeleteTarget(template);
                            }}
                            data-testid={`pt-delete-${template.id}`}
                          >
                            <DeleteIcon fontSize="small" />
                          </IconButton>
                        </Tooltip>
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      <PortfolioTemplateEditor
        open={editor !== null}
        template={editorTemplate}
        imported={editor?.imported}
        existingNames={data?.map((template) => template.name)}
        readOnly={editorTemplate !== null && !canEdit(editorTemplate)}
        onClose={() => setEditor(null)}
        onSaved={invalidate}
        onDeleted={invalidate}
      />

      <Dialog
        open={deleteTarget !== null}
        onClose={remove.isPending ? undefined : () => setDeleteTarget(null)}
        aria-labelledby="pt-delete-title"
        data-testid="pt-delete-dialog"
      >
        <DialogTitle id="pt-delete-title">{t(`${KEY}.deleteDialog.title`)}</DialogTitle>
        <DialogContent>
          <DialogContentText>
            {t(`${KEY}.deleteDialog.body`, { name: deleteTarget?.name ?? '' })}
          </DialogContentText>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setDeleteTarget(null)} disabled={remove.isPending}>
            {t(`${KEY}.deleteDialog.cancel`)}
          </Button>
          <Button
            color="error"
            variant="contained"
            disabled={remove.isPending}
            onClick={() => deleteTarget && remove.mutate(deleteTarget)}
            data-testid="pt-delete-confirm"
          >
            {t(`${KEY}.deleteDialog.confirm`)}
          </Button>
        </DialogActions>
      </Dialog>
    </Box>
  );
};

export default PortfolioTemplatesPage;
