import { useCallback, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { appErrorFromAxios, translateError } from '../../errors';
import { ComposerService } from '../../services/ComposerService';

interface Options {
  examId: number;
  onDone: () => void;
  onError: (message: string) => void;
  onNotice: (message: string | null) => void;
  /** Maps an exam-question id to its position number, for the failure message. */
  positionOf?: (eqId: number) => number | undefined;
}

/** Carries the progress of a bulk run that stopped at a failing position. */
class AdoptProgressError extends Error {
  constructor(
    readonly cause: unknown,
    readonly adopted: number,
    readonly total: number,
    readonly moodleReset: boolean,
    readonly failedEqId: number
  ) {
    super('adopt failed');
  }
}

/**
 * EXAMCRAFT-200: re-pins one or several positions to the current approved
 * version. The dialog is opened with a list of exam-question ids; confirming
 * adopts them one after the other (the backend endpoint is per position).
 * Stops at the first failure; positions adopted so far stay adopted.
 */
export function useAdoptVersions({ examId, onDone, onError, onNotice, positionOf }: Options) {
  const { t } = useTranslation();
  const [targets, setTargets] = useState<number[] | null>(null);

  const mutation = useMutation({
    mutationFn: async (eqIds: number[]) => {
      let moodleReset = false;
      let adopted = 0;
      for (const eqId of eqIds) {
        try {
          const result = await ComposerService.adoptVersion(examId, eqId);
          moodleReset = moodleReset || result.moodle_reference_reset;
          adopted += 1;
        } catch (err) {
          throw new AdoptProgressError(err, adopted, eqIds.length, moodleReset, eqId);
        }
      }
      return moodleReset;
    },
    onSuccess: (moodleReset) => {
      setTargets(null);
      onNotice(moodleReset ? t('composer.examBuilder.adoptMoodleReset') : null);
      onDone();
    },
    onError: (err) => {
      setTargets(null);
      const progress = err instanceof AdoptProgressError ? err : null;
      // Unexpected failures must not vanish behind the translated message.
      console.error('Adopting the new question version failed', progress?.cause ?? err);
      const reason = translateError(
        appErrorFromAxios(progress ? progress.cause : err, 'exams_adopt_failed'),
        t,
        'composer.examBuilder.errorAdoptVersion'
      );
      // Earlier positions of a bulk run may have been adopted already: say so,
      // and keep the Moodle warning for the ones that were.
      const partial =
        progress && progress.adopted > 0 && progress.total > 1
          ? t('composer.examBuilder.adoptPartial', {
              count: progress.adopted,
              total: progress.total,
            })
          : null;
      const position = progress ? positionOf?.(progress.failedEqId) : undefined;
      const failedAt =
        progress && progress.total > 1 && position !== undefined
          ? t('composer.examBuilder.adoptFailedAt', { position })
          : null;
      onNotice(progress?.moodleReset ? t('composer.examBuilder.adoptMoodleReset') : null);
      onError([partial, failedAt, reason].filter(Boolean).join(' '));
      onDone();
    },
  });

  const open = useCallback((eqIds: number[]) => setTargets(eqIds), []);
  const close = useCallback(() => setTargets(null), []);
  // Adopts exactly the positions the dialog shows, never a stale id list.
  const confirm = useCallback(
    (eqIds: number[]) => {
      if (eqIds.length > 0) mutation.mutate(eqIds);
    },
    [mutation]
  );

  return { targets, open, close, confirm, pending: mutation.isPending };
}
