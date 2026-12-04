"""``POST /api/cards/agent/request-hook``: an agent's ``propose_hook`` becomes a hook card.

Any chat or bot can ask, from a turn the person sent in the dashboard
(:func:`handlers.guide._resolve_agent_caller`). The body names the hook (``name``,
``does``, ``matcher``, ``command``) and why; it never names a scope. The gateway works out
what the card offers from the asking session itself:

* the bot the session belongs to (its own chat, or a task it started), by the
  bot's immutable ``member_id`` (``kiro_crew.hook_scope``);
* the folder of the project the chat is bound to, when it has one, resolved the way
  the store will store it.

The card pre-ticks the bot when there is one, else the folder; the person changes
the ticks before Create (:mod:`kiro_crew.change_card_hook`). The card lands in the
caller's own chat through ``propose_for_caller``; nothing is created until the
person presses it.
"""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from kiro_crew.change_card_hook import (
    KIND_HOOK_CREATE,
    PARAM_OFFER_BOT,
    PARAM_OFFER_FOLDER,
    PARAM_SCOPE_BOT,
    PARAM_SCOPE_FOLDER,
)
from kiro_crew.dashboard.guide_runs import GuideError
from kiro_crew.dashboard.handlers.guide import _audit, _deny, _json_body, _resolve_agent_caller

OP_REQUEST_HOOK = "cards.request_hook"

#: Request attribute: this request is an admitted ``hook.create`` card apply step
#: (set by ``change_cards`` before the route runs).
REQ_CARD_HOOK_CREATE = "card_hook_create_apply"
#: Set only by a ``hook.create`` card's Undo step: the settings the press created the
#: hook with. The delete route deletes it only while it still has them.
REQ_CARD_UNDO_HOOK_EXPECT = "card_undo_hook_expect"

_BODY_KEYS = frozenset({"name", "does", "matcher", "command", "reason"})

#: Why a caller gets words instead of a card: nobody who could press it sees it.
_CALLER_REFUSALS: dict[str, str] = {
    "subagent_caller": (
        "a subagent cannot raise a card; tell your parent session which hook would "
        "catch the mistake and let it ask"
    ),
    "unattended_caller": (
        "a scheduled run has nobody watching to create a hook; say in your result "
        "which hook would catch the mistake"
    ),
    "channel_caller": (
        "this message came from a messaging channel, and a hook card is shown only in "
        "the dashboard; tell the user which hook would catch the mistake"
    ),
    "not_user_turn": (
        "only a message the user sent in the dashboard can raise a hook card, not a "
        "task, a wake, a schedule or another session's message; a task tells its bot, "
        "and the bot asks when the user writes next"
    ),
}


def _caller_refusal(exc: GuideError) -> web.Response:
    message = _CALLER_REFUSALS.get(exc.code, exc.message.replace("guide", "card"))
    status = exc.status if exc.status in (400, 403, 404, 409, 429) else 400
    return _deny(status, exc.code, message)


def _bot_label(member_id: str) -> str | None:
    """The label the dashboard shows for the bot with *member_id*, or ``None``. Blocking."""
    from kiro_crew.agent_files import member_label
    from kiro_crew.config import KiroCrewConfig

    for name, agent in KiroCrewConfig.load().agents.items():
        if member_id and str(getattr(agent, "member_id", "") or "") == member_id:
            return member_label(name, agent)
    return None


def hook_snapshot(p: dict[str, Any], hook_id: str = "") -> dict[str, Any]:
    """What a ``hook.create`` card reads. Blocking.

    The offered bot's current label; once the card created a hook (*hook_id*, its
    evidence), also that hook's settings, so an Undo after the person edited the
    hook on the Hooks tab is refused as changed rather than deleting the edit.
    """
    bot = p.get(PARAM_OFFER_BOT) or ""
    out: dict[str, Any] = {"bot_name": _bot_label(bot) if bot else None}
    if hook_id:
        from kiro_crew.hooks import get_global_hook_store

        store = get_global_hook_store()
        hook = store.get(hook_id) if store is not None else None
        from kiro_crew.change_card_hook import hook_settings

        out["hook"] = hook_settings(hook) if hook is not None else None
    return out


def _offered_scope(sk: str) -> tuple[str, str]:
    """The bot and the folder the card offers for session *sk*: the same
    :func:`kiro_crew.hook_scope.scope_of` the hook is later judged by, so a
    channel-linked chat offers its own slot's project. Blocking."""
    from kiro_crew.hook_scope import scope_of

    return scope_of(sk)


async def api_cards_agent_request_hook(request: web.Request) -> web.Response:
    """POST /api/cards/agent/request-hook — ``{name, does, matcher?, command, reason?}`` → Card."""
    from kiro_crew.dashboard.handlers.change_cards import propose_for_caller

    try:
        slot_key, sk = await _resolve_agent_caller(request, OP_REQUEST_HOOK)
        body = await _json_body(request)
    except GuideError as exc:
        return _caller_refusal(exc)
    unknown = sorted(set(body) - _BODY_KEYS)
    if unknown:
        # The scope is the gateway's to offer and the person's to tick.
        _audit(sk, OP_REQUEST_HOOK, "denied", "unknown_field")
        return _deny(400, "invalid_body", f"unknown field '{unknown[0][:64]}'")
    bot, folder = await asyncio.to_thread(_offered_scope, sk)
    params = {
        "name": body.get("name"),
        "does": body.get("does"),
        "matcher": body.get("matcher", ""),
        "command": body.get("command"),
        PARAM_OFFER_BOT: bot,
        PARAM_OFFER_FOLDER: folder,
        # Pre-ticked: the bot when the chat is one, else the chat's folder.
        PARAM_SCOPE_BOT: bot,
        PARAM_SCOPE_FOLDER: "" if bot else folder,
    }
    return await propose_for_caller(
        request, slot_key, sk, kind=KIND_HOOK_CREATE, params=params, reason=body.get("reason")
    )
