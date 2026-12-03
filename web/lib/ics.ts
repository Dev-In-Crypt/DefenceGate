/**
 * iCalendar (RFC 5545) text for /calendar.ics. Only public fields of a notice go in: title, buyer or funder,
 * country, source name, link, deadline. No contact data exists in our records and none is added.
 */
import type { CalendarEntry } from './calendar';
import { absoluteUrl } from './seo';
import { countryName } from './taxonomy';

/**
 * A ceiling, not a cut that happens: the API serves up to 3,000 open tenders and there are some 60 calls (WP-87; it was 500 and
 * the feed of 1,486 open tenders silently held the first 500). When it does cut, the calendar's description says so.
 */
export const ICS_MAX_EVENTS = 5000;
/** Said in the calendar file and on the page for a call with several cut-offs or continuous submission. */
export const ROLLING_NOTE = 'Continuous submission or several cut-offs: this is the next cut-off the source states (the last one when all have passed), and the call may stay open after it.';
/**
 * The EU Funding & Tenders Portal gives a day and no time (its reference data carries midnight UTC). The file stays an all-day event
 * and says what the call page says (WP-99, p05: the file named 17:00 Brussels time where the page says the source publishes no time):
 * no time from the source, and the call document may set an hour on that day.
 */
export const EU_CUT_OFF_NOTE = 'The source publishes a day and no time; the call document may set a cut-off hour on that day, so check it before then.';
const isEuPortal = (e: CalendarEntry) => /funding\s*(?:&|and)\s*tenders/i.test(e.sourceName);
const SUMMARY_MAX = 120;
const DESCRIPTION_MAX = 700;
const UID_DOMAIN = 'defencegatehub.com';
const EVENT_MINUTES = 30;
const encoder = new TextEncoder();

/** Lines are folded at 75 octets, never inside a UTF-8 sequence; a continuation line starts with one space. */
export function foldLine(line: string): string {
  if (encoder.encode(line).length <= 75) return line;
  const parts: string[] = [];
  let cur = '';
  let bytes = 0;
  let limit = 75;
  for (const ch of line) {
    const n = encoder.encode(ch).length;
    if (bytes + n > limit) { parts.push(cur); cur = ''; bytes = 0; limit = 74; }
    cur += ch;
    bytes += n;
  }
  parts.push(cur);
  return parts.join('\r\n ');
}

/** Plain text of a TEXT value: control characters out, length capped, then \ ; , and line breaks escaped. */
export function icsText(value: string, max: number): string {
  const clean = value.replace(/[\u0000-\u001f\u007f]+/g, ' ').replace(/\s+/g, ' ').trim();
  const chars = Array.from(clean);
  const capped = chars.length > max ? `${chars.slice(0, max - 1).join('').trimEnd()}…` : clean;
  return capped.replace(/\\/g, '\\\\').replace(/;/g, '\\;').replace(/,/g, '\\,');
}

const stamp = (d: Date) => d.toISOString().replace(/[-:]/g, '').replace(/\.\d{3}/, '');
const dateValue = (d: Date) => stamp(d).slice(0, 8);

function event(e: CalendarEntry, dtstamp: string): string[] {
  const start = new Date(e.deadline);
  const url = absoluteUrl(e.href);
  const kind = e.kind === 'tender' ? 'Tender' : 'Funding call';
  const opens = e.event === 'opens';
  // An opening and a call's planned deadline are their own events (own UID), so a calendar shows both and the
  // deadline keeps its UID when the call opens.
  const word = opens ? 'Opens' : e.planned ? 'Deadline, call not open yet' : e.rolling ? 'Cut-off' : 'Deadline';
  const description = [
    `${kind}: ${e.who}${e.country ? ` (${countryName(e.country)})` : ''}.`,
    opens ? `Planned opening ${e.when}. The source may move it.` : e.rolling ? `Cut-off ${e.when}.` : `Deadline ${e.when}.`,
    e.dateOnly && !opens ? (isEuPortal(e) && e.kind === 'funding' ? EU_CUT_OFF_NOTE : 'The source publishes a day and no time.') : null,
    e.planned && !opens ? 'The call has not opened: the date is the source’s plan.' : null,
    e.note,
    `Source: ${e.sourceName}.`,
    'The original notice is authoritative: check it at the source before you act.',
    url,
  ].filter(Boolean).join(' ');
  const lines = ['BEGIN:VEVENT', `UID:${e.key}@${UID_DOMAIN}`, `DTSTAMP:${dtstamp}`];
  if (e.dateOnly) {
    const next = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), start.getUTCDate() + 1));
    lines.push(`DTSTART;VALUE=DATE:${dateValue(start)}`, `DTEND;VALUE=DATE:${dateValue(next)}`);
  } else {
    lines.push(`DTSTART:${stamp(start)}`, `DTEND:${stamp(new Date(start.getTime() + EVENT_MINUTES * 60_000))}`);
  }
  lines.push(
    `SUMMARY:${icsText(`${word}: ${e.title}`, SUMMARY_MAX)}`,
    `DESCRIPTION:${icsText(description, DESCRIPTION_MAX)}`,
    `URL:${url}`,
    'TRANSP:TRANSPARENT',
    'END:VEVENT',
  );
  return lines;
}

/**
 * The calendar file, CRLF lines, at most ICS_MAX_EVENTS events in the order given. `tendersBeyond`: open tenders the API did not
 * send (past its 3,000). Either cut is said in the calendar's description, never left silent (WP-87).
 */
export function buildIcs(entries: CalendarEntry[], at: Date = new Date(), opts: {
  tendersBeyond?: number; longRunning?: number;
  /** WP-96: open tenders of the filters that state no deadline, never in a calendar: said in its description. */
  withoutDeadline?: number;
  /** WP-91: the calendar's own name and a sentence of its own (a funding search, one call); the defaults are the deadline calendar's. */
  name?: string; about?: string;
} = {}): string {
  const dtstamp = stamp(at);
  const cut = entries.length > ICS_MAX_EVENTS;
  const beyond = Math.max(0, opts.tendersBeyond ?? 0);
  const long = Math.max(0, opts.longRunning ?? 0);
  const note = [
    cut ? `This file holds the first ${ICS_MAX_EVENTS} of ${entries.length} events; narrow the address with filters (kind, country, cpv, from, to) for the rest.` : null,
    beyond > 0 ? `${beyond} open tenders with later deadlines are not in it; narrow it with filters or see the tenders list.` : null,
    // WP-90: no silent cut: a deadline over three years ahead (a framework or a dynamic purchasing system) is left off, and counted
    long > 0 ? `${long} open ${long === 1 ? 'tender has' : 'tenders have'} a deadline more than three years ahead (frameworks, dynamic purchasing systems) and ${long === 1 ? 'is' : 'are'} not in it; the tenders list has them.` : null,
    (opts.withoutDeadline ?? 0) > 0 ? `${opts.withoutDeadline} open ${opts.withoutDeadline === 1 ? 'tender states' : 'tenders state'} no deadline and ${opts.withoutDeadline === 1 ? 'is' : 'are'} not in it; the tenders list has them.` : null,
  ].filter(Boolean).join(' ');
  const lines = [
    'BEGIN:VCALENDAR',
    'VERSION:2.0',
    'PRODID:-//DefenceGate Hub//Deadline calendar//EN',
    'CALSCALE:GREGORIAN',
    'METHOD:PUBLISH',
    `X-WR-CALNAME:${icsText(opts.name ?? 'DefenceGate Hub deadlines', SUMMARY_MAX)}`,
    `X-WR-CALDESC:${icsText(`${opts.about ?? 'Deadlines of open defence tenders and funding calls, and the opening days of calls that have not opened, in UTC.'} The original notice is authoritative.${note ? ` ${note}` : ''}`, DESCRIPTION_MAX)}`,
    ...entries.slice(0, ICS_MAX_EVENTS).flatMap((e) => event(e, dtstamp)),
    'END:VCALENDAR',
  ];
  return `${lines.map(foldLine).join('\r\n')}\r\n`;
}
