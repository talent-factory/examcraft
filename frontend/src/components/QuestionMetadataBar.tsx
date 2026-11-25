/**
 * QuestionMetadataBar (EXAMCRAFT-191)
 *
 * Dedicated place on the question head for metadata that stays editable
 * independent of the version status: tags, visibility, org unit and archive.
 * Changes need no new version and no approval; the backend writes a
 * `metadata_changed` history entry per change.
 *
 * Permissions: `edit_questions` for tags, visibility, org unit;
 * `review_questions` for archive/restore.
 */

import React, { useEffect, useState } from 'react';
import {
  Alert, Box, Button, FormControl, InputLabel, MenuItem, Paper, Select, Typography,
} from '@mui/material';
import { useTranslation } from 'react-i18next';
import { useAuth } from '../contexts/AuthContext';
import { ReviewService } from '../services/ReviewService';
import { OrgUnitsService } from '../services/orgUnitsService';
import { translateError } from '../errors';
import { tagsApi, isPendingTag, type Tag, type TagValue } from '../api/tagsApi';
import TagAutocomplete from './shared/TagAutocomplete';
import { QuestionReview } from '../types/review';
import { OrgUnitOut } from '../types/orgUnit';

type Visibility = 'private' | 'team' | 'institution';

interface Props {
  question: QuestionReview;
  onQuestionChanged: (updated: QuestionReview) => void;
}

const QuestionMetadataBar: React.FC<Props> = ({ question, onQuestionChanged }) => {
  const { t } = useTranslation();
  const { hasPermission } = useAuth();
  const canEdit = hasPermission('edit_questions');
  const canArchive = hasPermission('review_questions');

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState(false);
  const [orgUnits, setOrgUnits] = useState<OrgUnitOut[]>([]);
  const [orgUnitsLoadFailed, setOrgUnitsLoadFailed] = useState(false);
  // 'team' was picked but needs an org unit first; nothing is saved until then.
  const [teamPending, setTeamPending] = useState(false);
  const visibility = (question.visibility ?? 'private') as Visibility;
  const archived = !!question.archived_at;
  const showTeam = visibility === 'team' || teamPending;

  // Feedback and a half-done team pick belong to one question only.
  useEffect(() => {
    setError(null);
    setSuccess(false);
    setTeamPending(false);
  }, [question.id]);

  useEffect(() => {
    if (!canEdit) return;
    OrgUnitsService.mine()
      .then((res) => {
        setOrgUnits(res.items);
        setOrgUnitsLoadFailed(false);
      })
      .catch((err) => {
        console.error('Failed to load org units', err);
        setOrgUnits([]);
        setOrgUnitsLoadFailed(true);
      });
  }, [canEdit]);

  const run = async (action: () => Promise<QuestionReview | void>) => {
    setBusy(true);
    setError(null);
    setSuccess(false);
    try {
      const updated = await action();
      if (updated) onQuestionChanged(updated);
      setSuccess(true);
    } catch (err) {
      setError(translateError(err, t, 'components.questionMetadata.saveFailed'));
    } finally {
      setBusy(false);
    }
  };

  const handleTags = (tags: TagValue[]) =>
    run(async () => {
      // No deferCreation: the autocomplete creates tags immediately, so only
      // persisted tags (with id) reach this handler.
      const ids = tags.filter((x): x is Tag => !isPendingTag(x)).map((x) => x.id);
      const res = await tagsApi.setQuestionTags(question.id, ids);
      return { ...question, tags: res.tags };
    });

  const handleVisibility = (next: Visibility) => {
    if (next === 'team') {
      if (orgUnits.length === 0) {
        setSuccess(false);
        setError(t(orgUnitsLoadFailed ? 'components.questionMetadata.orgUnitsLoadFailed' : 'components.questionMetadata.noOrgUnit'));
        return;
      }
      if (orgUnits.length === 1) {
        void run(() =>
          ReviewService.editQuestion(question.id, { visibility: 'team', org_unit_id: orgUnits[0].id })
        );
        return;
      }
      // Several org units: show the picker, the pick saves.
      setError(null);
      setSuccess(false);
      setTeamPending(true);
      return;
    }
    setTeamPending(false);
    void run(() => ReviewService.editQuestion(question.id, { visibility: next }));
  };

  const handleOrgUnit = (orgUnitId: number) => {
    setTeamPending(false);
    return run(() => ReviewService.editQuestion(question.id, { visibility: 'team', org_unit_id: orgUnitId }));
  };

  const handleArchive = () =>
    run(() => (archived ? ReviewService.restoreQuestion(question.id) : ReviewService.archiveQuestion(question.id)));

  if (!canEdit && !canArchive) return null;

  return (
    <Paper sx={{ p: 2, mb: 3 }} data-testid="question-metadata-bar">
      <Typography variant="subtitle1" gutterBottom>
        {t('components.questionMetadata.title')}
      </Typography>
      <Typography variant="caption" color="text.secondary" display="block" sx={{ mb: 2 }}>
        {t('components.questionMetadata.hint')}
      </Typography>

      {archived && (
        <Alert severity="info" sx={{ mb: 2 }}>{t('components.questionMetadata.archived')}</Alert>
      )}
      {error && <Alert severity="error" sx={{ mb: 2 }}>{error}</Alert>}
      {success && <Alert severity="success" sx={{ mb: 2 }}>{t('components.questionMetadata.saved')}</Alert>}

      <Box sx={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
        {canEdit && (
          <>
            <TagAutocomplete
              value={(question.tags ?? []) as TagValue[]}
              onChange={handleTags}
              disabled={busy}
              label={t('components.questionMetadata.tags')}
            />
            <Box sx={{ display: 'flex', gap: 2, flexWrap: 'wrap' }}>
              <FormControl size="small" sx={{ minWidth: 220 }} disabled={busy}>
                <InputLabel id="qmeta-visibility">{t('components.questionMetadata.visibility')}</InputLabel>
                <Select
                  labelId="qmeta-visibility"
                  label={t('components.questionMetadata.visibility')}
                  value={teamPending ? 'team' : visibility}
                  onChange={(e) => handleVisibility(e.target.value as Visibility)}
                >
                  <MenuItem value="private">{t('components.questionMetadata.private')}</MenuItem>
                  <MenuItem value="team">{t('components.questionMetadata.team')}</MenuItem>
                  <MenuItem value="institution">{t('components.questionMetadata.institution')}</MenuItem>
                </Select>
              </FormControl>
              {showTeam && (
                <FormControl size="small" sx={{ minWidth: 220 }} disabled={busy || orgUnits.length === 0}>
                  <InputLabel id="qmeta-orgunit">{t('components.questionMetadata.orgUnit')}</InputLabel>
                  <Select
                    labelId="qmeta-orgunit"
                    label={t('components.questionMetadata.orgUnit')}
                    value={question.org_unit_id ?? ''}
                    displayEmpty
                    onChange={(e) => handleOrgUnit(Number(e.target.value))}
                  >
                    {orgUnits.length === 0 && (
                      <MenuItem value="" disabled>
                        {t(orgUnitsLoadFailed ? 'components.questionMetadata.orgUnitsLoadFailed' : 'components.questionMetadata.noOrgUnit')}
                      </MenuItem>
                    )}
                    {orgUnits.map((u) => (
                      <MenuItem key={u.id} value={u.id}>{u.name}</MenuItem>
                    ))}
                    {/* Current unit stays selectable even if the viewer is not a member (e.g. superuser). */}
                    {question.org_unit_id != null && !orgUnits.some((u) => u.id === question.org_unit_id) && (
                      <MenuItem value={question.org_unit_id}>#{question.org_unit_id}</MenuItem>
                    )}
                  </Select>
                </FormControl>
              )}
            </Box>
          </>
        )}
        {canArchive && (
          <Box>
            <Button variant="outlined" size="small" onClick={handleArchive} disabled={busy}>
              {archived ? t('components.questionMetadata.restore') : t('components.questionMetadata.archive')}
            </Button>
          </Box>
        )}
      </Box>
    </Paper>
  );
};

export default QuestionMetadataBar;
