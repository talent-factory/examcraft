/**
 * E2E for the Git repository import happy path (EXAMCRAFT-278).
 *
 * No real GitHub access: the three Git endpoints (`/documents/git/inspect`,
 * `/documents/git/import`, `/documents/git/import/{id}`) are answered by
 * `page.route`, so the test neither clones anything nor depends on the
 * network. Everything else (login, library, selection, navigation to the
 * question generation) runs against the real stack.
 *
 * The import itself (clone, document creation, provenance, deletion of the
 * provenance together with the document) is covered by the backend tests
 * `test_git_import*.py`. To still prove that an imported-looking document can
 * be used for question generation, a real document is seeded through the
 * upload API and then selected in the library.
 *
 * Pre-requisites: full dev stack running (`just dev-full`) and
 * `setup_e2e_test_data.py` has seeded the e2e user. To run:
 *   just e2e -- git-import.spec.ts
 * NOT part of the CI smoke run (ci.yml runs smoke.spec.ts only).
 */
/* eslint-disable testing-library/prefer-screen-queries */
import { test, expect } from './fixtures/auth';
import { type APIRequestContext } from '@playwright/test';
import { E2E_TEST_USER, testLoginApi } from './fixtures/auth';

const API_URL = process.env.E2E_API_URL ?? 'http://localhost:8000';

const REPO_URL = 'https://github.com/example-org/course-material';
const COMMIT = 'a1b2c3d4e5f60718293a4b5c6d7e8f9012345678';

const TREE = {
  owner: 'example-org',
  repo: 'course-material',
  total_files: 2,
  max_file_bytes: 10 * 1024 * 1024,
  files: [
    { path: 'docs/lecture-1.md', size: 1200, selected: true, too_large: false },
    { path: 'src/example.py', size: 800, selected: true, too_large: false },
  ],
};

const FINISHED_JOB = {
  id: 4711,
  status: 'succeeded',
  repo_url: REPO_URL,
  branch: 'main',
  commit_sha: COMMIT,
  total_files: 2,
  processed_files: 2,
  imported_files: 2,
  failed_files: 0,
  results: [
    { path: 'docs/lecture-1.md', status: 'imported', document_id: null, error_code: null },
    { path: 'src/example.py', status: 'imported', document_id: null, error_code: null },
  ],
  error_code: null,
  error_params: null,
};

async function deleteDoc(request: APIRequestContext, id: number): Promise<void> {
  // Best-effort: cleanup must never fail the suite.
  try {
    await request.delete(`${API_URL}/api/v1/documents/${id}`);
  } catch {
    // Ignore cleanup errors.
  }
}

test.describe('Git import happy path (EXAMCRAFT-278)', () => {
  const docName = `ex278-git-import-${Date.now()}.txt`;
  let seededId: number | undefined;

  test.beforeAll(async ({ request }) => {
    await testLoginApi(request, E2E_TEST_USER.email);
    const res = await request.post(`${API_URL}/api/v1/documents/upload`, {
      multipart: {
        visibility: 'private',
        file: {
          name: docName,
          mimeType: 'text/plain',
          buffer: Buffer.from('EXAMCRAFT-278 seed document standing in for an imported file.'),
        },
      },
    });
    expect(res.ok()).toBeTruthy();
    seededId = (await res.json()).document_id as number;
  });

  test.afterAll(async ({ request }) => {
    if (seededId !== undefined) await deleteDoc(request, seededId);
  });

  test.beforeEach(async ({ authenticatedPage: page }) => {
    // The onboarding modal would sit on top of the page and swallow clicks.
    await page.addInitScript(() => {
      localStorage.setItem('ec_onboarding_modal_dismissed', 'true');
    });
  });

  test('enter URL, select files, import, then pick a document for generation', async ({
    authenticatedPage: page,
  }) => {
    const importBodies: unknown[] = [];

    await page.route('**/api/v1/documents/git/inspect', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(TREE) }),
    );
    await page.route('**/api/v1/documents/git/import', (route) => {
      importBodies.push(route.request().postDataJSON());
      return route.fulfill({
        status: 202,
        contentType: 'application/json',
        body: JSON.stringify({
          ...FINISHED_JOB,
          status: 'queued',
          processed_files: 0,
          imported_files: 0,
          results: [],
        }),
      });
    });
    await page.route('**/api/v1/documents/git/import/4711', (route) =>
      route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FINISHED_JOB) }),
    );

    await page.goto('/documents');
    const git = page.getByTestId('git-import');
    await expect(git).toBeVisible({ timeout: 15000 });

    // 1. Enter the URL and check the repository.
    await git.getByRole('textbox').first().fill(REPO_URL);
    await git.locator('button[type="submit"]').click();

    // 2. The tree lists both files, pre-selected; deselect the code file.
    const tree = page.getByTestId('git-file-tree');
    await expect(tree).toBeVisible({ timeout: 10000 });
    await expect(tree.getByText('docs/lecture-1.md')).toBeVisible();
    await tree.getByRole('checkbox').nth(1).uncheck();
    await expect(tree.getByRole('checkbox').nth(0)).toBeChecked();

    // 3. Import: the request carries exactly the selected path.
    await git.getByRole('button', { name: /Import selected files|Ausgewählte Dateien importieren/ }).click();
    await expect(page.getByTestId('git-import-progress')).toBeVisible({ timeout: 10000 });
    await expect(page.getByTestId('git-import-progress')).toContainText(/a1b2c3d/, { timeout: 15000 });
    expect(importBodies).toHaveLength(1);
    expect(importBodies[0]).toMatchObject({ url: REPO_URL, paths: ['docs/lecture-1.md'] });

    // 4. A document of the library can be selected and handed to the generation.
    await page.getByText(docName).first().click();
    const rag = page.getByRole('button', { name: /RAG/i }).first();
    await expect(rag).toBeEnabled({ timeout: 15000 });
    await rag.click();
    await expect(page).toHaveURL(/\/questions\/generate/, { timeout: 10000 });
  });
});
