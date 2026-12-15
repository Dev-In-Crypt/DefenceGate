"""The Swedish run against a real Postgres.

The unit tests cover the rules; this is the path through the database: the whole
register landed, only the publisher's defence programmes becoming calls, a second night
costing no writes, and the country, currency and attribution reaching the API.
"""

from __future__ import annotations

import copy
import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from dgate import api, config, pipeline
from dgate.sources import vinnova

pytestmark = pytest.mark.integration

TODAY = date.today()


def _round(dnr, title, *, programme="civil-militära synergier", publik=1, text=None,
           closes=None, opens=None):
    return {
        "Diarienummer": dnr, "DiarienummerUtlysning": "2024-01511", "Titel": title,
        "TitelEngelska": "", "Oppningsdatum": (opens or TODAY - timedelta(days=30)).isoformat() + "T00:00:00",
        "Stangningsdatum": (closes or TODAY + timedelta(days=20)).isoformat() + "T14:00:00",
        "UppskattatBeslutsdatum": None, "Publik": publik, "Webbsida": publik,
        "WebTextLista": [{"TextSv": text or "Svenska företag kan söka.", "TextEn": ""}],
        "LankLista": [{"Beskrivning": "Ansök här", "URL": f"https://ansok.vinnova.se/utlysning/{dnr}"}],
        "DokumentLista": [],
        "KontaktLista": [{"Namn": "Per Persson", "Epost": "per.persson@example.invalid"}],
        "utlysning": {"Diarienummer": "2024-01511", "Titel": "Civil-militära synergier",
                      "TitelEngelska": "Civil-military synergies", "DiarienummerProgram": "P1"},
        "program": {"Diarienummer": "P1", "Titel": f"Innovationsprogrammet för {programme}",
                    "TitelEngelska": ""},
    }


OPEN = _round("2026-01503", "Stärkt ekosystem för civil-militär innovationssamverkan",
              text="Den totala budgeten för utlysningen är 12 miljoner kronor.")
INVITED = _round("2025-00979", "Extra omgång", publik=0)
CIVIL = _round("2026-00496", "Test och evaluering", programme="civilt försvar")
OTHER = _round("2025-04680", "Rymdsektorn", programme="sjätte generationens mobilnät")


@pytest.fixture
def fs_store(tmp_path, monkeypatch):
    monkeypatch.setenv("DGATE_RAW_BACKEND", "fs")
    monkeypatch.setenv("DGATE_RAW_DIR", str(tmp_path / "raw"))
    config.reset_cache()
    yield tmp_path / "raw"
    config.reset_cache()


def _register(monkeypatch, records):
    monkeypatch.setattr(vinnova, "fetch_all", lambda client=None: copy.deepcopy(records))


def test_only_the_defence_programmes_public_rounds_become_calls(conn, fs_store, monkeypatch):
    _register(monkeypatch, [OPEN, INVITED, CIVIL, OTHER])
    pipeline.run_vinnova()

    rows = conn.execute(
        """SELECT c.native_id, c.country, c.issuer, c.regime, c.status, c.budget, c.currency,
                  c.budget_scope, p.code AS programme
             FROM call c JOIN programme p ON p.id = c.programme_id
            WHERE c.country = 'SE' ORDER BY c.native_id""").fetchall()
    assert [r["native_id"] for r in rows] == ["2026-00496", "2026-01503"]
    civil, open_ = rows
    assert (open_["programme"], open_["regime"], open_["status"], open_["issuer"]) == \
        ("SE-VINNOVA", "defence", "open", "Vinnova")
    assert (float(open_["budget"]), open_["currency"], open_["budget_scope"]) == \
        (12_000_000.0, "SEK", "call")
    assert civil["regime"] == "dual_use"


def test_everything_in_the_register_is_landed_even_what_is_not_kept(conn, fs_store, monkeypatch):
    _register(monkeypatch, [OPEN, INVITED, CIVIL, OTHER])
    pipeline.run_vinnova()
    landed = conn.execute(
        "SELECT count(*) n FROM raw_ingest r JOIN source s ON s.id = r.source_id "
        "WHERE s.code = 'se_vinnova'").fetchone()["n"]
    assert landed == 4


def test_a_second_night_lands_nothing_new_and_changes_nothing(conn, fs_store, monkeypatch):
    _register(monkeypatch, [OPEN, INVITED, CIVIL, OTHER])
    pipeline.run_vinnova()
    pipeline.run_vinnova()
    assert conn.execute("SELECT count(*) n FROM raw_ingest").fetchone()["n"] == 4
    runs = conn.execute(
        """SELECT records_fetched, records_new, records_changed FROM ingest_run r
             JOIN source s ON s.id = r.source_id WHERE s.code = 'se_vinnova' ORDER BY r.id"""
    ).fetchall()
    assert [(r["records_fetched"], r["records_new"], r["records_changed"]) for r in runs] \
        == [(4, 2, 0), (4, 0, 0)]


def test_a_round_that_closes_is_updated_not_duplicated(conn, fs_store, monkeypatch):
    _register(monkeypatch, [OPEN])
    pipeline.run_vinnova()
    closed = _round("2026-01503", "Stärkt ekosystem för civil-militär innovationssamverkan",
                    text="Den totala budgeten för utlysningen är 12 miljoner kronor.",
                    closes=TODAY - timedelta(days=1))
    _register(monkeypatch, [closed])
    pipeline.run_vinnova()
    rows = conn.execute("SELECT status FROM call WHERE country = 'SE'").fetchall()
    assert [r["status"] for r in rows] == ["closed"]


def test_a_budget_that_stops_being_stated_does_not_wipe_one_already_known(
        conn, fs_store, monkeypatch):
    _register(monkeypatch, [OPEN])
    pipeline.run_vinnova()
    reworded = _round("2026-01503", "Stärkt ekosystem för civil-militär innovationssamverkan",
                      text="Svenska företag kan söka.")
    _register(monkeypatch, [reworded])
    pipeline.run_vinnova()
    row = conn.execute("SELECT budget, currency FROM call WHERE country = 'SE'").fetchone()
    assert (float(row["budget"]), row["currency"]) == (12_000_000.0, "SEK")


def test_the_country_the_currency_and_the_attribution_reach_the_api(conn, fs_store, monkeypatch):
    _register(monkeypatch, [OPEN])
    pipeline.run_vinnova()
    conn.commit()
    with TestClient(api.app) as client:
        swedish = client.get("/v1/calls?country=SE").json()
        assert [c["native_id"] for c in swedish] == ["2026-01503"]
        call = swedish[0]
        assert (call["country"], call["currency"], call["budget"]) == ("SE", "SEK", 12_000_000.0)
        assert call["attribution"].startswith("Källa: Vinnova")
        assert call["source_url"] == "https://ansok.vinnova.se/utlysning/2026-01503"
        one = client.get(f"/v1/calls/{call['id']}").json()
        assert "per.persson@example.invalid" not in json.dumps(one)


def test_the_landed_payload_carries_no_contact_person(conn, fs_store, monkeypatch):
    from dgate.rawstore import build_store

    _register(monkeypatch, [OPEN])
    pipeline.run_vinnova()
    key = conn.execute("SELECT storage_key FROM raw_ingest").fetchone()["storage_key"]
    landed = json.dumps(build_store().get(key), ensure_ascii=False)
    assert "per.persson@example.invalid" not in landed and "KontaktLista" not in landed


def test_a_call_whose_deadline_passes_closes_though_its_payload_did_not_change(
        conn, fs_store, monkeypatch):
    """The register states dates, not a status, so the status is worked out against
    today. The payload of a round is byte-identical the night after its deadline, the
    hash is the same, and the stored status used to stay `open` for good."""
    _register(monkeypatch, [OPEN])
    pipeline.run_vinnova()
    assert conn.execute("SELECT status FROM call").fetchone()["status"] == "open"

    monkeypatch.setattr(vinnova, "status", lambda record, now=None: "closed")
    # the night after the deadline is in the deadline's year; without this the test failed from
    # 12 December to 31 December, when TODAY + 20 days falls in the next year and the round left scope
    in_scope = vinnova.in_scope
    monkeypatch.setattr(vinnova, "in_scope", lambda r, today=None: in_scope(r, today=vinnova.deadline(r).date()))
    pipeline.run_vinnova()
    assert conn.execute("SELECT status FROM call").fetchone()["status"] == "closed"
    last = conn.execute(
        """SELECT records_changed FROM ingest_run r JOIN source s ON s.id = r.source_id
            WHERE s.code = 'se_vinnova' ORDER BY r.id DESC LIMIT 1""").fetchone()
    assert last["records_changed"] == 1


def test_a_register_in_which_no_round_matches_a_programme_is_a_failed_run(
        conn, fs_store, monkeypatch):
    """Every round fetched and none recognised is a renamed programme or a broken
    join, not a quiet night. It must not end as `success` with nothing new."""
    unjoined = [{**OTHER, "program": None, "utlysning": None}]
    _register(monkeypatch, unjoined)
    with pytest.raises(RuntimeError, match="none of 1 rounds belongs to a defence programme"):
        pipeline.run_vinnova()
    run = conn.execute(
        """SELECT r.status FROM ingest_run r JOIN source s ON s.id = r.source_id
            WHERE s.code = 'se_vinnova'""").fetchone()
    assert run["status"] == "failed"
