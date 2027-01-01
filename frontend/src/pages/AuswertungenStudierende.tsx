/**
 * Student list (TF-336 G3).
 *
 * Searches all students institution-wide, optionally filtered by
 * class or search text. Click → student detail.
 */

import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  Chip,
  CircularProgress,
  FormControl,
  IconButton,
  InputLabel,
  MenuItem,
  Paper,
  Select,
  SelectChangeEvent,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from '@mui/material';
import {
  Add as AddIcon,
  Delete as DeleteIcon,
  Edit as EditIcon,
  People as PeopleIcon,
} from '@mui/icons-material';

import { appErrorFromApiError, translateError } from '../errors';
import { useAuth } from '../contexts/AuthContext';
import { portfolioAssessmentsQueryKey } from '../hooks/usePortfolioAssessment';
import { ApiError } from '../services/submissionsService';
import { StudentClassesService } from '../services/studentClassesService';
import { StudentsService } from '../services/studentsService';
import type { StudentClassSummary } from '../types/studentClass';
import type { StudentRecord, StudentListItem } from '../types/student';
import QuotaBanner, {
  isQuotaError,
} from '../components/auswertungen/QuotaBanner';
import CreateStudentDialog from '../components/students/CreateStudentDialog';
import DeleteStudentDialog from '../components/students/DeleteStudentDialog';
import EraseStudentDialog from '../components/students/EraseStudentDialog';
import { takePendingErasure } from '../components/students/pendingErasure';
import EditStudentDialog from '../components/students/EditStudentDialog';
import RemoveFormerNameDialog from '../components/students/RemoveFormerNameDialog';

const SEARCH_DEBOUNCE_MS = 250;
// The list endpoint rejects longer search terms; identifiers may be longer.
const MAX_SEARCH_LENGTH = 200;

const AuswertungenStudierende: React.FC = () => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const [items, setItems] = useState<StudentListItem[]>([]);
  const [classes, setClasses] = useState<StudentClassSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ApiError | null>(null);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [search, setSearch] = useState('');
  const [classFilter, setClassFilter] = useState<number | ''>('');
  const [createOpen, setCreateOpen] = useState(false);
  const [editing, setEditing] = useState<StudentListItem | null>(null);
  const [deleting, setDeleting] = useState<StudentListItem | null>(null);
  const [erasingId, setErasingId] = useState<number | null>(null);
  const [formerNameOpen, setFormerNameOpen] = useState(false);
  const [reloadKey, setReloadKey] = useState(0);
  const { user } = useAuth();
  const userId = user?.id;

  // Back from the login the erasure asked for.
  useEffect(() => {
    const pending = takePendingErasure(userId);
    if (pending !== null) setErasingId(pending);
  }, [userId]);

  // Load classes once for the filter dropdown.
  useEffect(() => {
    let cancelled = false;
    StudentClassesService.list({ limit: 200 })
      .then((res) => {
        if (!cancelled) setClasses(res.items);
      })
      .catch(() => {
        if (!cancelled) setClasses([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    let cancelled = false;
    const handle = setTimeout(() => {
      setLoading(true);
      setError(null);
      setErrorText(null);
      StudentsService.list({
        search: search || undefined,
        classId: classFilter === '' ? undefined : classFilter,
        limit: 200,
      })
        .then((res) => {
          if (!cancelled) setItems(res.items);
        })
        .catch((err) => {
          if (cancelled) return;
          if (err instanceof ApiError) setError(err);
          setErrorText(
            translateError(
              appErrorFromApiError(err, 'students_list_failed'),
              t,
              'auswertungen.studierende.loadError',
            ),
          );
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      clearTimeout(handle);
    };
  }, [search, classFilter, reloadKey, t]);

  const handleCreated = (created: StudentRecord) => {
    setCreateOpen(false);
    // The list stops at 200 rows, so only a search shows the new row for sure.
    setSearch(created.external_id.slice(0, MAX_SEARCH_LENGTH));
    setClassFilter('');
    setReloadKey((key) => key + 1);
  };

  // The portfolio pages cache student names and identifiers.
  const refreshPortfolioData = () => {
    void queryClient.invalidateQueries({ queryKey: ['portfolioStudents'] });
    void queryClient.invalidateQueries({ queryKey: portfolioAssessmentsQueryKey });
    void queryClient.invalidateQueries({ queryKey: ['portfolioAssessment'] });
  };

  // The row is changed in place: after a reload, the current search might no
  // longer match the corrected student, who would seem to be gone.
  const handleUpdated = (updated: StudentRecord) => {
    setEditing(null);
    refreshPortfolioData();
    setItems((prev) =>
      prev.map((item) => (item.id === updated.id ? { ...item, ...updated } : item)),
    );
  };

  const handleDeleted = (studentId: number) => {
    setDeleting(null);
    setErasingId(null);
    refreshPortfolioData();
    setItems((prev) => prev.filter((item) => item.id !== studentId));
  };

  const onClassFilter = (e: SelectChangeEvent<number | ''>) => {
    setClassFilter(e.target.value === '' ? '' : Number(e.target.value));
  };

  return (
    // TF-625: page-level anchor for the onboarding tour — see Auswertungen.tsx.
    <Box sx={{ p: 3 }} data-testid="studierende-page">
      <Box sx={{ mb: 3, display: 'flex', alignItems: 'center', gap: 1 }}>
        <PeopleIcon color="primary" />
        <Typography variant="h4" component="h1">
          {t('auswertungen.studierende.title')}
        </Typography>
        <Box sx={{ flexGrow: 1 }} />
        <Button onClick={() => setFormerNameOpen(true)} data-testid="studi-former-name">
          {t('auswertungen.studierende.actionFormerName')}
        </Button>
        <Button
          variant="contained"
          startIcon={<AddIcon />}
          onClick={() => setCreateOpen(true)}
          data-testid="studi-create"
        >
          {t('auswertungen.studierende.actionCreate')}
        </Button>
      </Box>

      <Typography variant="body1" color="text.secondary" sx={{ mb: 3 }}>
        {t('auswertungen.studierende.subtitle')}
      </Typography>

      <Box sx={{ mb: 2, display: 'flex', gap: 2, flexWrap: 'wrap' }}>
        <TextField
          label={t('auswertungen.studierende.searchLabel')}
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          size="small"
          inputProps={{ 'data-testid': 'studi-search' }}
          sx={{ minWidth: 280 }}
        />
        <FormControl size="small" sx={{ minWidth: 220 }}>
          <InputLabel id="class-filter-label" shrink>
            {t('auswertungen.studierende.filterClass')}
          </InputLabel>
          <Select
            displayEmpty
            notched
            labelId="class-filter-label"
            label={t('auswertungen.studierende.filterClass')}
            value={classFilter}
            onChange={onClassFilter}
            data-testid="studi-class-filter"
          >
            <MenuItem value="">
              {t('auswertungen.studierende.filterAllClasses')}
            </MenuItem>
            {classes.map((cls) => (
              <MenuItem key={cls.id} value={cls.id}>
                {cls.name}
              </MenuItem>
            ))}
          </Select>
        </FormControl>
      </Box>

      {error && isQuotaError(error) && (
        <Box sx={{ mb: 2 }}>
          <QuotaBanner error={error} onDismiss={() => setError(null)} />
        </Box>
      )}
      {errorText && !(error && isQuotaError(error)) && (
        <Alert severity="error" sx={{ mb: 2 }}>
          {errorText}
        </Alert>
      )}

      {loading ? (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 4 }}>
          <CircularProgress />
        </Box>
      ) : items.length === 0 ? (
        !errorText && (
          <Alert severity="info">
            {t('auswertungen.studierende.emptyHint')}
          </Alert>
        )
      ) : (
        <TableContainer component={Paper} data-testid="studi-table">
          <Table>
            <TableHead>
              <TableRow>
                <TableCell>
                  {t('auswertungen.studierende.colExternalId')}
                </TableCell>
                <TableCell>
                  {t('auswertungen.studierende.colDisplayName')}
                </TableCell>
                <TableCell>
                  {t('auswertungen.studierende.colClasses')}
                </TableCell>
                <TableCell align="right">
                  {t('auswertungen.studierende.colSubmissions')}
                </TableCell>
                <TableCell align="right">
                  {t('auswertungen.studierende.colAvg')}
                </TableCell>
                <TableCell align="right">
                  {t('auswertungen.studierende.colActions')}
                </TableCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {items.map((s) => (
                <TableRow
                  key={s.id}
                  hover
                  sx={{ cursor: 'pointer' }}
                  onClick={() => navigate(`/auswertungen/studierende/${s.id}`)}
                  data-testid={`studi-${s.id}`}
                >
                  <TableCell>{s.external_id}</TableCell>
                  <TableCell>{s.display_name ?? '—'}</TableCell>
                  <TableCell>
                    {s.classes.length === 0
                      ? t('auswertungen.studierende.noClasses')
                      : s.classes.map((c) => (
                          <Chip
                            key={c.class_id}
                            size="small"
                            label={c.class_name}
                            sx={{ mr: 0.5 }}
                          />
                        ))}
                  </TableCell>
                  <TableCell align="right">{s.submission_count}</TableCell>
                  <TableCell align="right">
                    {s.avg_percentage !== null
                      ? `${s.avg_percentage.toFixed(1)}%`
                      : '—'}
                  </TableCell>
                  <TableCell
                    align="right"
                    sx={{ whiteSpace: 'nowrap', cursor: 'default' }}
                    onClick={(e) => e.stopPropagation()}
                  >
                    <IconButton
                      size="small"
                      onClick={() => setEditing(s)}
                      aria-label={t('auswertungen.studierende.actionEdit')}
                      title={t('auswertungen.studierende.actionEdit')}
                      data-testid={`studi-edit-${s.id}`}
                    >
                      <EditIcon fontSize="small" />
                    </IconButton>
                    <IconButton
                      size="small"
                      onClick={() => setDeleting(s)}
                      aria-label={t('auswertungen.studierende.actionDelete')}
                      title={t('auswertungen.studierende.actionDelete')}
                      data-testid={`studi-delete-${s.id}`}
                    >
                      <DeleteIcon fontSize="small" />
                    </IconButton>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableContainer>
      )}

      <CreateStudentDialog
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={handleCreated}
      />
      {formerNameOpen && (
        <RemoveFormerNameDialog onClose={() => setFormerNameOpen(false)} />
      )}
      {editing && (
        <EditStudentDialog
          student={editing}
          onClose={() => setEditing(null)}
          onUpdated={handleUpdated}
          onGone={() => {
            refreshPortfolioData();
            setReloadKey((key) => key + 1);
          }}
        />
      )}
      {deleting && (
        <DeleteStudentDialog
          student={deleting}
          onClose={() => setDeleting(null)}
          onDeleted={handleDeleted}
          onErase={(studentId) => {
            setDeleting(null);
            setErasingId(studentId);
          }}
        />
      )}
      {erasingId !== null && (
        <EraseStudentDialog
          key={erasingId}
          studentId={erasingId}
          onClose={() => setErasingId(null)}
          onErased={handleDeleted}
        />
      )}
    </Box>
  );
};

export default AuswertungenStudierende;
