/**
 * EXAMCRAFT-324/78: Use-Case-Optionen des PromptEditors trennen Einfach- und
 * Mehrfachauswahl (TF-403-Ueberbleibsel: falscher i18n-Key, Option fehlte).
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { PromptEditor } from '../PromptEditor';
import { PromptCategory } from '../../../types/prompt';
import { promptsApi } from '../../../api/promptsApi';
import { OrgUnitsService } from '../../../services/orgUnitsService';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { is_superuser: false }, hasRole: () => false }),
}));

jest.mock('../../MarkdownRenderer', () => () => null);

jest.mock('../../../api/promptsApi', () => ({
  promptsApi: {
    getPrompt: jest.fn(),
    createPrompt: jest.fn().mockResolvedValue({ id: 'p1', version: 1, tags: [] }),
    updatePrompt: jest.fn(),
  },
}));

jest.mock('../../../api/tagsApi', () => {
  const actual = jest.requireActual('../../../api/tagsApi');
  return {
    ...actual,
    tagsApi: {
      listTags: jest.fn().mockResolvedValue([]),
      createTag: jest.fn(),
    },
  };
});

jest.mock('../../../services/orgUnitsService', () => ({
  OrgUnitsService: {
    mine: jest.fn(),
  },
}));

const renderEditor = () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <PromptEditor
        initialData={{
          name: 'My Prompt',
          content: 'Some prompt content here',
          category: PromptCategory.SYSTEM_PROMPT,
          use_case: 'question_generation_single_choice',
        }}
      />
    </QueryClientProvider>
  );
};

describe('PromptEditor Use-Case-Optionen (EXAMCRAFT-324)', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    (OrgUnitsService.mine as jest.Mock).mockResolvedValue({ items: [] });
  });

  it('bietet Einfach- und Mehrfachauswahl als getrennte Optionen mit eigenem Label an', async () => {
    renderEditor();
    await userEvent.click(
      screen.getByRole('combobox', { name: /admin.promptEditor.useCaseLabel/ })
    );

    expect(
      screen.getByRole('option', { name: 'admin.promptEditor.useCaseSingleChoice' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('option', { name: 'admin.promptEditor.useCaseMultipleChoice' })
    ).toBeInTheDocument();
  });
});
