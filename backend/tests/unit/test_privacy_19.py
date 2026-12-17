"""Privacy 1.9 (11 November 2026): section 12 on e-mails we send to organisations (cold outreach), Google Workspace as
the mailbox processor, and a static copy of the text in docs/legal/versions."""

from __future__ import annotations

from pathlib import Path

from dgate import accounts

ROOT = Path(__file__).resolve().parents[3]
PAGE = ROOT / "web" / "app" / "(public)" / "privacy" / "page.tsx"


def test_privacy_19_describes_outreach_mail_and_its_opt_out():
    assert accounts._version(accounts.PRIVACY_VERSION) >= accounts._version("1.9")   # 1.10 keeps section 12
    text = PAGE.read_text(encoding="utf-8")
    record = ROOT / "docs" / "legal" / "versions" / "privacy-v1.9-2026-11-11.md"
    assert "Version 1.9, published 11 November 2026 (e-mails we send to organisations, section 12)." in record.read_text(encoding="utf-8")
    assert '<Clause n={12} title="E-mails we send to organisations">' in text
    for must in ("Art. 6(1)(f) GDPR", "Art. 21(2) and (3) GDPR", "do-not-contact list", "12 months after our last message",
                 "no tracking pixel and no link tracking", "We do not buy lists", "'Google (Google Workspace), as a processor"):
        assert must in text, must
    assert (ROOT / "docs" / "legal" / "versions" / "privacy-v1.9-2026-11-11.md").is_file()


def test_privacy_110_describes_the_detailed_visit_statistics():
    """Privacy 1.10 (15 November 2026, WP-169): section 3 as approved; the switch DGATE_STATS_DETAIL may be on only from here."""
    assert accounts._version(accounts.PRIVACY_VERSION) >= accounts._version("1.10")   # 1.11 keeps section 3
    text = PAGE.read_text(encoding="utf-8")
    record = ROOT / "docs" / "legal" / "versions" / "privacy-v1.10-2026-11-15.md"
    assert "Version 1.10, published 15 November 2026 (visit statistics by page address, referring site and country, section 3)." in record.read_text(encoding="utf-8")
    for must in ("never store the country together with the page, the referring site or the device",
                 "no analytics script and no analytics cookie", "fewer than three views on a day",
                 "counted only by their kind"):
        assert must in text, must
    assert (ROOT / "docs" / "legal" / "versions" / "privacy-v1.10-2026-11-15.md").is_file()


def test_privacy_111_is_110_under_the_name_defencegate_hub():
    """Privacy 1.11 (3 December 2026, WP-178): the product's name is DefenceGate Hub; the lead is the only change."""
    assert accounts._version(accounts.PRIVACY_VERSION) >= accounts._version("1.11")   # 1.12 keeps the name
    versions = ROOT / "docs" / "legal" / "versions"
    old = (versions / "privacy-v1.10-2026-11-15.md").read_text(encoding="utf-8").splitlines()
    new = (versions / "privacy-v1.11-2026-12-03.md").read_text(encoding="utf-8").splitlines()
    # the header line and the lead differ; every other line is 1.10 word for word
    assert [i for i, (a, b) in enumerate(zip(old, new, strict=True)) if a != b] == [0, 4]


def test_privacy_112_names_the_controller_until_registration():
    """Privacy 1.12 (15 December 2026, owner's decision): the founder is the controller until the company is registered."""
    assert accounts._version(accounts.PRIVACY_VERSION) >= accounts._version("1.12")
    versions = ROOT / "docs" / "legal" / "versions"
    old = (versions / "privacy-v1.11-2026-12-03.md").read_text(encoding="utf-8").splitlines()
    new = (versions / "privacy-v1.12-2026-12-15.md").read_text(encoding="utf-8").splitlines()
    # the header line, the lead and the controller sentence differ; every other line is 1.11 word for word
    assert [i for i, (a, b) in enumerate(zip(old, new, strict=True)) if a != b] == [0, 4, 18]


def test_privacy_113_takes_the_founders_name_off_the_site():
    """Privacy 1.13 (17 December 2026, owner's request): no personal name on the page; section 1 is as in 1.11 again."""
    assert accounts.PRIVACY_VERSION == "1.13"
    text = PAGE.read_text(encoding="utf-8")
    assert "lead=\"Version 1.13, published 17 December 2026 (section 1 again refers to the imprint for the controller; nothing else changed)." in text
    assert "Bashta" not in text and "Mykola" not in text
    assert "The controller is the operator identified in the " in text
    versions = ROOT / "docs" / "legal" / "versions"
    old = (versions / "privacy-v1.12-2026-12-15.md").read_text(encoding="utf-8").splitlines()
    new = (versions / "privacy-v1.13-2026-12-17.md").read_text(encoding="utf-8").splitlines()
    assert [i for i, (a, b) in enumerate(zip(old, new, strict=True)) if a != b] == [0, 4, 18]
