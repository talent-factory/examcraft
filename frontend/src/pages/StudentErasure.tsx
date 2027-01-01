/**
 * Erasure on request for the owner of a personal institution (EXAMCRAFT-410).
 *
 * They have no `students:manage` and so no student list. Everybody with that
 * permission starts the erasure from the list instead.
 */
import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Navigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Box,
  Button,
  List,
  ListItem,
  ListItemText,
  Paper,
  TextField,
  Typography,
} from '@mui/material';

import EraseStudentDialog from '../components/students/EraseStudentDialog';
import RemoveFormerNameDialog from '../components/students/RemoveFormerNameDialog';
import { takePendingErasure } from '../components/students/pendingErasure';
import { studentErrorText } from '../components/students/studentErrorText';
import { useAuth } from '../contexts/AuthContext';
import { portfolioAssessmentsQueryKey } from '../hooks/usePortfolioAssessment';
import { StudentsService } from '../services/studentsService';
import type { ErasureCandidate } from '../types/student';

const SEARCH_DEBOUNCE_MS = 250;

const StudentErasure: React.FC = () => {
  const { t } = useTranslation();
  const { user, hasPermission } = useAuth();
  const queryClient = useQueryClient();
  const [search, setSearch] = useState('');
  const [found, setFound] = useState<ErasureCandidate[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [erasingId, setErasingId] = useState<number | null>(null);
  const [formerNameOpen, setFormerNameOpen] = useState(false);
  const [erased, setErased] = useState(false);

  const userId = user?.id;
  useEffect(() => {
    const pending = takePendingErasure(userId);
    if (pending !== null) setErasingId(pending);
  }, [userId]);

  const term = search.trim();
  useEffect(() => {
    setFound(null);
    setError(null);
    if (!term) return undefined;
    let cancelled = false;
    const handle = setTimeout(() => {
      StudentsService.searchErasureCandidates(term)
        .then((items) => {
          if (!cancelled) setFound(items);
        })
        .catch((err) => {
          if (!cancelled) setError(studentErrorText(err, 'students_list_failed', t));
        });
    }, SEARCH_DEBOUNCE_MS);
    return () => {
      cancelled = true;
      clearTimeout(handle);
    };
  }, [term, t]);

  if (hasPermission('students:manage')) {
    return <Navigate to="/auswertungen/studierende" replace />;
  }
  if (!user?.institution?.is_personal) return <Navigate to="/unauthorized" replace />;

  const handleErased = () => {
    setErasingId(null);
    setSearch('');
    setErased(true);
    void queryClient.invalidateQueries({ queryKey: ['portfolioStudents'] });
    void queryClient.invalidateQueries({ queryKey: portfolioAssessmentsQueryKey });
    void queryClient.invalidateQueries({ queryKey: ['portfolioAssessment'] });
  };

  return (
    <Box sx={{ p: 3, maxWidth: 720 }}>
      <Typography variant="h4" component="h1" sx={{ mb: 1 }}>
        {t('auswertungen.studierende.erasePage.title')}
      </Typography>
      <Typography color="text.secondary" sx={{ mb: 3 }}>
        {t('auswertungen.studierende.erasePage.subtitle')}
      </Typography>
      {erased && (
        <Alert severity="success" sx={{ mb: 2 }} data-testid="student-erased">
          {t('auswertungen.studierende.erasePage.done')}
        </Alert>
      )}
      <TextField
        fullWidth
        label={t('auswertungen.studierende.searchLabel')}
        value={search}
        onChange={(e) => {
          setSearch(e.target.value);
          setErased(false);
        }}
        autoComplete="off"
        inputProps={{ 'data-testid': 'erasure-search', maxLength: 200 }}
      />
      {error && (
        <Alert severity="error" sx={{ mt: 2 }}>
          {error}
        </Alert>
      )}
      {found?.length === 0 && (
        <Alert severity="info" sx={{ mt: 2 }}>
          {t('auswertungen.studierende.erasePage.empty')}
        </Alert>
      )}
      {found && found.length > 0 && (
        <Paper sx={{ mt: 2 }}>
          <List>
            {found.map((student) => (
              <ListItem key={student.id}>
                <ListItemText
                  primary={student.display_name ?? student.external_id}
                  secondary={student.external_id}
                  sx={{ overflowWrap: 'anywhere' }}
                />
                <Button
                  color="error"
                  onClick={() => setErasingId(student.id)}
                  data-testid={`erase-${student.id}`}
                >
                  {t('auswertungen.studierende.deleteDialog.eraseAll')}
                </Button>
              </ListItem>
            ))}
          </List>
        </Paper>
      )}
      <Button
        sx={{ mt: 3 }}
        onClick={() => setFormerNameOpen(true)}
        data-testid="erasure-former-name"
      >
        {t('auswertungen.studierende.actionFormerName')}
      </Button>
      {formerNameOpen && (
        <RemoveFormerNameDialog onClose={() => setFormerNameOpen(false)} />
      )}
      {erasingId !== null && (
        <EraseStudentDialog
          key={erasingId}
          studentId={erasingId}
          onClose={() => setErasingId(null)}
          onErased={handleErased}
        />
      )}
    </Box>
  );
};

export default StudentErasure;
