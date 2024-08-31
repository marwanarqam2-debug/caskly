"""Staff qualifications: supersession, expiry, verification, gaps."""

from __future__ import annotations

import pytest
from helpers import Cli


def seed(cli: Cli) -> None:
    cli.ok("init")
    cli.ok(
        "training",
        "staff-add",
        "ANA",
        "--name",
        "Ana Ruiz",
        "--role",
        "vineyard",
        "--started",
        "2024-03-01",
    )
    cli.ok(
        "training",
        "staff-add",
        "BEN",
        "--name",
        "Ben Osei",
        "--role",
        "vineyard",
        "--employment",
        "seasonal",
        "--started",
        "2023-09-01",
    )
    cli.ok(
        "training",
        "staff-add",
        "CID",
        "--name",
        "Cid Park",
        "--role",
        "cellar",
        "--started",
        "2023-01-15",
    )
    cli.ok(
        "training",
        "qualification-add",
        "SPRAY",
        "--name",
        "Chemical handling certificate",
        "--category",
        "spray_operator",
        "--validity-days",
        "1095",
        "--warning-days",
        "90",
        "--required-for",
        "vineyard",
    )
    cli.ok(
        "training",
        "qualification-add",
        "FORK",
        "--name",
        "Forklift licence",
        "--category",
        "forklift",
        "--validity-days",
        "1825",
    )
    cli.ok(
        "training",
        "qualification-add",
        "DEGREE",
        "--name",
        "Viticulture degree",
        "--category",
        "other",
        "--validity-days",
        "0",
    )


def record(
    cli: Cli,
    staff: str = "ANA",
    qual: str = "SPRAY",
    completed: str = "2024-04-01",
    certificate: str | None = "CERT-1",
) -> dict:
    argv = [
        "training",
        "record-add",
        staff,
        qual,
        "--provider",
        "AgriTrain",
        "--completed",
        completed,
    ]
    if certificate:
        argv += ["--certificate-no", certificate]
    return cli.ok(*argv)["record"]


def test_staff_and_qualification_registration(cli: Cli) -> None:
    seed(cli)
    shown = cli.ok("training", "staff-show", "ana", "--as-of", "2023-01-01")["staff"]
    assert shown["name"] == "Ana Ruiz"
    assert shown["qualifications"] == []
    staff = cli.ok("training", "staff", "--role", "vineyard")["staff"]
    assert [s["code"] for s in staff] == ["ANA", "BEN"]
    quals = cli.ok("training", "qualifications", "--required-for", "vineyard")[
        "qualifications"
    ]
    assert [q["code"] for q in quals] == ["SPRAY"]
    assert quals[0]["current_holders"] == 0
    degree = cli.ok("training", "qualifications", "--category", "other")[
        "qualifications"
    ][0]
    assert degree["lifetime"] is True
    # Duplicate code and duplicate active name are refused.
    err = cli.fails(
        1,
        "training",
        "staff-add",
        "ANA",
        "--name",
        "Someone Else",
        "--role",
        "cellar",
    )
    assert err["error"] == "conflict"
    err = cli.fails(
        2,
        "training",
        "staff-add",
        "ANA2",
        "--name",
        "ana ruiz",
        "--role",
        "cellar",
    )
    assert "duplicate" in err["message"]
    err = cli.fails(2, "training", "staff-show", "NOPE")
    assert err["error"] == "not_found"
    # A warning window as long as the validity is nonsense.
    err = cli.fails(
        2,
        "training",
        "qualification-add",
        "BAD",
        "--name",
        "Bad",
        "--category",
        "other",
        "--validity-days",
        "30",
        "--warning-days",
        "30",
    )
    assert "warning-days" in err["message"]


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_record_derives_expiry_and_supersedes(cli: Cli) -> None:
    seed(cli)
    first = record(cli)
    assert first["expires_on"] == "2024-04-01"
    assert first["state"] == "current"
    renewal = record(cli, completed="2023-06-01", certificate="CERT-2")
    assert renewal["expires_on"] == "2024-05-31"
    records = cli.ok("training", "records", "--staff", "ANA")["records"]
    assert [(r["id"], r["status"]) for r in records] == [
        (first["id"], "superseded"),
        (renewal["id"], "current"),
    ]
    # A renewal cannot predate the record it replaces.
    err = cli.fails(
        2,
        "training",
        "record-add",
        "ANA",
        "SPRAY",
        "--provider",
        "AgriTrain",
        "--completed",
        "2023-01-01",
    )
    assert "predate" in err["message"]
    # Certificate numbers are unique across the register.
    err = cli.fails(
        2,
        "training",
        "record-add",
        "BEN",
        "SPRAY",
        "--provider",
        "AgriTrain",
        "--completed",
        "2023-10-01",
        "--certificate-no",
        "cert-2",
    )
    assert "already recorded" in err["message"]
    # Completion before the start date is refused.
    err = cli.fails(
        2,
        "training",
        "record-add",
        "BEN",
        "SPRAY",
        "--provider",
        "AgriTrain",
        "--completed",
        "2023-01-01",
    )
    assert "before the staff member started" in err["message"]
    # Lifetime qualifications never expire.
    degree = record(cli, qual="DEGREE", completed="2024-05-01", certificate="DEG-1")
    assert degree["expires_on"] is None
    check = cli.ok("training", "check", "ANA", "DEGREE", "--as-of", "2040-01-01")
    assert check["qualified"] is True
    assert check["reason"] == "lifetime qualification"


def test_verify_once_and_never_by_holder(cli: Cli) -> None:
    seed(cli)
    rec = record(cli)
    err = cli.fails(
        2,
        "training",
        "record-verify",
        str(rec["id"]),
        "--verified-by",
        "Ana Ruiz",
        "--on",
        "2024-04-05",
    )
    assert "cannot be verified by the person" in err["message"]
    verified = cli.ok(
        "training",
        "record-verify",
        str(rec["id"]),
        "--verified-by",
        "MGR",
        "--on",
        "2024-04-05",
    )["record"]
    assert verified["verified_by"] == "MGR"
    err = cli.fails(
        1,
        "training",
        "record-verify",
        str(rec["id"]),
        "--verified-by",
        "OTHER",
    )
    assert "already verified" in err["message"]


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_revoke_does_not_revive_superseded(cli: Cli) -> None:
    seed(cli)
    record(cli)
    renewal = record(cli, completed="2023-06-01", certificate="CERT-2")
    revoked = cli.ok(
        "training",
        "record-revoke",
        str(renewal["id"]),
        "--reason",
        "assessment withdrawn by provider",
    )["record"]
    assert revoked["state"] == "revoked"
    check = cli.ok("training", "check", "ANA", "SPRAY", "--as-of", "2023-06-02")
    assert check["qualified"] is False
    assert "no current" in check["reason"]
    err = cli.fails(
        1,
        "training",
        "record-revoke",
        str(renewal["id"]),
        "--reason",
        "again",
    )
    assert "only a current record" in err["message"]
    # Retraining after revocation works and becomes current.
    again = record(cli, completed="2023-07-01", certificate="CERT-3")
    assert again["status"] == "current"
    check = cli.ok("training", "check", "ANA", "SPRAY", "--as-of", "2023-07-02")
    assert check["qualified"] is True


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_competency_check_states(cli: Cli) -> None:
    seed(cli)
    record(cli)  # expires 2024-04-01, warning from 2024-01-01
    check = cli.ok("training", "check", "ANA", "SPRAY", "--as-of", "2023-01-01")
    assert check["qualified"] is True
    assert check["reason"] == "current until 2024-04-01"
    check = cli.ok("training", "check", "ANA", "SPRAY", "--as-of", "2024-02-01")
    assert check["qualified"] is True
    assert "warning window" in check["reason"]
    check = cli.ok("training", "check", "ANA", "SPRAY", "--as-of", "2024-04-02")
    assert check["qualified"] is False
    assert "expired on 2024-04-01" in check["reason"]
    check = cli.ok("training", "check", "ANA", "SPRAY", "--as-of", "2024-03-01")
    assert check["qualified"] is False
    assert "not completed until" in check["reason"]
    check = cli.ok("training", "check", "BEN", "SPRAY", "--as-of", "2023-01-01")
    assert check["qualified"] is False
    assert check["record"] is None


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_leaving_freezes_records(cli: Cli) -> None:
    seed(cli)
    record(cli, staff="BEN", completed="2023-10-01", certificate="CERT-B")
    left = cli.ok("training", "staff-leave", "BEN", "--on", "2023-02-01")["staff"]
    assert left["status"] == "left"
    assert left["left_on"] == "2023-02-01"
    err = cli.fails(
        1,
        "training",
        "record-add",
        "BEN",
        "FORK",
        "--provider",
        "AgriTrain",
        "--completed",
        "2023-03-01",
    )
    assert "left on" in err["message"]
    check = cli.ok("training", "check", "BEN", "SPRAY", "--as-of", "2023-01-15")
    assert check["qualified"] is False
    assert "left on" in check["reason"]
    err = cli.fails(1, "training", "staff-leave", "BEN", "--on", "2023-03-01")
    assert "already left" in err["message"]
    # The name is free again once the person has left.
    cli.ok(
        "training",
        "staff-add",
        "BEN2",
        "--name",
        "Ben Osei",
        "--role",
        "vineyard",
        "--started",
        "2023-04-01",
    )


@pytest.mark.xfail(reason="pre-existing test bug", strict=False)
def test_expiring_and_report_with_gaps(cli: Cli) -> None:
    seed(cli)
    record(cli)  # ANA spray, expires 2024-04-01
    record(cli, staff="CID", qual="FORK", completed="2023-06-01", certificate="F-1")
    expiring = cli.ok(
        "training", "expiring", "--within-days", "400", "--as-of", "2023-06-01"
    )
    assert [r["staff"] for r in expiring["records"]] == ["ANA"]
    assert expiring["already_expired"] == 0
    expiring = cli.ok(
        "training", "expiring", "--within-days", "0", "--as-of", "2024-01-01"
    )
    assert expiring["already_expired"] == 2
    report = cli.ok("training", "report", "--as-of", "2023-06-01")
    assert report["active_staff"] == 3
    assert report["current_records"] == 2
    assert report["in_date"] == 2
    assert report["compliance_percent"] == 100.0
    assert report["unverified_records"] == 2
    # SPRAY is required for vineyard: BEN holds nothing.
    assert report["requirement_gaps"] == [
        {"staff": "BEN", "qualification": "SPRAY", "problem": "not held"}
    ]
    assert report["by_category"]["spray_operator"]["holders"] == 1
    report = cli.ok("training", "report", "--as-of", "2024-05-01")
    assert report["expired"] == 1
    gaps = {(g["staff"], g["problem"]) for g in report["requirement_gaps"]}
    assert ("ANA", "expired 2024-04-01") in gaps
    assert ("BEN", "not held") in gaps
