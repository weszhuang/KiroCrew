"""The ``hook.create`` card: an agent proposes a hook, only the person's press creates it.

The catalog half (params, preview, plan, undo) is pure. The end-to-end half runs the
REAL card routes, the REAL card hook, the REAL ``request-hook`` agent route and the
REAL Hooks create and delete routes over a store in a temporary data home.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from guide_route_helpers import in_dashboard_turn

from kiro_crew import change_card_catalog as catalog
from kiro_crew.dashboard.change_cards import CardStore
from kiro_crew.dashboard.handlers import change_cards as routes
from kiro_crew.dashboard.handlers import hooks_scripts, request_hook
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.hooks import ScriptHookStore

KIND = "hook.create"
SLOT = "chat-1"
SK = f"dashboard:{SLOT}"
# Resolved the way the store saves a folder, so the same value holds on Windows.
REPO = os.path.realpath("/work/repo")
GUARD = "grep -q 'git checkout' && exit 2 || exit 0"
DOES = "Stops git checkout in /work/repo"


def _params(**over: Any) -> dict[str, Any]:
    base = {
        "name": "No git checkout in the live checkout",
        "does": DOES,
        "matcher": "execute_bash",
        "command": GUARD,
        "offer_bot": "m-1",
        "offer_folder": REPO,
        "scope_bot": "m-1",
        "scope_folder": "",
    }
    return {**base, **over}


def _preview(params: dict[str, Any], bot_name: str | None = "Ray Bot") -> dict[str, Any]:
    p = catalog.validate_params(KIND, params)
    return catalog.build_preview(KIND, p, {"bot_name": bot_name}, {})


# ── catalog ──


@pytest.mark.parametrize(
    "over",
    [
        {"matcher": "Every tool call"},  # tool names hold no spaces
        {"command": "echo hi \nexit 0"},  # an invisible space at a line's end
        {"offer_folder": os.path.join(REPO, "..", "repo")},  # not resolved as the store saves it
        {"command": "echo hi\u202e"},  # a bidirectional override
        {"command": "echo hi\u200b"},  # a zero-width space
        {"command": "echo hi\r"},
        {"name": "x\x00"},
        {"name": "guard"},  # a label, not what the hook does
        {"command": "echo hi "},  # the create route would trim it
        {"command": "cafe\u0301"},  # the create route would NFC it
        {"command": ""},
        {"scope_bot": "m-2"},  # not the bot the card offers
        {"scope_folder": os.path.realpath("/elsewhere")},  # not the folder the card offers
        {"offer_folder": "relative"},
    ],
)
def test_text_the_card_cannot_show_as_stored_is_refused(over):
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(KIND, _params(**over))


def test_the_kind_is_raised_only_through_propose_hook():
    assert KIND not in {k["id"] for k in catalog.list_kinds()}


def test_preview_shows_the_whole_command_and_plans_the_card_create():
    long_script = "\n".join(f"echo line {i}" for i in range(80))
    preview = _preview(_params(command=long_script))
    rows = {c.get("field"): c for c in preview["changes"]}
    assert rows["hook_command"]["after"] == long_script
    assert rows["hook_matcher"]["after"] == "execute_bash"
    assert preview["risk"] == "code_exec"
    body = preview["apply"][0]["body"]
    assert preview["apply"][0]["method"] == "POST" and preview["apply"][0]["path"] == "/api/hooks"
    assert body["command"] == long_script and "from_card" not in body
    assert (body["scope_bot"], body["scope_folder"]) == ("m-1", "")
    assert "Ray Bot and its tasks" in preview["title"]


@pytest.mark.parametrize(
    "does",
    [
        "",
        "   ",
        "No git checkout in the live checkout",  # the name again
        "no git checkout, in the live checkout!",  # the name again, other spelling
        "Runs a check before each tool call",  # says nothing about this hook
        "Guards tool calls.",
        "Stops git checkout. Also stops git reset.",  # two sentences
        "Stops git checkout\nin /work/repo",
        "x" * 201,
    ],
)
def test_a_does_line_that_does_not_say_what_the_hook_does_is_refused(does):
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(KIND, _params(does=does))
    with pytest.raises(catalog.CardCatalogError):
        catalog.validate_params(KIND, {k: v for k, v in _params().items() if k != "does"})


def test_the_does_row_sits_above_the_command_and_is_not_stored():
    preview = _preview(_params())
    fields = [c.get("field") for c in preview["changes"]]
    assert fields == ["hook_matcher", "hook_does", "hook_command", "hook_scope_offer"]
    assert preview["changes"][1] == {"field": "hook_does", "label": "Does", "after": DOES}
    assert "does" not in preview["apply"][0]["body"]


def test_every_chat_is_both_ticks_off():
    preview = _preview(_params(scope_bot="", scope_folder=""))
    assert preview["title"].endswith("runs in all chats")
    assert preview["apply"][0]["body"]["scope_bot"] == ""


def test_a_card_for_a_deleted_bot_is_refused():
    with pytest.raises(catalog.CardCatalogError) as exc:
        _preview(_params(), bot_name=None)
    assert exc.value.code == "not_found"


def test_undo_deletes_the_hook_the_press_made():
    p = catalog.validate_params(KIND, _params())
    created = {"id": "x1", "name": "n", "command": GUARD, "run_count": 4}
    evidence = catalog.extract_evidence(KIND, "apply", 0, {"ok": True, "hook": created})
    assert evidence["id"] == "x1"
    # The settings it was created with, never its run counts.
    assert evidence["settings"]["command"] == GUARD and "run_count" not in evidence["settings"]
    plan, reason = catalog.build_undo(KIND, p, {}, [evidence], 1)
    assert reason is None
    assert plan == [{"method": "DELETE", "path": "/api/hooks/x1", "body": None}]


def test_the_create_route_is_hooked_but_writes_no_memory_line():
    assert ("POST", "/api/hooks") in catalog.HOOKED_ROUTES
    assert ("POST", "/api/hooks") not in catalog.MEMORY_ROUTES


# ── end to end ──


class _State:
    owner_id = ""

    def __init__(self, home: Path) -> None:
        self._slots: dict[str, _ChatSlot] = {SLOT: in_dashboard_turn(_ChatSlot(SLOT))}
        self._change_card_store = CardStore(None)
        self._hook_store = ScriptHookStore(home)
        self._tags: list[Any] = []
        self.conversation_log = None
        self.push_slots_update = MagicMock()

    def get_slot(self, name: str):
        return self._slots.get(name)

    async def deliver_ws_owners(self, kind: str, payload: dict[str, Any]) -> int:
        return 1

    def broadcast_ws(self, kind: str, payload: dict[str, Any]) -> None:
        return None


@web.middleware
async def _fake_auth(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    if request.headers.get("X-Test-Auth") == "internal":
        request["internal_auth"] = True
        request["peer_verified"] = True
    return await handler(request)


def _run(state: _State, fn, monkeypatch):
    monkeypatch.setattr(request_hook, "_offered_scope", lambda sk: ("m-1", REPO))
    monkeypatch.setattr(request_hook, "_bot_label", lambda member_id: "Ray Bot")

    async def main():
        app = web.Application(middlewares=[_fake_auth, routes.change_card_middleware])
        app["state"] = state
        routes.register_change_card_routes(app)
        app.router.add_post(
            "/api/cards/agent/request-hook", request_hook.api_cards_agent_request_hook
        )
        app.router.add_post("/api/hooks", hooks_scripts.api_hooks_create)
        app.router.add_delete("/api/hooks/{hook_id}", hooks_scripts.api_hook_detail)
        async with TestClient(TestServer(app)) as client:
            out = await fn(client)
            if routes._BACKGROUND:
                await asyncio.gather(*list(routes._BACKGROUND))
            return out

    return asyncio.run(main())


AGENT = {"X-Test-Auth": "internal", "X-Session-Key": SK}
ASK = {
    "name": "No git checkout in the live checkout",
    "does": DOES,
    "matcher": "execute_bash",
    "command": GUARD,
    "reason": "twice today",
}


def _step(card: dict[str, Any], op: str = "apply") -> dict[str, str]:
    return {
        "X-Test-Auth": "owner",
        "X-Card-Id": card["id"],
        "X-Card-Revision": str(card["revision"]),
        "X-Card-Op": op,
        "X-Card-Step": "0",
    }


def test_nothing_is_created_until_the_press_and_then_exactly_the_ticks(tmp_path, monkeypatch):
    state = _State(tmp_path)

    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=ASK, headers=AGENT)
        assert r.status == 200, await r.text()
        card = await r.json()
        assert state._hook_store.list_all() == []
        first = card["plan"]["apply"][0]
        assert (first["body"]["scope_bot"], first["body"]["scope_folder"]) == ("m-1", "")
        # The agent cannot name a scope.
        r = await c.post(
            "/api/cards/agent/request-hook", json={**ASK, "scope_bot": ""}, headers=AGENT
        )
        assert r.status == 400
        assert state._hook_store.list_all() == []
        # The person ticks the folder instead of the bot: the card re-previews.
        r = await c.post(
            f"/api/cards/{card['id']}/preview",
            json={
                "params": {**card["params"], "scope_bot": "", "scope_folder": REPO},
                "revision": card["revision"],
            },
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status == 200, await r.text()
        ticked = await r.json()
        step = ticked["plan"]["apply"][0]
        assert (step["body"]["scope_bot"], step["body"]["scope_folder"]) == ("", REPO)
        # A replay of the plan shown before the tick is refused.
        r = await c.post(first["path"], json=first["body"], headers=_step(ticked))
        assert r.status in (400, 403, 409), await r.text()
        assert state._hook_store.list_all() == []
        r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
        live = await r.json()
        assert live["plan"]["apply"][0]["body"] == step["body"]
        # The press creates exactly what the boxes showed, as a hook like any other.
        r = await c.post(step["path"], json=step["body"], headers=_step(live))
        assert r.status == 200, await r.text()
        (hook,) = state._hook_store.list_all()
        assert (hook.scope_bot, hook.scope_folder, hook.command) == ("", REPO, GUARD)
        assert hook.id in {
            h["id"] for h in json.loads((tmp_path / "hooks.json").read_text())["hooks"]
        }
        r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
        applied = await r.json()
        assert applied["status"] == "applied", applied
        assert REPO in applied["title"]
        undo = applied["plan"]["undo"][0]
        r = await c.delete(undo["path"], headers=_step(applied, "undo"))
        assert r.status == 200, await r.text()
        assert state._hook_store.list_all() == []

    _run(state, go, monkeypatch)


def test_a_cancelled_card_creates_nothing(tmp_path, monkeypatch):
    state = _State(tmp_path)

    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=ASK, headers=AGENT)
        card = await r.json()
        step = card["plan"]["apply"][0]
        r = await c.post(
            f"/api/cards/{card['id']}/cancel",
            json={"revision": card["revision"]},
            headers={"X-Test-Auth": "owner"},
        )
        assert r.status in (200, 204), await r.text()
        r = await c.post(step["path"], json=step["body"], headers=_step(card))
        assert r.status >= 400, await r.text()
        assert state._hook_store.list_all() == []

    _run(state, go, monkeypatch)


def test_undo_after_an_edit_on_the_hooks_tab_keeps_the_edit(tmp_path, monkeypatch):
    import kiro_crew.hooks as hooks_facade

    state = _State(tmp_path)
    monkeypatch.setattr(hooks_facade, "get_global_hook_store", lambda: state._hook_store)

    async def go(c):
        r = await c.post("/api/cards/agent/request-hook", json=ASK, headers=AGENT)
        card = await r.json()
        r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
        live = await r.json()
        step = live["plan"]["apply"][0]
        r = await c.post(step["path"], json=step["body"], headers=_step(live))
        assert r.status == 200, await r.text()
        (hook,) = state._hook_store.list_all()
        # Run counts change on every fire and are no edit.
        state._hook_store.get(hook.id).run_count += 3
        state._hook_store.update(hook.id, {"command": "exit 0"})
        r = await c.get(f"/api/cards/agent/status?card_id={card['id']}", headers=AGENT)
        applied = await r.json()
        undo = applied["plan"]["undo"][0]
        r = await c.delete(undo["path"], headers=_step(applied, "undo"))
        assert r.status == 409, await r.text()
        assert state._hook_store.get(hook.id).command == "exit 0"

    _run(state, go, monkeypatch)


def test_a_conditional_delete_refuses_a_hook_edited_since(tmp_path):
    from kiro_crew.change_card_hook import hook_settings
    from kiro_crew.hooks import HookChanged

    store = ScriptHookStore(tmp_path)
    hook = store.create(
        {"name": "No git checkout in the live checkout", "event": "PreToolUse", "command": GUARD}
    )
    created = hook_settings(hook)
    store.update(hook.id, {"command": "exit 0"})
    with pytest.raises(HookChanged):
        store.delete(hook.id, if_unchanged=created)
    assert store.get(hook.id).command == "exit 0"
    assert store.delete(hook.id, if_unchanged=hook_settings(store.get(hook.id)))


def test_undo_is_not_refused_by_a_bot_rename():
    from kiro_crew.dashboard.change_cards_readers import comparable_state

    settings = {"name": "x", "command": GUARD}
    before = {"bot_name": "Ray Bot", "hook": settings}
    after = {"bot_name": "Renamed Bot", "hook": settings}
    assert comparable_state(KIND, before) == comparable_state(KIND, after)


def test_the_request_route_declares_its_action():
    from kiro_crew.dashboard.route_access import ROUTES

    assert ("POST", "/api/cards/agent/request-hook") in ROUTES


def test_a_channel_linked_chat_offers_its_own_slots_folder(tmp_path, monkeypatch):
    """A linked chat's turns run on the channel's key; the card still offers its project."""
    from types import SimpleNamespace

    from kiro_crew import hook_scope
    from kiro_crew.dashboard.handlers._shared_workspace import install_hook_scope_projects

    monkeypatch.setattr(hook_scope, "_member_id_for", lambda sk: "")
    linked = SimpleNamespace(
        key="chat-7", linked_session_key="slack:C1:1700.1", project=str(tmp_path)
    )
    install_hook_scope_projects(SimpleNamespace(_slots={"chat-7": linked}))
    assert request_hook._offered_scope("slack:C1:1700.1") == ("", os.path.realpath(tmp_path))
