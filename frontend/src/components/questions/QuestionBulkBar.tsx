import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Alert,
  Autocomplete,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Paper,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import type { Tag } from '../../api/tagsApi';

/**
 * Action bar of the review catalog while questions are selected
 * (EXAMCRAFT-203). The bar only collects input; the caller runs the bulk
 * request and reports the result.
 */

export type BulkDialog = 'approve' | 'reject' | 'archive' | 'tags' | null;

interface QuestionBulkBarProps {
  count: number;
  busy: boolean;
  canReview: boolean;
  canEdit: boolean;
  /** Archive view: approving, rejecting and archiving make no sense there. */
  archivedView: boolean;
  tags: Tag[];
  /** Failure of the last bulk request, shown inside the open dialog. */
  error?: string | null;
  onResetError: () => void;
  onClear: () => void;
  onApprove: (comment: string) => Promise<boolean>;
  onReject: (reason: string) => Promise<boolean>;
  onArchive: (reason: string) => Promise<boolean>;
  onTags: (addTagIds: number[], removeTagIds: number[]) => Promise<boolean>;
}

const QuestionBulkBar: React.FC<QuestionBulkBarProps> = ({
  count,
  busy,
  canReview,
  canEdit,
  archivedView,
  tags,
  error,
  onResetError,
  onClear,
  onApprove,
  onReject,
  onArchive,
  onTags,
}) => {
  const { t } = useTranslation();
  const [dialog, setDialog] = useState<BulkDialog>(null);
  const [text, setText] = useState('');
  const [addTags, setAddTags] = useState<Tag[]>([]);
  const [removeTags, setRemoveTags] = useState<Tag[]>([]);

  useEffect(() => {
    if (dialog === null) {
      setText('');
      setAddTags([]);
      setRemoveTags([]);
    }
  }, [dialog]);

  if (count <= 0) return null;

  const close = () => {
    if (busy) return;
    onResetError();
    setDialog(null);
  };
  const open = (d: BulkDialog) => {
    onResetError();
    setDialog(d);
  };
  const errorAlert = error ? (
    <Alert severity="error" sx={{ mt: 2 }}>
      {error}
    </Alert>
  ) : null;

  // The dialog stays open (with its input) when the request failed.
  const run = async (action: () => Promise<boolean>) => {
    if (await action()) setDialog(null);
  };

  const overlap = addTags.some((a) => removeTags.some((r) => r.id === a.id));
  const tagsInvalid = (addTags.length === 0 && removeTags.length === 0) || overlap;

  const confirmButton = (label: string, onClick: () => void, disabled = false, color?: 'error') => (
    <Button variant="contained" color={color} onClick={onClick} disabled={busy || disabled}>
      {busy ? <CircularProgress size={20} /> : label}
    </Button>
  );

  return (
    <>
      <Paper variant="outlined" sx={{ p: 1, mb: 2 }}>
        <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap" useFlexGap>
          <Typography variant="body2" color="text.secondary" sx={{ mr: 1 }}>
            {t('components.reviewQueue.bulkSelected', { count })}
          </Typography>
          {canReview && !archivedView && (
            <>
              <Button size="small" variant="contained" disabled={busy} onClick={() => open('approve')}>
                {t('components.reviewQueue.bulkApprove')}
              </Button>
              <Button size="small" variant="outlined" color="error" disabled={busy} onClick={() => open('reject')}>
                {t('components.reviewQueue.bulkReject')}
              </Button>
              <Button size="small" variant="outlined" disabled={busy} onClick={() => open('archive')}>
                {t('components.reviewQueue.bulkArchive')}
              </Button>
            </>
          )}
          {canEdit && (
            <Button size="small" variant="outlined" disabled={busy} onClick={() => open('tags')}>
              {t('components.reviewQueue.bulkTags')}
            </Button>
          )}
          <Button size="small" onClick={onClear} disabled={busy}>
            {t('components.reviewQueue.bulkClear')}
          </Button>
        </Stack>
      </Paper>

      <Dialog open={dialog === 'approve'} onClose={close} maxWidth="sm" fullWidth>
        <DialogTitle>{t('components.reviewQueue.bulkApproveTitle')}</DialogTitle>
        <DialogContent>
          <Typography sx={{ mb: 2 }}>{t('components.reviewQueue.bulkApproveText')}</Typography>
          <TextField
            fullWidth
            multiline
            rows={2}
            label={t('components.reviewQueue.bulkApproveComment')}
            value={text}
            onChange={(e) => setText(e.target.value)}
            inputProps={{ maxLength: 2000 }}
          />
          {errorAlert}
        </DialogContent>
        <DialogActions>
          <Button onClick={close} disabled={busy}>
            {t('components.reviewQueue.bulkCancel')}
          </Button>
          {confirmButton(t('components.reviewQueue.bulkApproveBtn'), () =>
            run(() => onApprove(text.trim())),
          )}
        </DialogActions>
      </Dialog>

      <Dialog open={dialog === 'reject'} onClose={close} maxWidth="sm" fullWidth>
        <DialogTitle>{t('components.reviewQueue.bulkRejectTitle')}</DialogTitle>
        <DialogContent>
          <TextField
            autoFocus
            required
            fullWidth
            multiline
            rows={3}
            sx={{ mt: 1 }}
            label={t('components.reviewQueue.bulkRejectReason')}
            value={text}
            onChange={(e) => setText(e.target.value)}
            inputProps={{ maxLength: 500 }}
          />
          {errorAlert}
        </DialogContent>
        <DialogActions>
          <Button onClick={close} disabled={busy}>
            {t('components.reviewQueue.bulkCancel')}
          </Button>
          {confirmButton(
            t('components.reviewQueue.bulkRejectBtn'),
            () => run(() => onReject(text.trim())),
            text.trim() === '',
            'error',
          )}
        </DialogActions>
      </Dialog>

      <Dialog open={dialog === 'archive'} onClose={close} maxWidth="sm" fullWidth>
        <DialogTitle>{t('components.reviewQueue.bulkArchiveTitle')}</DialogTitle>
        <DialogContent>
          <TextField
            fullWidth
            sx={{ mt: 1 }}
            label={t('components.reviewQueue.bulkArchiveReason')}
            value={text}
            onChange={(e) => setText(e.target.value)}
            inputProps={{ maxLength: 500 }}
          />
          {errorAlert}
        </DialogContent>
        <DialogActions>
          <Button onClick={close} disabled={busy}>
            {t('components.reviewQueue.bulkCancel')}
          </Button>
          {confirmButton(t('components.reviewQueue.bulkArchiveBtn'), () =>
            run(() => onArchive(text.trim())),
          )}
        </DialogActions>
      </Dialog>

      <Dialog open={dialog === 'tags'} onClose={close} maxWidth="sm" fullWidth>
        <DialogTitle>{t('components.reviewQueue.bulkTagsTitle')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ mt: 1 }}>
            <Autocomplete
              multiple
              size="small"
              options={tags.filter((tag) => !tag.is_archived)}
              value={addTags}
              disabled={busy}
              getOptionLabel={(tag) => tag.name}
              isOptionEqualToValue={(a, b) => a.id === b.id}
              onChange={(_e, value) => setAddTags(value)}
              renderInput={(params) => (
                <TextField {...params} label={t('components.reviewQueue.bulkTagsAdd')} />
              )}
            />
            <Autocomplete
              multiple
              size="small"
              options={tags}
              value={removeTags}
              disabled={busy}
              getOptionLabel={(tag) => tag.name}
              isOptionEqualToValue={(a, b) => a.id === b.id}
              onChange={(_e, value) => setRemoveTags(value)}
              renderInput={(params) => (
                <TextField {...params} label={t('components.reviewQueue.bulkTagsRemove')} />
              )}
            />
            {overlap && (
              <Typography variant="body2" color="error" role="alert">
                {t('errors.bulk_tags_overlap')}
              </Typography>
            )}
          </Stack>
          {errorAlert}
        </DialogContent>
        <DialogActions>
          <Button onClick={close} disabled={busy}>
            {t('components.reviewQueue.bulkCancel')}
          </Button>
          {confirmButton(
            t('components.reviewQueue.bulkTagsBtn'),
            () =>
              run(() =>
                onTags(
                  addTags.map((tag) => tag.id),
                  removeTags.map((tag) => tag.id),
                ),
              ),
            tagsInvalid,
          )}
        </DialogActions>
      </Dialog>
    </>
  );
};

export default QuestionBulkBar;
