"""``relayed_by_pane`` reads the relay marker and fails toward "not relayed"."""

from __future__ import annotations

from types import SimpleNamespace

from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER, relayed_by_pane


class _RaisingHeaders:
    def get(self, _name: str) -> str:
        raise RuntimeError("unreadable")


def test_a_marked_request_is_relayed() -> None:
    assert relayed_by_pane(SimpleNamespace(headers={PANE_RELAY_MARKER: "1"})) is True


def test_an_unmarked_or_empty_marker_is_not_relayed() -> None:
    assert relayed_by_pane(SimpleNamespace(headers={})) is False
    assert relayed_by_pane(SimpleNamespace(headers={PANE_RELAY_MARKER: ""})) is False


def test_a_request_without_readable_headers_is_not_relayed() -> None:
    assert relayed_by_pane(object()) is False
    assert relayed_by_pane(SimpleNamespace(headers=_RaisingHeaders())) is False


def test_a_relayed_pane_may_only_answer_one_call() -> None:
    from kiro_crew.dashboard.instance_pane_marker import refuses_standing_approval

    relayed = SimpleNamespace(headers={PANE_RELAY_MARKER: "1"})
    direct = SimpleNamespace(headers={})
    for one_call in ("approved", "rejected", "rejected_once", "approve", "reject", "reject_once"):
        assert refuses_standing_approval(relayed, one_call) is False, one_call
    for standing in (
        "trust",
        "trust_reads",
        "trust_command",
        "trust_base",
        "always_allow_tool",
        "yolo",
    ):
        assert refuses_standing_approval(relayed, standing) is True, standing
        assert refuses_standing_approval(direct, standing) is False, standing


def test_every_approval_route_a_pane_reaches_refuses_a_standing_grant() -> None:
    """The three approval routes the relay allows each ask the marker before they
    act on the answer."""
    from pathlib import Path

    src = Path(__file__).resolve().parent.parent / "src" / "kiro_crew" / "dashboard"
    for rel in (
        "chat_api/slot_approval.py",
        "handlers/crew_workers.py",
        "handlers_channel.py",
    ):
        assert "refuses_standing_approval(request" in (src / rel).read_text(encoding="utf-8"), rel
