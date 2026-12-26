/**
 * E2E for the actions menu of the user list in the admin panel (EXAMCRAFT-362).
 *
 * Needs a real browser: jsdom also focuses elements with `visibility: hidden`
 * and has no layout, so the unit tests miss a lost focus and can only simulate
 * a moved row.
 *
 * Login and page run against the real stack; only the user list is answered
 * by `page.route`, which makes its rows and the time of a reload predictable.
 *
 * To run: just e2e -- user-list-menu.spec.ts
 */
import { test, expect, type Page } from '@playwright/test';
import { E2E_TEST_ADMIN, loginUser } from './fixtures/auth';

const SEARCH = 'menu-row';

const makeUser = (id: number) => ({
  id,
  email: `menu-row-${id}@example.com`,
  first_name: 'Menu',
  last_name: `Row ${id}`,
  institution_id: 1,
  institution_name: 'E2E',
  roles: ['dozent'],
  status: 'active',
  is_superuser: false,
  created_at: '2026-01-01T00:00:00Z',
});
const USERS = [9001, 9002, 9003, 9004].map(makeUser);

const trigger = (page: Page, id: number) => page.getByTestId(`ul-actions-menu-trigger-${id}`);

/**
 * Opens `/admin` with the four users above. The request for the search
 * `SEARCH` stays unanswered until the returned function is called.
 */
async function openUserList(
  page: Page,
): Promise<(answer: { ids: number[] } | { status: number }) => Promise<void>> {
  let answerSearch: (answer: { ids: number[] } | { status: number }) => void = () => {};
  const searchAnswer = new Promise<{ ids: number[] } | { status: number }>((resolve) => {
    answerSearch = resolve;
  });

  await page.route(/\/api\/admin\/users\?/, async (route) => {
    const isSearch = new URL(route.request().url()).searchParams.get('search') === SEARCH;
    const answer = isSearch ? await searchAnswer : { ids: USERS.map((u) => u.id) };
    if ('status' in answer) {
      await route.fulfill({ status: answer.status, json: { detail: 'E2E' } });
      return;
    }
    const users = USERS.filter((u) => answer.ids.includes(u.id));
    await route.fulfill({
      json: { users, total: users.length, page: 1, page_size: 20, total_pages: 1, can_edit: true },
    });
  });

  await page.goto('/admin');
  await expect(trigger(page, 9004)).toBeVisible({ timeout: 15000 });

  return async (answer) => {
    const response = page.waitForResponse((r) => r.url().includes(`search=${SEARCH}`));
    answerSearch(answer);
    await response;
  };
}

/** Types the search and opens the menu of a row before the result is there. */
async function openMenuDuringSearch(page: Page, id: number): Promise<void> {
  const request = page.waitForRequest((r) => r.url().includes(`search=${SEARCH}`));
  await page.locator('input[type="text"]').first().fill(SEARCH);
  await request;
  await trigger(page, id).click();
  await expect(page.getByRole('menu')).toBeVisible();
}

test.describe('User list actions menu', () => {
  test.beforeEach(async ({ page }) => {
    await loginUser(page, E2E_TEST_ADMIN.email);
  });

  for (const key of ['Enter', 'Space']) {
    test(`opening with ${key} focuses the first entry, arrow keys, Home and End move it`, async ({ page }) => {
      await openUserList(page);
      await trigger(page, 9002).focus();
      await page.keyboard.press(key);

      const items = page.getByRole('menuitem');
      await expect(items.first()).toBeFocused();
      await page.keyboard.press('ArrowDown');
      await expect(items.nth(1)).toBeFocused();
      await page.keyboard.press('ArrowUp');
      await expect(items.first()).toBeFocused();
      await page.keyboard.press('End');
      await expect(items.last()).toBeFocused();
      await page.keyboard.press('Home');
      await expect(items.first()).toBeFocused();

      await page.keyboard.press('Escape');
      await expect(page.getByRole('menu')).toHaveCount(0);
      await expect(trigger(page, 9002)).toBeFocused();
    });
  }

  test('holding Enter opens the menu without triggering its first entry', async ({ page }) => {
    await openUserList(page);
    await trigger(page, 9002).focus();
    await page.keyboard.down('Enter');
    await expect(page.getByRole('menuitem').first()).toBeFocused();
    // A second `down` without `up` is an auto-repeat keydown. Only one: a third
    // would reopen a wrongly closed menu and hide the defect.
    await page.keyboard.down('Enter');
    await page.keyboard.up('Enter');

    await expect(page.getByRole('menuitem').first()).toBeFocused();
    // A fresh key press still triggers the entry.
    await page.keyboard.press('Enter');
    await expect(page.getByRole('menu')).toHaveCount(0);
  });

  test('holding Enter on an entry triggers it without reopening the menu', async ({ page }) => {
    await openUserList(page);
    await trigger(page, 9002).focus();
    await page.keyboard.press('Enter');
    await expect(page.getByRole('menuitem').first()).toBeFocused();

    await page.keyboard.down('Enter');
    await expect(page.getByRole('menu')).toHaveCount(0);
    // Auto-repeat: only one, a second would close a wrongly reopened menu.
    await page.keyboard.down('Enter');
    await page.keyboard.up('Enter');

    await expect(page.getByRole('menu')).toHaveCount(0);
  });

  for (const { key, target } of [
    { key: 'Tab', target: 9003 },
    { key: 'Shift+Tab', target: 9001 },
  ]) {
    test(`${key} closes the menu and continues from its row`, async ({ page }) => {
      await openUserList(page);
      await trigger(page, 9002).focus();
      await page.keyboard.press('Enter');
      await expect(page.getByRole('menuitem').first()).toBeFocused();

      await page.keyboard.press(key);

      await expect(page.getByRole('menu')).toHaveCount(0);
      await expect(trigger(page, target)).toBeFocused();
    });
  }

  test('closes when a reload moves the row of the open menu', async ({ page }) => {
    const answerSearch = await openUserList(page);
    await openMenuDuringSearch(page, 9003);

    await answerSearch({ ids: [9003, 9004] });

    await expect(trigger(page, 9001)).toHaveCount(0);
    await expect(page.getByRole('menu')).toHaveCount(0);
    await expect(trigger(page, 9003)).toBeFocused();
  });

  test('closes when the error message of a failed reload moves the row', async ({ page }) => {
    const answerSearch = await openUserList(page);
    await openMenuDuringSearch(page, 9003);
    const before = await trigger(page, 9003).boundingBox();

    await answerSearch({ status: 500 });

    await expect
      .poll(async () => (await trigger(page, 9003).boundingBox())?.y)
      .toBeGreaterThan(before!.y);
    await expect(page.getByRole('menu')).toHaveCount(0);
  });

  test('stays open and keeps the focus when a reload leaves the row in place', async ({ page }) => {
    const answerSearch = await openUserList(page);
    await openMenuDuringSearch(page, 9001);
    await page.keyboard.press('ArrowDown');

    await answerSearch({ ids: [9001, 9002] });

    await expect(trigger(page, 9004)).toHaveCount(0);
    await expect(page.getByRole('menu')).toBeVisible();
    await expect(page.getByRole('menuitem').nth(1)).toBeFocused();
  });
});
