/**
 * E2E for the SuperAdmin institution-transfer flow (TF-352).
 *
 * Pre-requisites: running stack with `E2E_TEST_LOGIN=true` and the data of
 * `setup_e2e_test_data.py` (superuser, two institutions, transfer user).
 *
 * The second test really moves a user. It works on E2E_TEST_TRANSFER_USER only:
 * moving any other seeded user would break the specs that rely on its
 * institution (EXAMCRAFT-18).
 *
 * To run: just e2e -- institution-transfer.spec.ts
 */
import { test, expect, type Locator, type Page } from '@playwright/test';
import { E2E_TEST_ADMIN, E2E_TEST_TRANSFER_USER, loginUser } from './fixtures/auth';
import { clickUserAction, showUserInAdminList, userIdOf } from './fixtures/admin';

const MOVE_INSTITUTION = /institution wechseln|move institution/i;
const CONFIRM_TRANSFER = /transfer bestätigen|confirm transfer/i;

/** Opens the edit dialog of the transfer user and returns its "move" button. */
async function openEditDialog(page: Page, userId: number): Promise<Locator> {
  await clickUserAction(
    page,
    userId,
    E2E_TEST_TRANSFER_USER.email,
    page.getByRole('menuitem', { name: /^(bearbeiten|edit)$/i }),
  );
  return page.getByRole('button', { name: MOVE_INSTITUTION });
}

/** The transfer dialog in the step with the given heading. */
function dialogWith(page: Page, heading: RegExp): Locator {
  return page
    .getByRole('dialog')
    .filter({ has: page.getByRole('heading', { name: heading }) });
}

test.describe('SuperAdmin Institution-Transfer', () => {
  // All tests work on the same user, one of them moves it.
  test.describe.configure({ mode: 'default' });

  let userId: number;

  test.beforeEach(async ({ page }) => {
    userId = await userIdOf(E2E_TEST_TRANSFER_USER.email);
    await loginUser(page, E2E_TEST_ADMIN.email);
  });

  test('SuperAdmin sees "Institution wechseln" button in user edit dialog', async ({ page }) => {
    await expect(await openEditDialog(page, userId)).toBeEnabled();
  });

  test('opens transfer dialog, loads preview, completes transfer', async ({ page }) => {
    await (await openEditDialog(page, userId)).click();

    const select = dialogWith(page, MOVE_INSTITUTION);
    await expect(select).toBeVisible();

    // The list leaves out the current institution, so the first real option is
    // always a valid target, also when a retry finds the user already moved.
    const target = select.locator('option:not([value=""])').first();
    const targetName = (await target.innerText()).trim();
    await select.getByRole('combobox').selectOption({ label: targetName });

    // The preview lists the artifact types.
    await expect(select.getByRole('checkbox', { name: /dokumente|documents/i })).toBeVisible({
      timeout: 10_000,
    });

    await select.getByRole('button', { name: /weiter|next/i }).click();
    const confirm = dialogWith(page, CONFIRM_TRANSFER);
    await expect(confirm).toContainText(targetName);

    await confirm.getByRole('button', { name: /transfer ausführen|execute/i }).click();
    await expect(confirm).toHaveCount(0, { timeout: 10_000 });

    // The edit dialog stays open and is up to date without a reload (EXAMCRAFT-360).
    await expect(page.getByTestId('ued-institution')).toHaveText(targetName);
    await expect(
      page.getByRole('status').filter({ hasText: /wurde nach .* verschoben|was moved to/i }),
    ).toContainText(targetName);

    // The move is persisted: the reloaded list shows the target institution too.
    await showUserInAdminList(page, userId, E2E_TEST_TRANSFER_USER.email);
    await expect(
      page.getByRole('row').filter({ hasText: E2E_TEST_TRANSFER_USER.email }),
    ).toContainText(targetName);
  });

  test('proceed button stays disabled while no target institution is selected', async ({ page }) => {
    await (await openEditDialog(page, userId)).click();

    await expect(
      dialogWith(page, MOVE_INSTITUTION).getByRole('button', { name: /weiter|next/i }),
    ).toBeDisabled();
  });
});
