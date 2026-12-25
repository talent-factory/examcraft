/**
 * Helpers for specs that work in the user tab of the admin panel.
 */
import { expect, request as pwRequest, type Locator, type Page } from '@playwright/test';
import { testLoginApi } from './auth';

const API_URL = process.env.E2E_API_URL ?? 'http://localhost:8000';

/** Id of a seeded user; uses its own context so the session of the test stays untouched. */
export async function userIdOf(email: string): Promise<number> {
  const ctx = await pwRequest.newContext();
  try {
    await testLoginApi(ctx, email);
    const res = await ctx.get(`${API_URL}/api/auth/me`);
    expect(res.ok(), `/api/auth/me failed for ${email}: ${res.status()}`).toBeTruthy();
    return (await res.json()).id as number;
  } finally {
    await ctx.dispose();
  }
}

/** Opens `/admin` and searches for one user, so that the list shows only this user. */
export async function showUserInAdminList(page: Page, userId: number, email: string): Promise<void> {
  await page.goto('/admin');
  // The list shows 20 users per page (superuser: all institutions); the search
  // brings the target to the first page. The field is the first text input of
  // the tab (no data-testid, the placeholder is translated).
  await page.locator('input[type="text"]').first().fill(email);
  const triggers = page.locator('[data-testid^="ul-actions-menu-trigger-"]');
  await expect(triggers).toHaveCount(1, { timeout: 10000 });
  await expect(triggers).toHaveAttribute('data-testid', `ul-actions-menu-trigger-${userId}`);
}

/**
 * Clicks an entry in the actions menu of one user in the admin panel.
 *
 * The menu closes on every scroll event, and the browser still fires one right
 * after the search has shortened the list. A menu opened in that moment closes
 * again at once, so the helper opens it a second time. Only once: a menu that
 * keeps closing is a bug and must fail the test.
 */
export async function clickUserAction(
  page: Page,
  userId: number,
  email: string,
  entry: Locator,
): Promise<void> {
  await showUserInAdminList(page, userId, email);
  const trigger = page.locator(`[data-testid="ul-actions-menu-trigger-${userId}"]`);
  await trigger.click();
  try {
    await entry.click({ timeout: 2000 });
  } catch {
    if ((await trigger.getAttribute('aria-expanded')) !== 'true') await trigger.click();
    await entry.click({ timeout: 5000 });
  }
}
