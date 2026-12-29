"""Faults found by giving the tool lists people really have, while 227 tests passed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from recall_notifier.addresses import parse_address
from recall_notifier.cli import NOTICE, cli
from recall_notifier.compose import render
from recall_notifier.delivery import verdict
from recall_notifier.models import Attempt, Signal

HEADER = "address,name,lot\n"


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def _run(text: str, *command: str, encoding: str = "utf-8"):
        path = tmp_path / "list.csv"
        path.write_text(text, encoding=encoding)
        monkeypatch.setenv("RN_RECIPIENTS", str(path))
        return CliRunner().invoke(cli, command or ("check",))

    return _run


def report(run, tmp_path: Path, text: str) -> dict:
    run(text, "report", "-o", str(tmp_path))
    return json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))


class TestAListThatCannotBeRead:
    def test_a_list_saved_by_excel_is_read(self, run) -> None:
        result = run(HEADER + "victor-no-at-sign,V,LOT-4471\n", encoding="utf-8-sig")
        assert result.exit_code == 1
        assert "no mailbox found for 1 row(s)" in result.output

    @pytest.mark.parametrize("text", ["Email,name\na@x.com,A\n", "", HEADER])
    def test_a_list_with_nobody_on_it_never_passes(self, run, text: str) -> None:
        assert run(text).exit_code == 2

    def test_a_missing_list_is_a_plain_error(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RN_RECIPIENTS", "nowhere.csv")
        result = CliRunner().invoke(cli, ["check"])
        assert result.exit_code == 2
        assert "no recipient list" in result.output


class TestNobodyIsLeftOutOfTheCount:
    def test_a_person_without_an_address_was_not_informed(self, run, tmp_path: Path) -> None:
        got = report(run, tmp_path, HEADER + ",Ann Lee,LOT-4471\nbad,Bo,LOT-4471\n")
        assert (got["supplied"], got["never_sent"]) == (2, 2)
        assert (got["failures_floor"], got["failures_ceiling"]) == (2, 2)
        assert "Ann Lee" in got["undeliverable"][0]

    def test_a_row_with_two_addresses_does_not_pick_one(self, run) -> None:
        parsed = parse_address("a@example.com, b@example.org")
        assert parsed.mailbox is None
        assert "2 addresses" in parsed.detail
        assert run(HEADER + '"a@example.com, b@example.org",Two,LOT-4471\n').exit_code == 1

    def test_a_suffix_after_the_address_is_not_the_mailbox(self) -> None:
        assert parse_address("john@example.com, Jr").mailbox == "john@example.com"

    @pytest.mark.parametrize("raw", ["a b@example.com", "a@example..com", "a@.com"])
    def test_an_address_no_server_can_take_is_not_a_mailbox(self, raw: str) -> None:
        assert parse_address(raw).mailbox is None

    @pytest.mark.parametrize("raw", ['"john doe"@example.com', "i18n@münchen.example", "o'b@x.co"])
    def test_unusual_good_addresses_are_kept(self, raw: str) -> None:
        assert parse_address(raw).mailbox == raw


class TestTheNotice:
    def test_plain_text_has_no_web_codes(self) -> None:
        notice = NOTICE.model_copy(
            update={"product": "Sleep & Play", "hazard": "It's < 3 cm", "lot": "A&B"}
        )
        rendered = render(notice)
        assert "SAFETY RECALL: Sleep & Play\n" in rendered.text
        assert "Sleep &amp; Play" in rendered.html
        assert rendered.agree
        assert "Sleep & Play" in render(notice, text_from_html=True).text

    def test_a_lot_the_notice_does_not_name_fails_the_check(self, run) -> None:
        result = run(HEADER + "a@example.com,A,LOT-9999\nb@example.com,B,LOT-4472\n")
        assert result.exit_code == 1
        assert "1 row(s) bought a lot this notice does not name" in result.output

    def test_your_own_notice_is_used(self, run, tmp_path: Path, monkeypatch) -> None:
        own = NOTICE.model_dump() | {"lot": "Z1", "product": "Kettle [red]"}
        path = tmp_path / "notice.json"
        path.write_text(json.dumps(own), encoding="utf-8")
        monkeypatch.setenv("RN_NOTICE", str(path))
        assert run(HEADER + "a@example.com,A,z1\n").exit_code == 0
        path.write_text(json.dumps(own | {"lot": " "}), encoding="utf-8")
        assert run(HEADER + "a@example.com,A,z1\n").exit_code == 2


class TestOutput:
    def test_brackets_in_an_address_are_shown(self, run) -> None:
        result = run(HEADER + "bob[/red]@x,B,LOT-4471\n", "explain", "bob[/red]@x")
        assert result.exit_code == 0
        assert "bob[/red]@x" in result.output

    def test_a_deadline_after_the_window_is_not_called_before_it(self) -> None:
        attempt = Attempt(mailbox="a@b.c", signal=Signal.DEFERRED, elapsed_hours=2.0, smtp_code=451)
        assert "inside the 120h deadline" in verdict(attempt, 120.0, 96.0).detail
