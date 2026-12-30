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
 * A second, opt-in test (`E2E_GIT_REAL_IMPORT=1`) imports a file from a real
 * public GitHub repository through the unmocked endpoints and the Celery
 * worker. It needs outbound network access to github.com.
 *
 * Pre-requisites: backend with `E2E_TEST_LOGIN=true` and
 * `RATE_LIMIT_ENABLED=false`, a Celery worker (uploads and the Git import are
 * queued), frontend, and `setup_e2e_test_data.py` has seeded the e2e user.
 * To run:
 *   just e2e -- git-import.spec.ts
 * Against a throwaway stack on other ports: `E2E_BASE_URL` (frontend) and
 * `E2E_API_URL` (backend). In CI the mocked test runs in the job `e2e-full`
 * (ci.yml); the real import stays opt-in.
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
  total_files: 1,
  processed_files: 1,
  imported_files: 1,
  failed_files: 0,
  results: [{ path: 'docs/lecture-1.md', status: 'imported', document_id: null, error_code: null }],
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
    if (seededId === undefined) return;
    try {
      await testLoginApi(request, E2E_TEST_USER.email);
    } catch {
      return; // Cleanup must never fail the suite.
    }
    await deleteDoc(request, seededId);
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
    let polls = 0;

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
    await page.route('**/api/v1/documents/git/import/4711', (route) => {
      polls += 1;
      return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(FINISHED_JOB) });
    });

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
    await tree.getByRole('checkbox', { name: 'src/example.py' }).uncheck();
    await expect(tree.getByRole('checkbox', { name: 'docs/lecture-1.md' })).toBeChecked();

    // 3. Import: the request carries exactly the selected path.
    await git.getByRole('button', { name: /Import selected files|Ausgewählte Dateien importieren/ }).click();
    await expect(page.getByTestId('git-import-progress')).toBeVisible({ timeout: 10000 });
    // Final state comes from the poll endpoint, not from the 202 answer.
    await expect(page.getByTestId('git-import-progress')).toContainText(/1 imported|1 importiert/, {
      timeout: 15000,
    });
    await expect(page.getByTestId('git-import-progress')).toContainText(/a1b2c3d/);
    expect(polls).toBeGreaterThan(0);
    expect(importBodies).toHaveLength(1);
    expect(importBodies[0]).toMatchObject({ url: REPO_URL, paths: ['docs/lecture-1.md'] });

    // 4. A document of the library can be selected and handed to the generation.
    // The RAG action needs a processed document with vectors. Vector search is
    // a Premium feature that a Core-only stack does not have, so the worker
    // marks the seeded document as failed there. The library response is
    // patched for this one document (only `status` and `has_vectors`); the
    // selection, the bulk action and the navigation stay real.
    await page.route(/\/api\/v1\/documents\/\?/, async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      for (const d of body.documents ?? []) {
        if (d.id === seededId) Object.assign(d, { status: 'processed', has_vectors: true });
      }
      await route.fulfill({ response, json: body });
    });
    await page.reload();
    // The library card shows the title (file name without extension); the
    // file name with extension is only in the tooltip.
    await page.getByText(docName.replace(/\.txt$/, '')).first().click();
    const rag = page.getByRole('button', { name: /RAG/i }).first();
    await expect(rag).toBeEnabled({ timeout: 15000 });
    await rag.click();
    await expect(page).toHaveURL(/\/questions\/generate/, { timeout: 10000 });
  });
});

// Opt-in: talks to github.com for real, so it must not run by default.
const REAL_REPO_URL = 'https://github.com/octocat/Spoon-Knife';
const REAL_FILE = 'README.md';

test.describe('Git import against a real public repository (EXAMCRAFT-293)', () => {
  test.skip(process.env.E2E_GIT_REAL_IMPORT !== '1', 'EXAMCRAFT-293: set E2E_GIT_REAL_IMPORT=1 (needs network access to github.com)');

  // Clone and Celery run for real: more than the default 30 s per test.
  test.setTimeout(150_000);

  // Import jobs started by this run. Cleanup reads the created document ids
  // from the job results, so it works even when an assertion failed midway and
  // touches neither documents of parallel specs nor older leftovers.
  const jobIds = new Set<number>();

  test.afterAll(async ({ request }) => {
    try {
      await testLoginApi(request, E2E_TEST_USER.email);
    } catch {
      return; // Cleanup must never fail the suite.
    }
    for (const jobId of jobIds) {
      try {
        const res = await request.get(`${API_URL}/api/v1/documents/git/import/${jobId}`);
        if (!res.ok()) continue;
        const job = (await res.json()) as { results?: { document_id: number | null }[] };
        for (const r of job.results ?? []) if (r.document_id !== null) await deleteDoc(request, r.document_id);
      } catch {
        // Cleanup must never fail the suite.
      }
    }
  });

  test.beforeEach(async ({ authenticatedPage: page }) => {
    await page.addInitScript(() => {
      localStorage.setItem('ec_onboarding_modal_dismissed', 'true');
    });
  });

  test('inspect, import and list a file of a real repository', async ({ authenticatedPage: page }) => {
    await page.goto('/documents');
    const git = page.getByTestId('git-import');
    await expect(git).toBeVisible({ timeout: 15000 });

    await git.getByRole('textbox').first().fill(REAL_REPO_URL);
    await git.locator('button[type="submit"]').click();

    const tree = page.getByTestId('git-file-tree');
    await expect(tree.getByText(REAL_FILE, { exact: true })).toBeVisible({ timeout: 30000 });

    // Import only the README: deselect everything, then tick the one file.
    await git.getByRole('button', { name: /Select none|Keine auswählen/ }).click();
    await tree.getByRole('checkbox', { name: REAL_FILE }).check();
    const started = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/documents/git/import') && r.request().method() === 'POST',
    );
    await git.getByRole('button', { name: /Import selected files|Ausgewählte Dateien importieren/ }).click();
    const jobId = ((await (await started).json()) as { id: number }).id;
    jobIds.add(jobId);

    const progress = page.getByTestId('git-import-progress');
    await expect(progress).toBeVisible({ timeout: 10000 });
    await expect(progress).toContainText(/1 imported|1 importiert/, { timeout: 90000 });
    // The snapshot is pinned to a commit.
    await expect(progress).toContainText(/commit [0-9a-f]{7}/i);

    // The job result names the created document; it must really exist.
    const job = await page.request.get(`${API_URL}/api/v1/documents/git/import/${jobId}`);
    expect(job.ok()).toBeTruthy();
    const results = ((await job.json()) as { results: { document_id: number | null }[] }).results;
    expect(results.filter((r) => r.document_id !== null)).toHaveLength(1);

    // The imported file is a regular document of the library.
    await page.reload();
    await expect(page.getByRole('heading', { name: REAL_FILE, exact: true }).first()).toBeVisible({ timeout: 15000 });
  });
});
