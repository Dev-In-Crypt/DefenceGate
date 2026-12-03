/**
 * The "what changed" feed as Atom 1.0 (RFC 4287). Pure and import-light: lib/atom.check.ts runs it on its own.
 *
 * Each entry is one notice on one UTC day (`Change.id`), so its `id` is stable for good: a reader never shows a
 * change twice, and `updated` is when we last observed that day's change. Titles, buyers, countries, dates and
 * statuses only, as everywhere else: no contact data and nothing about what is being bought beyond its title (and, for a
 * title that is only a reference, the official name of its main product code: lib/headings.ts).
 */
import { programmeNameOf } from './format';
import { callHeading, noticeHeading } from './headings';
import type { Change, FundingChange } from './types';

export interface AtomOptions {
  /** Site origin, no trailing slash: https://defencegatehub.com */
  origin: string;
  /** Path of the feed itself, with its query when it has one: /changes.atom?country=PL */
  selfPath: string;
  /** Path of the HTML page the feed mirrors: /changes?country=PL */
  pagePath: string;
  title: string;
  subtitle: string;
  /** Used for `updated` when there is no entry. */
  generatedAt: string;
  /** WP-100: the feed is paged (RFC 5005): the paths of its first, previous and next pages, where there are such. */
  first?: string;
  prev?: string;
  next?: string;
}

/** XML 1.0 forbids most control characters; a stray one in a title would make the whole feed unreadable. */
// eslint-disable-next-line no-control-regex
const ILLEGAL_XML = /[\u0000-\u0008\u000B\u000C\u000E-\u001F￾￿]/g;

export function xmlText(value: string): string {
  return value
    .replace(ILLEGAL_XML, '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

/** RFC 3339 in UTC, to the second: the one date form every reader parses. */
export function rfc3339(value: string): string {
  const t = new Date(value);
  return Number.isNaN(t.getTime()) ? '1970-01-01T00:00:00Z' : `${t.toISOString().slice(0, 19)}Z`;
}

/** A tag URI (RFC 4151) that stays the same whatever the site's URL becomes. */
export function tagId(origin: string, ...parts: string[]): string {
  let host = 'defencegatehub.com';
  try { host = new URL(origin).hostname; } catch { /* the default stands */ }
  return `tag:${host},2026:${parts.join(':')}`;
}

/**
 * The feed's subtitle. It promises the whole window; when the feed holds fewer entries than the window has (the cap
 * of the paged read), it says how many and that they are the newest, and nothing is said when it holds them all.
 */
/**
 * `funding` (WP-131: the subtitle said "the newest 400" while the first page held 403 entries): the funding-call entries the page carries
 * on top of the notice changes, said by their own count.
 */
export function feedSubtitle(windowDays: number, total: number, held: number, page?: { page: number; pages: number; size: number }, funding = 0): string {
  const base = `New defence and dual-use notices and amendments to their deadline, value, status or procedure, and new funding calls and moved funding dates, from the last ${windowDays} days. Our archive began in September 2026.`;
  const n = (v: number) => v.toLocaleString('en-GB');
  // WP-100: a page after the first says which entries it holds; the first page says how many there are and where the rest is
  if (page && page.page > 1) {
    const from = (page.page - 1) * page.size + 1;
    return `${base} Page ${n(page.page)} of ${n(page.pages)} of this feed: changes ${n(from)} to ${n(from + held - 1)} of ${n(total)}, newest first.`;
  }
  const calls = funding > 0 ? ` It also carries ${n(funding)} funding-call ${funding === 1 ? 'entry' : 'entries'}.` : '';
  if (held >= total) return `${base}${calls}`;
  const rest = page && page.pages > 1 ? ` The older ones are on the next pages of this feed (${n(page.size)} a page).` : '';
  return `${base} This feed holds the newest ${n(held)} of the ${n(total)} changes; the page lists them all.${rest}${calls}`;
}

function summary(c: Change): string {
  const t = c.tender;
  const where = t.country ? `${t.buyerName} (${t.country})` : t.buyerName;
  // WP-103: a new notice cancelled since says so (persona p04: "New" in the feed, "Cancelled" on the page)
  const since = t.statusNative === 'cancelled' ? ' Cancelled since.' : '';
  if (c.kind === 'new') return `New notice from ${where}.${since}`;
  if (c.kind === 'award') return `New award notice from ${where}.${since}`;
  const lines = c.changes.map((l) => `${l.label}: ${l.before ?? 'not stated'} to ${l.after ?? 'not stated'}`);
  return `Amended notice from ${where}. ${lines.join('. ')}.`;
}

export function entryTitle(c: Change): string {
  const head = c.kind === 'new' ? 'New' : c.kind === 'award' ? 'New award' : 'Amended';
  // WP-174 (A-3): "New: DAF_2026_000182" and titles in capitals said nothing (lib/headings.ts)
  return `${head}${c.kind !== 'amended' && c.tender.statusNative === 'cancelled' ? ' (cancelled since)' : ''}: ${noticeHeading(c.tender)}`;
}

/** Funding entries have their own kinds (`call-new`, `call-amended`), so a reader can tell them from notices. */
function fundingEntry(f: FundingChange, o: AtomOptions): string {
  const c = f.call;
  const lines = f.changes.map((l) => `${l.label}: ${l.before ?? 'not stated'} to ${l.after ?? 'not stated'}`);
  const text = f.kind === 'call-new' ? `New funding call: ${c.funder}, ${programmeNameOf(c)}.` : `Funding call from ${c.funder}, ${programmeNameOf(c)}. ${lines.join('. ')}.`;
  return [
    '  <entry>',
    `    <id>${xmlText(tagId(o.origin, 'change', f.id))}</id>`,
    `    <title>${xmlText(`${f.kind === 'call-new' ? 'New funding call' : 'Funding call, date moved'}: ${callHeading(c)}`)}</title>`,
    `    <link rel="alternate" type="text/html" href="${xmlText(`${o.origin}/funding/${c.slug}`)}"/>`,
    `    <updated>${rfc3339(f.detectedAt)}</updated>`,
    `    <category term="${f.kind}"/>`,
    `    <summary type="text">${xmlText(text)}</summary>`,
    '  </entry>',
  ].join('\n');
}

function changeEntry(c: Change, o: AtomOptions): string {
  const link = `${o.origin}/tenders/${c.tender.slug}`;
  return [
    '  <entry>',
    `    <id>${xmlText(tagId(o.origin, 'change', c.id))}</id>`,
    `    <title>${xmlText(entryTitle(c))}</title>`,
    `    <link rel="alternate" type="text/html" href="${xmlText(link)}"/>`,
    `    <updated>${rfc3339(c.detectedAt)}</updated>`,
    `    <category term="${c.kind}"/>`,
    `    <summary type="text">${xmlText(summary(c))}</summary>`,
    '  </entry>',
  ].join('\n');
}

export function buildAtom(changes: Change[], o: AtomOptions, funding: FundingChange[] = []): string {
  const stamps = [...changes.map((c) => c.detectedAt), ...funding.map((f) => f.detectedAt)];
  const updated = stamps.reduce((m, s) => (s > m ? s : m), '') || o.generatedAt;
  const self = `${o.origin}${o.selfPath}`;
  // WP-174 (A-2): one list, newest first, calls and notices together (the calls stood ahead of newer notices); ties keep
  // the order they came in
  const dated = [
    ...funding.map((f) => ({ at: f.detectedAt, xml: fundingEntry(f, o) })),
    ...changes.map((c) => ({ at: c.detectedAt, xml: changeEntry(c, o) })),
  ];
  const entries = dated.map((e, i) => ({ ...e, i }))
    .sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0) || a.i - b.i).map((e) => e.xml);
  return [
    '<?xml version="1.0" encoding="utf-8"?>',
    // WP-174 (F24): read as a list in a browser (public/feed.css); feed readers ignore it
    '<?xml-stylesheet type="text/css" href="/feed.css"?>',
    '<feed xmlns="http://www.w3.org/2005/Atom" xml:lang="en">',
    `  <id>${xmlText(tagId(o.origin, 'changes', o.selfPath.replace(/^\/changes\.atom\??/, '') || 'all'))}</id>`,
    `  <title>${xmlText(o.title)}</title>`,
    `  <subtitle>${xmlText(o.subtitle)}</subtitle>`,
    `  <updated>${rfc3339(updated)}</updated>`,
    `  <link rel="self" type="application/atom+xml" href="${xmlText(self)}"/>`,
    `  <link rel="alternate" type="text/html" href="${xmlText(`${o.origin}${o.pagePath}`)}"/>`,
    ...(['first', 'prev', 'next'] as const).filter((r) => o[r]).map((r) => `  <link rel="${r === 'prev' ? 'previous' : r}" type="application/atom+xml" href="${xmlText(`${o.origin}${o[r]}`)}"/>`),
    '  <author><name>DefenceGate Hub</name></author>',
    ...entries,
    '</feed>',
    '',
  ].join('\n');
}

/**
 * WP-174 (QA 16 Nov 2026, F24): the content type of a feed. A browser opening the feed (it asks for text/html first) gets it as
 * XML, which it draws with the feed's stylesheet (public/feed.css); as application/atom+xml Chrome shows it as plain text. A feed
 * reader asks for the feed types or anything and gets application/atom+xml. `vary` keeps a cache from mixing the two.
 */
export function feedHeaders(request: Request): Record<string, string> {
  const browser = /(^|[\s,])text\/html([;,\s]|$)/.test(request.headers.get('accept') ?? '');
  return { 'content-type': `${browser ? 'application/xml' : 'application/atom+xml'}; charset=utf-8`, vary: 'accept' };
}

/** A weak validator: the same entries and the same dates give the same tag. */
export function etagOf(body: string): string {
  // FNV-1a, 32 bit: not a security measure, only a change detector.
  let h = 0x811c9dc5;
  for (let i = 0; i < body.length; i += 1) {
    h ^= body.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return `"${h.toString(16)}-${body.length.toString(16)}"`;
}
