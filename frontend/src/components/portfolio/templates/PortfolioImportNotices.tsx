/**
 * Tells what an import left out, and which values stay intact only while the
 * phases are untouched (EXAMCRAFT-415, see `ImportNotice`).
 */
import React from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { Alert, Box } from '@mui/material';
import type { ImportLocation, ImportNotice } from './templateTransfer';

const KEY = 'pages.portfolio.templates.import';
const MAX_VALUE_LENGTH = 60;
const MAX_VALUES = 10;

/** «Phase 2, Criterion 1», with the numbering of the editor. */
export function importLocationLabel(t: TFunction, { phase, criterion }: ImportLocation): string {
  if (phase === undefined) return t(`${KEY}.wholeFile`);
  const phaseLabel = t('pages.portfolio.templates.editor.phaseNumber', { number: phase });
  if (criterion === undefined) return phaseLabel;
  return `${phaseLabel}, ${t('pages.portfolio.templates.editor.criterionNumber', { number: criterion })}`;
}

const quoteValue = (value: string) => {
  const line = value.replace(/\r\n|\r|\n/g, ' ↵ ');
  return `«${line.length > MAX_VALUE_LENGTH ? `${line.slice(0, MAX_VALUE_LENGTH)}…` : line}»`;
};

type LocatedNotice = Exclude<ImportNotice, { kind: 'encoding' }>;

const isOmission = (notice: LocatedNotice) =>
  notice.kind === 'unknownFields' || notice.kind === 'blankItems' || notice.kind === 'surplusRubric';

function noticeText(t: TFunction, notice: LocatedNotice): string {
  const shown = notice.values.slice(0, MAX_VALUES).map(quoteValue).join(', ');
  const params = {
    location: importLocationLabel(t, notice),
    values: notice.values.length > MAX_VALUES ? `${shown}, …` : shown,
  };
  switch (notice.kind) {
    case 'unknownFields':
      return t(`${KEY}.noticeUnknownFields`, params);
    case 'blankItems':
      return t(`${KEY}.noticeBlankItems`, params);
    case 'surplusRubric':
      return t(`${KEY}.noticeSurplusRubric`, params);
    case 'folderPatterns':
      return t(`${KEY}.noticeFolderPatterns`, params);
    case 'checklist':
      return t(`${KEY}.noticeChecklist`, params);
  }
}

const NoticeList: React.FC<{ intro: string; notices: LocatedNotice[]; testId: string }> = ({
  intro,
  notices,
  testId,
}) => {
  const { t } = useTranslation();
  if (notices.length === 0) return null;
  return (
    <Alert severity="warning" data-testid={testId}>
      {intro}
      <Box component="ul" sx={{ m: 0, pl: 3 }}>
        {notices.map((notice, index) => (
          // The list never changes while it is shown.
          <li key={index}>{noticeText(t, notice)}</li>
        ))}
      </Box>
    </Alert>
  );
};

const PortfolioImportNotices: React.FC<{ notices: ImportNotice[] }> = ({ notices }) => {
  const { t } = useTranslation();
  const located = notices.filter((notice): notice is LocatedNotice => notice.kind !== 'encoding');
  return (
    <>
      {located.length < notices.length && (
        <Alert severity="warning" data-testid="pt-import-encoding">
          {t(`${KEY}.noticeEncoding`)}
        </Alert>
      )}
      <NoticeList
        intro={t(`${KEY}.omittedIntro`)}
        notices={located.filter(isOmission)}
        testId="pt-import-omitted"
      />
      <NoticeList
        intro={t(`${KEY}.noticesIntro`)}
        notices={located.filter((notice) => !isOmission(notice))}
        testId="pt-import-notices"
      />
    </>
  );
};

export default PortfolioImportNotices;
