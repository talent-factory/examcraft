import React from 'react';
import { useTranslation } from 'react-i18next';
import { Alert, AlertTitle } from '@mui/material';
import { PromptVisibility, WiderPromptVersion } from '../../types/prompt';

const VISIBILITY_KEYS: Record<PromptVisibility, string> = {
  [PromptVisibility.PRIVATE]: 'admin.promptLibrary.visibilityPrivate',
  [PromptVisibility.TEAM]: 'admin.promptLibrary.visibilityTeam',
  [PromptVisibility.INSTITUTION]: 'admin.promptLibrary.visibilityInstitution',
  [PromptVisibility.SYSTEM]: 'admin.promptLibrary.visibilitySystem',
};

interface WiderVersionsAlertProps {
  versions?: WiderPromptVersion[];
  /** Where more than one prompt is shown. */
  promptName?: string;
  onClose?: () => void;
  action?: React.ReactNode;
}

/** EXAMCRAFT-390: names the versions that more people can still read. */
export const WiderVersionsAlert: React.FC<WiderVersionsAlertProps> = ({
  versions,
  promptName,
  onClose,
  action
}) => {
  const { t } = useTranslation();
  if (!versions?.length) return null;

  const names = versions
    .map((v) => `v${v.version} (${t(VISIBILITY_KEYS[v.visibility])})`)
    .join(', ');
  return (
    <Alert severity="warning" sx={{ mb: 3 }} onClose={onClose} action={action}>
      {promptName && <AlertTitle>{promptName}</AlertTitle>}
      {t('admin.promptActivation.stillWider', { versions: names })}
    </Alert>
  );
};
