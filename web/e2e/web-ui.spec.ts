import { expect, test } from '@playwright/test';

const OPEN_URL = 'http://127.0.0.1:18881';
const AUTH_URL = 'http://127.0.0.1:18882';

async function selectOption(page: import('@playwright/test').Page, triggerId: string, optionLabel: string | RegExp) {
  await page.locator(`#${triggerId}`).click();
  await page.getByRole('option', { name: optionLabel }).click();
}

test.describe('shared-agent-memory web UI (open mode)', () => {
  test('loads without auth controls, renders WaveGrid, custom Selects, search, and revision chain', async ({
    page,
  }) => {
    const errors: string[] = [];
    page.on('console', (msg) => {
      if (msg.type() === 'error') errors.push(msg.text());
    });
    page.on('pageerror', (err) => errors.push(err.message));

    await page.goto(OPEN_URL);
    await expect(page.getByTestId('entry-list')).toBeVisible();
    await expect(page.getByTestId('wave-grid-background')).toBeAttached();

    // No sign-in or sign-out UI exists when MEMORY_API_KEY is not configured.
    await expect(page.getByTestId('auth-gate')).toHaveCount(0);
    await expect(page.getByTestId('sign-out-btn')).toHaveCount(0);

    // Filter using custom bits-ui Select dropdown (Project = homelab).
    await selectOption(page, 'filter-project', /homelab/);
    await expect(page.getByTestId('results-meta')).toHaveText('Showing 1–2 of 2');
    await expect(page.getByTestId('active-filters')).toContainText('Project: homelab');

    // Clear filters and view all statuses.
    await page.getByTestId('clear-filters-btn').click();
    await selectOption(page, 'filter-status', 'All statuses');
    await expect(page.getByTestId('results-meta')).toContainText('of 7');

    // Sort oldest first.
    await selectOption(page, 'filter-sort', 'Oldest first');
    const firstId = await page.getByTestId('entry-list').locator('button').first().getAttribute('data-entry-id');
    expect(firstId).toBe('1');

    // Select entry #3 (head of 3-entry revision chain) and navigate chain to #1.
    await page.locator('[data-entry-id="3"]').click();
    await expect(page.getByTestId('revision-chain')).toBeVisible();
    await page.getByTestId('revision-chain').getByRole('button', { name: /#1/ }).click();
    await expect(page.getByTestId('detail-panel')).toContainText('Q4_K_M community quant');

    // Keyword search.
    await page.getByTestId('clear-filters-btn').click();
    await selectOption(page, 'search-mode', 'Keyword only');
    await page.locator('#search-input').fill('sqlite');
    await page.getByTestId('search-submit').click();
    await expect(page.getByTestId('results-meta')).toHaveText('Showing 1–1 of 1');
    await expect(page.getByTestId('entry-list')).toContainText('WAL online backup');

    // Hybrid search.
    await selectOption(page, 'search-mode', 'Hybrid (semantic)');
    await page.locator('#search-input').fill('RAM');
    await page.getByTestId('search-submit').click();
    await expect(page.getByTestId('results-meta')).toContainText('hybrid match');
    const hybridNext = page.getByTestId('hybrid-pagination').getByRole('button', { name: 'Next' });
    await expect(hybridNext).toBeDisabled();

    // Changing a filter with an active hybrid query switches to keyword results
    // instead of re-running recall (no embedder wake).
    await selectOption(page, 'filter-project', /shared-agent-memory/);
    await expect(page.getByTestId('results-meta')).toHaveText('Showing 1–1 of 1');
    await expect(page.locator('#search-mode')).toContainText('Keyword only');

    // Theme toggle flips html.dark class.
    const initiallyDark = await page.locator('html').evaluate((el) => el.classList.contains('dark'));
    await page.getByTestId('theme-toggle').click();
    const afterToggleDark = await page.locator('html').evaluate((el) => el.classList.contains('dark'));
    expect(afterToggleDark).toBe(!initiallyDark);

    // Zero console/CSP errors.
    expect(errors).toEqual([]);
  });

  test('validates input and supports full create, edit-in-place, revise, reject, and delete lifecycle', async ({
    page,
  }) => {
    await page.goto(OPEN_URL);
    await expect(page.getByTestId('entry-list')).toBeVisible();
    // Reject requests must not rewrite provenance (no source_agent in the body).
    const rejectBodies: Array<{ id?: number; status?: string }> = [];
    await page.route('**/api/revise', async (route) => {
      const body = route.request().postDataJSON() as { id?: number; status?: string } | undefined;
      if (body?.status === 'rejected') rejectBodies.push(body);
      await route.continue();
    });

    // Open Create modal and verify client-side validation.
    await page.getByTestId('new-memory-btn').click();
    await expect(page.getByTestId('entry-form-modal')).toBeVisible();

    // Empty claim blocked.
    await page.getByTestId('form-submit').click();
    await expect(page.getByTestId('error-claim')).toContainText('Claim is required');

    // Over-long tag blocked.
    await page.locator('#form-tags').fill('x'.repeat(65));
    await page.getByTestId('add-tag-btn').click();
    await expect(page.getByTestId('error-tag')).toContainText('64 characters');

    // Create a valid memory.
    await page.locator('#form-claim').fill('Playwright E2E created entry.');
    await page.locator('#form-rationale').fill('Verifies end-to-end persistence.');
    await selectOption(page, 'form-kind', 'fact');
    await page.locator('#form-project').fill('e2e-proj');
    await page.locator('#form-tags').fill('e2e');
    await page.getByTestId('add-tag-btn').click();
    await expect(page.getByTestId('form-tag-list')).toContainText('#e2e');
    await page.getByTestId('form-submit').click();

    await expect(page.getByTestId('entry-form-modal')).toBeHidden();
    await expect(page.getByTestId('detail-panel')).toContainText('Playwright E2E created entry.');
    const createdIdText = await page.getByTestId('detail-panel').locator('span.font-mono').first().textContent();
    const createdId = Number((createdIdText ?? '').replace('#', ''));
    expect(createdId).toBeGreaterThan(0);

    // Edit tags only -> shows in-place banner, preserves ID.
    await page.getByTestId('detail-edit-btn').click();
    await expect(page.getByTestId('inplace-mode-banner')).toBeVisible();
    await page.locator('#form-tags').fill('verified');
    await page.getByTestId('add-tag-btn').click();
    await page.getByTestId('form-submit').click();
    await expect(page.getByTestId('detail-panel')).toContainText(`#${createdId}`);
    await expect(page.getByTestId('detail-panel')).toContainText('#verified');

    // Edit claim -> shows new-revision banner, creates successor ID.
    await page.getByTestId('detail-edit-btn').click();
    await page.locator('#form-claim').fill('Playwright E2E revised entry.');
    await expect(page.getByTestId('revision-mode-banner')).toBeVisible();
    await page.getByTestId('form-submit').click();
    await expect(page.getByTestId('detail-panel')).toContainText('Playwright E2E revised entry.');
    await expect(page.getByTestId('revision-chain')).toBeVisible();

    // Mark rejected -> content inputs locked in edit modal.
    await page.getByTestId('detail-reject-btn').click();
    await expect(page.getByTestId('confirm-modal')).toBeVisible();
    await page.getByTestId('confirm-action-btn').click();
    await expect(page.getByTestId('detail-panel')).toContainText('rejected');
    // Reject must be a status-only revise: no source_agent rewrite.
    expect(rejectBodies).toEqual([{ id: expect.any(Number), status: 'rejected' }]);
    await page.getByTestId('detail-edit-btn').click();
    await expect(page.getByTestId('edit-locked-banner')).toBeVisible();
    await expect(page.locator('#form-claim')).toBeDisabled();
    // Locked entries must not show the "blank clears rationale" hint.
    await expect(page.getByTestId('entry-form-modal')).not.toContainText('Blank clears the rationale.');
    await page.getByRole('button', { name: 'Cancel' }).click();

    // Delete revised entry permanently.
    await page.getByTestId('detail-delete-btn').click();
    await expect(page.getByTestId('confirm-modal')).toBeVisible();
    await page.getByTestId('confirm-action-btn').click();
    await expect(page.getByTestId('confirm-modal')).toBeHidden();
    await expect(page.getByTestId('detail-panel')).toHaveCount(0);
  });

  test('sorting after switching to hybrid without submit does not run recall', async ({
    page,
  }) => {
    await page.goto(OPEN_URL);
    await expect(page.getByTestId('entry-list')).toBeVisible();
    await selectOption(page, 'search-mode', 'Keyword only');
    await page.locator('#search-input').fill('sqlite');
    await page.getByTestId('search-submit').click();
    await expect(page.getByTestId('results-meta')).toHaveText('Showing 1–1 of 1');

    let recallCalls = 0;
    page.on('request', (req) => {
      if (req.url().includes('/api/recall')) recallCalls += 1;
    });
    await selectOption(page, 'search-mode', 'Hybrid (semantic)');
    await expect(page.getByTestId('results-meta')).toHaveText('Showing 1–1 of 1');
    await expect(page.getByTestId('hybrid-pagination')).toHaveCount(0);
    await selectOption(page, 'filter-sort', 'Oldest first');
    await expect(page.getByTestId('results-meta')).toHaveText('Showing 1–1 of 1');
    expect(recallCalls).toBe(0);
  });

  test('hybrid paging shows a page-relative match count on later pages', async ({
    page,
  }) => {
    await page.route('**/api/recall', async (route) => {
      const body = route.request().postDataJSON() as { offset?: number };
      const offset = body.offset ?? 0;
      const make = (i: number) => ({
        id: 1000 + i,
        kind: 'fact',
        claim: `Mock hybrid match ${i}`,
        rationale: null,
        status: 'active',
        supersedes_id: null,
        tags: [],
        source_agent: null,
        source_session: null,
        source_ref: null,
        source_host: null,
        source_os: null,
        source_os_version: null,
        project: null,
        created_at: '2027-01-01T00:00:00Z',
        updated_at: '2027-01-01T00:00:00Z',
        score: 1,
      });
      // 57 matches total: 50 on page 1, 7 on the short last page.
      const results = Array.from({ length: offset === 0 ? 50 : 7 }, (_, i) => make(offset + i));
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ results }),
      });
    });
    await page.goto(OPEN_URL);
    await expect(page.getByTestId('entry-list')).toBeVisible();
    await page.locator('#search-input').fill('mock');
    await page.getByTestId('search-submit').click();
    // First page is full, so the meta shows the page range.
    await expect(page.getByTestId('results-meta')).toContainText('1–50 hybrid matches');

    const next = page.getByTestId('hybrid-pagination').getByRole('button', { name: 'Next' });
    await expect(next).toBeEnabled();
    await next.click();
    await expect(page.getByTestId('entry-list').locator('button')).toHaveCount(7);
    // Short last page still reports the matched range 51–57.
    await expect(page.getByTestId('results-meta')).toContainText('51–57 hybrid matches');
    const prev = page.getByTestId('hybrid-pagination').getByRole('button', { name: 'Previous' });
    await expect(prev).toBeEnabled();
    await prev.click();
    await expect(page.getByTestId('entry-list').locator('button')).toHaveCount(50);
    await expect(page.getByTestId('results-meta')).toContainText('1–50 hybrid matches');
  });

  test('empty hybrid next page keeps the pager so Previous returns to results', async ({
    page,
  }) => {
    await page.route('**/api/recall', async (route) => {
      const body = route.request().postDataJSON() as { offset?: number };
      const results =
        (body.offset ?? 0) === 0
          ? Array.from({ length: 50 }, (_, i) => ({
              id: 2000 + i,
              kind: 'fact',
              claim: `Mock hybrid match ${i}`,
              rationale: null,
              status: 'active',
              supersedes_id: null,
              tags: [],
              source_agent: null,
              source_session: null,
              source_ref: null,
              source_host: null,
              source_os: null,
              source_os_version: null,
              project: null,
              created_at: '2027-01-01T00:00:00Z',
              updated_at: '2027-01-01T00:00:00Z',
              score: 1,
            }))
          : [];
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ results }),
      });
    });
    await page.goto(OPEN_URL);
    await expect(page.getByTestId('entry-list')).toBeVisible();
    await page.locator('#search-input').fill('mock');
    await page.getByTestId('search-submit').click();
    const next = page.getByTestId('hybrid-pagination').getByRole('button', { name: 'Next' });
    await expect(next).toBeEnabled();
    await next.click();
    await expect(page.getByTestId('entry-list')).toHaveCount(0);
    await expect(page.getByTestId('hybrid-pagination')).toBeVisible();
    const prev = page.getByTestId('hybrid-pagination').getByRole('button', { name: 'Previous' });
    await expect(prev).toBeEnabled();
    await prev.click();
    await expect(page.getByTestId('entry-list').locator('button')).toHaveCount(50);
  });

  test('401 after open-mode boot clears private state and re-prompts for API key', async ({
    page,
  }) => {
    await page.goto(OPEN_URL);
    await expect(page.getByTestId('entry-list')).toBeVisible();
    let reject = false;
    await page.route('**/api/list', async (route) => {
      if (!reject) return route.continue();
      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ error: 'unauthorized' }),
      });
    });
    reject = true;
    await selectOption(page, 'filter-status', 'All statuses');
    await expect(page.getByTestId('auth-gate')).toBeVisible();
    await expect(page.getByTestId('entry-list')).toHaveCount(0);
  });

  test('copy claim falls back to execCommand when Clipboard API is unavailable and shows toast', async ({
    page,
  }) => {
    await page.addInitScript(() => {
      Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
      const orig = document.execCommand?.bind(document);
      document.execCommand = (command: string) => {
        if (command === 'copy') {
          (window as unknown as { __legacyCopy?: boolean }).__legacyCopy = true;
          return true;
        }
        return orig ? orig(command) : false;
      };
    });
    await page.goto(OPEN_URL);
    await page.locator('[data-entry-id="3"]').click();
    await expect(page.getByTestId('detail-panel')).toBeVisible();
    await page.getByTitle('Copy claim').click();
    await expect(page.getByRole('status').filter({ hasText: 'Copied' })).toBeVisible();
    expect(
      await page.evaluate(() => (window as unknown as { __legacyCopy?: boolean }).__legacyCopy),
    ).toBe(true);
  });

  test('mobile viewport 390x844 has no horizontal overflow and opens detail dialog', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(OPEN_URL);
    await expect(page.getByTestId('entry-list')).toBeVisible();

    const overflow = await page.evaluate(
      () => document.documentElement.scrollWidth > window.innerWidth,
    );
    expect(overflow).toBe(false);

    await page.getByTestId('entry-list').locator('button').first().click();
    await expect(page.getByTestId('mobile-detail-dialog')).toBeVisible();
    await page.getByRole('button', { name: 'Close memory details' }).click();
    await expect(page.getByTestId('mobile-detail-dialog')).toBeHidden();
  });
});

test.describe('shared-agent-memory web UI (MEMORY_API_KEY mode)', () => {
  test('gates access, hides Sign out while locked, persists login, handles Sign out and stale/rotated keys', async ({
    page,
  }) => {
    await page.goto(AUTH_URL);
    await expect(page.getByTestId('auth-gate')).toBeVisible();
    // Sign out must NOT appear before the user signs in.
    await expect(page.getByTestId('sign-out-btn')).toHaveCount(0);
    await expect(page.getByTestId('new-memory-btn')).toHaveCount(0);

    // Wrong key rejected.
    await page.locator('#api-key-input').fill('wrong-key');
    await page.getByTestId('auth-submit').click();
    await expect(page.getByTestId('auth-error')).toContainText('Invalid API key');

    // Valid key unlocks and reveals Sign out.
    await page.locator('#api-key-input').fill('e2e-key-1');
    await page.getByTestId('auth-submit').click();
    await expect(page.getByTestId('auth-gate')).toHaveCount(0);
    await expect(page.getByTestId('sign-out-btn')).toBeVisible();
    await expect(page.getByTestId('entry-list')).toBeVisible();

    // Reload stays unlocked.
    await page.reload();
    await expect(page.getByTestId('auth-gate')).toHaveCount(0);
    await expect(page.getByTestId('sign-out-btn')).toBeVisible();

    // Sign out hides Sign out and re-locks.
    await page.getByTestId('sign-out-btn').click();
    await expect(page.getByTestId('auth-gate')).toBeVisible();
    await expect(page.getByTestId('sign-out-btn')).toHaveCount(0);

    // Simulate rotated server key by seeding a stale token in localStorage and reloading.
    await page.evaluate(() => localStorage.setItem('sam_api_key', 'rotated-old-key'));
    await page.reload();
    await expect(page.getByTestId('auth-gate')).toBeVisible();
    await expect(page.getByTestId('auth-message')).toContainText('no longer valid');
    await expect(page.getByTestId('sign-out-btn')).toHaveCount(0);
  });
});
