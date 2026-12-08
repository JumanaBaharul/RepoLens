import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import type { AxeResults } from 'axe-core';

const require = createRequire(import.meta.url);
const fixture = resolve(import.meta.dirname, '../../.tools/phase5-fixtures/parcel-desk.zip');

async function audit(page: Page) {
  await page.addScriptTag({ path: require.resolve('axe-core/axe.min.js') });
  const report = await page.evaluate(async () => {
    const axe = (window as Window & { axe?: { run: () => Promise<AxeResults> } }).axe;
    if (!axe) throw new Error('axe did not load');
    return axe.run();
  });
  expect(report.violations.map(({ id, nodes }) => ({
    id, elements: nodes.map((node) => ({ target: node.target, summary: node.failureSummary })),
  }))).toEqual([]);
}

async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
}

async function uploadArchive(page: Page, drop: boolean) {
  await expect(page.getByRole('heading', { name: 'Understand any codebase, intelligently.' })).toBeVisible();
  await page.getByRole('button', { name: 'ZIP archive', exact: true }).click();
  if (drop) {
    const transfer = await page.evaluateHandle((bytes) => {
      const data = new DataTransfer();
      data.items.add(new File([new Uint8Array(bytes)], 'parcel-desk.zip', { type: 'application/zip' }));
      return data;
    }, Array.from(readFileSync(fixture)));
    await page.getByRole('button', { name: /Drop a ZIP here/ }).dispatchEvent('drop', { dataTransfer: transfer });
    await transfer.dispose();
  } else {
    await page.getByLabel('Local ZIP', { exact: true }).setInputFiles(fixture);
  }
  await page.getByRole('button', { name: 'Upload ZIP', exact: true }).click();
  await expect(page.getByRole('region', { name: 'Indexing progress' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Language distribution' })).toBeVisible();
}

async function newConversation(page: Page) {
  await page.getByRole('button', { name: 'New conversation' }).click();
  await expect(page.getByRole('textbox', { name: 'Ask about the repository' })).toBeVisible();
}

async function ask(page: Page, question: string, shortcut = false) {
  const editor = page.getByRole('textbox', { name: 'Ask about the repository' });
  await editor.fill(question);
  const send = page.getByRole('button', { name: 'Send question' });
  await expect(send).toBeEnabled();
  if (shortcut) await editor.press('Control+Enter');
  else await send.click();
}

async function navigateMobile(page: Page, name: 'Chat' | 'Overview' | 'Explorer') {
  const menu = page.getByRole('button', { name: 'Toggle workspace navigation' });
  await menu.click();
  await expect(menu).toHaveAttribute('aria-expanded', 'true');
  await page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name, exact: true }).click();
  await expect(menu).toHaveAttribute('aria-expanded', 'false');
}

test('desktop import, repository intelligence, chat, source and repository switching', async ({ page, context }, testInfo) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  await page.goto('/');
  await audit(page);
  await expect(page.getByRole('heading', { name: 'Your first repository starts here' })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('fixture-desktop-import.png'), fullPage: true });
  await uploadArchive(page, true);
  const original = await page.getByLabel('Repository', { exact: true }).inputValue();
  await expect(page.getByRole('heading', { name: 'parcel-desk' })).toBeVisible();
  await expect(page.getByRole('heading', { name: /API endpoints/ })).toBeVisible();
  await expect(page.getByRole('heading', { name: /Dependencies/ })).toBeVisible();
  await audit(page);
  await noOverflow(page);
  await page.screenshot({ path: testInfo.outputPath('fixture-desktop-overview.png'), fullPage: true });

  await page.getByRole('link', { name: /GET.*quote.*service\/api.py:8/ }).click();
  await expect(page.locator('.cited-source-line')).toContainText('@app.get("/quote")');
  const serviceFolder = page.getByRole('button', { name: 'service', exact: true });
  await expect(serviceFolder).toHaveAttribute('aria-expanded', 'true');
  await serviceFolder.click();
  await expect(serviceFolder).toHaveAttribute('aria-expanded', 'false');
  await serviceFolder.click();
  await expect(page.getByRole('button', { name: 'api.py', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Copy source' }).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toContain('def quote');
  await page.getByRole('textbox', { name: 'Find indexed files' }).fill('shipping');
  await page.getByRole('button', { name: 'service/shipping.py' }).click();
  await expect(page.getByRole('heading', { name: 'service/shipping.py' })).toBeVisible();
  await page.getByLabel('Jump to symbol').selectOption('0');
  await expect(page.locator('.source-range')).toContainText('Lines 1–3');
  await audit(page);

  await page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: 'Chat' }).click();
  await newConversation(page);
  await expect(page.getByRole('button', { name: /How is GET \/quote implemented/ })).toBeVisible();
  await ask(page, 'Where is GET /quote implemented in service/api.py?', true);
  await expect(page.getByRole('link', { name: 'service/api.py:8' })).toBeVisible();
  await page.getByRole('button', { name: 'Copy answer' }).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toContain('service/api.py:8');
  await ask(page, 'What does it call?');
  await page.getByRole('link', { name: 'service/shipping.py:3' }).click();
  await expect(page.getByRole('complementary', { name: 'Cited source preview' })).toBeVisible();
  await expect(page.locator('.cited-source-line')).toContainText('return 300 + 25');
  await page.reload();
  await expect(page.getByRole('link', { name: 'service/shipping.py:3' })).toBeVisible();
  await expect(page.locator('.cited-source-line')).toContainText('return 300 + 25');
  await audit(page);
  await noOverflow(page);
  await page.screenshot({ path: testInfo.outputPath('fixture-desktop-chat.png'), fullPage: true });
  await page.getByRole('button', { name: 'Close source preview' }).click();

  await ask(page, 'How does calculate_quote in service/shipping.py handle negative weight?');
  await expect(page.locator('.chat-claim pre code.hljs')).toContainText('max(weight, 0)');
  await page.getByRole('button', { name: 'Copy code snippet' }).click();
  await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toContain('max(weight, 0)');
  await ask(page, 'Where is the SMS dispatch service?');
  await expect(page.getByText('Insufficient evidence', { exact: true })).toBeVisible();
  await ask(page, 'Retry the connection check.');
  await expect(page.getByText('Chat could not complete this turn. Retry shortly.')).toBeVisible();
  await page.getByRole('button', { name: 'Retry question' }).click();
  await expect(page.getByText('Insufficient evidence', { exact: true })).toHaveCount(2);

  await page.getByRole('link', { name: 'Import repository', exact: true }).click();
  await page.getByLabel('Public GitHub URL').fill('https://github.com/parcel/console');
  await page.getByLabel('Branch, tag, or commit').fill('release/demo');
  await page.getByRole('button', { name: 'Import from GitHub' }).click();
  await expect(page.getByRole('heading', { name: 'parcel/console' })).toBeVisible();
  await expect(page.getByText('release/demo', { exact: true })).toBeVisible();
  await page.getByLabel('Repository', { exact: true }).selectOption(original);
  await expect(page.getByRole('heading', { name: 'parcel-desk' })).toBeVisible();
  await page.getByRole('button', { name: 'Collapse navigation' }).click();
  await expect(page.getByRole('button', { name: 'Expand navigation' })).toBeVisible();
  await page.getByRole('button', { name: 'Expand navigation' }).click();
  await page.getByRole('navigation', { name: 'Workspace' }).getByRole('link', { name: 'Chat' }).click();
  await expect(page.getByRole('link', { name: 'service/api.py:8' }).first()).toBeVisible();
});

test('light theme persists and mobile and tablet stay usable', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/');
  await page.getByRole('button', { name: 'Switch to light theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'light');
  await page.getByRole('button', { name: 'ZIP archive', exact: true }).click();
  await page.getByLabel('Local ZIP', { exact: true }).setInputFiles({
    name: 'broken.zip', mimeType: 'application/zip', buffer: Buffer.from('not a zip'),
  });
  await page.getByRole('button', { name: 'Upload ZIP' }).click();
  await expect(page.getByRole('alert')).toContainText('recognized ZIP header');
  await uploadArchive(page, false);
  await noOverflow(page);
  await audit(page);
  await page.screenshot({ path: testInfo.outputPath('fixture-mobile-overview.png'), fullPage: true });
  await navigateMobile(page, 'Chat');
  await newConversation(page);
  await ask(page, 'Where is GET /quote implemented in service/api.py?');
  await expect(page.getByRole('link', { name: 'service/api.py:8' })).toBeVisible();
  await page.getByRole('link', { name: 'service/api.py:8' }).click();
  await expect(page.getByRole('heading', { name: 'Source explorer' })).toBeVisible();
  await expect(page.locator('.cited-source-line')).toContainText('@app.get("/quote")');
  await navigateMobile(page, 'Chat');
  await expect(page.getByRole('link', { name: 'service/api.py:8' })).toBeVisible();
  await noOverflow(page);
  await audit(page);
  await page.screenshot({ path: testInfo.outputPath('fixture-mobile-chat.png'), fullPage: true });
  await page.setViewportSize({ width: 820, height: 1100 });
  await expect(page.getByRole('heading', { name: 'Chat', exact: true })).toBeVisible();
  await noOverflow(page);
  await audit(page);
});
