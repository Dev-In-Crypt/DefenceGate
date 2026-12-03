import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { visit } from './helpers';

/**
 * "Does this call fit me?" and partner suggestions (WP-32). The saved profile is put into localStorage before the page
 * loads, as the wizard would have left it. The two reads that need the API (the facts behind the badges, the partner
 * list) and the verdict of the rules engine are answered here, so the specs prove what the browser does with them:
 *
 *   - a visitor without a profile causes no request to /api/fit/facts and sees no badge;
 *   - with a profile each call of a list gets a badge, and "Fits my profile" hides what is not eligible or unknown;
 *   - the call page shows the readiness block with the profile (and the way to the check without one);
 *   - partner suggestions load on request, filter by country, and link to the organisation pages.
 *
 * Read-only. Runs at desktop width and at 375 px. Locators are roles and labels.
 */

const fixture = (name: string) => JSON.parse(readFileSync(path.join(__dirname, 'fixtures', name), 'utf8'));

const PROFILE_BASE = {
  version: 2, step: 6, updatedAt: '2026-10-17T10:00:00.000Z', name: '', management: 'same', managementCountry: '',
  uaOccupied: '', regime: 'dual_use', componentPct: '10', restricted: 'no', statuses: {}, classified: 'no', exportIntent: 'none',
};
const profile = (over: Record<string, unknown>) => ({ ...PROFILE_BASE, sizeClass: 'small', control: 'no', ...over });
const ES_SMALL = profile({ country: 'ES' });
const ES_LARGE = profile({ country: 'ES', sizeClass: 'large' });
const UA_SMALL = profile({ country: 'UA', uaOccupied: 'no', name: 'Secret Works Ltd' });

async function saveProfile(page: Page, p: Record<string, unknown> | null) {
  await page.addInitScript((value) => { if (value) window.localStorage.setItem('dg.profile.v1', JSON.stringify(value)); }, p);
}

const fact = (value: unknown, scope = 'call_document') => ({ value, note: null, scope });
/** The facts of a call by its id: three kinds, so a list shows every verdict (the topic is a Horizon one: no programme rules to ask for). */
function factsOf(id: number) {
  switch (id % 3) {
    case 0: return { state: 'read', basis: 'call_document', programme: 'HORIZON', topic: 'HORIZON-CL3-2026-01-BM-01', facts: { eligible_countries: fact('EU Member States'), consortium_required: fact(false), sme_only: fact(false), ownership_control_restriction: fact(false) } };
    case 1: return { state: 'read', basis: 'call_document', programme: 'HORIZON', topic: 'HORIZON-CL3-2026-01-BM-01', facts: { eligible_countries: fact('EU Member States'), consortium_required: fact(false), sme_only: fact(true) } };
    default: return { state: 'not_read', basis: 'call_document', programme: 'HORIZON', topic: 'HORIZON-CL3-2026-01-BM-01', facts: {} };
  }
}

/** Answer the facts route, and count the requests. */
async function mockFacts(page: Page): Promise<{ calls: number }> {
  const seen = { calls: 0 };
  await page.route('**/api/fit/facts*', async (route) => {
    seen.calls += 1;
    const ids = (new URL(route.request().url()).searchParams.get('ids') ?? '').split(',').filter(Boolean).map(Number);
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items: Object.fromEntries(ids.map((i) => [String(i), factsOf(i)])) }) });
  });
  return seen;
}

/** The words of a badge (U4): what is known, never "eligible" beside a condition. */
const BADGE = /^(Eligible|Nothing known blocks you.*|Blocked by: .*|Rules not read)$/;

const listItems = (page: Page) => page.locator('section[aria-labelledby="results-heading"] > ul > li');

test('a visitor without a profile gets no badge, no request and a way to the check', async ({ page }) => {
  const facts = await mockFacts(page);
  await saveProfile(page, null);
  await visit(page, '/funding?status=all', { title: /funding/i, h1: /funding/i });
  await expect(page.getByRole('link', { name: 'Answer the readiness check' })).toBeVisible();
  await expect(page.getByLabel('Fits my profile')).toHaveCount(0);
  await expect(page.getByText(BADGE)).toHaveCount(0);
  await page.waitForTimeout(400);
  expect(facts.calls, 'no request for the facts without a profile').toBe(0);
});

test('with a profile each call of the list gets a badge and the list can be narrowed to what fits', async ({ page }) => {
  const facts = await mockFacts(page);
  await saveProfile(page, ES_LARGE);
  await visit(page, '/funding?status=all', { title: /funding/i, h1: /funding/i });
  const switchBox = page.getByLabel('Fits my profile');
  await expect(switchBox).toBeVisible();
  await expect(page.getByRole('status').filter({ hasText: /On this page: \d+ eligible/ })).toBeVisible();
  expect(facts.calls, 'one request for the page, not one per call').toBe(1);

  // A large company: the SME-only calls are "not eligible", the unread ones "unknown", the open ones eligible.
  const badges = page.locator('article').getByText(BADGE);
  await expect(badges.first()).toBeVisible();
  const words = await badges.allTextContents();
  expect(new Set(words).size, `several different verdicts in ${words.join(', ')}`).toBeGreaterThan(1);
  expect(words.some((w) => w === 'Blocked by: Organisation size'), `a large company is blocked by the size of an SME-only call: ${words.join(', ')}`).toBe(true);

  // WP-99: switched on, the filter opens every call of the search on one page (`fit=1`) and judges all of them, not one page
  await switchBox.check();
  await expect(page).toHaveURL(/[?&]fit=1/);
  await expect(page.getByRole('status').filter({ hasText: /Of the \d+ calls of this search: [^]*hidden/ })).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Pagination' })).toHaveCount(0);
  const total = await listItems(page).count();
  const hidden = await page.locator('section[aria-labelledby="results-heading"] > ul > li[hidden]').count();
  expect(hidden).toBeGreaterThan(0);
  expect(hidden).toBeLessThan(total);
  await page.getByLabel('Fits my profile').uncheck();
  await expect(page).not.toHaveURL(/[?&]fit=1/);
  await expect(page.locator('section[aria-labelledby="results-heading"] > ul > li[hidden]')).toHaveCount(0);
});

test('two profiles see different verdicts on the same calls', async ({ browser, baseURL }) => {
  const words: Record<string, string[]> = {};
  for (const [name, p] of [['es', ES_SMALL], ['ua', UA_SMALL]] as const) {
    const context = await browser.newContext({ baseURL });
    const page = await context.newPage();
    await mockFacts(page);
    await saveProfile(page, p);
    await visit(page, '/funding?status=all', { title: /funding/i, h1: /funding/i });
    await expect(page.locator('article').getByText(BADGE).first()).toBeVisible();
    words[name] = await page.locator('article').getByText(BADGE).allTextContents();
    await context.close();
  }
  expect(words.es.length).toBe(words.ua.length);
  expect(words.es, 'a Spanish company is eligible where a Ukrainian one has conditions to check').toContain('Eligible');
  expect(words.ua).not.toContain('Eligible');
  expect(words.ua.some((w) => /^Nothing known blocks you, \d+ conditions? to check$/.test(w)), `a Ukrainian company has conditions to check: ${words.ua.join(', ')}`).toBe(true);
});

async function firstEdfCall(page: Page): Promise<string> {
  await page.goto('/funding?programme=EDF&status=all');
  const href = await page.locator('a[href^="/funding/"]:not([href*="export"])').first().getAttribute('href');
  expect(href, 'an EDF call on /funding').toMatch(/^\/funding\/\d+/);
  return href!;
}

test('a call page without a profile shows the way to the readiness check and no request goes out', async ({ page }) => {
  let assessed = 0;
  await page.route('**/api/readiness/assess', async (route) => { assessed += 1; await route.abort(); });
  await saveProfile(page, null);
  const href = await firstEdfCall(page);
  await visit(page, href, { title: /DefenceGate Hub/, h1: /.+/ });
  await expect(page.getByRole('heading', { name: 'Your readiness for this call' })).toBeVisible();
  const start = page.getByRole('link', { name: 'Start the readiness check' });
  await expect(start).toHaveAttribute('href', '/readiness');
  await page.waitForTimeout(400);
  expect(assessed, 'nothing is computed without a profile').toBe(0);
});

test('a call page with a profile shows the document rules, the programme rules and the time left', async ({ page }) => {
  await mockFacts(page);
  await mockPartners(page);
  const posted: { call?: number; profile: { country: string } }[] = [];
  await page.route('**/api/readiness/assess', async (route) => {
    const body = route.request().postDataJSON() as { call?: number; profile: { country: string } };
    posted.push(body);
    const base = fixture('assess-ua.json');
    await route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        ...base,
        call: {
          id: String(body.call), title: 'A call', programme: 'EDF', status: 'open', deadline: '2026-12-15T17:00:00+00:00', covered: true,
          timings: [{
            programme: 'EDF', name: 'European Defence Fund (EDF)', verdict: 'blocked', deadline: '2026-12-15T17:00:00+00:00', daysLeft: 59,
            steps: ['REQ-PIC'], fastestPathDays: { min: 0, max: 0 }, notFixable: [], realistic: 'yes',
            text: 'The missing steps need no time; the call closes in 59 days.',
          }],
        },
      }),
    });
  });
  await saveProfile(page, UA_SMALL);
  const href = await firstEdfCall(page);
  await visit(page, href, { title: /DefenceGate Hub/, h1: /.+/ });
  const section = page.getByRole('region', { name: 'Your readiness for this call' });
  await expect(section.getByText(/The programme’s rules allow you once the missing steps are done/)).toBeVisible();
  await expect(section.getByRole('heading', { name: /This call’s rules and its programme’s, against your profile/ })).toBeVisible();
  await expect(section.getByRole('heading', { name: /The programme’s rules, and the time left/ })).toBeVisible();
  await expect(section.getByText('European Defence Fund (EDF): Blocked')).toBeVisible();
  await expect(section.getByRole('link', { name: 'Your roadmap' })).toHaveAttribute('href', '/readiness/roadmap');
  await expect(section.getByText(/not legal advice/).first()).toBeVisible();
  expect(posted).toHaveLength(1);
  expect(posted[0].call).toBe(Number(href.match(/\/funding\/(\d+)/)![1]));
  expect(posted[0].profile.country).toBe('UA');
  // The company name never leaves the browser.
  expect(JSON.stringify(posted[0])).not.toContain('Secret');
});

const PARTNERS = {
  call: { id: '1', slug: '1-x', topic: 'EDF-2026-DA-SPACE-PRS-STEP' },
  area: { kind: 'edf-category', label: 'EDF capability category SPACE', rule: 'EDF projects whose factsheet file name names the category SPACE, as this call’s topic code does.', projects: 12, organisations: 40, firstYear: 2022, lastYear: 2025, broaderThanCall: false },
  partners: [
    { organisationId: '11', slug: '11-alpha-sa', name: 'Alpha SA', country: 'FR', projects: 5, coordinated: 2, firstYear: 2022, lastYear: 2025, evidence: [{ projectId: '1', acronym: 'ORBITX', title: 'Orbit', year: 2025, role: 'coordinator' }, { projectId: '2', acronym: 'SKYZ', title: 'Sky', year: 2024, role: 'participant' }] },
    { organisationId: '12', slug: '12-charlie-sl', name: 'Charlie SL', country: 'ES', projects: 2, coordinated: 0, firstYear: 2023, lastYear: 2024, evidence: [{ projectId: '3', acronym: 'MOON', title: 'Moon', year: 2024, role: 'participant' }] },
  ],
  countries: [{ country: 'FR', organisations: 30 }, { country: 'ES', organisations: 10 }],
  total: 40, country: null, note: null,
  source: { readAt: '2026-10-17T12:00:00Z', sources: ['CORDIS, European Commission', 'European Commission, DG DEFIS, EDF results factsheets'], licence: 'Commission Decision 2011/833/EU (reuse of Commission documents)' },
};

/** Answers like the API: `country` keeps one country, `prefer` lists one first. `preferred` remembers the `prefer` of every request. */
async function mockPartners(page: Page, answer: Record<string, unknown> = PARTNERS): Promise<string[] & { preferred: string[] }> {
  const asked = Object.assign([] as string[], { preferred: [] as string[] });
  await page.route('**/api/funding/*/partners*', async (route) => {
    const url = new URL(route.request().url());
    asked.push(url.searchParams.get('country') ?? '');
    const country = url.searchParams.get('country');
    const prefer = url.searchParams.get('prefer');
    asked.preferred.push(prefer ?? '');
    const all = (answer.partners as typeof PARTNERS.partners);
    const partners = country ? all.filter((p) => p.country === country)
      : prefer ? [...all].sort((a, b) => Number(b.country === prefer) - Number(a.country === prefer)) : all;
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ ...answer, partners, country, prefer }) });
  });
  return asked;
}

test('partner suggestions load on request, are ranked with their evidence, and filter by country', async ({ page }) => {
  const asked = await mockPartners(page);
  await saveProfile(page, null);
  const href = await firstEdfCall(page);
  await visit(page, href, { title: /DefenceGate Hub/, h1: /.+/ });
  await expect(page.getByRole('heading', { name: 'Partners from earlier projects' })).toBeVisible();
  expect(asked, 'nothing is fetched until the visitor asks').toHaveLength(0);
  await page.getByRole('button', { name: 'Show organisations from earlier projects' }).click();
  await expect(page.getByText('EDF capability category SPACE').first()).toBeVisible();
  const items = page.getByRole('list').filter({ has: page.getByRole('link', { name: 'Alpha SA' }) }).getByRole('listitem');
  await expect(items).toHaveCount(2);
  await expect(items.first()).toContainText('5 projects in this area, 2 as coordinator, latest 2025');
  await expect(items.first()).toContainText('ORBITX (2025, coordinator); SKYZ (2024)');
  await expect(page.getByRole('link', { name: 'Alpha SA' })).toHaveAttribute('href', '/organisations/11-alpha-sa');
  await expect(page.getByText(/not a recommendation/).first()).toBeVisible();
  await page.getByLabel('Show organisations from').selectOption('ES');
  await expect(page.getByRole('link', { name: 'Alpha SA' })).toHaveCount(0);
  await expect(page.getByRole('link', { name: 'Charlie SL' })).toBeVisible();
  expect([...asked]).toEqual(['', 'ES']);
});

test('with a profile the partner list loads by itself with nothing about the profile in the request, and puts its country first on request', async ({ page }) => {
  const asked = await mockPartners(page);
  await mockFacts(page);
  // The saved profile also asks for the programme verdict: answer it (the CI site has no API behind it).
  await page.route('**/api/readiness/assess', async (route) => {
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(fixture('assess-ua.json')) });
  });
  await saveProfile(page, ES_SMALL);
  const href = await firstEdfCall(page);
  await visit(page, href, { title: /DefenceGate Hub/, h1: /.+/ });
  const links = page.getByRole('link', { name: /^(Alpha SA|Charlie SL)$/ });
  await expect(links).toHaveCount(2);
  // the API's own order, and no country in the request: the profile stays in the browser until the visitor chooses
  expect(await links.allTextContents()).toEqual(['Alpha SA', 'Charlie SL']);
  expect(asked.preferred).toEqual(['']);
  await expect(page.getByText(/This sends only the country code, ES, to our server/)).toBeVisible();
  // U1: the country goes to the server as `prefer`, which does the ordering; a browser can only re-sort the twenty it was given.
  await page.getByRole('button', { name: 'Put organisations from Spain first' }).click();
  await expect(page.getByText(/are listed first \(10 in this area\)/)).toBeVisible();
  await expect(links).toHaveCount(2);
  expect(await links.allTextContents()).toEqual(['Charlie SL', 'Alpha SA']);
  expect(asked.preferred).toEqual(['', 'ES']);
  await page.getByRole('button', { name: 'Show the largest organisations of all countries instead' }).click();
  await expect.poll(() => asked.preferred.length).toBe(3);
  expect(asked.preferred).toEqual(['', 'ES', '']);
  expect(asked.every((c) => c === '')).toBe(true);
});

test('a call that names no capability category says the list is the whole programme and offers the country first', async ({ page }) => {
  const wide = {
    ...PARTNERS, call: { id: '1', slug: '1-x', topic: 'EDF-EDIP-P-2027-FNLC-CPA-AMDS' },
    area: { kind: 'edf', label: 'all projects of the European Defence Fund', rule: 'All EDF projects read from the factsheets of the call results, 2021 onwards.', projects: 283, organisations: 1200, firstYear: 2021, lastYear: 2025, broaderThanCall: false },
  };
  await mockPartners(page, wide);
  await saveProfile(page, null);
  const href = await firstEdfCall(page);
  await visit(page, href, { title: /DefenceGate Hub/, h1: /.+/ });
  await page.getByRole('button', { name: 'Show organisations from earlier projects' }).click();
  await expect(page.getByText(/names no capability category, so this list is compared with the whole programme/)).toBeVisible();
  await expect(page.getByText(/Choose a country first/)).toBeVisible();
  // the country choice comes before the list, not after it
  const picker = page.getByLabel('Show organisations from');
  const first = page.getByRole('link', { name: 'Alpha SA' });
  expect((await picker.boundingBox())!.y).toBeLessThan((await first.boundingBox())!.y);
});

test('the home page names the three parts', async ({ page }) => {
  await visit(page, '/', { title: /DefenceGate Hub/, h1: /Win, partner, qualify\./ });
  // WP-117 (owner's option A, 25 Oct 2026): the "Three questions, three parts" block became the three question tiles
  await expect(page.getByRole('region', { name: 'Three questions' })).toBeVisible();
  for (const name of ['What is open?', 'Who is already in?', 'Can I take part?']) {
    await expect(page.getByRole('heading', { name, exact: true })).toBeVisible();
  }
  // WP-86: the third part leads to the one entry of the checks
  await expect(page.getByRole('region', { name: 'Three questions' }).getByRole('link', { name: /Check if my company qualifies/ })).toHaveAttribute('href', '/check');
});
