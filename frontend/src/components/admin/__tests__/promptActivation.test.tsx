/**
 * EXAMCRAFT-390: activating a version asks what to do with versions that more
 * people can read, and names those that could not be restricted.
 */
import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';

import { PromptLibrary } from '../PromptLibrary';
import { PromptVersionHistory } from '../PromptVersionHistory';
import { promptsApi } from '../../../api/promptsApi';
import { AppError } from '../../../errors';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, params?: { versions?: string }) =>
      params?.versions ? `${key}: ${params.versions}` : key,
    i18n: { language: 'de' },
  }),
}));

jest.mock('../../MarkdownRenderer', () => () => null);

jest.mock('../../../api/promptsApi', () => ({
  promptsApi: { listPrompts: jest.fn(), getVersionHistory: jest.fn(), toggleActive: jest.fn() },
}));

const VERSION = {
  id: 'p1',
  name: 'Prompt',
  content: 'Content',
  category: 'system_prompt',
  use_case: 'chatbot',
  tags: [],
  is_active: false,
  version: 1,
  visibility: 'private',
  can_edit: true,
  created_at: '2026-12-01T10:00:00Z',
  updated_at: '2026-12-01T10:00:00Z',
};
const toggleActive = promptsApi.toggleActive as jest.Mock;
const HINT = /admin\.promptActivation\.stillWider/;

const SURFACES = [
  {
    name: 'PromptVersionHistory',
    ui: <PromptVersionHistory promptId="p1" promptName="Prompt" />,
    activate: 'admin.promptVersionHistory.btnActivate',
    load: promptsApi.getVersionHistory as jest.Mock,
  },
  {
    name: 'PromptLibrary',
    ui: <PromptLibrary />,
    activate: 'admin.promptLibrary.btnActivate',
    load: promptsApi.listPrompts as jest.Mock,
  },
];

describe.each(SURFACES)('activating in $name', ({ ui, activate, load }) => {
  beforeEach(() => {
    jest.resetAllMocks();
    load.mockResolvedValue([VERSION]);
    jest.spyOn(window, 'confirm').mockReturnValue(true);
  });

  const open = async () => {
    render(ui);
    await userEvent.click(await screen.findByRole('button', { name: activate }));
  };

  it('does not ask if no other version is wider', async () => {
    toggleActive.mockResolvedValue({ ...VERSION, is_active: true });
    await open();
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    expect(toggleActive.mock.calls).toEqual([['p1', true, 'ask']]);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it.each([
    ['btnRestrict', 'restrict'],
    ['btnKeep', 'keep'],
  ])('%s activates with "%s"', async (button, mode) => {
    toggleActive
      .mockRejectedValueOnce(new AppError('prompts_wider_versions_exist'))
      .mockResolvedValueOnce({ ...VERSION, is_active: true });
    await open();
    await userEvent.click(
      await screen.findByRole('button', { name: `admin.promptActivation.${button}` })
    );
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    expect(toggleActive).toHaveBeenLastCalledWith('p1', true, mode);
    expect(screen.queryByText(HINT)).not.toBeInTheDocument();
  });

  it('blocks the page during the request', async () => {
    let finish: (value: object) => void = () => {};
    toggleActive.mockReturnValue(new Promise((resolve) => { finish = resolve; }));
    await open();
    // Leaving the page would lose the question and the result.
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    finish({ ...VERSION, is_active: true });
    expect(await screen.findByRole('button', { name: activate })).toBeInTheDocument();
  });

  it('changes nothing after cancelling', async () => {
    toggleActive.mockRejectedValueOnce(new AppError('prompts_wider_versions_exist'));
    await open();
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptActivation.btnCancel' })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(toggleActive).toHaveBeenCalledTimes(1);
    expect(load).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('names the versions that stay wider, also after reloading the list', async () => {
    toggleActive
      .mockRejectedValueOnce(new AppError('prompts_wider_versions_exist'))
      .mockResolvedValueOnce({
        ...VERSION,
        still_wider_versions: [{ id: 'p0', version: 7, visibility: 'team' }],
      });
    await open();
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptActivation.btnRestrict' })
    );
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2));
    expect(await screen.findByText(HINT)).toHaveTextContent(
      'v7 (admin.promptLibrary.visibilityTeam)'
    );
  });

  it('shows other errors', async () => {
    toggleActive.mockRejectedValue(new AppError('prompts_active_version_not_editable'));
    await open();
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(toggleActive).toHaveBeenCalledTimes(1);
  });
});

describe('PromptLibrary', () => {
  beforeEach(() => {
    jest.resetAllMocks();
    jest.spyOn(window, 'confirm').mockReturnValue(true);
  });

  it('deactivates without asking and drops the hint of an earlier activation', async () => {
    (promptsApi.listPrompts as jest.Mock)
      .mockResolvedValueOnce([VERSION])
      .mockResolvedValue([{ ...VERSION, name: 'Listed', is_active: true }]);
    toggleActive.mockResolvedValueOnce({
      ...VERSION,
      still_wider_versions: [{ id: 'p0', version: 7, visibility: 'team' }],
    });
    render(<PromptLibrary />);
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptLibrary.btnActivate' })
    );
    // The hint names the prompt, because the library shows several.
    expect(await screen.findByRole('alert')).toHaveTextContent('Prompt');

    toggleActive.mockResolvedValueOnce(VERSION);
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptLibrary.btnDeactivate' })
    );
    await waitFor(() => expect(toggleActive).toHaveBeenLastCalledWith('p1', false));
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument());
  });
});
