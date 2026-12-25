/**
 * E2E for the pages around the evaluation of results (TF-336): Moodle
 * connection, Auswertungen, Klassen and Studierende.
 *
 * Navigation level only: the pages open for an institution admin and stay
 * closed for a dozent. The import from Moodle itself is covered by the backend
 * tests; the backend talks to Moodle, so the browser could not mock it.
 *
 * Pre-requisites: running stack with `E2E_TEST_LOGIN=true` and the users of
 * `setup_e2e_test_data.py`.
 */

import { test, expect } from '@playwright/test';
import { E2E_TEST_INSTITUTION_ADMIN, E2E_TEST_USER, loginUser } from './fixtures/auth';

// `moodle:configure` and `students:manage` belong to the admin role only
// (seed_roles.py). The login is an institution admin on purpose: a superuser
// passes every permission check and would hide a missing permission.
test.describe('Auswertungen — Institutions-Admin', () => {
  test.beforeEach(async ({ page }) => {
    await loginUser(page, E2E_TEST_INSTITUTION_ADMIN.email);
  });

  test('admin renders the Moodle connection form', async ({ page }) => {
    await page.goto('/admin/integrations/moodle');

    // The form's base-url field is the canonical entry point.
    await expect(page.getByTestId('moodle-base-url')).toBeVisible({ timeout: 10000 });
  });

  test('Auswertungen, Klassen and Studierende pages are reachable', async ({ page }) => {
    await page.goto('/auswertungen');
    await expect(page.getByTestId('auswertungen-page')).toBeVisible({ timeout: 10000 });

    await page.goto('/auswertungen/klassen');
    await expect(page.getByTestId('klassen-page')).toBeVisible({ timeout: 10000 });

    await page.goto('/auswertungen/studierende');
    await expect(page.getByTestId('studierende-page')).toBeVisible({ timeout: 10000 });
  });

  test('Klassen page exposes a "Klasse anlegen" action', async ({ page }) => {
    await page.goto('/auswertungen/klassen');

    await expect(page.getByTestId('klassen-create')).toBeVisible({ timeout: 10000 });
  });
});

test('a dozent cannot open the Klassen and Moodle pages', async ({ page }) => {
  await loginUser(page, E2E_TEST_USER.email);

  for (const route of ['/auswertungen/klassen', '/admin/integrations/moodle']) {
    await page.goto(route);
    // PermissionGuard redirects to /unauthorized. That route is not registered
    // in AppWithAuth, so today the user ends up on the dashboard.
    await expect(page).toHaveURL(/\/(unauthorized|dashboard)$/, { timeout: 10000 });
  }
});
