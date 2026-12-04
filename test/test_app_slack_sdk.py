"""``ctx.slack`` (seam level 47): an app's own messages in a configured Slack channel.

What is pinned, per ruling D7 A ("Slack: an app may only post and edit in a configured
channel, and only link a thread to its own slot; declared, shown at install"): the
capability exists only for a manifest that declares ``permissions.slack`` as the literal
``true``, a staged flag grant an install approves and an update that adds it holds for the
owner; every call re-reads that grant; a post goes only into a key of the gateway's
``slack.channels``; an edit, a reply in a thread and a thread link name only a message the
gateway posted for this app; a link reaches only a live slot the app owns; everything
posted goes through the outbound redaction; every write, allowed or refused, writes one
Security Event Log row under ``app:<name>``; and the grant is shown at install, disclosed
before a store install and held to the wheel copy at adoption.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import app_slack_posts
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import flag_grant, host_exec_grants, manager, point_grants, slack_grant
from kiro_crew.apps import slack_sdk as slack
from kiro_crew.apps.builtin_adoption_baseline import GrantBaseline
from kiro_crew.apps.builtin_adoption_checks import widening_refusal
from kiro_crew.apps.context import build_app_context
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
from kiro_crew.apps.permissions import format_permissions_summary
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "board-app"
CHANNEL = "C0123456789"
OTHER_CHANNEL = "C0999999999"
TS = "1700000000.000100"
FOREIGN_TS = "1700000000.000999"
INSTALLED_AT = "2026-12-04T00:00:00Z"
#: A credential-shaped value a provider alarm could carry into the text.
_SECRET = github_classic(seed=21)


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


class _Client:
    """The gateway's Slack client at the network edge: records every call, posts nothing."""

    def __init__(self, ts: str = TS) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self._ts = ts

    async def post_message(self, channel: str, text: str, thread_ts: str | None = None) -> str:
        self.calls.append(("post_message", (channel, text), {"thread_ts": thread_ts}))
        return self._ts

    async def post_blocks(
        self, channel: str, blocks: list[dict], text: str, thread_ts: str | None = None
    ) -> str:
        self.calls.append(("post_blocks", (channel, blocks, text), {"thread_ts": thread_ts}))
        return self._ts

    async def update_message(
        self, channel: str, ts: str, text: str = "", blocks: list[dict] | None = None
    ) -> None:
        self.calls.append(("update_message", (channel, ts), {"text": text, "blocks": blocks}))


class _State:
    def __init__(self, client: Any, slots: dict[str, Any] | None = None) -> None:
        self.slack_client = client
        self._slot_map = slots or {}
        self.links: list[tuple[str, str, str]] = []

    def get_slot(self, key: str) -> Any:
        return self._slot_map.get(key)

    async def alink_slack(self, slot_name: str, thread_ts: str, channel_id: str) -> None:
        self.links.append((slot_name, thread_ts, channel_id))


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch, sel_private_root):
    """Every test writes its post records into its own data home."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, str]:
    """The grant holds, ``CHANNEL`` is configured, and posts land in a planted record."""
    state = {"refusal": ""}
    monkeypatch.setattr(slack, "grant_refusal", lambda _app: state["refusal"])
    monkeypatch.setattr(slack, "configured_channels", lambda: frozenset({CHANNEL}))
    monkeypatch.setattr(app_slack_posts, "_installed_at", lambda _app: INSTALLED_AT)
    return state


def _sdk(state: Any = None) -> slack.AppSlackSDK:
    return slack.AppSlackSDK(APP, http_app={"state": state} if state is not None else {})


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _manifest(**perms: Any) -> AppManifest:
    return AppManifest.from_dict({"name": APP, "version": "1.0.0", "permissions": perms})


def _refused(coro: Any) -> str:
    with pytest.raises(slack.AppSlackRefused) as caught:
        _run(coro)
    return caught.value.code


# ── the declaration ─────────────────────────────────────────────────────────


def test_only_the_literal_true_declares_it() -> None:
    for loose in ("true", 1, None):
        assert Permissions.from_dict({"slack": loose}).slack is False
    declared = Permissions.from_dict({"slack": True})
    assert declared.slack is True and declared.to_dict() == {"slack": True}


def test_the_context_carries_the_seam_only_for_a_declaring_app(tmp_path) -> None:
    gateway = {"state": _State(_Client())}
    plain = build_app_context(APP, tmp_path, permissions={}, http_app=gateway)
    assert plain.slack is None
    loose = build_app_context(APP, tmp_path, permissions={"slack": "true"}, http_app=gateway)
    assert loose.slack is None
    declared = build_app_context(APP, tmp_path, permissions={"slack": True}, turn_host=gateway)
    assert isinstance(declared.slack, slack.AppSlackSDK)
    assert declared.slack.app_name == APP


def test_the_grant_is_an_explicit_only_staged_family() -> None:
    family = slack_grant.GRANT_FAMILY
    assert family in point_grants.point_grant_families()
    assert family in point_grants.explicit_only_grant_families()
    assert slack_grant.slack_grant_entries({"slack": True}) == {family: [slack_grant.GRANT_ENTRY]}
    for loose in ({"slack": "true"}, {"slack": 1}, {}):
        assert slack_grant.slack_grant_entries(loose) == {family: []}


def test_the_reading_refuses_in_order_and_when_it_cannot_read(monkeypatch) -> None:
    state: dict[str, Any] = {"declares": True, "approved": True, "enabled": True}

    def _live(name: str) -> AppManifest | None:
        return _manifest(slack=True) if state["declares"] else _manifest()

    monkeypatch.setattr(manager, "get_app_manifest", _live)
    monkeypatch.setattr(
        manager,
        "staged_app_grants",
        lambda _n, _f, read: list(read()) if state["approved"] else [],
    )
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda _n: state["enabled"])
    assert slack.grant_refusal(APP) == ""
    state["enabled"] = False
    assert slack.grant_refusal(APP) == flag_grant.NOT_ENABLED
    state["approved"] = False
    assert slack.grant_refusal(APP) == flag_grant.NOT_APPROVED
    state["declares"] = False
    assert slack.grant_refusal(APP) == flag_grant.NOT_DECLARED

    def _unreadable(_name: str) -> None:
        raise OSError("record unreadable")

    monkeypatch.setattr(manager, "get_app_manifest", _unreadable)
    assert slack.grant_refusal(APP) == flag_grant.NOT_ENABLED


def test_the_trust_prompt_and_the_install_summary_show_it() -> None:
    disclosed = _disclosed_permissions_manifest({"permissions": {"slack": True}})
    assert disclosed is not None and disclosed["permissions"]["slack"] is True
    for value in ("true", False):
        disclosed = _disclosed_permissions_manifest({"permissions": {"slack": value}})
        assert "slack" not in ((disclosed or {}).get("permissions") or {})
    summary = format_permissions_summary(_manifest(slack=True))
    assert "Slack:" in summary and "Settings > Slack" in summary
    assert "Slack:" not in format_permissions_summary(_manifest())


def test_an_adopted_copy_may_declare_it_only_where_the_wheel_copy_does() -> None:
    def _baseline(**perms: Any) -> GrantBaseline:
        return GrantBaseline(permissions=Permissions.from_dict(perms), grants=None, approved=None)

    adopted = _manifest(slack=True)
    assert widening_refusal(adopted, _baseline()) == "permission_widening"
    assert widening_refusal(adopted, _baseline(slack=True)) is None
    assert widening_refusal(_manifest(), _baseline(slack=True)) is None


def test_the_backend_sdk_names_the_two_classes_it_raises() -> None:
    assert sdk.AppSlackRefused is slack.AppSlackRefused
    assert sdk.AppSlackUnavailable is slack.AppSlackUnavailable
    assert issubclass(sdk.AppSlackRefused, PermissionError)
    assert issubclass(sdk.AppSlackUnavailable, RuntimeError)
    assert sdk._EXPORT_LEVELS["AppSlackRefused"] == 47
    assert sdk._EXPORT_LEVELS["AppSlackUnavailable"] == 47


# ── the configured channels ─────────────────────────────────────────────────


def test_a_configured_channel_is_a_key_of_slack_channels(monkeypatch) -> None:
    cfg = SimpleNamespace(slack_channels={CHANNEL: object(), 7: object()})
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", lambda: cfg)
    assert slack.configured_channels() == frozenset({CHANNEL})
    assert _sdk().allows_channel(CHANNEL) is True
    assert _sdk().allows_channel(OTHER_CHANNEL) is False
    assert _sdk().allows_channel("#ops") is False


def test_a_config_that_cannot_be_read_configures_no_channel(monkeypatch) -> None:
    def _broken() -> None:
        raise ValueError("config.json is not JSON")

    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", _broken)
    assert slack.configured_channels() == frozenset()


# ── post ────────────────────────────────────────────────────────────────────


def test_a_post_into_a_configured_channel_is_sent_recorded_and_audited(granted, rows) -> None:
    client = _Client()
    ts = _run(_sdk(_State(client)).post(CHANNEL, "INV-7 is firing"))
    assert ts == TS
    assert client.calls == [("post_message", (CHANNEL, "INV-7 is firing"), {"thread_ts": None})]
    assert app_slack_posts.is_own(APP, CHANNEL, TS) is True
    assert [(r["operation"], r["outcome"], r["caller"]) for r in rows] == [
        ("slack_post", "allowed", f"app:{APP}")
    ]
    assert rows[0]["source"] == "app_context" and TS in rows[0]["resources"]


def test_blocks_go_through_post_blocks_and_every_string_is_redacted(granted, rows) -> None:
    client = _Client()
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"key {_SECRET}"}}]
    _run(_sdk(_State(client)).post(CHANNEL, f"fallback {_SECRET}", blocks=blocks))
    name, args, _ = client.calls[0]
    assert name == "post_blocks"
    assert _SECRET not in json.dumps(args)
    assert _SECRET not in json.dumps(rows)


def test_an_unconfigured_channel_is_refused_before_slack_is_touched(granted, rows) -> None:
    client = _Client()
    code = _refused(_sdk(_State(client)).post(OTHER_CHANNEL, "hello"))
    assert code == slack.CHANNEL_NOT_CONFIGURED
    assert client.calls == []
    assert [(r["operation"], r["outcome"], r["error"]) for r in rows] == [
        ("slack_post", "denied", slack.CHANNEL_NOT_CONFIGURED)
    ]


@pytest.mark.parametrize(
    "refusal", [flag_grant.NOT_DECLARED, flag_grant.NOT_APPROVED, flag_grant.NOT_ENABLED]
)
def test_every_grant_refusal_refuses_with_a_denial_row(granted, rows, refusal: str) -> None:
    granted["refusal"] = refusal
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "hello")) == refusal
    assert client.calls == []
    assert rows[-1]["outcome"] == "denied" and rows[-1]["error"] == refusal
    assert _sdk(_State(client)).available() is False


@pytest.mark.parametrize(
    "call",
    [
        {"channel": "#ops", "text": "hi"},
        {"channel": CHANNEL, "text": "   "},
        {"channel": CHANNEL, "text": "x" * (slack.MAX_TEXT_CHARS + 1)},
        {"channel": CHANNEL, "text": "hi", "blocks": [{}] * (slack.MAX_BLOCKS + 1)},
        {"channel": CHANNEL, "text": "hi", "blocks": ["not a block"]},
        {"channel": CHANNEL, "text": "hi", "thread_ts": "yesterday"},
    ],
)
def test_a_malformed_post_is_refused(granted, rows, call: dict[str, Any]) -> None:
    client = _Client()
    assert _refused(_sdk(_State(client)).post(**call)) == slack.INVALID_ARGUMENT
    assert client.calls == []
    assert rows[-1]["outcome"] == "denied"


@pytest.mark.parametrize(
    "blocks",
    [
        [
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Acknowledge"},
                        "action_id": "mc_ch_remove_x",
                        "value": CHANNEL,
                    }
                ],
            }
        ],
        [
            {
                "type": "actions",
                "elements": [{"type": "button", "text": {"type": "plain_text", "text": "Ack"}}],
            }
        ],
        [
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "INV-7"},
                "accessory": {"type": "static_select", "options": []},
            }
        ],
        [
            {
                "type": "section",
                "block_id": "mc_session_end_1",
                "text": {"type": "mrkdwn", "text": "x"},
            }
        ],
        [
            {
                "type": "input",
                "element": {"type": "plain_text_input"},
                "label": {"type": "plain_text", "text": "x"},
            }
        ],
    ],
)
def test_a_block_a_click_could_run_is_refused_on_post_and_edit(granted, rows, blocks) -> None:
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    app_slack_posts.record(APP, CHANNEL, TS)
    assert _refused(_sdk(_State(client)).update(CHANNEL, TS, text="INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    assert client.calls == []
    assert [r["outcome"] for r in rows] == ["denied", "denied"]


def test_display_blocks_pass(granted, rows) -> None:
    client = _Client()
    blocks = [
        {"type": "header", "text": {"type": "plain_text", "text": "INV-7"}},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": "*INV-7* firing"},
            "fields": [{"type": "mrkdwn", "text": "cloudwatch"}],
        },
        {"type": "context", "elements": [{"type": "mrkdwn", "text": "cloudwatch"}]},
        {"type": "divider"},
    ]
    assert _run(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == TS
    assert client.calls[0][0] == "post_blocks"


@pytest.mark.parametrize(
    "blocks",
    [
        [{"type": "image", "image_url": "https://example.test/i.png", "alt_text": "x"}],
        [
            {
                "type": "context",
                "elements": [
                    {"type": "image", "image_url": "https://example.test/i.png", "alt_text": "x"}
                ],
            }
        ],
    ],
)
def test_a_block_that_fetches_remote_media_is_refused_before_the_client(
    granted, rows, blocks
) -> None:
    client = _Client()
    assert _refused(_sdk(_State(client)).post(CHANNEL, "INV-7", blocks=blocks)) == (
        slack.INVALID_ARGUMENT
    )
    assert client.calls == [] and rows[-1]["outcome"] == "denied"


def test_a_reply_goes_only_under_a_thread_the_app_started(granted, rows) -> None:
    client = _Client(ts="1700000001.000200")
    app_slack_posts.record(APP, CHANNEL, TS)
    code = _refused(_sdk(_State(client)).post(CHANNEL, "detail", thread_ts=FOREIGN_TS))
    assert code == slack.NOT_OWN_MESSAGE and client.calls == []
    _run(_sdk(_State(client)).post(CHANNEL, "detail", thread_ts=TS))
    assert client.calls[0][2] == {"thread_ts": TS}


def test_no_slack_connection_is_unavailable_with_a_failed_row(granted, rows) -> None:
    with pytest.raises(slack.AppSlackUnavailable):
        _run(_sdk(_State(None)).post(CHANNEL, "hello"))
    assert rows[-1]["outcome"] == "failed" and rows[-1]["error"] == slack.SLACK_UNAVAILABLE
    assert _sdk(_State(None)).available() is False
    assert _sdk(_State(_Client())).available() is True


def test_a_failed_api_call_raises_after_a_failed_row(granted, rows) -> None:
    class _Down(_Client):
        async def post_message(self, channel: str, text: str, thread_ts: str | None = None) -> str:
            raise ConnectionError("slack is down")

    with pytest.raises(ConnectionError):
        _run(_sdk(_State(_Down())).post(CHANNEL, "hello"))
    assert rows[-1]["outcome"] == "failed" and rows[-1]["error"] == "ConnectionError"


def test_an_answer_with_no_timestamp_is_recorded_as_nothing(granted, rows) -> None:
    assert _run(_sdk(_State(_Client(ts=""))).post(CHANNEL, "hello")) == ""
    assert rows[-1]["outcome"] == "failed"
    assert app_slack_posts.is_own(APP, CHANNEL, "") is False


# ── update ──────────────────────────────────────────────────────────────────


def test_an_edit_reaches_only_the_apps_own_message(granted, rows) -> None:
    client = _Client()
    app_slack_posts.record(APP, CHANNEL, TS)
    code = _refused(_sdk(_State(client)).update(CHANNEL, FOREIGN_TS, text="resolved"))
    assert code == slack.NOT_OWN_MESSAGE and client.calls == []
    assert rows[-1]["operation"] == "slack_update" and rows[-1]["outcome"] == "denied"
    _run(_sdk(_State(client)).update(CHANNEL, TS, text="resolved"))
    assert client.calls == [("update_message", (CHANNEL, TS), {"text": "resolved", "blocks": None})]
    assert rows[-1]["outcome"] == "allowed"


def test_a_message_of_another_install_or_app_is_not_own(granted, monkeypatch) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    assert app_slack_posts.is_own("other-app", CHANNEL, TS) is False
    monkeypatch.setattr(app_slack_posts, "_installed_at", lambda _app: "2026-12-05T00:00:00Z")
    assert app_slack_posts.is_own(APP, CHANNEL, TS) is False


def test_an_unreadable_record_refuses(granted, rows) -> None:
    path = app_slack_posts._path(APP)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json", encoding="utf-8")
    code = _refused(_sdk(_State(_Client())).update(CHANNEL, TS, text="resolved"))
    assert code == slack.NOT_OWN_MESSAGE
    assert rows[-1]["error"] == "post record unreadable"


def test_an_uninstall_forgets_the_apps_messages(granted) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    app_slack_posts.forget_app(APP)
    assert app_slack_posts.is_own(APP, CHANNEL, TS) is False


def test_the_record_keeps_the_newest_bounded_set(granted, monkeypatch) -> None:
    monkeypatch.setattr(app_slack_posts, "MAX_POSTS", 3)
    clock = iter(range(1, 10))
    monkeypatch.setattr(app_slack_posts, "_now", lambda: float(next(clock)))
    for n in range(5):
        app_slack_posts.record(APP, CHANNEL, f"170000000{n}.000100")
    posts = json.loads(app_slack_posts._path(APP).read_text(encoding="utf-8"))["posts"]
    assert sorted(posts) == [f"{CHANNEL}:170000000{n}.000100" for n in (2, 3, 4)]


# ── link_thread ─────────────────────────────────────────────────────────────


def test_a_thread_links_only_to_a_live_slot_the_app_owns(granted, rows) -> None:
    key = f"{APP}-INV-7"
    app_slack_posts.record(APP, CHANNEL, TS)
    own = SimpleNamespace(_app=APP)
    state = _State(_Client(), {key: own, "notes-1": SimpleNamespace(_app="notes")})
    _run(_sdk(state).link_thread(key, CHANNEL, TS))
    assert state.links == [(key, TS, CHANNEL)]
    assert rows[-1]["operation"] == "slack_link_thread" and rows[-1]["outcome"] == "allowed"
    for slot_key in ("notes-1", f"{APP}-INV-8"):
        assert _refused(_sdk(state).link_thread(slot_key, CHANNEL, TS)) == slack.NOT_OWN_SLOT
        assert rows[-1]["outcome"] == "denied"
    assert state.links == [(key, TS, CHANNEL)]


def test_a_thread_the_app_did_not_start_is_never_linked(granted, rows) -> None:
    key = f"{APP}-INV-7"
    state = _State(_Client(), {key: SimpleNamespace(_app=APP)})
    assert _refused(_sdk(state).link_thread(key, CHANNEL, FOREIGN_TS)) == slack.NOT_OWN_MESSAGE
    app_slack_posts.record(APP, CHANNEL, TS)
    assert _refused(_sdk(state).link_thread(key, OTHER_CHANNEL, TS)) == (
        slack.CHANNEL_NOT_CONFIGURED
    )
    assert state.links == []


# ── the off-loop link ───────────────────────────────────────────────────────


def test_the_dashboard_link_writes_the_session_map_off_the_loop(monkeypatch) -> None:
    """``alink_slack`` lands both handoff mutations in one batch and writes in a worker."""
    from kiro_crew.dashboard.state_parts import slot_directory
    from kiro_crew.session_map import SessionMap

    sessions = SessionMap()
    writes: list[str] = []
    real_write = sessions._write_payload

    def _recorded(payload: str, seq: int) -> None:
        writes.append(threading.current_thread().name)
        real_write(payload, seq)

    monkeypatch.setattr(sessions, "_write_payload", _recorded)
    monkeypatch.setattr(sessions, "_write", lambda: pytest.fail("the map was written inline"))
    monkeypatch.setattr(
        "kiro_crew.slack.code_channels.binding.check_anchor_handoff", lambda ts, slot: None
    )
    old = SimpleNamespace(_slack_linked=True, _slack_thread_ts=TS, _slack_channel=CHANNEL)
    new = SimpleNamespace(_slack_linked=False, _slack_thread_ts="", _slack_channel="")
    state = SimpleNamespace(
        _slots={"a-1": old, "a-2": new},
        _slack_to_slot={TS: "a-1"},
        sessions=sessions,
        pushed=[],
    )
    state.push_slots_update = lambda: state.pushed.append(1)
    state._link_slack_persisted = lambda *a: slot_directory._link_slack_persisted(state, *a)
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: f"dashboard:{id(slot)}"
    )

    async def _scenario() -> None:
        loop_thread = threading.current_thread().name
        await slot_directory.alink_slack(state, "a-2", TS, CHANNEL)
        assert writes and all(name != loop_thread for name in writes)

    _run(_scenario())
    assert state._slack_to_slot[TS] == "a-2"
    assert new._slack_linked is True and old._slack_linked is False
    assert state.pushed == [1]
