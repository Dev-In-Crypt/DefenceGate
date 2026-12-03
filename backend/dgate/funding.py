"""The funding hub's API: the shape docs/design/API_CONTRACT.md fixes.

Separate from `/v1/calls`, which stays as it is: that is the data model's own view,
this is the page's. What differs is deliberate and decided with the owner on
12 October 2026:

  - amounts are never converted; a budget filter matches one currency at a time
  - a call that has not opened is `forthcoming`, not folded into open
  - the heading is English where the source publishes an English title, otherwise
    the source's own language, labelled; nothing is translated here
  - a call with no stated deadline has `deadline: null`
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from . import db, textsearch
from .config import settings
from .normalise import VALUE_NOT_READ_SOURCES, http_url, redact_emails
from .suppress import removed
from .ukraine import NO_FUNDING

router = APIRouter()


def get_conn():
    cfg = settings()
    with db.bounded_connect(cfg.api_dsn or cfg.dsn, cfg.api_connections, cfg.pool_wait_ms / 1000) as conn:
        yield conn


def known_params(request: Request) -> None:
    """A dependency that refuses a query parameter the endpoint does not take (422) instead of ignoring it:
    `/v1/changes?cpv=35` answered every change as if the code had been read (WP-87). The answer names the
    parameters the endpoint takes, never the one sent. (Here since WP-120, which put it on the funding, buyer and
    supplier lists too: `tenders` imports this module.)"""
    route = request.scope.get("route")
    if route is None or not hasattr(route, "dependant"):
        return
    names: set[str] = set()
    todo = [route.dependant]
    while todo:                          # the endpoint's own parameters and those of its dependencies
        d = todo.pop()
        names.update(p.alias for p in d.query_params)
        todo.extend(d.dependencies)
    if set(request.query_params) - names:
        raise HTTPException(422, "unknown query parameter; this endpoint takes: " + ", ".join(sorted(names)))


MAX_LIST_ITEMS = 20

CLOSING_SOON_DAYS = 30

# The design's programme chips. Every national source is NATIONAL; the programme's
# own name travels in `programmeName`. EDIDP, the predecessor of the defence fund,
# has no calls and sits under EDF.
EU_PROGRAMMES = {"EDF": "EDF", "EDIDP": "EDF", "EDIP": "EDIP",
                 "HORIZON": "HORIZON", "DIGITAL": "DIGITAL", "CEF2027": "CEF"}
# The chips a request may name (the label and the filter read the one table above), and
# the chip of a stored EU programme this table does not know yet: Horizon, the broadest.
PROGRAMME_CHIPS = {*EU_PROGRAMMES.values(), "NATIONAL", "EDIP-USI"}
FALLBACK_CHIP = "HORIZON"
REGIME_VALUES = {"defence": "defence", "dual-use": "dual_use", "dual_use": "dual_use"}
NATIONAL_PROGRAMME = re.compile(r"^[A-Z]{2}-")

# The language a national source writes in, by the funder country.
LANGUAGE_BY_COUNTRY = {"ES": "es", "PL": "pl", "FR": "fr", "SE": "sv", "FI": "fi",
                       "DE": "de", "IT": "it", "NL": "nl"}

# `eligibility_text` is the source's own words for these two only; the other
# connectors assemble it from structured fields, which are already in the rows.
SOURCE_TEXT_SOURCES = {"eu_portal", "se_vinnova"}

# A call whose source still says `open` after its stated deadline is not closed when it
# takes submissions continuously or in several cut-offs: the deadline held is a cut-off,
# not the end. The portal's own word `Open` decides, and the status turns `closed` the
# night the source says so (HORIZON-EIC-2026-STEP was served closed on 8 October 2026
# while the portal showed it open).
ROLLING_MODELS = "('continuous', 'rolling', 'multiple cut-off')"

# A call that has not opened (`forthcoming`) and whose deadline has passed never opens
# (7 of 32 "Opens soon" on 14 October 2026): it is closed here, in the one place the web, the
# API and the CSV read it from, not worked out again by each.
#
# A call the source still lists as `forthcoming` whose opening day has come and whose deadline
# is ahead is open (ux-funding F1, 16 October 2026: 9 calls, among them 3 EIC Pathfinder calls
# closing 28 October, sat in "Opens soon" and were missing from Open now, Closing soon, the
# calendar and the .ics). The dates decide; `sourceStatus` still carries the source's word.
# This one expression is the only place the rule lives: the list filters, the sort, the
# calendar, the .ics and the CSV all read `status` from it.
#
# WP-132 (round-7 funding audit): a call the source last called open or forthcoming that it has stopped listing is `unlisted`, its own
# status, not `closed` (the source did not say it closed): out of every open list and count, and its page says since when. The EU portal
# publishes its whole standing list each night; HORIZON-BRIDGING-2027-01-12 and -13 left it on 22 October and HORIZON-CL4-2027-01-MAT-
# PROD-50 on 8 October, and were still served open on 25 October. Two complete runs in a row without the call, not one: in the 30
# nightly runs before 25 October every call that dropped out stayed out (each rise of the count is a run's new calls), and one bad
# snapshot must not unlist a call.
#
# WP-173 (QA A-7, F33, 24 Nov 2026): held open past its cut-off only for ROLLING_GRACE_DAYS. EIC Accelerator 2026 (cut-off 4 Nov) and
# EIC STEP Scale Up 2026 (8 Oct) were still served Open on 24 Nov with no cut-off to come, beside their 2027 editions; the portal
# had published no later cut-off for either. A call with a later cut-off gets it as its deadline (eu_portal.with_stored_cut_offs).
ROLLING_GRACE_DAYS = 7
UNLISTED_AFTER_RUNS = 2
UNLISTED = f"(c.unlisted_runs >= {UNLISTED_AFTER_RUNS} AND c.status IN ('open', 'forthcoming'))"
EFFECTIVE_STATUS = f"""(CASE
    WHEN c.status IN ('open', 'forthcoming') AND c.deadline_at < now()
         AND (COALESCE(lower(c.conditions_raw->>'deadline_model'), '') NOT IN {ROLLING_MODELS}
              OR c.deadline_at < now() - interval '{ROLLING_GRACE_DAYS} days') THEN 'closed'
    WHEN {UNLISTED} THEN 'unlisted'
    WHEN c.status = 'forthcoming' AND c.opens_at <= (now() AT TIME ZONE 'UTC')::date
         AND c.deadline_at >= now() THEN 'open'
    WHEN c.status = 'evaluated' OR c.status IS NULL THEN 'closed'
    ELSE c.status END)"""


class Budget(BaseModel):
    amount: float
    currency: str


class DocumentBudget(BaseModel):
    """WP-167: the call document's own total where it differs from `budget` (the portal's figure, the voted EU budget), and how
    much of it the document says is the voted EU budget (null where it does not say)."""
    amount: float
    votedEu: float | None = None
    currency: str = "EUR"
    documentUrl: str


class Row(BaseModel):
    label: str
    value: str


class BudgetNote(BaseModel):
    """Why a call has no budget figure, from what we hold of it (`budget_note`). Never a number
    of our own: `perProject` is a ceiling the source states per project, not the call's budget."""
    reason: str
    short: str
    text: str
    perProject: Budget | None = None


class Document(BaseModel):
    label: str
    url: str


class SourceAttribution(BaseModel):
    sourceId: str
    sourceName: str
    url: str | None
    retrievedAt: datetime
    # When the source's collection run that holds this record last finished (tenders only):
    # `retrievedAt` is when the notice last CHANGED, this is when we last looked at the source.
    checkedAt: datetime | None = None
    # Tenders only: what `retrievedAt` is. `amendment`: the newest change we saw the source make to the
    # notice; `first_seen`: no change seen, it is when we first collected the notice. Null for a call.
    lastChangeKind: str | None = None
    licence: str
    attribution: str


# Stated by the source and not contradicted by anything else we hold, so the site says
# "source-stated, please verify" rather than hiding the row. Computed, never stored.
DEADLINE_HORIZON_DAYS = 3 * 365


def anomalies(deadline: datetime | None, published: date | datetime | None,
              *, now: datetime | None = None) -> list[str]:
    out: list[str] = []
    if deadline is None:
        return out
    if published is not None:
        day = published.date() if isinstance(published, datetime) else published
        if deadline.astimezone(timezone.utc).date() < day:
            out.append("deadline-before-publication")
    if deadline > (now or datetime.now(timezone.utc)) + timedelta(days=DEADLINE_HORIZON_DAYS):
        out.append("deadline-more-than-3y")
    return out


def is_rolling(cond: dict[str, Any] | None) -> bool:
    """The call's own `deadline_model` is one of ROLLING_MODELS (the SQL above, in
    Python): continuous, rolling or several cut-offs."""
    model = str((cond or {}).get("deadline_model") or "").strip().lower()
    return model in {m.strip("' ") for m in ROLLING_MODELS.strip("()").split(",")}


def _is_utc_midnight(value: Any) -> bool:
    """A deadline stored before `deadline_precision` existed: the EU portal's date-only
    stamps are exactly 00:00:00 UTC, which no real closing time is."""
    return (isinstance(value, datetime) and value.tzinfo is not None
            and value.astimezone(timezone.utc).time() == time(0, 0))


class FundingCall(BaseModel):
    id: str
    slug: str
    programme: str
    programmeName: str
    # The body that pays: the issuing body of a national call, otherwise the Commission, which
    # runs the portal the EU calls come from (ux-funding F6). Never a guess from the title.
    funder: str
    callId: str | None
    topicId: str
    title: str
    titleLanguage: str
    originalTitle: str | None
    originalLanguage: str | None
    regime: str
    funderCountry: str
    issuer: str | None
    # open, forthcoming, closed, or (WP-132) unlisted: the source stopped listing a call it last called open or forthcoming
    # (EFFECTIVE_STATUS); `lastSeenAt` is the last time it listed it
    status: str
    # What the source itself says (`forthcoming`, `open`, `closed`...). It differs from `status`
    # when the dates settle it: an opening day that has passed makes a forthcoming call open.
    sourceStatus: str | None = None
    openingDate: datetime | None
    deadline: datetime | None
    deadlineIsDate: bool = False
    # The call takes submissions continuously or in several cut-offs: `deadline` is the
    # latest cut-off, and an open call past it is open, not closed.
    rolling: bool = False
    anomalies: list[str] = []
    budget: Budget | None
    budgetScope: str | None
    # Set only when `budget` is null: why there is none (the source gives none, the portal states 0...).
    budgetNote: BudgetNote | None = None
    documentBudget: DocumentBudget | None = None
    actionType: str | None
    fundingRate: str | None
    scope: list[str]
    eligibility: list[Row]
    # Financial support to third parties (cascade funding): true or false where a source we hold
    # says so, null where nothing does (dgate/cascade.py). Null is "not determined", not "no".
    cascade: bool | None = None
    # Open to Ukrainian participants: true or false where a source we hold says so, null where nothing
    # does (dgate/ukraine.py). Null is "unknown", not "no".
    openToUkraine: bool | None = None
    # WP-145: the call document says Ukrainian entities cannot receive funding under this call (an EDIP call; the sentence is the
    # detail's `ukraineBasis.evidence`). False where it does not say so.
    ukraineNoFunding: bool = False
    # WP-91: `companies` (a company can take part), `public` (only public bodies may apply), null where nothing we hold says.
    whoMayApply: str | None = None
    # WP-109: whether a university or a research organisation may apply (null: nothing we hold says)
    researchMayApply: bool | None = None
    # WP-92: true where the call's own eligibility facts say it is reserved for SMEs (dgate/who_apply.py); null otherwise.
    smeOnly: bool | None = None
    publishedAt: datetime | None
    firstSeenAt: datetime
    lastSeenAt: datetime
    source: SourceAttribution


class EligibilityFact(BaseModel):
    """One fact read from the call document. Only a fact whose quote was found in the document's
    text is served (`verified`), so `quote` is always the document's own sentence."""
    value: Any
    note: str | None = None
    quote: str
    confidence: float
    # Where it was read: `call_document`, `general` (work programme annexes), `topic`, or (WP-93) `programme`: the EIC work
    # programme read for this topic, the scheme's own call text. An agency page's rule (WP-93) has an empty quote: its text is not served.
    scope: str = "call_document"


class EligibilitySource(BaseModel):
    """A place where some of the call's rules are written: its call document, the work programme's
    general annexes, or the topic's own conditions text. `extractedAt` is null when not read yet."""
    scope: str
    label: str
    url: str | None
    extractedAt: datetime | None


class CallEligibility(BaseModel):
    # The call document the facts were read from, and when. Read by a language model; the
    # document is authoritative. Without a call document the facts come from the work programme's
    # general annexes and the topic's own text: `basis` is then `work_programme`, and every fact
    # says which of the two it is (`scope`) and carries a note saying so.
    documentUrl: str | None
    extractedAt: datetime
    basis: str = "call_document"
    sources: list[EligibilitySource] = []
    facts: dict[str, EligibilityFact]


class CascadeBasis(BaseModel):
    reason: str
    evidence: str | None


class WhoLimit(BaseModel):
    # WP-137 (who_apply.limits_of): `established` (where an applicant must be established) or `control` (entities controlled from
    # elsewhere are excluded), with the call's own sentence and its note
    kind: str
    quote: str
    note: str


class FundingCallDetail(FundingCall):
    conditionsText: str | None = None
    # WP-92: what the call funds, at most three sentences of the topic description's Objective / Expected outcome that
    # pass the commercial filter (dgate/topic_summary.py). Null when none does: the page links the official text instead.
    fundsSummary: str | None = None
    # Who may apply, in the source's own words where it gives them (the eligible-countries and
    # other-eligibility sections of its conditions) and from its structured fields (applicants of
    # a national call). Empty when the source gives nothing: the page then points at the call text.
    whoCanApply: list[Row] = []
    # The official documents the source links from the call (call document, application forms...).
    documents: list[Document] = []
    # What the call document says about who may apply (null when it has not been read).
    documentEligibility: CallEligibility | None = None
    # `read`: facts are served; `not_read`: the places the rules are written are known and none has
    # been read yet (`eligibilitySources`); `no_source`: the portal lists nothing we can read.
    eligibilityState: str = "no_source"
    eligibilitySources: list[EligibilitySource] = []
    # How `cascade` was decided and the sentence it rests on (null when it is not determined).
    cascadeBasis: CascadeBasis | None = None
    # The area earlier projects are compared in for partner suggestions (dgate/partners.py), from the topic
    # code alone; null when the call has none (Digital Europe, CEF, national calls). No database read.
    partnerArea: str | None = None
    # How `openToUkraine` was decided and the sentence it rests on (null when the call has no flag yet).
    ukraineBasis: CascadeBasis | None = None
    # The regime the call is under and its headline conditions, with the source of each (dgate/rules_apply.py).
    rulesApply: dict[str, Any] | None = None
    # WP-132: the scope rule no longer takes the call (WP-109, `call.out_of_scope`): left out of the lists and the sitemap; its page
    # says it is outside DefenceGate Hub's scope and is not indexed.
    outOfScope: bool = False
    # WP-173 (QA C-1, C-9): every deadline the portal lists for the topic, earliest first, where it lists more than one: the stages of a
    # two-stage call, the cut-offs of a multiple cut-off call (its `deadlineModel`, `deadlineModel` below). Days (YYYY-MM-DD, as the
    # portal states them: a day, no time). Empty otherwise.
    cutOffs: list[str] = []
    deadlineModel: str | None = None
    # WP-137: the call's own limits beside "Companies can take part" (Art. 22.5 of the Horizon Europe Regulation, a control restriction):
    # who_apply.limits_of on the served facts; empty when the call states none
    whoMayApplyLimits: list[WhoLimit] = []


def serves_meta() -> bool:
    """A dependency that is True for an HTTP request. The account code calls the list
    functions directly, as a role that may not read `ingest_run`; it gets the Depends
    object instead, which is not True, and the lists then skip `meta`."""
    return True


class ListMeta(BaseModel):
    # When the newest successful or partial collection run of the list's sources finished
    # (UTC): the freshness of the data, not of the response. Null before any run.
    updatedAt: datetime | None = None
    # WP-87: the source whose run that was, so a page names it ("Tender data: latest run of TED").
    updatedBy: str | None = None


class SearchInfo(BaseModel):
    # The words searched (folded), and the synonyms searched as well: "also searched: ...".
    terms: list[str]
    alsoSearched: list[str]


class FundingPage(BaseModel):
    items: list[FundingCall]
    total: int
    page: int
    pageSize: int
    meta: ListMeta = ListMeta()
    search: SearchInfo | None = None
    # Calls with cascade funding among those that match every filter but this one (the filter bar's count).
    cascadeTotal: int | None = None
    # Calls open to Ukrainian participants among those that match every filter but this one.
    ukraineTotal: int | None = None
    # WP-145b: calls whose document says Ukrainian entities cannot receive funding, among those that match every filter but this one.
    uaNoFundingTotal: int | None = None


class SourceHealth(BaseModel):
    id: str
    name: str
    country: str | None
    type: str
    url: str | None
    lastRunAt: datetime | None
    status: str
    records: int
    coverage: float | None
    licence: str
    attribution: str
    # What we hold of this source: how many records, and the span of their publication
    # dates (stats.source_spans). Null where the source gives no publication date.
    heldFrom: date | None = None
    heldTo: date | None = None
    heldCount: int | None = None
    # Of a tender source: how many of the held notices state an estimated value (a placeholder
    # amount does not count). Null for a grant source.
    valueStatedCount: int | None = None
    # Of a tender source: false when our connector never reads an estimated value from its notices
    # (`normalise.VALUE_NOT_READ_SOURCES`), so a missing value is not the buyer's doing. Null for a grant source.
    valueRead: bool | None = None
    # Of a tender source: the usual notices per month (median) and the months, as
    # `YYYY-MM`, well below it (stats.month_gaps). Null where it was not worked out.
    monthlyMedian: int | None = None
    gapMonths: list[str] | None = None
    # How often the source is collected (`source.update_freq`: daily, monthly, one-off, on demand), after how
    # many hours a run counts as late for that rhythm (null: it has none, a one-off load is not late), and
    # whether the last run is later than that. A monthly source is not stale after three days (WP-52, T16).
    updateFreq: str | None = None
    staleAfterHours: int | None = None
    stale: bool | None = None
    # Why a run that is not `ok` is not, in a fixed sentence (never the run's own error text), and its kind:
    # `below_minimum`, `stale_feed`, `unreadable`, `quarantined`, `failed`, `other`. A run can be `partial` with
    # the expected minimum met: the minimum measures how much arrived, not whether all of it could be used (T18).
    statusReason: str | None = None
    statusReasonKind: str | None = None
    # WP-114: since when the runs have said the same (`refused`: the first run of the unbroken row that was refused), null
    # for any other kind
    statusReasonSince: datetime | None = None


class ControlAlert(BaseModel):
    """WP-114: a data check (ops/controls.py) in alert, in a fixed sentence: the owner looks at /data, not at /v1/health."""
    control: str
    since: datetime | None = None
    checkedAt: datetime
    message: str


class Health(BaseModel):
    generatedAt: datetime
    sources: list[SourceHealth]
    alerts: list[ControlAlert] = []


# ----------------------------------------------------------------- mapping

# WP-175 (D-18): Greek and Cyrillic letters in Latin for an address, which kept only the id of a Greek or Bulgarian buyer
# ("/buyers/12345" beside "/buyers/196-bundesamt-fur-..."). One letter or two per letter, by the usual romanisations (ELOT 743
# without its digraph rules, the Bulgarian Streamlined System); for the address only, never for a name or a match.
_SLUG_LETTERS = str.maketrans({
    **dict(zip("αβγδεζηθικλμνξοπρσςτυφχψω", ["a", "v", "g", "d", "e", "z", "i", "th", "i", "k", "l", "m", "n", "x", "o", "p",
                                              "r", "s", "s", "t", "y", "f", "ch", "ps", "o"], strict=True)),
    **dict(zip("абвгдежзийклмнопрстуфхцчшщъьюяєіїґђјљњћџёыэ",
               ["a", "b", "v", "g", "d", "e", "zh", "z", "i", "y", "k", "l", "m", "n", "o", "p", "r", "s", "t", "u", "f", "h",
                "ts", "ch", "sh", "sht", "a", "", "yu", "ya", "ye", "i", "yi", "g", "dj", "j", "lj", "nj", "c", "dz", "e", "y",
                "e"], strict=True)),
})


def slugify(text: str) -> str:
    # The Cyrillic letters NFKD would split (й into и and a breve) are taken first; then accents go (Greek tonos too)
    s = unicodedata.normalize("NFC", text.lower()).translate(str.maketrans({"й": "y", "ё": "e", "ї": "yi"}))
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    folded = s.replace("ου", "ou").translate(_SLUG_LETTERS)
    folded = folded.encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")


def make_slug(call_id: int, title: str) -> str:
    words = slugify(title)[:60].strip("-")
    return f"{call_id}-{words}" if words else str(call_id)


def programme_of(code: str, topic_code: str | None = None) -> str:
    """The design's programme chip for a stored programme code. With the topic code (WP-91): the portal files the
    EDIP calls under the EDF, and the topic code tells them apart (`regime.regime_of`), so an EDF-EDIP-USI- topic is
    `EDIP-USI` and an EDF-EDIP-P- topic `EDIP`, never `EDF` (UX audit 6: the list said EDF where /regulation says no
    EDF call is open to Ukraine)."""
    if NATIONAL_PROGRAMME.match(code):
        return "NATIONAL"
    if code == "EDF" and topic_code:
        from .regime import regime_of

        regime = regime_of(code, topic_code)
        if regime is not None and regime.code in ("EDIP", "EDIP-USI"):
            return regime.code
    return EU_PROGRAMMES.get(code, FALLBACK_CHIP)


# The same reading in SQL, for the programme filter: the topic prefixes of `regime.regime_of`.
_USI_SQL = "(p.code = 'EDF' AND upper(COALESCE(c.topic_code, '')) LIKE 'EDF-EDIP-USI-%%')"
_EDIP_SQL = ("(p.code = 'EDIP' OR (p.code = 'EDF' AND (upper(COALESCE(c.topic_code, '')) LIKE 'EDF-EDIP-P-%%' "
             f"OR {_USI_SQL[1:-1]})))")

# Who may apply (WP-91, UX audit 6), from what the rules and the stored call data state, as one SQL expression that the
# list, the card and the filter all read: `public` where the readiness rules say only public bodies may apply (the EDIP
# actions of common procurement, support for SEAPs and preparation of projects of common interest: rules EDIP-CPA-APPLICANT,
# EDIP-SEAP-APPLICANT, EDIP-PREP-APPLICANT, the tokens of `regime.action_of`); `companies` where a company can take part: a
# call of the defence fund or EDIP (their recipients are legal entities, public or private: rules EDF-LEGAL-ENTITY,
# EDIP-LEGAL-ENTITY, USI-LEGAL-ENTITY), a topic the EU portal flags for SMEs, a Polish call whose applicant types name an SME,
# a micro or a large enterprise, a Spanish call whose beneficiary types name companies or SMEs; null where nothing we hold says.
# WP-132: a Horizon Europe call whose own facts say nothing either way takes the work programme's general annexes ("Any legal
# entity ... is eligible to participate"), read for the call: who_apply.decide, so it is in `who_may_apply_doc` with its sentence.
# WP-92: the call's own eligibility facts come first (`call.who_may_apply_doc`, set by dgate/who_apply.py from the call
# document or the topic's own conditions); the programme rules below only where those facts say nothing.
_T = "('-' || upper(COALESCE(c.topic_code, '')) || '-')"
WHO_MAY_APPLY = f"""COALESCE(c.who_may_apply_doc, CASE
    WHEN p.code IN ('EDF', 'EDIP') AND {_T} LIKE '%%-EDIP-%%' AND (
         {_T} LIKE '%%-CPA-%%' OR ({_T} LIKE '%%-SA-%%' AND {_T} LIKE '%%-SEAP-%%')
         OR ({_T} LIKE '%%-CSA-%%' AND {_T} LIKE '%%-PREP-%%')) THEN 'public'
    WHEN p.code IN ('EDF', 'EDIDP', 'EDIP') THEN 'companies'
    WHEN c.conditions_raw->>'for_smes' = 'true' THEN 'companies'
    WHEN p.code = 'PL-NCBR' AND jsonb_typeof(c.conditions_raw->'applicant_types') = 'array'
         AND c.conditions_raw->'applicant_types' ?| array['sme', 'micro', 'large_enterprise'] THEN 'companies'
    WHEN p.code = 'ES-BDNS' AND (c.conditions_raw->>'beneficiary_types') ~* '(empresa|pyme|aut[oó]nom)' THEN 'companies'
    END)"""
WHO_VALUES = ("companies", "public")
# WP-109: a call the scope rule no longer takes (migration 0121, ops/wp109_scope.py) is left out of every list and count
IN_SCOPE = "NOT c.suppressed AND NOT c.out_of_scope"
# WP-109 (p09): may a university or a research organisation apply? The call's own facts first (`research_may_apply_doc`, who_apply.py
# `research_of`); else the programme's rule: EDF and Horizon Europe calls are open to legal entities, research bodies among them, except
# the actions only public buyers or designated bodies may apply to; else unknown (NULL), and the filter leaves the call out.
RESEARCH_MAY_APPLY = f"""COALESCE(c.research_may_apply_doc, CASE
    WHEN {WHO_MAY_APPLY} IN ('public', 'designated') THEN false
    WHEN p.code IN ('EDF', 'EDIDP', 'HORIZON') THEN true
    END)"""


def _day(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, time(0, 0), tzinfo=timezone.utc)
    return None


def _money(amount: Any, currency: str | None) -> str:
    return f"{currency or 'EUR'} {float(amount):,.0f}"


# The Polish register's applicant codes, said the way an applicant would say them.
APPLICANT_LABELS = {"sme": "SME", "micro": "Micro-enterprise", "ngo": "NGO",
                    "large_enterprise": "Large enterprise", "research_unit": "Research unit",
                    "public_institution": "Public institution", "university": "University",
                    "consortium": "Consortium"}


def _nice(value: str) -> str:
    return APPLICANT_LABELS.get(value) or value.replace("_", " ").strip().capitalize()


def _iso_day(value: Any) -> str | None:
    return str(value)[:10] if value else None


def eligibility_rows(programme_code: str, cond: dict[str, Any], row: dict[str, Any]) -> list[dict[str, str]]:
    """Label/value rows from what the connector structured. Never prose."""
    out: list[dict[str, str]] = []

    def add(label: str, value: Any) -> None:
        if value in (None, "", [], {}):
            return
        if isinstance(value, list):
            value = ", ".join(str(v).strip() for v in value if v)
        out.append({"label": label, "value": str(value).strip()})

    if not NATIONAL_PROGRAMME.match(programme_code):
        # WP-109 (p09, EIC STEP): an equity-only action (HORIZON-EIC-EQU) makes investments, not grants: named from its type of action
        equity = bool(re.search(r"\bequity\b", str(row.get("type_of_action") or ""), re.I))
        award, amount = ("investments", "Investment per company") if equity else ("grants", "Contribution per grant")
        add(f"Expected number of {award}", cond.get("expected_grants"))
        low, high = cond.get("min_contribution"), cond.get("max_contribution")
        if low is not None and high is not None and low != high:
            add(amount, f"{_money(low, 'EUR')} to {_money(high, 'EUR')}")
        elif high is not None or low is not None:
            add(amount, _money(high if high is not None else low, "EUR"))
        if cond.get("for_smes"):
            add("SME-focused", "Yes")
        add("Deadline model", _nice(str(cond["deadline_model"])) if cond.get("deadline_model") else None)
        # WP-132: the call's verified facts first (who_apply.consortium_of, with where they were read): the topic text's "at least 2
        # Border or Coast Guard Authorities from at least 2 Member States" is a rule on some partners, not the consortium's size
        size, states = row.get("min_consortium_size"), row.get("min_member_states")
        if row.get("consortium_rule"):
            add("Minimum consortium", row["consortium_rule"])
        elif size or states:
            parts = []
            if size:
                parts.append(f"{size} legal entities")
            if states:
                parts.append(f"from {states} Member States")
            add("Minimum consortium", " ".join(parts) + " (the topic's conditions)")
    elif programme_code == "PL-NCBR":
        add("Applicants", [_nice(v) for v in cond.get("applicant_types") or []])
        add("Source of funding", [_nice(v) for v in cond.get("sources_of_funding") or []])
        add("Programme type", [v.upper() if len(v) <= 3 else _nice(v) for v in cond.get("programme_types") or []])
    elif programme_code == "SE-VINNOVA":
        add("Programme", cond.get("programme"))
        add("Decision expected", _iso_day(cond.get("decision_expected")))
        start_a, start_b = _iso_day(cond.get("project_start_earliest")), _iso_day(cond.get("project_start_latest"))
        both = start_a and start_b and start_a != start_b
        add("Project start", f"{start_a} to {start_b}" if both else start_a or start_b)
        add("Project ends at the latest", _iso_day(cond.get("project_end_latest")))
    elif programme_code == "FR-AID":
        if cond.get("max_aid_eur_per_project"):
            add("Maximum aid per project", _money(cond["max_aid_eur_per_project"], "EUR"))
    elif programme_code == "ES-BDNS":
        add("Beneficiaries", [str(v).strip() for v in cond.get("beneficiary_types") or []])
        add("Regions", [str(v).strip() for v in cond.get("regions") or []])
        add("Instruments", [str(v).strip() for v in cond.get("instruments") or []])
        add("Call type", cond.get("call_type"))
        add("Regulation", cond.get("regulation"))
    return out


def scope_keywords(programme_code: str, cond: dict[str, Any]) -> list[str]:
    if not NATIONAL_PROGRAMME.match(programme_code):
        return [str(t) for t in cond.get("tags") or [] if isinstance(t, str)][:12]
    if programme_code == "PL-NCBR":
        return [_nice(v) for v in cond.get("thematic_areas") or []]
    if programme_code == "ES-BDNS":
        return [s["name"].strip() for s in cond.get("sectors") or [] if isinstance(s, dict) and s.get("name")]
    return []


# WP-173 (QA C-9, A-7): the EIC schemes by the word in their topic code. The portal titles the yearly editions alike ("EIC STEP Scale Up"
# for 2026 and 2027, both listed), titles a topic by its stage alone ("Short proposal", EIC Accelerator 2027) or by its code
# ("HORIZON-EIC-2027-PATHFINDEROPEN-two-stage"); the heading names the scheme and the edition's year.
_EIC_CODE = re.compile(r"^HORIZON-EIC-(20\d\d)-([A-Z]+)")
EIC_SCHEMES = {"ACCELERATOR": "EIC Accelerator", "PATHFINDEROPEN": "EIC Pathfinder Open",
               "PATHFINDERCHALLENGES": "EIC Pathfinder Challenges", "TRANSITION": "EIC Transition",
               "STEP": "EIC STEP", "DEFENCE": "EIC STEP Defence"}


def edition_title(title: str, topic_code: str | None) -> str:
    """An EIC topic's title that tells its edition apart (EIC_SCHEMES); any other title unchanged."""
    code = (topic_code or "").upper()
    m = _EIC_CODE.match(code)
    bare = title.strip().upper() == code
    if not m or (not bare and re.search(r"(?<!\d)20\d\d(?!\d)", title)):
        return title
    year, scheme = m.group(1), EIC_SCHEMES.get(m.group(2))
    if scheme is None:
        return f"{title} {year}"
    if bare:
        return f"{scheme} {year}" + (" (two-stage)" if "TWO-STAGE" in code else "")
    if scheme.lower() not in title.lower() and not title.lower().startswith(scheme.lower().split()[0] + " "):
        return f"{scheme} {year}: {title}"
    return f"{title} {year}"


def titles(programme_code: str, country: str | None, title: str,
           cond: dict[str, Any], topic_code: str | None = None) -> tuple[str, str, str | None, str | None]:
    """(heading, its language, other title, its language)."""
    if not NATIONAL_PROGRAMME.match(programme_code):
        return edition_title(title, topic_code), "en", None, None
    national = LANGUAGE_BY_COUNTRY.get(country or "", "en")
    original = cond.get("title_sv") if programme_code == "SE-VINNOVA" else None
    if original and original.strip() != title.strip():
        # the connector took the English title the source publishes
        return title, "en", original.strip(), national
    return title, national, None, None


# The body behind an EU programme's calls: the portal they are read from is the Commission's
# (sources/eu_portal.py, "Operator: European Commission (SEDIA)").
EU_FUNDER = "European Commission"


def programme_name_of(chip: str, stored: str) -> str:
    """WP-137 (round-8 data audit fund-8): the name of the programme the call is labelled with. The portal files the EDIP and the Ukraine
    Support Instrument calls under the EDF, so the programme row's name is "European Defence Fund" for them; the chip (`programme_of`)
    is EDIP or EDIP-USI, and the name follows it (`regime.EDIP`, `regime.USI`; web/lib/taxonomy.ts PROGRAMMES)."""
    from .regime import EDIP, USI

    return {"EDIP": EDIP.name, "EDIP-USI": USI.name}.get(chip, stored)


def funder_of(programme_code: str, issuer: str | None, programme_name: str) -> str:
    """Who pays, from the call's own fields: the issuing body where the source names one, the
    programme for a national call without one, otherwise the Commission."""
    if issuer and issuer.strip():
        return issuer.strip()
    return programme_name if NATIONAL_PROGRAMME.match(programme_code) else EU_FUNDER


# The two sections of an EU call's conditions that answer "who can apply". The source writes
# them as numbered headings ("2. Eligible countries", "3. Other eligibility conditions"); the
# text has been flattened by then (`sources.eu_portal.conditions_text`), so a section runs to
# the next numbered heading.
_NEXT_HEADING = r"(?=\s\d[a-c]?\.\s+[A-Z]|\Z)"
_WHO_SECTIONS = (
    ("Eligible countries", re.compile(
        r"(?:^|\s)2\.\s+(?i:eligible\s+countries)\s+(.*?)" + _NEXT_HEADING, re.S)),
    ("Other eligibility conditions", re.compile(
        r"(?:^|\s)3\.\s+(?i:other\s+eligib\w+\s+conditions)\s+(.*?)" + _NEXT_HEADING, re.S)),
)
# The labels of a national call's structured fields that say who may apply.
WHO_LABELS = ("Applicants", "Beneficiaries")
MAX_DOCUMENTS = 12


def who_can_apply(conditions_text: str | None, terms: list[dict[str, str]]) -> list[dict[str, str]]:
    """Label/value rows answering "who can apply", only from what the source states. A section is
    served whole: it was cut at 700 characters until WP-56, which hid the end of a country list
    behind an ellipsis (UX audit T20); the page shortens what it shows and offers the rest."""
    out = [dict(r) for r in terms if r["label"] in WHO_LABELS]
    for label, pattern in _WHO_SECTIONS:
        m = pattern.search(conditions_text or "")
        if not m:
            continue
        value = re.sub(r"\s+([.,;:])", lambda g: g.group(1), re.sub(r"\s+", " ", m.group(1))).strip()
        if len(value) < 3:
            continue
        out.append({"label": label, "value": value[0].upper() + value[1:]})
    return out


def documents_of(cond: dict[str, Any]) -> list[dict[str, str]]:
    """The documents the source links from the call, as the connector stored them."""
    out: list[dict[str, str]] = []
    for d in cond.get("documents") or []:
        if not isinstance(d, dict):
            continue
        url = http_url(d.get("url"))
        label = str(d.get("label") or "").strip()
        if url and url.startswith("https://") and label:
            out.append({"label": redact_emails(label[:120]), "url": url})
    return out[:MAX_DOCUMENTS]


def _year_total(line: dict[str, Any]) -> float:
    total = 0.0
    for amount in (line.get("budgetYearMap") or {}).values():
        try:
            total += float(amount)
        except (TypeError, ValueError):
            continue
    return total


def budget_note(programme_code: str, cond: dict[str, Any]) -> dict[str, Any]:
    """The reason a call without a budget has none, as far as the data we hold says. Only the
    source's own statements are used: the EU portal's stored budget line (a 0 or an empty map
    is the portal's word, not ours), Vinnova's register having no budget field (the connector
    reads none; `sources/vinnova.py`), the French agency's per-project ceiling where the page
    states one. No figure is estimated or read from prose here."""
    docs = " ".join(str(d.get("label") or "") for d in cond.get("documents") or [] if isinstance(d, dict)).lower()
    where = " It is linked under Documents." if "work programme" in docs else ""
    if not NATIONAL_PROGRAMME.match(programme_code):
        line = cond.get("budget_line")
        if isinstance(line, dict) and line and "budgetYearMap" in line:
            if _year_total(line) == 0 and line.get("budgetYearMap"):
                # WP-87: a 0 is no amount; the card says so in plain words, the page says what the portal states
                return {"reason": "portal_zero", "short": "Amount not stated",
                        "text": "The portal's topic data states a budget of 0 for this topic. That is not a budget: "
                                "the programme's work programme is where the amount is set." + where}
            return {"reason": "portal_empty", "short": "The portal gives no figure for this topic",
                    "text": "The portal's budget table for this topic is empty. The programme's work programme "
                            "is where to look for the amount." + where}
        return {"reason": "portal_no_line", "short": "The portal gives no figure for this topic",
                "text": "The portal's budget table has no line for this topic, so we hold no figure for it." + where}
    if programme_code == "SE-VINNOVA":
        return {"reason": "source_no_field", "short": "Vinnova publishes no budget field",
                "text": "Vinnova's call register has no budget field. Amounts, where there are any, are in the call "
                        "text or the call document, and are usually limits per project, not a total for the call."}
    if programme_code == "FR-AID":
        per = cond.get("max_aid_eur_per_project")
        out: dict[str, Any] = {"reason": "source_no_total", "short": "No total stated by the agency",
                               "text": "The agency's page for this call states no total budget."}
        if per:
            out["perProject"] = {"amount": float(per), "currency": "EUR"}
            out["text"] += " It states a ceiling for each project."
        return out
    return {"reason": "source_none", "short": "The source states no budget",
            "text": "The source states no budget for this call."}


def document_budget_of(r: dict[str, Any]) -> dict[str, Any] | None:
    """WP-167: the call document's total next to the portal's figure, only where the two measure the same thing and differ: the
    document says the portal's figure is its voted EU budget part, or the portal's figure is the call's own (not one topic's)."""
    doc, budget = r.get("document_budget"), r.get("budget")
    if not doc or budget is None or (r.get("currency") or "EUR") != "EUR" or not http_url(doc.get("url")):
        return None
    portal = float(budget)
    if doc["total"] == portal or (doc.get("voted") != portal and r.get("budget_scope") != "call"):
        return None
    return {"amount": float(doc["total"]), "votedEu": float(doc["voted"]) if doc.get("voted") is not None else None,
            "currency": "EUR", "documentUrl": http_url(doc["url"])}


def to_call(r: dict[str, Any], *, detail: bool = False) -> dict[str, Any]:
    from .api import _attribution  # api includes this router, so import it late

    cond = r.get("conditions_raw") or {}
    prog = r["programme_code"]
    heading, lang, original, original_lang = titles(prog, r.get("country"), r["title"], cond, r.get("topic_code"))
    status = r["effective_status"]
    out = {
        "id": str(r["id"]),
        "slug": make_slug(r["id"], r["title"]),
        "programme": programme_of(prog, r.get("topic_code")),
        "programmeName": programme_name_of(programme_of(prog, r.get("topic_code")), r["programme_name"]),
        "funder": redact_emails(funder_of(prog, r.get("issuer"), r["programme_name"])),
        "callId": r.get("call_identifier"),
        "topicId": source_id_of(r.get("topic_code") or r["native_id"]),
        "title": redact_emails(heading),
        "titleLanguage": lang,
        "originalTitle": redact_emails(original),
        "originalLanguage": original_lang,
        "regime": "dual-use" if r["regime"] == "dual_use" else r["regime"],
        "funderCountry": r.get("country") or "EU",
        "issuer": redact_emails(r.get("issuer")),
        "status": status,
        "sourceStatus": r.get("status"),
        "openingDate": _day(r.get("opens_at")),
        "deadline": r.get("deadline_at"),
        # The source gave a day and no time: print the date only. Stored as the end of
        # that day, so the instant is never shown as if the source had stated it.
        "deadlineIsDate": bool(r.get("deadline_at")) and (
            r.get("deadline_precision") == "date" or _is_utc_midnight(r.get("deadline_at"))),
        "rolling": is_rolling(cond),
        "anomalies": anomalies(r.get("deadline_at"), r.get("published_at")),
        "budget": ({"amount": float(r["budget"]), "currency": r["currency"] or "EUR"}
                   if r.get("budget") is not None else None),
        "budgetScope": r.get("budget_scope"),
        "budgetNote": budget_note(prog, cond) if r.get("budget") is None else None,
        "documentBudget": document_budget_of(r),
        # WP-173 (QA C-13): NCBR's programme type codes ("eu") are no action type; Terms says them as "Programme type"
        "actionType": None if prog == "PL-NCBR" else r.get("type_of_action"),
        "fundingRate": None,
        "scope": scope_keywords(prog, cond),
        "eligibility": redact_emails(eligibility_rows(prog, cond, r)),
        "cascade": r.get("cascade"),
        "openToUkraine": r.get("open_to_ukraine"),
        # WP-145: the call document says Ukrainian entities cannot receive funding under this call (ukraine.no_funding_sentence)
        "ukraineNoFunding": r.get("open_to_ukraine_reason") == NO_FUNDING,
        "whoMayApply": r.get("who_may_apply"),
        "researchMayApply": r.get("research_may_apply"),
        "smeOnly": True if r.get("sme_only") is True else None,
        "publishedAt": _day(r.get("published_at")),
        "firstSeenAt": r["first_seen_at"],
        "lastSeenAt": r["last_seen_at"],
        "source": {
            "sourceId": r["source_code"],
            "sourceName": r["source_name"],
            "url": http_url(r.get("source_url")),
            "retrievedAt": r["last_seen_at"],
            "licence": r["source_licence"] or "",
            "attribution": _attribution(r),
        },
    }
    if detail:
        # The source's own words are served only where it is on the list AND its
        # licence row says commercial reuse is allowed. NULL is "unknown", which is
        # not a yes: setting the flag withdraws the text without a deploy.
        may_serve = r["source_code"] in SOURCE_TEXT_SOURCES and r.get("source_commercial_ok") is True
        text = r.get("eligibility_text") if may_serve else None
        out["conditionsText"] = redact_emails(text.strip()) if text and text.strip() else None
        summary = r.get("funds_summary") if may_serve else None
        if not summary and prog == "FR-AID" and r.get("source_commercial_ok") is True:
            # WP-109 (p05: Cyber Defense Factory, RAPID "no description"): the agency's own summary of the call (its page's lead,
            # Licence Ouverte 2.0), stored by the connector; a description of the offer, not of any system
            summary = (cond.get("summary") or "").strip() or None
        out["fundsSummary"] = redact_emails(summary) if summary else None
        out["whoCanApply"] = redact_emails(who_can_apply(out["conditionsText"], out["eligibility"]))
        out["documents"] = documents_of(cond) if may_serve else []
        out["cutOffs"] = cut_offs(cond)
        out["deadlineModel"] = (str(cond.get("deadline_model") or "").strip().lower() or None) if out["cutOffs"] else None
    return out


def source_id_of(value: str) -> str:
    """WP-173 (QA C-13): the source's key as an ID: NCBR's key is its page path ("/web/ncbr/feng0101-ip01-00426-sciezka-smart-..."), shown
    by its last part."""
    return value.rstrip("/").rsplit("/", 1)[-1] if value.startswith("/") else value


def cut_offs(cond: dict[str, Any]) -> list[str]:
    """The days the topic's stored budget line lists as deadlines (`FundingCallDetail.cutOffs`), when it lists more than one."""
    line = cond.get("budget_line")
    days: set[str] = set()
    for value in (line.get("deadlineDates") or []) if isinstance(line, dict) else []:
        try:
            days.add(datetime.fromtimestamp(int(value) / 1000, timezone.utc).date().isoformat())
        except (TypeError, ValueError, OSError):
            continue
    return sorted(days) if len(days) > 1 else []


SELECT = f"""
    SELECT c.*, {EFFECTIVE_STATUS} AS effective_status, {WHO_MAY_APPLY} AS who_may_apply, {RESEARCH_MAY_APPLY} AS research_may_apply,
           p.code AS programme_code, p.name AS programme_name,
           s.code AS source_code, s.name AS source_name, s.licence AS source_licence,
           s.attribution AS source_attribution, s.commercial_ok AS source_commercial_ok
      FROM call c
      JOIN programme p ON p.id = c.programme_id
      LEFT JOIN source s ON s.id = c.source_id
"""


# What the word search reads of a call (WP-91, UX audit 6: "software", "autonomy", "SME" found nothing): the title, the issuer,
# the Swedish title, and the topic words the source states (the EU portal's tags, the Polish register's thematic areas, the
# Spanish sectors), and the word SME where the EU portal flags the topic for SMEs. Identifiers are searched by their start.
SEARCH_TEXT = """SELECT c.id,
           concat_ws(' ', c.title, c.issuer, c.conditions_raw->>'title_sv', c.conditions_raw->>'tags',
                     c.conditions_raw->>'thematic_areas',
                     CASE WHEN jsonb_typeof(c.conditions_raw->'sectors') = 'array'
                          THEN jsonb_path_query_array(c.conditions_raw->'sectors', '$[*].name')::text END,
                     CASE WHEN c.conditions_raw->>'for_smes' = 'true' THEN 'SME' END) AS text,
           concat_ws(' ', c.topic_code, c.call_identifier) AS codes
      FROM call c WHERE NOT c.suppressed"""


def _like(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _csv(value: str | None) -> list[str]:
    items = [v.strip() for v in (value or "").split(",") if v.strip()]
    if len(items) > MAX_LIST_ITEMS or any(len(i) > 32 or "\x00" in i for i in items):
        raise HTTPException(422, "too many or too long values in a list parameter")
    return items


# --------------------------------------------------------------- endpoints

@router.get("/v1/funding", response_model=FundingPage, dependencies=[Depends(known_params)])
def list_funding(
    q: str | None = Query(None, max_length=100),
    programme: str | None = Query(None, max_length=200),
    regime: str | None = Query(None, max_length=100),
    country: str | None = Query(None, max_length=200),
    # WP-109 (p09): `open-forthcoming`, the calls one can apply to now or soon, in one list
    status: str = Query("open", pattern="^(open|forthcoming|open-forthcoming|closing-soon|closed|all)$"),
    from_: date | None = Query(None, alias="from"),
    to: date | None = None,
    min_: float | None = Query(None, alias="min", ge=0, le=1e13),
    max_: float | None = Query(None, alias="max", ge=0, le=1e13),
    currency: str | None = Query(None, pattern="^[A-Za-z]{3}$"),
    # Soonest first, except on a closed list: its soonest is the oldest, so the newest leads (F13).
    sort: str | None = Query(None, pattern="^(deadline-asc|deadline-desc|budget-desc)$"),
    # Only `true` is a filter: calls that have cascade funding (financial support to third parties).
    cascade: str | None = Query(None, pattern="^true$"),
    # Only `true` is a filter: calls the flag says are open to Ukrainian participants (unknown is not included).
    ukraine: str | None = Query(None, pattern="^true$"),
    # WP-145: only `true` is a filter: calls whose document says Ukrainian entities cannot receive funding under them.
    uaNoFunding: str | None = Query(None, pattern="^true$"),
    # WP-91: who may apply, as `whoMayApply` states it: `companies` or `public` (a call nothing we hold speaks for is in neither).
    who: str | None = Query(None, pattern="^(companies|public|research)$"),
    page: int = Query(1, ge=1, le=1000),
    pageSize: int = Query(10, ge=1, le=500),
    conn=Depends(get_conn),
    with_meta=Depends(serves_meta),
):
    where: list[str] = [IN_SCOPE]
    params: list[Any] = []

    if status == "open-forthcoming":
        where.append(f"{EFFECTIVE_STATUS} IN ('open', 'forthcoming')")
    elif status == "closing-soon":
        where.append(f"{EFFECTIVE_STATUS} = 'open' AND c.deadline_at >= now() "
                     f"AND c.deadline_at <= now() + interval '{CLOSING_SOON_DAYS} days'")
    elif status != "all":
        where.append(f"{EFFECTIVE_STATUS} = %s")
        params.append(status)

    search = None
    if q and q.replace("\x00", "").strip():
        # Word search over the call texts, in Python (textsearch.py): the SQL then takes the ids.
        # WP-110: with the product words of the tender search ("cybersécurité" found no ECCC cyber call)
        query = textsearch.parse(q.replace("\x00", ""), products=True)
        hits = [r["id"] for r in conn.execute(SEARCH_TEXT).fetchall()
                if query is not None and query.matches(r["text"], r["codes"])]
        where.append("c.id = ANY(%s)")
        params.append(hits)
        search = {"terms": query.terms if query else [], "alsoSearched": query.also if query else []}

    wanted = [c.upper() for c in _csv(programme)]
    unknown = sorted(set(wanted) - PROGRAMME_CHIPS)
    if unknown:
        # A value that matches nothing used to add no clause and return every call
        # (audit M11): a typo read as "all programmes".
        raise HTTPException(422, f"programme: unknown value {unknown[0][:20]!r}; "
                                 f"use {', '.join(sorted(PROGRAMME_CHIPS))}")
    if wanted:
        clauses: list[str] = []
        # EDIP: the programme's own code and the EDIP topics the portal files under the EDF (the Ukraine Support Instrument
        # is part of EDIP); EDIP-USI: those topics only. EDF stays every call the portal files under it (the chip "EDF and EDIP").
        stored = [code for code, chip in EU_PROGRAMMES.items() if chip in wanted and chip != "EDIP"]
        if "EDIP" in wanted:
            clauses.append(_EDIP_SQL)
        if "EDIP-USI" in wanted:
            clauses.append(_USI_SQL)
        if stored:
            clauses.append("p.code = ANY(%s)")
            params.append(stored)
        if FALLBACK_CHIP in wanted:
            # The programmes the label table maps to nothing are labelled Horizon, so
            # they are found by it: the label and the filter cannot disagree.
            clauses.append("(p.code <> ALL(%s) AND p.code !~ '^[A-Z]{2}-')")
            params.append(list(EU_PROGRAMMES))
        if "NATIONAL" in wanted:
            clauses.append("p.code ~ '^[A-Z]{2}-'")
        if clauses:
            where.append("(" + " OR ".join(clauses) + ")")

    asked = [r.lower() for r in _csv(regime)]
    bad = sorted(set(asked) - set(REGIME_VALUES))
    if bad:
        raise HTTPException(422, f"regime: unknown value {bad[0][:20]!r}; use defence, dual-use")
    regimes = sorted({REGIME_VALUES[r] for r in asked})
    if regimes:
        where.append("c.regime = ANY(%s)")
        params.append(regimes)

    countries = [c.upper() for c in _csv(country)]
    if countries:
        where.append("COALESCE(c.country, 'EU') = ANY(%s)")
        params.append(countries)

    # called as a plain function (accounts.run_search) a parameter left out is its Query object, not a value
    if isinstance(who, str) and who in WHO_VALUES:
        where.append(f"{WHO_MAY_APPLY} = %s")
        params.append(who)
    elif who == "research":
        where.append(f"{RESEARCH_MAY_APPLY} IS TRUE")

    if from_:
        where.append("c.deadline_at >= %s")
        params.append(datetime.combine(from_, time(0, 0), tzinfo=timezone.utc))
    if to:
        # The whole of the day in UTC (QA M15), as tenders.py reads `to`.
        where.append("c.deadline_at <= %s")
        params.append(datetime.combine(to, time.max, tzinfo=timezone.utc))

    cur = (currency or "EUR").upper()
    if min_ is not None or max_ is not None or currency:
        # An amount is only comparable with another in the same currency, so the range selects that
        # currency and says nothing about the others. A currency alone selects the calls that state
        # a budget in it; without one a range is read in EUR.
        where.append("c.currency = %s AND c.budget IS NOT NULL")
        params.append(cur)
        if min_ is not None:
            where.append("c.budget >= %s")
            params.append(min_)
        if max_ is not None:
            where.append("c.budget <= %s")
            params.append(max_)

    # The counts the filter bar shows: each is the number of calls that match every other filter, this one included
    # as "yes" (cascade funding; open to Ukrainian participants), so the two counts follow each other's choice.
    def count_with(*extra: str, args: tuple = ()) -> int:
        return conn.execute(f"SELECT count(*) AS n FROM ({SELECT} WHERE {' AND '.join([*where, *extra])}) c",
                            [*params, *args]).fetchone()["n"]

    cascade_clause = ["c.cascade IS TRUE"] if cascade == "true" else []
    ukraine_clause = ["c.open_to_ukraine IS TRUE"] if ukraine == "true" else []
    # WP-145b: the calls whose document refuses funding to Ukrainian entities, with the two other choices applied; the
    # filter bar offers this choice only when it can find one (none does on 26 Oct 2026).
    ua_no_funding_total = count_with(*cascade_clause, *ukraine_clause, "c.open_to_ukraine_reason = %s", args=(NO_FUNDING,))
    if uaNoFunding == "true":
        where.append("c.open_to_ukraine_reason = %s")
        params.append(NO_FUNDING)
    cascade_total = count_with(*ukraine_clause, "c.cascade IS TRUE")
    ukraine_total = count_with(*cascade_clause, "c.open_to_ukraine IS TRUE")
    where.extend([*cascade_clause, *ukraine_clause])

    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = conn.execute(
        f"SELECT count(*) AS n FROM ({SELECT}{clause}) c", params).fetchone()["n"]

    # An open call held open past its cut-off (continuous, several cut-offs) sorts after
    # the ones with a deadline still to come, not first because its date is oldest.
    # WP-87: the default order (no sort asked for) lists the defence calls first and the dual-use ones after them, each
    # part in its own deadline order; the site heads the second part "Dual-use calls". A sort asked for is honoured
    # as it is. The total is the same list's.
    defence_first = sort is None
    sort = sort or ("deadline-desc" if status == "closed" else "deadline-asc")
    closed_last = (f"({EFFECTIVE_STATUS} = 'closed') ASC, "
                   f"({EFFECTIVE_STATUS} = 'open' AND c.deadline_at < now()) ASC")
    if defence_first:
        closed_last = f"(c.regime = 'dual_use') ASC, {closed_last}"
    if sort == "budget-desc":
        # The chosen currency first, largest first; then the amounts in other currencies, each currency
        # on its own and largest first within it (never compared across currencies: nothing is
        # converted); then the calls without a budget. Ties fall back to the deadline (WP-56, T24).
        order = (f"{closed_last}, (c.currency = %s AND c.budget IS NOT NULL) DESC, "
                 "CASE WHEN c.currency = %s THEN c.budget END DESC NULLS LAST, "
                 "(c.budget IS NULL) ASC, c.currency ASC NULLS LAST, c.budget DESC NULLS LAST, "
                 "c.deadline_at ASC NULLS LAST, c.id")
        order_params = [cur, cur]
    elif sort == "deadline-desc":
        order = f"{closed_last}, c.deadline_at IS NULL, c.deadline_at DESC, c.id"
        order_params = []
    else:
        order = f"{closed_last}, c.deadline_at IS NULL, c.deadline_at ASC, c.id"
        order_params = []

    rows = conn.execute(
        f"{SELECT}{clause} ORDER BY {order} LIMIT %s OFFSET %s",
        params + order_params + [pageSize, (page - 1) * pageSize]).fetchall()
    from .stats import list_meta  # stats imports tenders, which imports this module

    return {"items": [to_call(r) for r in rows], "total": total,
            "page": page, "pageSize": pageSize, "search": search, "cascadeTotal": cascade_total,
            "ukraineTotal": ukraine_total, "uaNoFundingTotal": ua_no_funding_total,
            "meta": list_meta(conn, "grant") if with_meta is True else {}}


@router.get("/v1/funding/slugs")
def funding_slugs(conn=Depends(get_conn)):
    # WP-132: a call outside the scope rule (WP-109) is no page to index: out of the sitemap, as it is out of the lists
    rows = conn.execute("SELECT c.id, c.title, c.last_seen_at FROM call c "
                        "WHERE NOT c.suppressed AND NOT c.out_of_scope ORDER BY c.id").fetchall()
    return [{"slug": make_slug(r["id"], r["title"]), "updatedAt": r["last_seen_at"]} for r in rows]


@router.get("/v1/funding/{slug}", response_model=FundingCallDetail)
def get_funding(slug: str, conn=Depends(get_conn)):
    m = re.match(r"^([0-9]{1,9})(?:-|$)", slug, re.ASCII)
    if not m:
        raise HTTPException(404, "no such call")
    row = conn.execute(SELECT + " WHERE c.id = %s", (int(m.group(1)),)).fetchone()
    if not row:
        raise HTTPException(404, "no such call")
    if row["suppressed"]:
        raise removed()
    out = to_call(row, detail=True)
    out["outOfScope"] = bool(row.get("out_of_scope"))
    from .partners import area_label  # partners imports this module

    out["partnerArea"] = area_label(row.get("topic_code"))
    if row["source_code"] in SOURCE_TEXT_SOURCES and row.get("source_commercial_ok") is True:
        read = eligibility_of(conn, row)
        out["documentEligibility"] = read["documentEligibility"]
        out["eligibilityState"] = read["state"]
        if read["documentEligibility"]:
            from . import who_apply

            out["whoMayApplyLimits"] = redact_emails(who_apply.limits_of(read["documentEligibility"]["facts"]))
        out["eligibilitySources"] = read["sources"]
    else:
        # WP-93 (finding 6): an agency's page whose text is not served may still state a rule; the facts come without its words
        from . import eligibility

        page = eligibility.page_rules(row.get("conditions_raw"), http_url(row.get("source_url")))
        if page:
            out["documentEligibility"] = {"documentUrl": page["sources"][0]["url"], "extractedAt": page["sources"][0]["extractedAt"] or row["last_seen_at"],
                                          "basis": page["basis"], "sources": page["sources"], "facts": page["facts"]}
            out["eligibilityState"] = "read"
            out["eligibilitySources"] = page["sources"]
    if row.get("cascade_reason") and row["cascade_reason"] != "not_stated":
        out["cascadeBasis"] = {"reason": row["cascade_reason"], "evidence": redact_emails(row.get("cascade_evidence"))}
    if row.get("open_to_ukraine_reason"):
        out["ukraineBasis"] = {"reason": row["open_to_ukraine_reason"], "evidence": redact_emails(row.get("open_to_ukraine_evidence"))}
    out["rulesApply"] = _rules_apply(conn, row)
    return out


def _rules_apply(conn, row: dict[str, Any]) -> dict[str, Any] | None:
    """The "rules that apply" block (rules_apply.py). The readiness rules may not be loaded yet (a fresh
    database): the block then names the regime and says no rules are encoded, it never fails the page."""
    from . import rules_apply
    from .readiness.api import content

    try:
        rules = content(conn)
    except HTTPException:
        rules = None
    return rules_apply.build(rules, row["programme_code"], row.get("topic_code"))


def eligibility_of(conn, row: dict[str, Any]) -> dict[str, Any]:
    """What is known of the call's eligibility rules (`eligibility.read_many`), in the shape the
    detail serves: the verified facts, from the call document or, without one, from the work
    programme's general annexes and the topic's own text; or the honest state that none was read."""
    from . import eligibility

    got = eligibility.read_many(
        conn, [(row["id"], row.get("conditions_raw") or {}, row.get("eligibility_text"), row.get("topic_code"),
                row.get("type_of_action"))])[row["id"]]
    read_at = [s["extractedAt"] for s in got["sources"] if s["extractedAt"]]
    doc = None
    if got["facts"]:
        doc = {"documentUrl": next((s["url"] for s in got["sources"] if s["url"] and s["extractedAt"]), None),
               "extractedAt": max(read_at), "basis": got["basis"], "sources": got["sources"],
               "facts": got["facts"]}
    return {"state": got["state"], "sources": got["sources"], "documentEligibility": doc}


# After how long a run is late, by the rhythm the source is collected in. Daily: the site's three days (a
# missed weekend). Monthly: the month, and ten days for the run that is late or runs again after a failure.
STALE_AFTER_HOURS_BY_FREQ = {"daily": 3 * 24, "monthly": 40 * 24}
RUN_REASONS = {
    "below_minimum": "The run fetched fewer records than the minimum expected from this source.",
    "stale_feed": "The source's live feed had published nothing new for longer than expected when the run ended.",
    "quarantined": "Some records were set aside for review and are not shown.",
    "failed": "The last run did not finish.",
    "interrupted": "The last run was cut off by a restart of the service; it is run again when the service starts.",
    "other": "The run finished with a problem; the records it did read are kept.",
}
_UNREADABLE = re.compile(r"^(\d{1,6}) (\w+) could not be read$")
_REFUSED = re.compile(re.escape(db.REFUSED_TEXT) + r"(\d{3})\)")


def run_reason(status: str | None, fetched: int, floor: int | None,
               message: str | None) -> tuple[str | None, str | None]:
    """(kind, sentence) for a run that is not `success`. The sentence is chosen here, from the kind: the
    run's own message is an exception text and stays in the table."""
    text = (message or "").strip()
    # WP-114: the two causes a reader must be told in their own words: the source refuses us (pl_ezam, 24 October 2026:
    # 403 to every request, and /data said only "fewer records than the minimum"), and a run a restart cut off.
    if status in ("failed", "partial") and (m := _REFUSED.search(text)):
        return "refused", f"The source refuses access (HTTP {m.group(1)}); no new records arrive from it until it lets us in again."
    if status == "failed" and text.startswith(db.INTERRUPTED_TEXT):
        return "interrupted", RUN_REASONS["interrupted"]
    if status == "failed":
        return "failed", RUN_REASONS["failed"]
    if status != "partial":
        return None, None
    if floor and fetched < floor:
        return "below_minimum", RUN_REASONS["below_minimum"]
    if text.startswith("live feed stale"):
        return "stale_feed", RUN_REASONS["stale_feed"]
    m = _UNREADABLE.match(text)
    if m:
        # Runs store "1 factsheets could not be read"; the sentence says "1 factsheet".
        n, noun = m.group(1), m.group(2)
        if n == "1" and noun.endswith("s"):
            noun = noun[:-1]
        return "unreadable", f"{n} {noun} could not be read; the rest of the run is kept."
    if "quarantined" in text:
        return "quarantined", RUN_REASONS["quarantined"]
    return "other", RUN_REASONS["other"]


def run_signals(conn, now: datetime | None = None) -> dict[str, dict[str, Any]]:
    """WP-114, per source code, from its finished runs of the last 30 days, newest first:
      - `refusedSince`: the start of the unbroken row of newest runs whose message says the source refused access.
        WP-119: the row goes on back over the runs before it that fetched nothing and did not succeed, as the refusal
        began before the runs said so (pl_ezam: refused from 24 October 06:45, the last success 23 October 10:27, the
        message written only from 25 October 06:51, when the check was deployed)
      - `zeroRuns`: how many newest runs in a row fetched nothing although the source has a minimum (a floor)
      - `zeroDay`: every run of the last 24 hours (one at least) was such a run
    (pl_ezam on 24 October 2026: eight runs, every one 0 records, health "ok" and the stale flag 72 hours away)."""
    now = now or datetime.now(timezone.utc)
    rows = conn.execute(
        """SELECT s.code, r.started_at, r.finished_at, r.records_fetched, r.expected_min, r.error_message, r.status
             FROM ingest_run r JOIN source s ON s.id = r.source_id
            WHERE r.finished_at IS NOT NULL AND r.started_at > %s
            ORDER BY s.code, r.started_at DESC""", (now - timedelta(days=30),)).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        sig = out.setdefault(r["code"], {"refusedSince": None, "zeroRuns": 0, "zeroDay": None,
                                         "_refusing": True, "_zero": True})
        empty = (r["expected_min"] or 0) > 0 and not r["records_fetched"]
        if sig["_refusing"] and (_REFUSED.search(r["error_message"] or "")
                                 or (sig["refusedSince"] and not r["records_fetched"] and r["status"] != "success")):
            sig["refusedSince"] = r["started_at"]
        else:
            sig["_refusing"] = False
        if sig["_zero"] and empty:
            sig["zeroRuns"] += 1
        else:
            sig["_zero"] = False
        if r["finished_at"] > now - timedelta(hours=24):
            sig["zeroDay"] = empty if sig["zeroDay"] is None else sig["zeroDay"] and empty
    return {code: {"refusedSince": s["refusedSince"], "zeroRuns": s["zeroRuns"], "zeroDay": bool(s["zeroDay"])}
            for code, s in out.items()}


CONTROL_MESSAGES = {
    "placsp_links": "Spanish data check in alert: too many notices of the Spanish procurement platform have no publication "
                    "date, or too many Spanish TED notices are not linked to their copy on that platform.",
    "atlas_zenodo": "Polish Atlas data check in alert: the published dataset changed since it was last checked.",
}


def control_alerts(conn) -> list[dict[str, Any]]:
    """WP-114: the data checks in alert, each in a fixed sentence (the detail stays on /v1/health)."""
    return [{"control": r["control"], "since": r["alert_since"], "checkedAt": r["checked_at"],
             "message": CONTROL_MESSAGES.get(r["control"], f"Data check {r['control']} in alert.")}
            for r in conn.execute("SELECT control, alert_since, checked_at FROM control_check "
                                  "WHERE status = 'alert' ORDER BY control").fetchall()]


@router.get("/v1/sources", response_model=Health)
def list_sources(conn=Depends(get_conn)):
    from .api import _attribution  # api includes this router, so import it late
    from .stats import cached_source_spans

    spans = cached_source_spans(conn)
    rows = conn.execute(
        """SELECT DISTINCT ON (s.code)
                  s.code, s.name, s.country, s.kind, s.base_url, s.licence, s.attribution,
                  s.update_freq, r.status, r.finished_at, r.records_fetched, r.expected_min,
                  r.error_message
             FROM source s
             LEFT JOIN ingest_run r ON r.source_id = s.id AND r.finished_at IS NOT NULL
            WHERE s.active
            ORDER BY s.code, r.started_at DESC NULLS LAST""").fetchall()
    sources = []
    now = datetime.now(timezone.utc)
    signals = run_signals(conn, now)
    for r in rows:
        floor, fetched = r["expected_min"], r["records_fetched"] or 0
        freq = (r["update_freq"] or "").strip().lower()
        after = STALE_AFTER_HOURS_BY_FREQ.get(freq)
        kind, reason = run_reason(r["status"], fetched, floor, r["error_message"])
        sig = signals.get(r["code"], {})
        since = sig.get("refusedSince") if kind == "refused" else None
        if since is not None:
            reason = f"{reason} Refused since {since.astimezone(timezone.utc):%d %b %Y %H:%M} UTC."
        sources.append({
            "updateFreq": r["update_freq"], "staleAfterHours": after,
            # WP-114: a daily source whose every run of the last day fetched nothing is late now, not after 72 hours
            "stale": None if after is None or r["finished_at"] is None
            else (now - r["finished_at"]) > timedelta(hours=after) or (freq == "daily" and bool(sig.get("zeroDay"))),
            "statusReason": reason, "statusReasonKind": kind, "statusReasonSince": since,
            "id": r["code"], "name": r["name"], "country": r["country"],
            "type": "grants" if r["kind"] == "grant" else "tenders",
            "url": r["base_url"], "lastRunAt": r["finished_at"],
            "status": {"success": "ok", "partial": "partial", "failed": "failed"}.get(
                r["status"], "never"),
            "records": fetched,
            "coverage": min(1.0, fetched / floor) if floor else None,
            "licence": r["licence"] or "", "attribution": _attribution(
                {"source_attribution": r["attribution"], "source_code": r["code"]}),
            **({"valueRead": r["code"] not in VALUE_NOT_READ_SOURCES} if r["kind"] != "grant" else {}),
            # A source with nothing held reads 0; no entry at all means the read was skipped.
            **(spans.get(r["code"], {"heldFrom": None, "heldTo": None, "heldCount": 0})
               if spans else {}),
        })
    return {"generatedAt": now, "sources": sources, "alerts": control_alerts(conn)}

