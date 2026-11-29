import React from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Box, Button, IconButton, Tooltip } from '@mui/material';
import {
  Archive,
  Comment,
  DeleteForever,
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
  onComment: (id: number) => void;
  onArchive: (id: number) => void;
  onRestore: (id: number) => void;
  onDelete: (id: number) => void;
}

interface ActionIconProps {
  label: string;
  /** Tooltip text; defaults to the label. */
  tooltip?: string;
  onClick: () => void;
  disabled?: boolean;
  color?: 'default' | 'error';
  icon: React.ReactNode;
}

/**
 * Icon button with tooltip and aria-label. The span wrapper keeps the tooltip working while the
 * button is disabled; MUI shows it on hover and on keyboard focus.
 */
const ActionIcon: React.FC<ActionIconProps> = ({
  label,
  tooltip,
  onClick,
  disabled,
  color,
  icon,
}) => {
  const button = (
    <IconButton
      aria-label={label}
      onClick={onClick}
      disabled={disabled}
      color={color}
      size="small"
    >
      {icon}
    </IconButton>
  );
  const wrapped = <span>{button}</span>;
  return <Tooltip title={tooltip || label}>{wrapped}</Tooltip>;
};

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
  onComment,
  onArchive,
  onRestore,
  onDelete,
}) => {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const status = question.review_status;
  const canStartReview =
    status === ReviewStatus.PENDING || status === ReviewStatus.EDITED;

  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'flex-end',
        gap: 0.5,
      }}
    >
      <Box
        sx={{
          display: 'flex',
          gap: 1,
          flexWrap: 'wrap',
          justifyContent: 'flex-end',
        }}
      >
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
        <ActionIcon
          label={t('components.questionCard.addComment')}
          onClick={() => onComment(question.id)}
          disabled={loading}
          icon={<Comment />}
        />
        <ActionIcon
          label={t('components.questionCard.showDetailsAndEdit')}
          onClick={() =>
            navigate(`/questions/review/${question.id}`, {
              state: { fromList: true },
            })
          }
          icon={<Visibility />}
        />
        {!question.archived_at ? (
          <ActionIcon
            label={t('components.questionCard.archiveBtn')}
            onClick={() => onArchive(question.id)}
            disabled={loading}
            icon={<Archive />}
          />
        ) : (
          <>
            <ActionIcon
              label={t('components.questionCard.restoreBtn')}
              onClick={() => onRestore(question.id)}
              disabled={loading}
              icon={<Unarchive />}
            />
            {canDelete && (
              <ActionIcon
                label={t('components.questionCard.deleteBtn')}
                onClick={() => onDelete(question.id)}
                disabled={loading}
                color="error"
                icon={<DeleteForever />}
              />
            )}
          </>
        )}
      </Box>
    </Box>
  );
};

export default CatalogRowActions;
