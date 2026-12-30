/**
 * Tests for ImportDialog.
 */

import React from 'react';
import {
  act,
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from '@testing-library/react';
import '@testing-library/jest-dom';
import { ThemeProvider, createTheme } from '@mui/material/styles';

import ImportDialog from '../ImportDialog';
import { SubmissionsService } from '../../../services/submissionsService';
import { ImportJob, ImportPreview } from '../../../types/submission';
import { useActivityHeartbeat } from '../../../hooks/useActivityHeartbeat';
jest.mock('../../../api/apiClient');

jest.mock('../../../services/submissionsService');
// Tier limits unknown (TF-1055): nothing is locked up front, so these
// tests keep covering the ungated behaviour; tierLocks.test.tsx covers
// the locks.
jest.mock('../../../hooks/useFeatures', () => ({
  useFeatures: () => ({ evaluationLimits: null, isLoading: false }),
}));
const mockSubmissionsService = SubmissionsService as jest.Mocked<
  typeof SubmissionsService
>;

// TF-838 (PR #286 review): mocked so pre-existing tests don't fire real,
// unmocked heartbeat POSTs as a side effect — and so the "open vs. closed"
// wiring below can assert on it directly.
jest.mock('../../../hooks/useActivityHeartbeat', () => ({
  useActivityHeartbeat: jest.fn(),
}));
const mockUseActivityHeartbeat = useActivityHeartbeat as jest.Mock;

const theme = createTheme();
const Wrapper: React.FC<{ children: React.ReactNode }> = ({ children }) => (
  <ThemeProvider theme={theme}>{children}</ThemeProvider>
);

const samplePreview: ImportPreview = {
  exam_id: 42,
  driver_name: 'moodle_json',
  student_count: 2,
  attempt_count: 2,
  students: [
    { external_id: 'anna@example.org', display_name: 'Anna Beispiel' },
    { external_id: 'bruno@example.org', display_name: null },
  ],
  attempts: [
    {
      student_external_id: 'anna@example.org',
      attempt_number: 1,
      started_at: null,
      submitted_at: null,
      answer_count: 2,
    },
    {
      student_external_id: 'bruno@example.org',
      attempt_number: 1,
      started_at: null,
      submitted_at: null,
      answer_count: 2,
    },
  ],
  warnings: ['Spalte X hat keine zugehörige Frage'],
  errors: [],
  source_metadata: { delimiter: ';' },
};

const sampleJob: ImportJob = {
  id: 7,
  exam_id: 42,
  driver_name: 'moodle_json',
  status: 'succeeded',
  rows_processed: 2,
  rows_failed: 0,
  graded_total: 2,
  graded_done: 2,
  error_log: null,
  source_metadata: null,
  started_at: null,
  finished_at: null,
};

const renderDialog = (
  overrides: Partial<React.ComponentProps<typeof ImportDialog>> = {},
) => {
  const onClose = jest.fn();
  const onImported = jest.fn();
  render(
    <Wrapper>
      <ImportDialog
        open
        examId={42}
        examTitle="Allgemeinbildung"
        onClose={onClose}
        onImported={onImported}
        {...overrides}
      />
    </Wrapper>,
  );
  return { onClose, onImported };
};

const jsonFile = new File(['[[]]'], 'klasse.json', {
  type: 'application/json',
});

describe('ImportDialog', () => {
  // On a stalled CI runner, the real 1000 ms limit of waitFor and findBy can
  // expire before React has rendered the preview or the result. With fake timers
  // they advance the clock themselves and re-check after each step, so a stall
  // does not use up the limit.
  beforeEach(() => {
    jest.useFakeTimers();
    jest.clearAllMocks();
  });

  afterEach(() => {
    act(() => {
      jest.runOnlyPendingTimers();
    });
    jest.useRealTimers();
  });

  test('renders title and source step', () => {
    renderDialog();
    expect(
      screen.getByTestId('auswertungen-import-dialog'),
    ).toBeInTheDocument();
    expect(screen.getByTestId('import-driver-radio')).toBeInTheDocument();
  });

  test('moves through all steps and calls preview + commit', async () => {
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce(sampleJob);
    const { onImported } = renderDialog();

    // 1. Source → Next
    fireEvent.click(screen.getByTestId('import-next-source'));

    // 2. Upload: choose file
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    expect(screen.getByTestId('import-file-name')).toHaveTextContent(
      'klasse.json',
    );

    fireEvent.click(screen.getByTestId('import-run-preview'));

    await waitFor(() => {
      expect(mockSubmissionsService.preview).toHaveBeenCalledWith(
        expect.objectContaining({
          examId: 42,
          file: jsonFile,
          driverName: 'moodle_json',
        }),
      );
    });

    // 3. Preview rendered (waiting for React re-render after state update)
    expect(
      await screen.findByTestId('preview-student-count'),
    ).toHaveTextContent('2');
    expect(screen.getByTestId('preview-warnings')).toBeInTheDocument();
    expect(screen.getByText('anna@example.org')).toBeInTheDocument();

    // 4. Confirm → commit
    fireEvent.click(screen.getByTestId('import-confirm'));
    await waitFor(() => {
      expect(mockSubmissionsService.commit).toHaveBeenCalled();
    });
    await waitFor(() => {
      expect(onImported).toHaveBeenCalledWith(sampleJob);
    });
    // onImported fires before the result view renders, so wait for the view.
    expect(await screen.findByTestId('import-result')).toBeInTheDocument();
  });

  test('polls the queued job until it succeeds, then fires onImported (TF-412)', async () => {
    // Backend now returns a *queued* job and grades asynchronously; the
    // dialog must poll the job until a terminal status before reporting.
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce({
      ...sampleJob,
      status: 'queued',
      rows_processed: 0,
    });
    mockSubmissionsService.getImportJob
      .mockResolvedValueOnce({ ...sampleJob, status: 'running', rows_processed: 0 })
      .mockResolvedValueOnce(sampleJob); // succeeded
    const { onImported } = renderDialog({ pollIntervalMs: 5 });

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));
    await screen.findByTestId('preview-student-count');

    fireEvent.click(screen.getByTestId('import-confirm'));

    await waitFor(() => {
      expect(mockSubmissionsService.getImportJob).toHaveBeenCalledWith(7);
    });
    await waitFor(() => {
      expect(onImported).toHaveBeenCalledWith(sampleJob);
    });
    // onImported fires before the result view renders, so wait for the view.
    expect(await screen.findByTestId('import-result')).toBeInTheDocument();
  });

  test('polls until failed without firing onImported (TF-412)', async () => {
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce({
      ...sampleJob,
      status: 'queued',
      rows_processed: 0,
    });
    mockSubmissionsService.getImportJob.mockResolvedValueOnce({
      ...sampleJob,
      status: 'failed',
      rows_processed: 0,
      rows_failed: 0,
      error_log: [
        { row_index: -1, reason: 'Grading abgebrochen', step: 'grade' },
      ],
    });
    const { onImported } = renderDialog({ pollIntervalMs: 5 });

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));
    await screen.findByTestId('preview-student-count');

    fireEvent.click(screen.getByTestId('import-confirm'));

    await waitFor(() => {
      expect(mockSubmissionsService.getImportJob).toHaveBeenCalledWith(7);
    });
    // import-result only renders once a *terminal* status is reached (queued/
    // running show the spinner), so finding it confirms polling completed.
    const result = await screen.findByTestId('import-result');
    // A 0-row *failed* import must stay an error — never be mistaken for the
    // 0-row all-duplicates "info" case (which requires status=succeeded).
    expect(result).toHaveTextContent('Import fehlgeschlagen');
    expect(result).not.toHaveTextContent('Keine neuen Resultate importiert');
    // Only a job-level entry, no row: the list must not announce skipped rows.
    expect(result).toHaveTextContent('Meldungen zum Import:');
    expect(result).not.toHaveTextContent('Fehlerhafte Zeilen');
    expect(onImported).not.toHaveBeenCalled();
  });

  test('rendert den Code eines gescheiterten Jobs übersetzt statt des reason (TF-971)', async () => {
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce({
      ...sampleJob,
      status: 'queued',
      rows_processed: 0,
    });
    mockSubmissionsService.getImportJob.mockResolvedValueOnce({
      ...sampleJob,
      status: 'failed',
      rows_processed: 0,
      rows_failed: 0,
      error_log: [
        {
          row_index: 0,
          // What a poll in another UI language returns: the backend's own
          // translation. The dialog must render the code in *its* language.
          reason: 'The import failed because of a database error.',
          step: 'pipeline',
          error_code: 'submissions_import_database_error',
        },
        {
          row_index: 4,
          reason: 'DB-Fehler beim Persistieren des Attempts',
          error_code: 'submissions_import_row_persist_failed',
        },
      ],
    });
    renderDialog({ pollIntervalMs: 5 });

    fireEvent.click(screen.getByTestId('import-next-source'));
    // The <label> wraps the hidden input, so the label text finds it without
    // reaching into the DOM.
    fireEvent.change(screen.getByLabelText('JSON-Datei wählen'), {
      target: { files: [jsonFile] },
    });
    fireEvent.click(screen.getByTestId('import-run-preview'));
    await screen.findByTestId('preview-student-count');
    fireEvent.click(screen.getByTestId('import-confirm'));

    const errors = await screen.findByTestId('import-result-errors');
    const items = within(errors)
      .getAllByRole('listitem')
      .map((li) => li.textContent);
    expect(items).toEqual([
      'Der Import ist an einem Datenbankfehler gescheitert. Bitte versuche es in ein paar Minuten erneut.',
      'Zeile 4: Dieser Versuch konnte nicht gespeichert werden und wurde übersprungen.',
    ]);
    // At least one real row in the list: the row heading stays.
    expect(errors).toHaveTextContent('Fehlerhafte Zeilen werden übersprungen:');
    expect(errors).not.toHaveTextContent('database error');
    expect(errors).not.toHaveTextContent('Persistieren');
  });

  test('all-duplicates import shows an info result and does not navigate away (TF-500)', async () => {
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce({
      ...sampleJob,
      status: 'queued',
      rows_processed: 0,
    });
    // Terminal: succeeded, but nothing persisted — every attempt was an
    // already-imported duplicate (attempts_skipped_idempotent > 0). Without
    // the TF-500 handling this rendered a green "success" with "0 processed",
    // which reads as a silent no-op.
    mockSubmissionsService.getImportJob.mockResolvedValueOnce({
      ...sampleJob,
      status: 'succeeded',
      rows_processed: 0,
      rows_failed: 0,
      graded_total: 0,
      graded_done: 0,
      source_metadata: { attempts_skipped_idempotent: 2 },
    });
    const { onImported } = renderDialog({ pollIntervalMs: 5 });

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));
    await screen.findByTestId('preview-student-count');

    fireEvent.click(screen.getByTestId('import-confirm'));

    const result = await screen.findByTestId('import-result');
    // The all-duplicates banner only renders in the `allDuplicates` branch,
    // which is the sole code path that sets severity='info'. Asserting its
    // text proves both the informational rendering and that the skip count
    // (2) flowed through — without coupling to MUI's internal class names.
    expect(result).toHaveTextContent('Keine neuen Resultate importiert');
    expect(result).toHaveTextContent('Alle 2 Versuche waren bereits importiert');
    // A hollow success must keep the dialog open (no parent navigation).
    expect(onImported).not.toHaveBeenCalled();
  });

  test('shows the operation fallback, not the raw text, when preview fails', async () => {
    mockSubmissionsService.preview.mockRejectedValueOnce(
      new Error('CSV ist leer'),
    );
    renderDialog();

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));

    // TF-772: an untyped rejection carries no error_code, so the operation
    // sentence renders. The specific import reasons arrive as codes with
    // TF-773 PR 2c — see ImportDialog.errorCode.test.tsx for that path.
    await waitFor(() => {
      expect(screen.getByTestId('import-error')).toHaveTextContent(
        'Vorschau fehlgeschlagen.',
      );
    });
    expect(screen.getByTestId('import-error')).not.toHaveTextContent('CSV ist leer');
    expect(mockSubmissionsService.commit).not.toHaveBeenCalled();
  });

  test('shows row errors in preview alert', async () => {
    const previewWithErrors: ImportPreview = {
      ...samplePreview,
      errors: [
        { row_index: 3, reason: 'Leere external_id' },
        { row_index: 5, reason: 'Datum ungültig' },
      ],
    };
    mockSubmissionsService.preview.mockResolvedValueOnce(previewWithErrors);
    renderDialog();

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));

    await waitFor(() => {
      expect(screen.getByTestId('preview-errors')).toBeInTheDocument();
    });
    expect(screen.getByText(/Leere external_id/)).toBeInTheDocument();
  });

  test('cancel button calls onClose without committing', () => {
    const { onClose } = renderDialog();
    fireEvent.click(screen.getByText(/Abbrechen|Cancel/));
    expect(onClose).toHaveBeenCalled();
    expect(mockSubmissionsService.preview).not.toHaveBeenCalled();
    expect(mockSubmissionsService.commit).not.toHaveBeenCalled();
  });

  test('lets a long-running import finish in the background instead of timing out (TF-428)', async () => {
    // A free-text-heavy import legitimately runs for minutes. The dialog must
    // NOT surface a client-side timeout (the backend guarantees a terminal
    // status via the task time_limit + the reaper); instead it shows live
    // n/total progress, and the user can close the dialog to let grading
    // finish in the background — onImported never fires on close, and no
    // error is shown.
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce({
      ...sampleJob,
      status: 'queued',
      rows_processed: 0,
      graded_total: 4,
      graded_done: 0,
    });
    // Stays non-terminal with climbing progress — never reaches a deadline.
    mockSubmissionsService.getImportJob.mockResolvedValue({
      ...sampleJob,
      status: 'running',
      rows_processed: 0,
      graded_total: 4,
      graded_done: 2,
    });
    const { onImported, onClose } = renderDialog({ pollIntervalMs: 5 });

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));
    await screen.findByTestId('preview-student-count');

    fireEvent.click(screen.getByTestId('import-confirm'));

    // Live progress is shown — never a timeout/error alert.
    await screen.findByTestId('import-grading-progress');
    expect(screen.queryByTestId('import-error')).toBeNull();

    // The close button stays enabled while the import runs; closing lets the
    // job finish in the background without an error or a (false) success.
    const closeBtn = screen.getByTestId('import-close');
    expect(closeBtn).not.toBeDisabled();
    fireEvent.click(closeBtn);
    expect(onClose).toHaveBeenCalled();
    expect(onImported).not.toHaveBeenCalled();
  });

  test('aborts the poll loop on unmount without firing onImported (TF-412)', async () => {
    // Closing the dialog mid-poll must stop the loop; a late terminal status
    // must never call onImported on an unmounted component.
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce({
      ...sampleJob,
      status: 'queued',
      rows_processed: 0,
    });
    // Not terminal while mounted → the loop only stops when aborted on unmount.
    mockSubmissionsService.getImportJob.mockResolvedValue({
      ...sampleJob,
      status: 'running',
      rows_processed: 0,
    });
    const onImported = jest.fn();
    const { unmount } = render(
      <Wrapper>
        <ImportDialog
          open
          examId={42}
          examTitle="Allgemeinbildung"
          onClose={jest.fn()}
          onImported={onImported}
          pollIntervalMs={5}
        />
      </Wrapper>,
    );

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));
    await screen.findByTestId('preview-student-count');

    fireEvent.click(screen.getByTestId('import-confirm'));
    await waitFor(() => {
      expect(mockSubmissionsService.getImportJob).toHaveBeenCalled();
    });

    unmount(); // triggers the abort in the cleanup effect

    // From here on the job is finished: a loop that is still running would
    // report it within the next polls.
    mockSubmissionsService.getImportJob.mockResolvedValue(sampleJob);
    for (let poll = 0; poll < 6; poll += 1) {
      await act(async () => {
        jest.advanceTimersByTime(5);
      });
    }
    expect(onImported).not.toHaveBeenCalled();
  });

  test('does not fire onImported for partial commit so the user can read the alert', async () => {
    mockSubmissionsService.preview.mockResolvedValueOnce(samplePreview);
    mockSubmissionsService.commit.mockResolvedValueOnce({
      ...sampleJob,
      status: 'partial',
      rows_failed: 1,
      error_log: [{ row_index: 3, reason: 'Leere external_id', step: null }],
    });
    const { onImported } = renderDialog();

    fireEvent.click(screen.getByTestId('import-next-source'));
    const input = screen
      .getByTestId('import-file-upload')
      .querySelector('input[type=file]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [jsonFile] } });
    fireEvent.click(screen.getByTestId('import-run-preview'));

    await screen.findByTestId('preview-student-count');
    fireEvent.click(screen.getByTestId('import-confirm'));

    // Result alert renders, but onImported must NOT fire — otherwise the
    // parent page navigates away before the user reads the warning.
    await waitFor(() => {
      expect(screen.getByTestId('import-result')).toBeInTheDocument();
    });
    expect(onImported).not.toHaveBeenCalled();
  });

  // ---------------------------------------------------------------------
  // Live-Activity heartbeat wiring (TF-838, PR #286 review): the hook's own
  // tests cover its internal behavior — this only verifies ImportDialog
  // passes the *correct* bucket-or-null value for `open`, since an inverted
  // condition here wouldn't be caught anywhere else (the component stays
  // mounted across open/close, controlled by the `open` prop).
  // ---------------------------------------------------------------------

  describe('Live-Activity heartbeat wiring', () => {
    it('passes "exam_results_import" while the dialog is open', () => {
      renderDialog({ open: true });

      expect(mockUseActivityHeartbeat).toHaveBeenLastCalledWith('exam_results_import');
    });

    it('passes null (not "exam_results_import") while the dialog is closed', () => {
      renderDialog({ open: false });

      expect(mockUseActivityHeartbeat).toHaveBeenLastCalledWith(null);
    });
  });

  describe('drag & drop (TF-326)', () => {
    const openUploadStep = () => {
      renderDialog();
      fireEvent.click(screen.getByTestId('import-next-source'));
      return screen.getByTestId('import-dropzone');
    };

    test('accepts a dropped JSON file and enables preview', () => {
      const zone = openUploadStep();
      fireEvent.drop(zone, { dataTransfer: { files: [jsonFile] } });
      expect(screen.getByTestId('import-file-name')).toHaveTextContent(
        'klasse.json',
      );
      expect(screen.queryByTestId('import-error')).not.toBeInTheDocument();
      expect(screen.getByTestId('import-run-preview')).not.toBeDisabled();
    });

    test('picker can re-select a file after a drop', () => {
      const zone = openUploadStep();
      const input = screen
        .getByTestId('import-file-upload')
        .querySelector('input[type=file]') as HTMLInputElement;
      const other = new File(['{}'], 'andere.json', {
        type: 'application/json',
      });
      fireEvent.change(input, { target: { files: [jsonFile] } });
      fireEvent.drop(zone, { dataTransfer: { files: [other] } });
      expect(screen.getByTestId('import-file-name')).toHaveTextContent(
        'andere.json',
      );
      fireEvent.change(input, { target: { files: [jsonFile] } });
      expect(screen.getByTestId('import-file-name')).toHaveTextContent(
        'klasse.json',
      );
    });

    test('rejects a non-JSON file', () => {
      const zone = openUploadStep();
      const png = new File(['x'], 'bild.png', { type: 'image/png' });
      fireEvent.drop(zone, { dataTransfer: { files: [png] } });
      expect(screen.getByTestId('import-error')).toBeInTheDocument();
      expect(screen.queryByTestId('import-file-name')).not.toBeInTheDocument();
    });

    test('rejects several dropped files', () => {
      const zone = openUploadStep();
      fireEvent.drop(zone, {
        dataTransfer: { files: [jsonFile, jsonFile] },
      });
      expect(screen.getByTestId('import-error')).toBeInTheDocument();
      expect(screen.queryByTestId('import-file-name')).not.toBeInTheDocument();
    });
  });
});
