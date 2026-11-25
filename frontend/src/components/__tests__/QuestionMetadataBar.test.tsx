import React from 'react';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';

import QuestionMetadataBar from '../QuestionMetadataBar';
import { ReviewService } from '../../services/ReviewService';
import { OrgUnitsService } from '../../services/orgUnitsService';
import { tagsApi } from '../../api/tagsApi';

let mockPermissions: string[] = [];
jest.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ hasPermission: (p: string) => mockPermissions.includes(p) }),
}));
jest.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));
jest.mock('../../services/orgUnitsService', () => ({
  OrgUnitsService: { mine: jest.fn().mockResolvedValue({ items: [] }) },
}));
jest.mock('../../api/tagsApi', () => ({
  ...jest.requireActual('../../api/tagsApi'),
  tagsApi: { setQuestionTags: jest.fn() },
}));
jest.mock('../shared/TagAutocomplete', () => ({
  __esModule: true,
  default: ({ onChange }: { onChange: (t: unknown[]) => void }) => (
    <button data-testid="tag-autocomplete" onClick={() => onChange([{ id: 3, name: 'a' }, { id: 4, name: 'b' }])} />
  ),
}));
jest.mock('../../services/ReviewService', () => ({
  ReviewService: {
    editQuestion: jest.fn(),
    archiveQuestion: jest.fn(),
    restoreQuestion: jest.fn(),
    getQuestionDetail: jest.fn(),
  },
}));

const question: any = { id: 7, visibility: 'private', tags: [], archived_at: null };

describe('QuestionMetadataBar (EXAMCRAFT-191)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (OrgUnitsService.mine as jest.Mock).mockResolvedValue({ items: [] });
  });

  const pickVisibility = (label: string) => {
    fireEvent.mouseDown(screen.getByLabelText('components.questionMetadata.visibility'));
    fireEvent.click(screen.getByRole('option', { name: label }));
  };

  it('renders nothing without edit/review permission', () => {
    mockPermissions = [];
    const { container } = render(<QuestionMetadataBar question={question} onQuestionChanged={jest.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('edit_questions shows tags and visibility but no archive button', () => {
    mockPermissions = ['edit_questions'];
    render(<QuestionMetadataBar question={question} onQuestionChanged={jest.fn()} />);
    expect(screen.getByTestId('tag-autocomplete')).toBeInTheDocument();
    expect(screen.queryByText('components.questionMetadata.archive')).not.toBeInTheDocument();
  });

  it('review_questions alone shows only archive and archives', async () => {
    mockPermissions = ['review_questions'];
    const updated = { ...question, archived_at: '2026-01-01' };
    (ReviewService.archiveQuestion as jest.Mock).mockResolvedValue(updated);
    const onChanged = jest.fn();
    render(<QuestionMetadataBar question={question} onQuestionChanged={onChanged} />);
    expect(screen.queryByTestId('tag-autocomplete')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('components.questionMetadata.archive'));
    await waitFor(() => expect(onChanged).toHaveBeenCalledWith(updated));
    expect(ReviewService.archiveQuestion).toHaveBeenCalledWith(7);
  });

  it('restores an archived question', async () => {
    mockPermissions = ['review_questions'];
    (ReviewService.restoreQuestion as jest.Mock).mockResolvedValue(question);
    render(
      <QuestionMetadataBar question={{ ...question, archived_at: '2026-01-01' }} onQuestionChanged={jest.fn()} />
    );
    fireEvent.click(screen.getByText('components.questionMetadata.restore'));
    await waitFor(() => expect(ReviewService.restoreQuestion).toHaveBeenCalledWith(7));
  });

  it('saves a single selected tag set from the persisted tags', async () => {
    mockPermissions = ['edit_questions'];
    (tagsApi.setQuestionTags as jest.Mock).mockResolvedValue({ tags: [{ id: 3, name: 'a' }] });
    const onChanged = jest.fn();
    render(<QuestionMetadataBar question={question} onQuestionChanged={onChanged} />);
    fireEvent.click(screen.getByTestId('tag-autocomplete'));
    await waitFor(() => expect(tagsApi.setQuestionTags).toHaveBeenCalledWith(7, [3, 4]));
    await waitFor(() =>
      expect(onChanged).toHaveBeenCalledWith({ ...question, tags: [{ id: 3, name: 'a' }] })
    );
  });

  it('switches to private without org unit', async () => {
    mockPermissions = ['edit_questions'];
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(question);
    render(<QuestionMetadataBar question={{ ...question, visibility: 'institution' }} onQuestionChanged={jest.fn()} />);
    pickVisibility('components.questionMetadata.private');
    await waitFor(() => expect(ReviewService.editQuestion).toHaveBeenCalledWith(7, { visibility: 'private' }));
  });

  it('team with exactly one org unit saves immediately', async () => {
    mockPermissions = ['edit_questions'];
    (OrgUnitsService.mine as jest.Mock).mockResolvedValue({ items: [{ id: 11, name: 'Informatik' }] });
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(question);
    render(<QuestionMetadataBar question={question} onQuestionChanged={jest.fn()} />);
    await waitFor(() => expect(OrgUnitsService.mine).toHaveBeenCalled());
    await screen.findByTestId('tag-autocomplete');
    await new Promise((r) => setTimeout(r, 0));
    pickVisibility('components.questionMetadata.team');
    await waitFor(() =>
      expect(ReviewService.editQuestion).toHaveBeenCalledWith(7, { visibility: 'team', org_unit_id: 11 })
    );
  });

  it('team with several org units shows the picker and saves on pick', async () => {
    mockPermissions = ['edit_questions'];
    (OrgUnitsService.mine as jest.Mock).mockResolvedValue({
      items: [{ id: 11, name: 'Informatik' }, { id: 12, name: 'Mathe' }],
    });
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(question);
    render(<QuestionMetadataBar question={question} onQuestionChanged={jest.fn()} />);
    await new Promise((r) => setTimeout(r, 0));
    pickVisibility('components.questionMetadata.team');
    expect(ReviewService.editQuestion).not.toHaveBeenCalled();
    fireEvent.mouseDown(await screen.findByLabelText('components.questionMetadata.orgUnit'));
    fireEvent.click(screen.getByRole('option', { name: 'Mathe' }));
    await waitFor(() =>
      expect(ReviewService.editQuestion).toHaveBeenCalledWith(7, { visibility: 'team', org_unit_id: 12 })
    );
  });

  it('team without org units shows a message and saves nothing', async () => {
    mockPermissions = ['edit_questions'];
    render(<QuestionMetadataBar question={question} onQuestionChanged={jest.fn()} />);
    await new Promise((r) => setTimeout(r, 0));
    pickVisibility('components.questionMetadata.team');
    expect(await screen.findByText('components.questionMetadata.noOrgUnit')).toBeInTheDocument();
    expect(ReviewService.editQuestion).not.toHaveBeenCalled();
  });

  it('reports a failed org unit load instead of "no org unit"', async () => {
    mockPermissions = ['edit_questions'];
    const spy = jest.spyOn(console, 'error').mockImplementation(() => undefined);
    (OrgUnitsService.mine as jest.Mock).mockRejectedValue(new Error('boom'));
    render(<QuestionMetadataBar question={question} onQuestionChanged={jest.fn()} />);
    await waitFor(() => expect(spy).toHaveBeenCalled());
    pickVisibility('components.questionMetadata.team');
    expect(await screen.findByText('components.questionMetadata.orgUnitsLoadFailed')).toBeInTheDocument();
    spy.mockRestore();
  });

  it('shows an error and keeps the bar usable when archiving fails', async () => {
    mockPermissions = ['review_questions'];
    (ReviewService.archiveQuestion as jest.Mock).mockRejectedValue(new Error('nope'));
    const onChanged = jest.fn();
    render(<QuestionMetadataBar question={question} onQuestionChanged={onChanged} />);
    fireEvent.click(screen.getByText('components.questionMetadata.archive'));
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
    expect(screen.getByText('components.questionMetadata.archive')).toBeEnabled();
  });

  it('shows the archived notice for archived questions', () => {
    mockPermissions = ['review_questions'];
    render(<QuestionMetadataBar question={{ ...question, archived_at: '2026-01-01' }} onQuestionChanged={jest.fn()} />);
    expect(screen.getByText('components.questionMetadata.archived')).toBeInTheDocument();
  });

  it('shows the error and no success notice when editQuestion fails', async () => {
    mockPermissions = ['edit_questions'];
    (ReviewService.editQuestion as jest.Mock).mockRejectedValue(new Error('403'));
    const onChanged = jest.fn();
    render(<QuestionMetadataBar question={{ ...question, visibility: 'institution' }} onQuestionChanged={onChanged} />);
    pickVisibility('components.questionMetadata.private');
    expect(await screen.findByText('components.questionMetadata.saveFailed')).toBeInTheDocument();
    expect(screen.queryByText('components.questionMetadata.saved')).not.toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('shows the error when saving tags fails', async () => {
    mockPermissions = ['edit_questions'];
    (tagsApi.setQuestionTags as jest.Mock).mockRejectedValue(new Error('boom'));
    const onChanged = jest.fn();
    render(<QuestionMetadataBar question={question} onQuestionChanged={onChanged} />);
    fireEvent.click(screen.getByTestId('tag-autocomplete'));
    expect(await screen.findByText('components.questionMetadata.saveFailed')).toBeInTheDocument();
    expect(onChanged).not.toHaveBeenCalled();
  });

  it('shows the success notice after a saved change', async () => {
    mockPermissions = ['edit_questions'];
    (ReviewService.editQuestion as jest.Mock).mockResolvedValue(question);
    render(<QuestionMetadataBar question={{ ...question, visibility: 'institution' }} onQuestionChanged={jest.fn()} />);
    pickVisibility('components.questionMetadata.private');
    expect(await screen.findByText('components.questionMetadata.saved')).toBeInTheDocument();
  });

  it('drops feedback when another question is shown', async () => {
    mockPermissions = ['edit_questions'];
    (ReviewService.editQuestion as jest.Mock).mockRejectedValue(new Error('x'));
    const { rerender } = render(
      <QuestionMetadataBar question={{ ...question, visibility: 'institution' }} onQuestionChanged={jest.fn()} />
    );
    pickVisibility('components.questionMetadata.private');
    await screen.findByText('components.questionMetadata.saveFailed');
    rerender(<QuestionMetadataBar question={{ ...question, id: 8 }} onQuestionChanged={jest.fn()} />);
    await waitFor(() =>
      expect(screen.queryByText('components.questionMetadata.saveFailed')).not.toBeInTheDocument()
    );
  });
});
