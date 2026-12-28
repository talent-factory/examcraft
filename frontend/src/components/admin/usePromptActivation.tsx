import React, { useCallback, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Backdrop,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogContentText,
  DialogTitle,
  Modal
} from '@mui/material';
import { promptsApi, Prompt, WiderVersionsMode } from '../../api/promptsApi';
import { isAppError } from '../../errors';

type Choice = Exclude<WiderVersionsMode, 'ask'> | null;

/**
 * EXAMCRAFT-390: activate a prompt version. If other versions can be read by more
 * people, a dialog asks whether to restrict them too.
 *
 * `activate` resolves to `null` if the user cancels; nothing has changed then.
 * Render `activationDialog` in the component. It also blocks the page during the
 * requests: if the component were unmounted meanwhile, the question, the result
 * or an error would be lost.
 */
export function usePromptActivation() {
  const { t } = useTranslation();
  const [answer, setAnswer] = useState<{ resolve: (choice: Choice) => void } | null>(null);

  const [activating, setActivating] = useState(false);

  const activate = useCallback(async (id: string): Promise<Prompt | null> => {
    setActivating(true);
    try {
      try {
        return await promptsApi.toggleActive(id, true, 'ask');
      } catch (err) {
        if (!isAppError(err) || err.code !== 'prompts_wider_versions_exist') throw err;
      }
      const choice = await new Promise<Choice>((resolve) => setAnswer({ resolve }));
      return choice && (await promptsApi.toggleActive(id, true, choice));
    } finally {
      setActivating(false);
    }
  }, []);

  const choose = (choice: Choice) => {
    answer?.resolve(choice);
    setAnswer(null);
  };

  const activationDialog = answer ? (
    <Dialog
      open
      onClose={() => choose(null)}
      aria-labelledby="prompt-activation-title"
      aria-describedby="prompt-activation-text"
    >
      <DialogTitle id="prompt-activation-title">{t('admin.promptActivation.title')}</DialogTitle>
      <DialogContent>
        <DialogContentText id="prompt-activation-text">
          {t('admin.promptActivation.text')}
        </DialogContentText>
      </DialogContent>
      <DialogActions>
        <Button onClick={() => choose(null)}>{t('admin.promptActivation.btnCancel')}</Button>
        <Button onClick={() => choose('keep')}>{t('admin.promptActivation.btnKeep')}</Button>
        <Button variant="contained" onClick={() => choose('restrict')}>
          {t('admin.promptActivation.btnRestrict')}
        </Button>
      </DialogActions>
    </Dialog>
  ) : (
    <Modal open={activating} slots={{ backdrop: Backdrop }}>
      <CircularProgress
        aria-label={t('admin.promptActivation.running')}
        sx={{ position: 'fixed', top: '50%', left: '50%', outline: 0 }}
      />
    </Modal>
  );

  return { activate, activationDialog };
}
