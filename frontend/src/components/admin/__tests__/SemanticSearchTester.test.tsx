/** EXAMCRAFT-465: ranked prompt search without a threshold. */
import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

import { SemanticSearchTester } from '../SemanticSearchTester';
import { promptsApi, PromptSearchResult } from '../../../api/promptsApi';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

jest.mock('../../../api/promptsApi', () => ({
  promptsApi: { searchPrompts: jest.fn() },
}));

const searchPrompts = promptsApi.searchPrompts as jest.Mock;

const EMPTY = 'admin.semanticSearch.emptyTitle';
const LITERAL_ONLY = 'admin.semanticSearch.literalOnly';

const hit = (fields: Partial<PromptSearchResult>): PromptSearchResult => ({
  prompt_id: 'p1',
  name: 'Prompt',
  category: 'template',
  tags: [],
  content_preview: 'content',
  version: 1,
  match_type: 'semantic',
  similarity_score: 0.282,
  ...fields,
});

const queryField = () => screen.getByLabelText('admin.semanticSearch.queryLabel');
const clickSearch = () =>
  userEvent.click(screen.getByRole('button', { name: 'admin.semanticSearch.btnSearch' }));

beforeEach(() => searchPrompts.mockReset());

it('reports an empty result only for a query that was searched', async () => {
  render(<SemanticSearchTester />);
  searchPrompts.mockResolvedValue({ results: [], semantic_available: true });

  await userEvent.type(queryField(), 'BSc');
  expect(screen.queryByText(EMPTY)).not.toBeInTheDocument();

  await clickSearch();
  expect(await screen.findByText(EMPTY)).toBeInTheDocument();

  await userEvent.type(queryField(), ' Informatik');
  expect(screen.queryByText(EMPTY)).not.toBeInTheDocument();
});

it('sends no threshold and labels the kind of match instead of a percentage', async () => {
  render(<SemanticSearchTester />);
  searchPrompts.mockResolvedValue({
    results: [
      hit({ prompt_id: 'p1', name: 'First', match_type: 'literal' }),
      hit({ prompt_id: 'p2', name: 'Second' }),
    ],
    semantic_available: true,
  });

  await userEvent.type(queryField(), 'BSc Informatik');
  await clickSearch();

  const names = (await screen.findAllByRole('heading', { level: 3 })).map((h) => h.textContent);
  expect(names).toEqual(['1. First', '2. Second']);
  expect(screen.getByText('admin.semanticSearch.matchLiteral')).toBeInTheDocument();
  expect(screen.getByText('admin.semanticSearch.matchSemantic')).toBeInTheDocument();
  expect(screen.queryByText(/%/)).not.toBeInTheDocument();
  expect(screen.queryByText(LITERAL_ONLY)).not.toBeInTheDocument();
  expect(searchPrompts).toHaveBeenCalledWith({ query: 'BSc Informatik', limit: 5 });
});

it('says so if only literal matches are available', async () => {
  render(<SemanticSearchTester />);
  searchPrompts.mockResolvedValue({
    results: [hit({ match_type: 'literal', similarity_score: null })],
    semantic_available: false,
  });

  await userEvent.type(queryField(), 'BSc');
  await clickSearch();

  expect(await screen.findByText(LITERAL_ONLY)).toBeInTheDocument();
});

it('starts no second search while one is running', async () => {
  render(<SemanticSearchTester />);
  searchPrompts.mockReturnValue(new Promise(() => {}));

  await userEvent.type(queryField(), 'BSc{enter} Informatik{enter}');

  expect(searchPrompts).toHaveBeenCalledTimes(1);
});

it('shows a failed search as an error, without old results or an empty result', async () => {
  render(<SemanticSearchTester />);
  searchPrompts.mockResolvedValueOnce({ results: [hit({})], semantic_available: true });
  searchPrompts.mockRejectedValueOnce(new Error('boom'));

  await userEvent.type(queryField(), 'BSc');
  await clickSearch();
  expect(await screen.findByText('1. Prompt')).toBeInTheDocument();
  await clickSearch();

  expect(await screen.findByRole('alert')).toBeInTheDocument();
  expect(screen.queryByText('1. Prompt')).not.toBeInTheDocument();
  expect(screen.queryByText(EMPTY)).not.toBeInTheDocument();
});
