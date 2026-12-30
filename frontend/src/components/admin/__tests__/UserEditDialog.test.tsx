/**
 * UserEditDialog tests.
 *
 * TF-772 PR 3: `loadUser`, `loadInstitutions` and `handleSubmit`'s catch
 * blocks migrated to `translateError`. This component had no test file at
 * all, so the migration went live with zero coverage of any of its three
 * error paths — these tests pin that behaviour.
 */

import React from 'react';
import { act, render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { UserEditDialog } from '../UserEditDialog';
import AdminService from '../../../services/AdminService';
import { AppError } from '../../../errors';

jest.mock('../../../services/AdminService', () => ({
  __esModule: true,
  default: {
    getUser: jest.fn(),
    updateUser: jest.fn(),
    listInstitutions: jest.fn(),
    previewTransfer: jest.fn(),
    transferUser: jest.fn(),
  },
}));

const mockCurrentUser = { id: 1, is_superuser: false };
jest.mock('../../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: mockCurrentUser }),
}));

jest.mock('react-i18next', () => {
  // A mock that echoes every key would send every AppError down the fallback
  // branch and make the translated-text assertion below silently vacuous —
  // resolve the real errors.* block, same as the sibling admin dialog tests.
  //
  // `t` must be hoisted OUTSIDE useTranslation() and stay referentially
  // stable across calls, exactly like the real i18next's `t`: this
  // component's loadUser/loadInstitutions are useCallback([...,  t]), so an
  // unstable mock `t` reference re-triggers their effects on every render —
  // an infinite load->render->reload loop that never lets state settle.
  const de = require('../../../locales/de/translation.json');
  const t = (key: string) =>
    key.startsWith('errors.') ? (de.errors[key.slice('errors.'.length)] ?? key) : key;
  return {
    useTranslation: () => ({ t }),
  };
});

const mockUser = {
  id: 7,
  email: 'u@x',
  first_name: 'Max',
  last_name: 'Muster',
  institution_id: 1,
  institution_name: 'Musterschule',
  roles: [],
  status: 'active',
  is_superuser: false,
  created_at: '2026-01-01',
};

describe('UserEditDialog', () => {
  it('shows the translated message when getUser rejects with a specific code', async () => {
    (AdminService.getUser as jest.Mock).mockRejectedValue(
      new AppError('admin_user_load_failed', 'User could not be loaded', 404),
    );

    render(<UserEditDialog userId={7} isOpen={true} onClose={jest.fn()} onSuccess={jest.fn()} />);

    expect(
      await screen.findByText('Benutzer konnte nicht geladen werden'),
    ).toBeInTheDocument();
  });

  it('shows the fallback banner when getUser rejects without a specific code', async () => {
    (AdminService.getUser as jest.Mock).mockRejectedValue(new Error('network blip'));

    render(<UserEditDialog userId={7} isOpen={true} onClose={jest.fn()} onSuccess={jest.fn()} />);

    await waitFor(() => {
      expect(screen.getByText('admin.userEditDialog.failedLoad')).toBeInTheDocument();
    });
  });

  it('shows the translated message when updateUser rejects with a specific code', async () => {
    (AdminService.getUser as jest.Mock).mockResolvedValue(mockUser);
    (AdminService.updateUser as jest.Mock).mockRejectedValue(
      new AppError('admin_user_update_failed', 'User could not be updated', 500),
    );

    render(<UserEditDialog userId={7} isOpen={true} onClose={jest.fn()} onSuccess={jest.fn()} />);

    const firstName = await screen.findByLabelText('admin.userEditDialog.firstNameLabel');
    fireEvent.change(firstName, { target: { value: 'Moritz' } });
    fireEvent.click(screen.getByText('admin.userEditDialog.saveChanges'));

    expect(
      await screen.findByText('Benutzer konnte nicht aktualisiert werden'),
    ).toBeInTheDocument();
  });

  it('disables the transfer button and shows the load-failed note when loadInstitutions rejects for a superuser', async () => {
    // `translateError`'s return value here (`msg`) only ever drives the
    // `institutionsError !== null` gate — the JSX renders a static
    // `admin.institutionTransfer.institutionsLoadFailed` string regardless of
    // which branch produced it (see the component). So the observable
    // contract this test can pin is: the catch block ran, the note appears,
    // and the transfer button is disabled — not which translateError branch
    // fired.
    mockCurrentUser.is_superuser = true;
    (AdminService.getUser as jest.Mock).mockResolvedValue(mockUser);
    (AdminService.listInstitutions as jest.Mock).mockRejectedValue(new Error('network blip'));

    render(<UserEditDialog userId={7} isOpen={true} onClose={jest.fn()} onSuccess={jest.fn()} />);

    await waitFor(() => {
      expect(
        screen.getByText('admin.institutionTransfer.institutionsLoadFailed'),
      ).toBeInTheDocument();
    });
    expect(screen.getByText('admin.institutionTransfer.button')).toBeDisabled();

    mockCurrentUser.is_superuser = false;
  });
});

// EXAMCRAFT-360: uses the real InstitutionTransferDialog, the bug sat in the
// hand-over between the two dialogs.
describe('UserEditDialog after an institution transfer', () => {
  const SUCCESS = 'admin.institutionTransfer.successToast';
  const dialog = (userId: number | null, onSuccess = jest.fn(), onClose = jest.fn()) => (
    <UserEditDialog
      userId={userId}
      isOpen={userId !== null}
      onClose={onClose}
      onSuccess={onSuccess}
    />
  );

  async function startTransfer() {
    const openTransfer = await screen.findByText('admin.institutionTransfer.button');
    await waitFor(() => expect(openTransfer).toBeEnabled());
    fireEvent.click(openTransfer);
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '2' } });
    const next = screen.getByText('admin.institutionTransfer.next');
    await waitFor(() => expect(next).toBeEnabled());
    fireEvent.click(next);
    fireEvent.click(screen.getByText('admin.institutionTransfer.execute'));
  }

  async function transferToTarget() {
    await startTransfer();
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  }

  beforeEach(() => {
    // The transfer dialog debounces its preview by 300 ms. On a stalled
    // CI runner, waitFor's real 1000 ms limit can expire before React has rendered
    // the result. With fake timers waitFor advances the clock itself and re-checks
    // after each step, so a stall does not use up the limit.
    jest.useFakeTimers();
    jest.clearAllMocks();
    mockCurrentUser.is_superuser = true;
    const counts = { documents: 0, exams: 0, questions: 0, tags: 0 };
    (AdminService.getUser as jest.Mock).mockResolvedValue(mockUser);
    (AdminService.listInstitutions as jest.Mock).mockResolvedValue([
      { id: 1, name: 'Musterschule' },
      { id: 2, name: 'Zielschule' },
    ]);
    (AdminService.previewTransfer as jest.Mock).mockResolvedValue({
      source_institution_id: 1,
      source_institution_name: 'Musterschule',
      target_institution_id: 2,
      target_institution_name: 'Zielschule',
      transferable: counts,
      excluded: { students: 0, classes: 0, submissions: 0 },
      org_unit_memberships: 0,
    });
    (AdminService.transferUser as jest.Mock).mockResolvedValue({
      user: { ...mockUser, institution_id: 2, institution_name: 'Zielschule' },
      transferred: counts,
      org_unit_memberships_cleared: 0,
    });
  });

  afterEach(() => {
    act(() => {
      jest.runOnlyPendingTimers();
    });
    jest.useRealTimers();
    mockCurrentUser.is_superuser = false;
  });

  it('shows the new institution and the success message', async () => {
    const onSuccess = jest.fn();
    render(dialog(7, onSuccess));
    await transferToTarget();

    expect(screen.getByTestId('ued-institution')).toHaveTextContent('Zielschule');
    expect(screen.getByRole('status')).toHaveTextContent(SUCCESS);
    expect(onSuccess).toHaveBeenCalledTimes(1);
  });

  it('offers the old institution as target when the transfer dialog is opened again', async () => {
    render(dialog(7));
    await transferToTarget();
    fireEvent.click(screen.getByText('admin.institutionTransfer.button'));

    expect(screen.getByRole('option', { name: 'Musterschule' })).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'Zielschule' })).not.toBeInTheDocument();
  });

  it('keeps unsaved form edits', async () => {
    render(dialog(7));
    fireEvent.change(await screen.findByLabelText('admin.userEditDialog.firstNameLabel'), {
      target: { value: 'Moritz' },
    });
    await transferToTarget();

    expect(screen.getByLabelText('admin.userEditDialog.firstNameLabel')).toHaveValue('Moritz');
  });

  it('does not revert a name that someone else changed in the meantime', async () => {
    (AdminService.transferUser as jest.Mock).mockResolvedValue({
      user: { ...mockUser, first_name: 'Moritz', institution_id: 2, institution_name: 'Zielschule' },
    });
    const onClose = jest.fn();
    render(dialog(7, jest.fn(), onClose));
    await transferToTarget();
    fireEvent.click(screen.getByText('admin.userEditDialog.saveChanges'));

    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
    expect(AdminService.updateUser).not.toHaveBeenCalled();
  });

  it('ignores a late transfer response once another user is open', async () => {
    let finishTransfer: (value: unknown) => void = () => {};
    (AdminService.transferUser as jest.Mock).mockReturnValue(
      new Promise((resolve) => {
        finishTransfer = resolve;
      }),
    );
    const onSuccess = jest.fn();
    const { rerender } = render(dialog(7, onSuccess));
    await startTransfer();

    (AdminService.getUser as jest.Mock).mockResolvedValue({
      ...mockUser,
      id: 8,
      first_name: 'Berta',
      institution_name: 'Andere Schule',
    });
    rerender(dialog(null, onSuccess));
    rerender(dialog(8, onSuccess));
    await waitFor(() =>
      expect(screen.getByTestId('ued-institution')).toHaveTextContent('Andere Schule'),
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('admin.institutionTransfer.button'));

    await act(async () => {
      finishTransfer({
        user: { ...mockUser, institution_id: 2, institution_name: 'Zielschule' },
      });
    });

    // The list still refreshes, but the dialogs of the other user stay as they are.
    expect(onSuccess).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('ued-institution')).toHaveTextContent('Andere Schule');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
    expect(screen.getByRole('dialog')).toHaveTextContent('Berta');
  });

  it('drops the success message when the dialog is opened again', async () => {
    const { rerender } = render(dialog(7));
    await transferToTarget();
    expect(screen.getByRole('status')).toBeInTheDocument();

    rerender(dialog(null));
    rerender(dialog(7));
    await screen.findByTestId('ued-institution');

    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});
