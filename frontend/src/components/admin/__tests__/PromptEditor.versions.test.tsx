/**
 * EXAMCRAFT-58: "Versionen anzeigen" opens the version history on top of the
 * editor, for the stored prompt name, without dropping unsaved edits.
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { PromptEditor } from '../PromptEditor';
import { promptsApi } from '../../../api/promptsApi';

jest.mock('react-i18next', () => {
  // Stable references, as in the real hook: loadPrompt depends on them.
  const translation = { t: (key: string) => key, i18n: { language: 'de' } };
  return { useTranslation: () => translation };
});

jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { is_superuser: false }, hasRole: () => false }),
}));

jest.mock('../../MarkdownRenderer', () => () => null);

jest.mock('../../../services/orgUnitsService', () => ({
  OrgUnitsService: { mine: jest.fn().mockResolvedValue({ items: [] }) },
}));

jest.mock('../../../api/promptsApi', () => ({
  promptsApi: { getPrompt: jest.fn(), getVersionHistory: jest.fn() },
}));

jest.mock('../../../api/tagsApi', () => ({
  ...jest.requireActual('../../../api/tagsApi'),
  tagsApi: { listTags: jest.fn().mockResolvedValue([]), createTag: jest.fn() },
}));

const PROMPT = {
  id: 'p2',
  name: 'Stored name',
  content: 'Content',
  description: '',
  category: 'system_prompt',
  use_case: 'chatbot',
  tags: [],
  is_active: true,
  version: 2,
  visibility: 'private',
  created_at: '2026-12-01T10:00:00Z',
  updated_at: '2026-12-01T10:00:00Z',
};

const renderEditor = (promptId?: string) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <PromptEditor promptId={promptId} />
    </QueryClientProvider>
  );

describe('PromptEditor version history (EXAMCRAFT-58)', () => {
  beforeEach(() => {
    (promptsApi.getPrompt as jest.Mock).mockResolvedValue(PROMPT);
    (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([PROMPT]);
  });

  it('opens the versions of the stored name and keeps unsaved edits', async () => {
    renderEditor('p2');
    const nameField = await screen.findByDisplayValue('Stored name');
    await userEvent.type(nameField, ' edited');

    await userEvent.click(
      screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    );

    expect(await screen.findByText('v2')).toBeInTheDocument();
    expect(promptsApi.getVersionHistory).toHaveBeenCalledWith('Stored name');

    await userEvent.click(
      screen.getByRole('button', { name: 'admin.promptVersionHistory.btnBack' })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByDisplayValue('Stored name edited')).toBeInTheDocument();
  });

  it('offers no version history for a new prompt', () => {
    renderEditor();
    expect(
      screen.queryByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    ).not.toBeInTheDocument();
  });
});
