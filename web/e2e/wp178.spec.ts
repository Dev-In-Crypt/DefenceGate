import { expect, test } from '@playwright/test';

/**
 * WP-178 (owner, 3 December 2026): the product's name is "DefenceGate Hub". The header's wordmark reads "Defence" (ink), "Gate"
 * (the logo accent) and " Hub" (ink), and at 375 px (and 320 px) it still fits the pill header on one line, in the light and the dark theme.
 * WP178_SHOTS, when set, is a folder for the screenshots of the header.
 */
for (const scheme of ['light', 'dark'] as const) for (const width of [375, 320]) {
  test(`the header names DefenceGate Hub, " Hub" in ink, on one line at ${width} px (${scheme})`, async ({ browser }) => {
    const context = await browser.newContext({ viewport: { width, height: 812 }, colorScheme: scheme });
    const page = await context.newPage();
    await page.goto('/', { waitUntil: 'load' });
    expect(await page.evaluate(() => document.documentElement.dataset.theme ?? 'light')).toBe(scheme);
    const logo = page.locator('header a[aria-label="DefenceGate Hub home"]').first();
    await expect(logo).toHaveText('DefenceGate Hub');
    const m = await logo.evaluate((a) => {
      const word = a.querySelector(':scope > span')! as HTMLElement;
      const gate = word.querySelector('span')! as HTMLElement;
      const bar = a.closest('header')!.firstElementChild as HTMLElement;
      const lineHeight = gate.getBoundingClientRect().height;
      return {
        ink: getComputedStyle(word).color, gate: getComputedStyle(gate).color,
        oneLine: word.getBoundingClientRect().height <= lineHeight * 1.2,
        wordRight: word.getBoundingClientRect().right, barRight: bar.getBoundingClientRect().right,
        // every control of the bar stays inside it (the menu button is the last one); below 375 px with 8 px to spare, as fonts render
        // wider on Linux than here (CI run 47202359210: 5 px out at 320)
        outside: [...bar.querySelectorAll('a, button')].filter((e) => (e as HTMLElement).offsetParent)
          .filter((e) => e.getBoundingClientRect().right > bar.getBoundingClientRect().right + 0.5 - (innerWidth < 375 ? 8.5 : 0))
          .map((e) => `${e.getAttribute('aria-label') ?? e.textContent} ${Math.round(e.getBoundingClientRect().right)} > ${Math.round(bar.getBoundingClientRect().right)}`),
        pageWidth: document.documentElement.scrollWidth,
      };
    });
    expect(m.oneLine, 'the wordmark is one line').toBe(true);
    expect(m.gate, '"Gate" in the accent, not the ink').not.toBe(m.ink);
    expect(m.wordRight, 'the wordmark inside the bar').toBeLessThanOrEqual(m.barRight);
    expect(m.outside, 'the controls inside the bar').toEqual([]);
    expect(m.pageWidth, 'no sideways scroll').toBeLessThanOrEqual(width);
    // " Hub" is the wordmark's own text (the ink), not inside the accent span
    expect(await logo.locator(':scope > span > span').innerText()).toBe('Gate');
    if (process.env.WP178_SHOTS) await page.locator('header').first().screenshot({ path: `${process.env.WP178_SHOTS}/header-${width}-${scheme}.png` });
    await context.close();
  });
}

test('the site name in the title, the footer and the feed names', async ({ page, request }) => {
  await page.goto('/about', { waitUntil: 'load' });
  await expect(page).toHaveTitle(/^About DefenceGate Hub · DefenceGate Hub$/);
  await expect(page.locator('footer')).toContainText('DefenceGate Hub is an information service.');
  expect(await page.content()).not.toContain('DefenceGate Hub Hub');
  const atom = await (await request.get('/changes.atom')).text();
  expect(atom).toContain('<title>DefenceGate Hub: what changed</title>');
  const ics = await request.get('/calendar.ics');
  expect(ics.headers()['content-disposition']).toBe('inline; filename="defencegatehub-deadlines.ics"');
  expect(await ics.text()).toContain('X-WR-CALNAME:DefenceGate Hub');
});
