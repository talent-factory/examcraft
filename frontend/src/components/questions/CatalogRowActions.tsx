import React from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Box, Button, IconButton, Tooltip } from '@mui/material';
import {
  Archive,
  Comment,
  DeleteForever,
  Edit,
  RateReview,
  Unarchive,
  Visibility,
} from '@mui/icons-material';
import { ReviewStatus, type QuestionReview } from '../../types/review';

interface CatalogRowActionsProps {
  question: QuestionReview;
  loading: boolean;
  canDelete: boolean;
  onStartReview: (id: number) => void;
  onEdit: (id: number) => void;
  onComment: (id: number) => void;
  onArchive: (id: number) => void;
  onRestore: (id: number) => void;
  onDelete: (id: number) => void;
}

/**
 * Actions of a catalog row (rights as on the former review card; approving and rejecting happen in
 * the detail view, where answers and comments are visible: approved questions are locked for editing, hard delete needs
 * `delete_questions` and an archived question).
 */
const CatalogRowActions: React.FC<CatalogRowActionsProps> = ({
  question,
  loading,
  canDelete,
  onStartReview,
  onEdit,
  onComment,
  onArchive,
  onRestore,
  onDelete,
}) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const status = question.review_status;
  const isEditLocked = status === ReviewStatus.APPROVED;
  const canStartReview = status === ReviewStatus.PENDING || status === ReviewStatus.EDITED;

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', alignItems: 'flex-end', gap: 0.5 }}>
      <Box sx={{ display: 'flex', gap: 1, flexWrap: 'wrap', justifyContent: 'flex-end' }}>
        {canStartReview && (
          <Button
            variant="outlined"
            color="info"
            startIcon={<RateReview />}
            onClick={() => onStartReview(question.id)}
            disabled={loading}
            size="small"
          >
            {t('questionList.row.review')}
          </Button>
        )}
      </Box>
      <Box>
        <Tooltip
          title={
            isEditLocked
              ? t('components.questionCard.editLockedApproved')
              : t('components.questionCard.editQuestion')
          }
        >
          <span>
            <IconButton
              aria-label={t('components.questionCard.editQuestion')}
              onClick={() => onEdit(question.id)}
              disabled={loading || isEditLocked}
              size="small"
            >
              <Edit />
            </IconButton>
          </span>
        </Tooltip>
        <IconButton
          aria-label={t('components.questionCard.addComment')}
          onClick={() => onComment(question.id)}
          disabled={loading}
          size="small"
        >
          <Comment />
        </IconButton>
        <IconButton
          aria-label={t('components.questionCard.showDetails')}
          onClick={() => navigate(`/questions/review/${question.id}`, { state: { fromList: true } })}
          size="small"
        >
          <Visibility />
        </IconButton>
        {!question.archived_at ? (
          <IconButton
            aria-label={t('components.questionCard.archiveBtn')}
            onClick={() => onArchive(question.id)}
            disabled={loading}
            size="small"
          >
            <Archive />
          </IconButton>
        ) : (
          <>
            <IconButton
              aria-label={t('components.questionCard.restoreBtn')}
              onClick={() => onRestore(question.id)}
              disabled={loading}
              size="small"
            >
              <Unarchive />
            </IconButton>
            {canDelete && (
              <IconButton
                aria-label={t('components.questionCard.deleteBtn')}
                onClick={() => onDelete(question.id)}
                disabled={loading}
                size="small"
                color="error"
              >
                <DeleteForever />
              </IconButton>
            )}
          </>
        )}
      </Box>
    </Box>
  );
};

export default CatalogRowActions;
