import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import ResultRetentionSettings from '../ResultRetentionSettings';
import { ResultRetentionService } from '../../../services/ResultRetentionService';
import { ResultRetention } from '../../../types/resultRetention';

jest.mock('../../../services/ResultRetentionService');
// Stable identity: the component loads in an effect that depends on `t`.
const mockT = (key: string, params?: Record<string, unknown>) =>
  params ? `${key} ${JSON.stringify(params)}` : key;
const mockI18n = { language: 'de' };
jest.mock('react-i18next', () => ({
  useTranslation: () => ({ t: mockT, i18n: mockI18n }),
}));

const service = ResultRetentionService as jest.Mocked<typeof ResultRetentionService>;
const K = 'pages.admin.resultRetention';

const settings: ResultRetention = {
  institution_id: 1,
  answer_retention_days: 365,
  grade_retention_days: 730,
  default_answer_retention_days: 365,
  default_grade_retention_days: 730,
  min_retention_days: 90,
  max_retention_days: 1825,
  import_protection_days: 90,
  shortening_grace_days: 30,
  active_from: '2027-03-01T12:00:00Z',
  answers_due: 3,
  results_due: 2,
  upcoming: {
    days: 60,
    answers: 4,
    results: 2,
    exams: [
      { exam_id: 7, title: 'Netzwerke', answers: 3, results: 0, first_deletion: '2027-03-02' },
    ],
    hidden_exams: 1,
  },
};

const type = (name: 'answers' | 'grades', value: string) =>
  fireEvent.change(screen.getByTestId(`retention-${name}`), { target: { value } });
const saveButton = () => screen.getByRole('button', { name: `${K}.save` });

beforeEach(() => {
  jest.resetAllMocks();
  service.get.mockResolvedValue(settings);
});

test('shows start date and affected results', async () => {
  render(<ResultRetentionSettings />);
  expect(await screen.findByTestId('retention-start')).toHaveTextContent('1.3.2027');
  expect(screen.getByTestId('retention-due')).toHaveTextContent('"answers":3,"results":2');
  expect(saveButton()).toBeDisabled();
});

test('shows no start date once deletion is running', async () => {
  service.get.mockResolvedValue({ ...settings, active_from: null });
  render(<ResultRetentionSettings />);
  await screen.findByTestId('retention-due');
  expect(screen.queryByTestId('retention-start')).not.toBeInTheDocument();
});

test('lists the exams that lose results soon', async () => {
  render(<ResultRetentionSettings />);
  const upcoming = await screen.findByTestId('retention-upcoming');
  expect(upcoming).toHaveTextContent('"answers":4,"results":2');
  expect(screen.getByRole('row', { name: 'Netzwerke 2.3.2027 3 0' })).toBeInTheDocument();
  expect(upcoming).toHaveTextContent('upcomingHidden {"exams":1}');
});

test('says so when nothing is deleted soon', async () => {
  service.get.mockResolvedValue({
    ...settings,
    upcoming: { days: 60, answers: 0, results: 0, exams: [], hidden_exams: 0 },
  });
  render(<ResultRetentionSettings />);
  expect(await screen.findByTestId('retention-upcoming')).toHaveTextContent('upcomingNone');
  expect(screen.queryByRole('table')).not.toBeInTheDocument();
});

test('a shortening is saved only after confirming the affected number', async () => {
  service.preview.mockResolvedValue({ shortens: true, answers_due: 7, results_due: 5 });
  service.update.mockResolvedValue({ ...settings, answer_retention_days: 100 });
  render(<ResultRetentionSettings />);
  await screen.findByTestId('retention-due');

  type('answers', '100');
  fireEvent.click(saveButton());
  expect(
    await screen.findByText(new RegExp('"answers":7,"results":5,"days":30')),
  ).toBeInTheDocument();
  expect(service.update).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole('button', { name: `${K}.confirm` }));
  expect(await screen.findByText(`${K}.saved`)).toBeInTheDocument();
  expect(service.update).toHaveBeenCalledWith(
    { answer_retention_days: 100, grade_retention_days: 730 },
    true,
  );
});

test('cancelling a shortening changes nothing', async () => {
  service.preview.mockResolvedValue({ shortens: true, answers_due: 1, results_due: 0 });
  render(<ResultRetentionSettings />);
  await screen.findByTestId('retention-due');
  type('answers', '100');
  fireEvent.click(saveButton());
  fireEvent.click(await screen.findByRole('button', { name: `${K}.cancel` }));
  await waitFor(() =>
    expect(screen.queryByText(`${K}.confirmTitle`)).not.toBeInTheDocument(),
  );
  expect(service.update).not.toHaveBeenCalled();
});

test('an extension is saved without a confirmation', async () => {
  service.preview.mockResolvedValue({ shortens: false, answers_due: 0, results_due: 0 });
  service.update.mockResolvedValue({ ...settings, grade_retention_days: 900 });
  render(<ResultRetentionSettings />);
  await screen.findByTestId('retention-due');
  type('grades', '900');
  fireEvent.click(saveButton());
  expect(await screen.findByText(`${K}.saved`)).toBeInTheDocument();
  expect(service.update).toHaveBeenCalledWith(
    { answer_retention_days: 365, grade_retention_days: 900 },
    false,
  );
});

test.each([
  ['answers', '89'],
  ['grades', '1826'],
  ['grades', '364'],
  ['answers', ''],
] as const)('%s = "%s" cannot be saved', async (name, value) => {
  render(<ResultRetentionSettings />);
  await screen.findByTestId('retention-due');
  type(name, value);
  expect(saveButton()).toBeDisabled();
});

test('shows load and save errors', async () => {
  service.preview.mockRejectedValue(new Error('offline'));
  const { unmount } = render(<ResultRetentionSettings />);
  await screen.findByTestId('retention-due');
  type('grades', '900');
  fireEvent.click(saveButton());
  expect(await screen.findByText(/result_retention_save_failed/)).toBeInTheDocument();
  await waitFor(() => expect(saveButton()).toBeEnabled());
  unmount();

  service.get.mockRejectedValue(new Error('offline'));
  render(<ResultRetentionSettings />);
  expect(await screen.findByText(/result_retention_load_failed/)).toBeInTheDocument();
});
