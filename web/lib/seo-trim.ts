/**
 * Title and description limits of the metadata helper (WP-56, UX audit C5). A title is shown with the site template
 * ("%s · DefenceGate Hub", 18 characters) and search results show about 60 characters of it; a description about 160. A longer text is
 * cut at a word, never inside one, and ends in an ellipsis; one that fits is unchanged.
 * WP-178: the page's own part keeps the 46 characters it had under the name "DefenceGate" (suffix 14). Counting the 4 characters of
 * " Hub" would cut the home page, pricing and more ("Defence and dual-use tenders…"); a search result that runs short cuts the end,
 * the site's name, which it shows beside the result anyway. A full title is at most 64 characters.
 */
export const TITLE_TEMPLATE_SUFFIX = ' · DefenceGate Hub';
export const TITLE_MAX = 60 - (TITLE_TEMPLATE_SUFFIX.length - ' Hub'.length);
export const DESCRIPTION_MAX = 160;

export function trimAtWord(text: string, max: number): string {
  const t = text.trim();
  if (t.length <= max) return t;
  const room = t.slice(0, max - 1);
  // The cut falls on a space or a mark: the last word is whole. Otherwise it falls inside a word: that word goes.
  const at = /[\s,;:.)]/.test(t.charAt(max - 1)) ? room.length : room.search(/\s\S*$/);
  let head = (at > 0 ? room.slice(0, at) : room).replace(/[\s,;:.\-–(]+$/, '');
  // WP-139 (r8 audit: "Suministro de repuestos consumibles para…", "Commissariat a L Energie Atomique et Aux…"): a cut never
  // ends on a word that only leads into the next one; the phrase before it ends the title
  for (let m = /\s(\S+)$/.exec(head); m && LEAD_WORDS.test(m[1]); m = /\s(\S+)$/.exec(head)) {
    head = head.slice(0, m.index).replace(/[\s,;:.\-–(]+$/, '');
  }
  return `${head}…`;
}

/** Articles, prepositions and conjunctions of the notices' languages, and a lone letter ("L", "à"): never the last word of a cut. */
const LEAD_WORDS = /^(?:\p{L}|the|an|of|for|and|or|to|in|on|at|by|with|from|as|de|del|la|las|el|los|y|para|por|con|en|al|du|des|le|les|et|aux|au|pour|sur|der|die|das|und|für|von|zur|zum|mit|im|di|della|per|il|dla|oraz|na|do|da|dos|van|het|een|voor|och|för|af)$/iu;

/**
 * A text cut where a phrase ends, so the tab and the search snippet do not stop mid-phrase (WP-59, re-audit NEW-5): the last whole
 * sentence that fits, else the part before the last colon, semicolon, dash or bracket that fits, followed by `end` ("." for a
 * description). A head shorter than `min` says too little: the text is then cut at a word with an ellipsis (trimAtWord).
 */
export function trimAtPhrase(text: string, max: number, min: number, end = ''): string {
  const t = text.trim();
  if (t.length <= max) return t;
  const room = t.slice(0, max + 1);
  // WP-130: the dot of an abbreviation ends no sentence ("Akademia Marynarki Wojennej im. Bohaterów ..." was titled "... im.").
  const ends = [...room.matchAll(/[.?!](?= )/g)].map((m) => m.index ?? -1).filter((i) => room[i] !== '.' || !ABBREVIATION.test(room.slice(0, i)));
  const sentence = Math.max(-1, ...ends) + 1;
  if (sentence >= min) return t.slice(0, sentence);
  // A colon, semicolon or dash ends a phrase before a bracket does ("... supply: each requirement, who issues it (in ..."). A quoted
  // search after the mark ("Tenders, page 2: “drone ...”") is what the view is: it is cut at a word, not dropped.
  for (const marks of [/(?:: |; | – | — )(?!“)/g, / \(/g]) {
    const clause = Math.max(-1, ...[...t.matchAll(marks)].map((m) => m.index ?? -1).filter((i) => i + end.length <= max));
    if (clause >= min) return `${t.slice(0, clause).replace(/[\s,]+$/, '')}${end}`;
  }
  return trimAtWord(t, max);
}

/** The word before a dot that makes it an abbreviation: one letter ("S.A.", "J."), a legal form or a title of a name ("im.", "Ltd."). */
const ABBREVIATION = /(?:^|[\s(.])(?:\p{L}|im|ul|al|nr|no|st|sp|co|ltd|inc|corp|cie|dr|mr|mrs|ms|prof|ing|mgr|jr|sr|vs|e\.g|i\.e)$/iu;

/**
 * WP-130: a title of a subject and its reference ("Microwave tubes and equipment (40702-2026)"). The subject comes first: the reference
 * is added when both fit, and left out rather than cutting the subject ("Framework agreement for… (561204-2026)" lost what is bought).
 * Before, the subject was the TED place prefix and the reference was always cut away.
 */
export function titleWithRef(subject: string, ref: string | null | undefined): string {
  const s = subject.trim();
  const tail = ref?.trim() ? ` (${ref.trim()})` : '';
  // ponytail: two long subjects that start alike can still share a title; their addresses and descriptions differ
  return s.length + tail.length <= TITLE_MAX ? `${s}${tail}` : trimAtPhrase(s, TITLE_MAX, 12);
}
