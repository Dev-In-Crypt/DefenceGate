import type { Metadata } from 'next';
import Link from 'next/link';
import { buildMetadata } from '@/lib/seo';
import { ContentPage, ContentSection } from '@/components/dg/content-page';

export const revalidate = 3600;

export const metadata: Metadata = buildMetadata({
  title: 'Where the data runs',
  description: 'What DefenceGate Hub runs where: server, archive and backups, account mail, DNS, certificate, code and the language-model service. What is in the EU and what is not.',
  path: '/data/sovereignty',
});

/**
 * Read on 18 October 2026: the server's compose file and Caddyfile, the DNS and registry records, the certificate, and the pages' HTML.
 * WP-131 (25 October 2026): the language-model row (the fact sheets, from backend/dgate/networks.py) and the backup row (the dump of
 * 16 September, docs/DATA_PROTECTION.md) corrected from the code and the inventory.
 */
const CHECKED = '18 October 2026';
const CORRECTED = '25 October 2026';
// A-12 (QA 24 Nov 2026): the backup row said a plaintext dump stayed on the server; none does (checked that day)
const BACKUPS_CHECKED = '24 November 2026';

interface Row { what: string; who: string; where: string; eu: 'Yes' | 'No' | 'Not assessed'; note: string }

const RUNS_IN_THE_EU: Row[] = [
  {
    what: 'Server: the website, the API, the database and the collection jobs',
    who: 'Hetzner Online GmbH', where: 'Helsinki, Finland (the server’s address is registered to Hetzner in Helsinki)', eu: 'Yes',
    note: 'One virtual server. Visitors reach it through Cloudflare’s proxy (below).',
  },
  {
    what: 'Archive of source payloads, and database backups',
    who: 'Hetzner Online GmbH (a Storage Box)', where: 'Germany (the box’s address is in Hetzner’s German range; we have not asked Hetzner for the data centre)', eu: 'Yes',
    note: 'Database backups are encrypted before they leave the server; the key is not on the server. No unencrypted copy of the database is kept, on the server or on the box (checked on 24 November 2026). Production writes the archive to the Storage Box only.',
  },
  {
    // WP-143: privacy notice 1.7 (26 October 2026) names the mail processor; this page said it would be named later
    what: 'Account mail: confirmation and password links, password notices, alert digests',
    who: 'Brevo (Sendinblue SAS)', where: 'France (a French company; we have not asked it which data centres send the mail)', eu: 'Yes',
    note: 'It receives the address a mail goes to and the text of the mail, and sends it as our processor (privacy notice, section 5). Sign-in is not open yet, so it sends no account mail until then. It sees no page and no visitor of the site.',
  },
];

const OUTSIDE_THE_EU: Row[] = [
  {
    what: 'Domain registration, name service (DNS) and the proxy in front of the server',
    who: 'Cloudflare, Inc.', where: 'United States company; DNS answers come from its worldwide network', eu: 'No',
    note: 'Registrar, name service, and processor for network security and content delivery: all requests to the site pass through it (privacy notice, sections 2 and 4).',
  },
  {
    what: 'Certificate for https',
    who: 'Let’s Encrypt (Internet Security Research Group)', where: 'United States organisation', eu: 'No',
    note: 'The server asks it for a certificate for our domain name and renews it. It never sees a page or a visitor. The certificate in use on 18 October 2026 was issued by Let’s Encrypt.',
  },
  {
    what: 'Source code, and the tests run on every change',
    who: 'GitHub (Microsoft)', where: 'United States company', eu: 'No',
    note: 'The code is in a public repository, which is the origin of the server’s copy of it. The tests there run on invented data, not on ours. No visitor data is in the repository.',
  },
  {
    what: 'Reading public call documents and EDF project fact sheets',
    who: 'OpenAI', where: 'United States company', eu: 'No',
    note: 'For funding calls whose rules are written in a PDF, the text of that public document is sent to OpenAI’s API with a fixed question, to find who may apply. For the projects the European Defence Fund selected, the text of each published project fact sheet is sent the same way, to read which organisations are in its consortium; the fact sheet’s technical description is cut before it is sent. Each answer must quote the document, and a quote that is not found in the document is dropped. Sent: the text of public call documents (and of a topic’s published conditions), the text of public EDF project fact sheets, and our instructions. Not sent: visitor data, account data, profiles from the readiness check, or anything from the database other than the document. We ask that OpenAI does not store the request (the API’s store option is off). A monthly spending cap applies. This is the only language-model service our server is set up to use.',
  },
  {
    what: 'Operator alerts',
    who: 'Telegram', where: 'Not assessed', eu: 'Not assessed',
    note: 'A short text goes to the operator’s chat when a collection job fails or a backup is late. The texts describe jobs and sources, not visitors. We have not assessed where Telegram processes messages.',
  },
];

function Table({ rows }: { rows: Row[] }) {
  return (
    // One card per group, one row per service with a hairline between: no box inside the box.
    <ul className="m-0 flex list-none flex-col p-0">
      {rows.map((r) => (
        <li key={r.what} className="flex min-w-0 flex-col gap-2 border-t border-line py-4 first:border-t-0 first:pt-0 last:pb-0">
          <p className="m-0 text-body font-semibold">{r.what}</p>
          <dl className="m-0 grid gap-x-4 gap-y-1 text-small sm:grid-cols-[6rem_minmax(0,1fr)]">
            <dt className="text-label text-ink-muted sm:pt-0.5">Provider</dt><dd className="m-0">{r.who}</dd>
            <dt className="text-label text-ink-muted sm:pt-0.5">Where</dt><dd className="m-0">{r.where}</dd>
            <dt className="text-label text-ink-muted sm:pt-0.5">In the EU</dt><dd className="m-0 font-semibold">{r.eu}</dd>
          </dl>
          <p className="m-0 text-small text-ink-muted">{r.note}</p>
        </li>
      ))}
    </ul>
  );
}

export default function SovereigntyPage() {
  return (
    <ContentPage
      toc
      crumbs={[{ label: 'Home', href: '/' }, { label: 'Source status', href: '/data' }, { label: 'Where the data runs', href: '/data/sovereignty' }]}
      title="Where the data runs"
      lead={`What DefenceGate Hub runs where, as read on ${CHECKED} (the language-model row corrected on ${CORRECTED}, the mail row added on 26 October 2026, the backup row checked again on ${BACKUPS_CHECKED}). The site and its data are on servers in the EU. Some services we depend on are not: they are listed below, with what each one sees.`}
    >
      <ContentSection title="In the EU">
        <Table rows={RUNS_IN_THE_EU} />
      </ContentSection>

      <ContentSection title="Not in the EU, or not assessed">
        <Table rows={OUTSIDE_THE_EU} />
      </ContentSection>

      <ContentSection title="What your browser loads">
        <p className="m-0 text-body">
          The pages load their scripts, styles and fonts from our own server. The fonts are copied into the site when it is built; a visitor’s browser does not contact
          Google Fonts. The site sets no tracking cookies and loads no analytics, advertising or social-media code. Its content security policy only allows requests to our own address.
          We count page views by page, day and kind of referrer without an identifier (see the <Link href="/privacy" className="font-semibold">privacy notice</Link>).
        </p>
        <p className="m-0 text-body">
          We checked the home page and a call page: the HTML names no resource from another host. A call page links to the source’s own website; that is a link you choose to follow.
        </p>
        <p className="m-0 text-small text-ink-muted">At build time, on the server, the build tool downloads the fonts from Google and the code libraries from the npm registry. No visitor data is involved.</p>
      </ContentSection>

      <ContentSection title="What this does not say">
        <ul className="m-0 flex max-w-prose list-none flex-col gap-2 p-0 text-body">
          <li>It does not say that no US company is in the path: the services above are US companies, and the list says which do what.</li>
          <li>It does not say who can be compelled by which country’s law. A server in the EU run by an EU company is one fact; the law that applies to it is another, and we do not give legal advice.</li>
          <li>Account sign-in is not open yet, so no account mail goes through Brevo until it opens.</li>
          <li>Where the answer is “not assessed”, we have not checked it.</li>
        </ul>
      </ContentSection>
    </ContentPage>
  );
}
