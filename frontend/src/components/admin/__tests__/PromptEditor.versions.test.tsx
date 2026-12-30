/**
 * EXAMCRAFT-58: "Versionen anzeigen" opens the version history on top of the
 * editor, for exactly this prompt, without dropping unsaved edits.
 */
import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import '@testing-library/jest-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import { PromptEditor } from '../PromptEditor';
import { promptsApi } from '../../../api/promptsApi';
import { AppError } from '../../../errors';

jest.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, params?: { versions?: string }) =>
      params?.versions ? `${key}: ${params.versions}` : key,
    i18n: { language: 'de' },
  }),
}));

jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { is_superuser: false }, hasRole: () => false }),
}));

jest.mock('../../MarkdownRenderer', () => () => null);

jest.mock('../../../services/orgUnitsService', () => ({
  OrgUnitsService: { mine: jest.fn().mockResolvedValue({ items: [] }) },
}));

jest.mock('../../../api/promptsApi', () => ({
  promptsApi: {
    getPrompt: jest.fn(),
    getVersionHistory: jest.fn(),
    toggleActive: jest.fn(),
    updatePrompt: jest.fn(),
  },
}));

jest.mock('../../../api/tagsApi', () => ({
  ...jest.requireActual('../../../api/tagsApi'),
  tagsApi: { listTags: jest.fn().mockResolvedValue([]), createTag: jest.fn() },
}));

const HINT = /admin\.promptActivation\.stillWider/;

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
  revision: 'r1',
  created_at: '2026-12-01T10:00:00Z',
  updated_at: '2026-12-01T10:00:00Z',
};

const renderEditor = (promptId?: string, onSave?: () => void) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <PromptEditor promptId={promptId} onSave={onSave} />
    </QueryClientProvider>
  );

describe('PromptEditor version history (EXAMCRAFT-58)', () => {
  beforeEach(() => {
    (promptsApi.getPrompt as jest.Mock).mockResolvedValue(PROMPT);
    (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([PROMPT]);
  });

  afterEach(() => {
    jest.useRealTimers();
    jest.restoreAllMocks();
  });

  /** For tests that wait for a timer, so that a slow runner cannot break them. */
  const setupFakeTimers = () => {
    jest.useFakeTimers();
    return userEvent.setup({ advanceTimers: jest.advanceTimersByTime });
  };

  it('opens the versions of this prompt and keeps unsaved edits', async () => {
    renderEditor('p2');
    const nameField = await screen.findByDisplayValue('Stored name');
    await userEvent.type(nameField, ' edited');

    await userEvent.click(
      screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    );

    expect(await screen.findByText('v2')).toBeInTheDocument();
    expect(
      screen.getByRole('dialog', { name: 'admin.promptVersionHistory.title' })
    ).toBeInTheDocument();
    expect(promptsApi.getVersionHistory).toHaveBeenCalledWith('p2');
    expect(within(screen.getByRole('dialog')).getByText('Stored name')).toBeInTheDocument();

    await userEvent.click(
      screen.getByRole('button', { name: 'admin.promptVersionHistory.btnBack' })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByDisplayValue('Stored name edited')).toBeInTheDocument();
  });

  it('shows the prompt as active after activating it in the dialog', async () => {
    const inactive = { ...PROMPT, is_active: false };
    (promptsApi.getPrompt as jest.Mock).mockResolvedValue(inactive);
    (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([inactive]);
    (promptsApi.toggleActive as jest.Mock).mockResolvedValue(PROMPT);
    renderEditor('p2');
    const activeSwitch = await screen.findByLabelText('admin.promptEditor.activeLabel');
    expect(activeSwitch).not.toBeChecked();

    await userEvent.click(
      screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    );
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptVersionHistory.btnActivate' })
    );

    await waitFor(() => expect(activeSwitch).toBeChecked());
    expect(promptsApi.toggleActive).toHaveBeenCalledWith('p2', true, 'ask');
  });

  it('shows the prompt as inactive after activating another version', async () => {
    const older = { ...PROMPT, id: 'p1', version: 1, is_active: false };
    (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([PROMPT, older]);
    (promptsApi.toggleActive as jest.Mock).mockResolvedValue({ ...older, is_active: true });
    renderEditor('p2');
    const activeSwitch = await screen.findByLabelText('admin.promptEditor.activeLabel');
    expect(activeSwitch).toBeChecked();

    await userEvent.click(
      screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    );
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptVersionHistory.btnActivate' })
    );

    await waitFor(() => expect(activeSwitch).not.toBeChecked());
    expect(promptsApi.toggleActive).toHaveBeenCalledWith('p1', true, 'ask');
  });

  // EXAMCRAFT-387
  it('sends the loaded state on save and keeps the form after a conflict', async () => {
    (promptsApi.updatePrompt as jest.Mock).mockRejectedValue(new Error('conflict'));
    renderEditor('p2');
    const nameField = await screen.findByDisplayValue('Stored name');
    await userEvent.type(nameField, ' edited');
    // The switch does not change the stored prompt.
    await userEvent.click(screen.getByLabelText('admin.promptEditor.activeLabel'));
    await userEvent.click(screen.getByRole('button', { name: 'admin.promptEditor.btnSave' }));

    await waitFor(() =>
      expect(promptsApi.updatePrompt).toHaveBeenCalledWith(
        'p2',
        expect.objectContaining({ expected_revision: 'r1', expected_is_active: true })
      )
    );
    expect(await screen.findByRole('alert')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Stored name edited')).toBeInTheDocument();
  });

  it('cannot be saved again while it closes after a successful save', async () => {
    const user = setupFakeTimers();
    (promptsApi.updatePrompt as jest.Mock).mockResolvedValue({ ...PROMPT, id: 'p3', version: 3 });
    const onSave = jest.fn();
    renderEditor('p2', onSave);
    await screen.findByDisplayValue('Stored name');
    const save = screen.getByRole('button', { name: 'admin.promptEditor.btnSave' });
    await user.click(save);
    expect(
      await screen.findByText('admin.promptEditor.successVersionCreated')
    ).toBeInTheDocument();
    expect(save).toBeDisabled();
    act(() => jest.advanceTimersByTime(5000));
    expect(onSave).toHaveBeenCalledTimes(1);
  });

  it('expects the active state that its own version dialog has set', async () => {
    const older = { ...PROMPT, id: 'p1', version: 1, is_active: false };
    (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([PROMPT, older]);
    (promptsApi.toggleActive as jest.Mock).mockResolvedValue({ ...older, is_active: true });
    (promptsApi.updatePrompt as jest.Mock).mockRejectedValue(new Error('offline'));
    renderEditor('p2');
    await screen.findByDisplayValue('Stored name');
    await userEvent.click(
      screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    );
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptVersionHistory.btnActivate' })
    );
    await userEvent.click(
      await screen.findByRole('button', { name: 'admin.promptVersionHistory.btnBack' })
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    await userEvent.click(screen.getByRole('button', { name: 'admin.promptEditor.btnSave' }));

    await waitFor(() =>
      expect(promptsApi.updatePrompt).toHaveBeenLastCalledWith(
        'p2',
        expect.objectContaining({ expected_revision: 'r1', expected_is_active: false })
      )
    );
  });

  // EXAMCRAFT-390
  describe('versions that more people can read', () => {
    const older = { ...PROMPT, id: 'p1', version: 1, is_active: false };
    const open = { ...PROMPT, visibility: 'institution' };
    const restricted = { ...open, is_active: false, visibility: 'private', revision: 'r2' };

    /** Activates v1 with "restrict", which also restricts the open version. */
    const activateAndRestrict = async (reloaded: object, editForm?: () => Promise<void>) => {
      (promptsApi.getPrompt as jest.Mock)
        .mockResolvedValueOnce(open)
        .mockResolvedValueOnce(reloaded);
      (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([open, older]);
      (promptsApi.toggleActive as jest.Mock)
        .mockRejectedValueOnce(new AppError('prompts_wider_versions_exist'))
        .mockResolvedValueOnce({ ...older, is_active: true, restricted_version_ids: ['p2'] });
      (promptsApi.updatePrompt as jest.Mock).mockRejectedValue(new Error('offline'));
      renderEditor('p2');
      await userEvent.type(await screen.findByDisplayValue('Content'), ' edited');
      await editForm?.();
      await userEvent.click(
        screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
      );
      await userEvent.click(
        await screen.findByRole('button', { name: 'admin.promptVersionHistory.btnActivate' })
      );
      await userEvent.click(
        await screen.findByRole('button', { name: 'admin.promptActivation.btnRestrict' })
      );
      await waitFor(() => expect(promptsApi.getPrompt).toHaveBeenCalledTimes(2));
      await userEvent.click(
        await screen.findByRole('button', { name: 'admin.promptVersionHistory.btnBack' })
      );
      await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
      await userEvent.click(screen.getByRole('button', { name: 'admin.promptEditor.btnSave' }));
      await waitFor(() => expect(promptsApi.updatePrompt).toHaveBeenCalled());
    };

    beforeEach(() => jest.clearAllMocks());

    it('takes over the new state of the open prompt and keeps unsaved edits', async () => {
      await activateAndRestrict(restricted);
      expect(promptsApi.updatePrompt).toHaveBeenLastCalledWith(
        'p2',
        expect.objectContaining({
          content: 'Content edited',
          visibility: 'private',
          expected_revision: 'r2',
          expected_is_active: false,
        })
      );
    });

    it('keeps an unsaved visibility', async () => {
      await activateAndRestrict({ ...restricted, visibility: 'team', org_unit_id: 3 }, async () => {
        await userEvent.click(
          screen.getByText('admin.promptEditor.visibilityInstitution', { selector: '[role=combobox]' })
        );
        await userEvent.click(
          screen.getByRole('option', { name: 'admin.promptEditor.visibilityPrivate' })
        );
      });
      expect(promptsApi.updatePrompt).toHaveBeenLastCalledWith(
        'p2',
        expect.objectContaining({
          visibility: 'private',
          org_unit_id: null,
          expected_revision: 'r2',
        })
      );
    });

    it('cannot be saved until the new revision is loaded', async () => {
      let load: (value: object) => void = () => {};
      (promptsApi.getPrompt as jest.Mock)
        .mockResolvedValueOnce(open)
        .mockReturnValueOnce(new Promise((resolve) => { load = resolve; }));
      (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([open, older]);
      (promptsApi.toggleActive as jest.Mock).mockResolvedValue({
        ...older,
        is_active: true,
        restricted_version_ids: ['p2'],
      });
      renderEditor('p2');
      await screen.findByDisplayValue('Content');
      await userEvent.click(
        screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
      );
      await userEvent.click(
        await screen.findByRole('button', { name: 'admin.promptVersionHistory.btnActivate' })
      );
      await waitFor(() => expect(promptsApi.getPrompt).toHaveBeenCalledTimes(2));
      const save = screen.getByRole('button', {
        name: 'admin.promptEditor.btnSave',
        hidden: true,
      });
      expect(save).toBeDisabled();
      load(restricted);
      await waitFor(() => expect(save).toBeEnabled());
    });

    it('cannot close the version dialog while a version is being activated', async () => {
      const user = setupFakeTimers();
      (promptsApi.getPrompt as jest.Mock).mockResolvedValue(open);
      (promptsApi.getVersionHistory as jest.Mock).mockResolvedValue([open, older]);
      let finish: (value: object) => void = () => {};
      (promptsApi.toggleActive as jest.Mock).mockReturnValue(
        new Promise((resolve) => { finish = resolve; })
      );
      renderEditor('p2');
      await screen.findByDisplayValue('Content');
      await user.click(
        screen.getByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
      );
      const activate = await screen.findByRole('button', {
        name: 'admin.promptVersionHistory.btnActivate',
      });
      const versions = screen.getByRole('dialog');
      await user.click(activate);
      // Covered by the overlay, so neither a click nor Escape reaches it.
      expect(
        screen.queryByRole('button', { name: 'admin.promptVersionHistory.btnBack' })
      ).not.toBeInTheDocument();
      fireEvent.keyDown(versions, { key: 'Escape' });
      // Longer than the closing animation, during which the dialog is still there.
      act(() => jest.advanceTimersByTime(5000));

      finish({
        ...older,
        is_active: true,
        still_wider_versions: [{ id: 'p0', version: 9, visibility: 'institution' }],
      });
      expect(await screen.findByText(HINT)).toBeInTheDocument();
    });

    it.each([
      ['content', 'theirs'],
      ['description', 'theirs'],
      ['category', 'template'],
      ['use_case', 'evaluation'],
      ['tags', [{ id: 5, name: 'theirs' }]],
    ])('still conflicts if someone else changed the %s', async (field, value) => {
      await activateAndRestrict({ ...restricted, [field]: value });
      expect(promptsApi.updatePrompt).toHaveBeenLastCalledWith(
        'p2',
        expect.objectContaining({ expected_revision: 'r1' })
      );
    });

    // EXAMCRAFT-396
    it('names the active and newer versions after saving an inactive one', async () => {
      const user = setupFakeTimers();
      (promptsApi.getPrompt as jest.Mock).mockResolvedValue(older);
      (promptsApi.updatePrompt as jest.Mock).mockResolvedValue({
        ...older,
        still_wider_versions: [
          { id: 'p2', version: 2, visibility: 'institution' },
          { id: 'p3', version: 3, visibility: 'team' },
        ],
      });
      const onSave = jest.fn();
      renderEditor('p1', onSave);
      await screen.findByDisplayValue('Stored name');
      await user.click(screen.getByRole('button', { name: 'admin.promptEditor.btnSave' }));

      expect(await screen.findByText(HINT)).toHaveTextContent(
        'v2 (admin.promptLibrary.visibilityInstitution), v3 (admin.promptLibrary.visibilityTeam)'
      );
      // Longer than the editor waits before it closes itself.
      act(() => jest.advanceTimersByTime(5000));
      expect(onSave).not.toHaveBeenCalled();
    });

    it('stays open after saving until the hint is closed', async () => {
      const user = setupFakeTimers();
      (promptsApi.updatePrompt as jest.Mock).mockResolvedValue({
        ...PROMPT,
        id: 'p3',
        version: 3,
        still_wider_versions: [{ id: 'p1', version: 1, visibility: 'institution' }],
      });
      const onSave = jest.fn();
      renderEditor('p2', onSave);
      await screen.findByDisplayValue('Stored name');
      const save = screen.getByRole('button', { name: 'admin.promptEditor.btnSave' });
      await user.click(save);

      expect(await screen.findByText(HINT)).toBeInTheDocument();
      expect(save).toBeDisabled();
      // Longer than the editor waits before it closes itself.
      act(() => jest.advanceTimersByTime(5000));
      expect(onSave).not.toHaveBeenCalled();

      await user.click(
        screen.getByRole('button', { name: 'admin.promptActivation.btnClose' })
      );
      expect(onSave).toHaveBeenCalledTimes(1);
    });
  });

  it('disables the button when the prompt could not be loaded', async () => {
    jest.spyOn(console, 'warn').mockImplementation(() => {});
    (promptsApi.getPrompt as jest.Mock).mockRejectedValue(new Error('offline'));
    renderEditor('p2');
    expect(
      await screen.findByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    ).toBeDisabled();
  });

  it('offers no version history for a new prompt', () => {
    renderEditor();
    expect(
      screen.queryByRole('button', { name: 'admin.promptEditor.btnShowVersions' })
    ).not.toBeInTheDocument();
  });
});
