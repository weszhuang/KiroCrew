"""``ctx.slack``: an app posts and edits its own messages in a configured Slack channel.

An app that mirrors its work into the team's Slack (an incident board: one message per
incident, edited as it changes, a reply in its thread reaching the investigation) needs
the gateway's Slack connection. Before this seam such an app read the client and the
session linker off the dashboard state by private name, which hands it every channel the
bot can reach, every message the bot ever posted and every thread on the session map.
The owner's ruling on that reach (D7, option A, "declare, then grant by scope") is: post
and edit only in a configured channel, link a thread only to the app's own slot, and show
the capability at install. So this seam (App Kit level 47):

* is a declared capability: ``permissions.slack`` as the literal ``true``, a staged grant
  family (``apps/slack_grant.py``): shown at the trust prompt and in the CLI's install
  summary, approved by an install, held back on an update that adds it. ``ctx.slack`` is
  ``None`` without it.
* is checked by the host on every call, never only when the context was built: the live
  manifest must still declare it, the owner's approval must hold it, and the owner's
  enable must stand, read from the sandbox-sealed marker
  (``host_exec_grants.host_exec_granted``), not from ``installed.json``.
* posts only into a configured channel: a key of ``slack.channels`` in the gateway's
  config, a channel the owner set up for Kiro Crew in Settings > Slack. The config is
  read-only to every sandbox, so neither the app's agent nor its sandboxed code can add
  one. A config that cannot be read configures none.
* edits, threads under and links only the app's own messages: the gateway records every
  message it posted for the app (``apps/app_slack_posts.py``), and a timestamp it did not
  record is refused, because the one bot posts for every session and Slack lets it edit
  each of those messages.
* links a thread only to a live chat slot the app owns (``slot._app`` is the app's name,
  the ownership rule of the app-owned chat slots), through the dashboard's own
  ``alink_slack``, which writes the session map off the event loop.
* posts display blocks only: a button, a menu, an input or any element with an
  ``action_id`` or ``block_id`` is refused, because the gateway routes a Slack click to
  its own handlers by those ids, so a button on an app's message could run a gateway
  control under the owner's click.
  Nor anything that makes Slack fetch remote media (an image), which the gateway's
  client refuses too.
* redacts everything it posts with the gateway's outbound pass (``ctx.scrub.outbound``),
  the text and every string in the blocks, on top of whatever the app did; a host whose
  redaction cannot compose posts nothing.

Every post, edit and link, allowed or refused, writes one Security Event Log row with the
app as the caller (``app:<name>``) and source ``app_context``, so a refusal is always a
denial row. The two read-only predicates, :meth:`AppSlackSDK.available` and
:meth:`AppSlackSDK.allows_channel`, write none: they only answer. Nothing here names an
app, and nothing holds per-caller state.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Iterable
from typing import Any, NoReturn

logger = logging.getLogger(__name__)

#: A Slack channel id: ``C`` (public), ``G`` (private) or ``D`` (direct), then upper-case
#: letters and digits.
CHANNEL_RE = re.compile(r"[CDG][A-Z0-9]{2,63}\Z")
#: A Slack message timestamp, ``<seconds>.<micros>``.
TS_RE = re.compile(r"[0-9]{1,12}\.[0-9]{1,9}\Z")

#: The manifest key under ``permissions`` that declares this capability.
PERMISSION = "slack"

#: Refused: the live manifest does not declare ``permissions.slack``.
NOT_DECLARED = "not_declared"
#: Refused: an update added the declaration and the owner has not approved it yet.
NOT_APPROVED = "not_approved"
#: Refused: the owner's enable marker is absent, or the grant cannot be read.
NOT_ENABLED = "not_enabled"
#: Refused: an argument that is not the shape the call takes.
INVALID_ARGUMENT = "invalid_argument"
#: Refused: the channel is not a key of the gateway's ``slack.channels``.
CHANNEL_NOT_CONFIGURED = "channel_not_configured"
#: Refused: the timestamp names no message the gateway posted for this app.
NOT_OWN_MESSAGE = "not_own_message"
#: Refused: no live chat slot this app owns has the key.
NOT_OWN_SLOT = "not_own_slot"
#: Raised as :class:`AppSlackUnavailable`: the gateway has no Slack connection.
SLACK_UNAVAILABLE = "slack_unavailable"

#: The longest message text a call takes, Slack's own limit for ``text``.
MAX_TEXT_CHARS = 40_000
#: The most blocks one message takes, Slack's own limit.
MAX_BLOCKS = 50
#: The largest serialized ``blocks`` a call takes.
MAX_BLOCKS_BYTES = 64 * 1024
#: The longest slot key :meth:`AppSlackSDK.link_thread` takes.
MAX_SLOT_KEY_CHARS = 256

#: The Block Kit types a message may carry: display blocks, text objects and rich text.
#: Anything else (a button, a menu, an input, an ``actions`` block) is interactive and
#: refused, since the gateway dispatches Slack clicks to its own handlers by id. No
#: ``image``: the gateway's client refuses every block that makes Slack fetch remote
#: media (``slack.client.blocks_request_remote_media``), and so does this seam.
DISPLAY_TYPES = frozenset(
    {
        "section",
        "context",
        "divider",
        "header",
        "rich_text",
        "mrkdwn",
        "plain_text",
        "rich_text_section",
        "rich_text_list",
        "rich_text_preformatted",
        "rich_text_quote",
        "text",
        "link",
        "emoji",
        "user",
        "usergroup",
        "channel",
        "broadcast",
        "date",
    }
)

_OP_POST = "slack_post"
_OP_UPDATE = "slack_update"
_OP_LINK = "slack_link_thread"


class AppSlackRefused(PermissionError):
    """``ctx.slack`` refused the call before touching Slack; :attr:`code` says why."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AppSlackUnavailable(RuntimeError):
    """The gateway has no Slack connection to post with (:data:`SLACK_UNAVAILABLE`)."""

    code = SLACK_UNAVAILABLE

    def __init__(self) -> None:
        super().__init__(SLACK_UNAVAILABLE)


def _audit(app_name: str, operation: str, outcome: str, *, resources: str, error: str) -> None:
    """One row for one decision, the app as the caller. Best effort, as admission's is."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=f"app:{app_name}",
            operation=operation,
            outcome=outcome,
            source="app_context",
            resources=resources,
            error=error,
        )
    except Exception:  # noqa: BLE001 - the decision stands whether or not it is logged
        logger.debug("app slack audit failed", exc_info=True)


def grant_refusal(app_name: str) -> str:
    """Why *app_name* may not use the seam now, or ``""``. Blocking; fails closed."""
    from kiro_crew.apps.slack_grant import SLACK

    return SLACK.refusal(app_name)


def configured_channels() -> frozenset[str]:
    """The channel ids the gateway's config sets up (keys of ``slack.channels``). Blocking.

    A config that cannot be loaded configures none, so every channel is refused.
    """
    try:
        from kiro_crew.config.loader import KiroCrewConfig

        channels = KiroCrewConfig.load().slack_channels
    except Exception:  # noqa: BLE001 - an unreadable config configures no channel
        logger.warning("the Slack channel config could not be read; no channel is configured")
        return frozenset()
    if not isinstance(channels, dict):
        return frozenset()
    return frozenset(key for key in channels if isinstance(key, str))


def _is_channel(value: Any) -> bool:
    return isinstance(value, str) and CHANNEL_RE.fullmatch(value) is not None


def _is_ts(value: Any) -> bool:
    return isinstance(value, str) and TS_RE.fullmatch(value) is not None


def _text_ok(text: Any) -> bool:
    return isinstance(text, str) and bool(text.strip()) and len(text) <= MAX_TEXT_CHARS


def _non_interactive(item: Any) -> bool:
    """Whether *item* holds no interactive element, at any depth.

    Every object with a ``type`` must be one of :data:`DISPLAY_TYPES`, and no object may
    carry an ``action_id`` or a ``block_id``: the gateway's Slack interaction handlers
    route a click on those ids alone, so a button on an app's message could run a
    gateway control (a channel setting, a session end) under the owner's click.
    """
    if isinstance(item, list):
        return all(_non_interactive(entry) for entry in item)
    if not isinstance(item, dict):
        return True
    if "action_id" in item or "block_id" in item:
        return False
    kind = item.get("type")
    if kind is not None and kind not in DISPLAY_TYPES:
        return False
    return all(_non_interactive(entry) for entry in item.values())


def _blocks_ok(blocks: Any) -> bool:
    if blocks is None:
        return True
    if not isinstance(blocks, list) or len(blocks) > MAX_BLOCKS:
        return False
    if not all(isinstance(block, dict) for block in blocks):
        return False
    try:
        size = len(json.dumps(blocks).encode("utf-8"))
    except (TypeError, ValueError, RecursionError):
        return False
    if size > MAX_BLOCKS_BYTES or not _non_interactive(blocks):
        return False
    # Deferred: the client module loads the Slack SDK, which only a post with blocks needs.
    from kiro_crew.slack.client import blocks_request_remote_media

    return not blocks_request_remote_media(blocks)


def _scrub(value: Any) -> Any:
    """*value* with every string through the gateway's outbound redaction.

    Raises what the pass raises (``PlatformCompositionError`` on a host whose companion
    could not compose), so the caller posts nothing.
    """
    from kiro_crew.apps.scrub_sdk import ScrubSDK

    scrub = ScrubSDK()

    def walk(item: Any) -> Any:
        if isinstance(item, str):
            return scrub.outbound(item).text
        if isinstance(item, list):
            return [walk(entry) for entry in item]
        if isinstance(item, dict):
            return {key: walk(entry) for key, entry in item.items()}
        return item

    return walk(value)


class AppSlackSDK:
    """``ctx.slack`` for one app: its own messages in configured channels, and thread links."""

    def __init__(self, app_name: str, http_app: Any = None) -> None:
        self._app_name = app_name
        self._http_app = http_app

    @property
    def app_name(self) -> str:
        return self._app_name

    # ── the gateway's state and client ──

    def _state(self) -> Any:
        getter = getattr(self._http_app, "get", None)
        return getter("state") if callable(getter) else None

    def _client(self) -> Any:
        return getattr(self._state(), "slack_client", None)

    # ── read-only predicates ──

    def available(self) -> bool:
        """Whether a post could go out now: the grant holds and Slack is connected. Blocking.

        Reads the grant (files), so call it through ``asyncio.to_thread`` from the event
        loop. Writes no audit row: it only answers.
        """
        if grant_refusal(self._app_name):
            return False
        return self._client() is not None

    def allows_channel(self, channel: str) -> bool:
        """Whether *channel* is a channel the owner configured for Kiro Crew. Blocking.

        Reads the gateway's config, so call it through ``asyncio.to_thread`` from the event
        loop. ``False`` for a value that is not a Slack channel id. Writes no audit row.
        """
        return _is_channel(channel) and channel in configured_channels()

    # ── the checks every write shares ──

    def _deny(self, operation: str, code: str, resources: str, error: str = "") -> NoReturn:
        _audit(self._app_name, operation, "denied", resources=resources, error=error or code)
        raise AppSlackRefused(code)

    def _gate(
        self,
        operation: str,
        channel: str,
        resources: str,
        own_ts: Iterable[str] = (),
    ) -> None:
        """Every check a write makes before Slack is touched. Blocking; raises a refusal."""
        refusal = grant_refusal(self._app_name)
        if refusal:
            self._deny(operation, refusal, resources)
        if channel not in configured_channels():
            self._deny(operation, CHANNEL_NOT_CONFIGURED, resources)
        from kiro_crew.apps import app_slack_posts

        for ts in own_ts:
            try:
                own = app_slack_posts.is_own(self._app_name, channel, ts)
            except Exception:  # noqa: BLE001 - an unreadable record proves nothing
                self._deny(operation, NOT_OWN_MESSAGE, resources, "post record unreadable")
            if not own:
                self._deny(operation, NOT_OWN_MESSAGE, resources)

    async def _require_client(self, operation: str, resources: str) -> Any:
        client = self._client()
        if client is None:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                operation,
                "failed",
                resources=resources,
                error=SLACK_UNAVAILABLE,
            )
            raise AppSlackUnavailable()
        return client

    async def _scrubbed(self, operation: str, resources: str, value: Any) -> Any:
        try:
            return _scrub(value)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                operation,
                "failed",
                resources=resources,
                error=f"redaction unavailable: {type(exc).__name__}",
            )
            raise

    # ── writes ──

    async def post(
        self,
        channel: str,
        text: str,
        *,
        blocks: list[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> str:
        """Post *text* (and *blocks*) in *channel*, and return the new message's timestamp.

        *channel* must be a configured channel; *thread_ts*, when given, must be one of
        this app's own messages there, so a reply lands only under a thread the app
        started. *blocks* hold display types only (:data:`DISPLAY_TYPES`, no ``action_id``
        or ``block_id``), so the message carries nothing a click runs, and nothing that
        makes Slack fetch remote media. The text and every
        string in the blocks go through the gateway's outbound redaction first. The message is recorded as the app's own, so :meth:`update` and
        :meth:`link_thread` accept it. Raises :class:`AppSlackRefused` before anything is
        sent, :class:`AppSlackUnavailable` with no Slack connection, and what the Slack
        client raised when the API call failed. ``""`` when Slack answered with no
        timestamp, after a ``failed`` row.
        """
        resources = f"channel={channel if _is_channel(channel) else '?'}"
        if (
            not _is_channel(channel)
            or not _text_ok(text)
            or not _blocks_ok(blocks)
            or (thread_ts is not None and not _is_ts(thread_ts))
        ):
            await asyncio.to_thread(self._deny, _OP_POST, INVALID_ARGUMENT, resources)
        own = (thread_ts,) if thread_ts is not None else ()
        await asyncio.to_thread(self._gate, _OP_POST, channel, resources, own)
        client = await self._require_client(_OP_POST, resources)
        safe_text = await self._scrubbed(_OP_POST, resources, text)
        safe_blocks = await self._scrubbed(_OP_POST, resources, blocks)
        try:
            if safe_blocks:
                ts = await client.post_blocks(channel, safe_blocks, safe_text, thread_ts=thread_ts)
            else:
                ts = await client.post_message(channel, safe_text, thread_ts=thread_ts)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_POST,
                "failed",
                resources=resources,
                error=type(exc).__name__,
            )
            raise
        if not _is_ts(ts):
            await asyncio.to_thread(
                _audit, self._app_name, _OP_POST, "failed", resources=resources, error="no ts"
            )
            return ""
        resources = f"{resources} ts={ts}"
        await asyncio.to_thread(self._record_post, channel, ts, resources)
        return str(ts)

    def _record_post(self, channel: str, ts: str, resources: str) -> None:
        from kiro_crew.apps import app_slack_posts

        try:
            app_slack_posts.record(self._app_name, channel, ts)
        except Exception as exc:  # noqa: BLE001 - the message is out; it is just not editable
            logger.warning("app %s: a posted Slack message could not be recorded", self._app_name)
            _audit(
                self._app_name,
                _OP_POST,
                "allowed",
                resources=resources,
                error=f"not recorded: {type(exc).__name__}",
            )
            return
        _audit(self._app_name, _OP_POST, "allowed", resources=resources, error="")

    async def update(
        self,
        channel: str,
        ts: str,
        *,
        text: str,
        blocks: list[dict[str, Any]] | None = None,
    ) -> None:
        """Edit the app's own message *ts* in *channel* to *text* (and *blocks*).

        The same checks as :meth:`post`, and *ts* must be a message the gateway posted
        for this app. Raises like :meth:`post`.
        """
        resources = (
            f"channel={channel if _is_channel(channel) else '?'} ts={ts if _is_ts(ts) else '?'}"
        )
        shape_ok = _is_channel(channel) and _is_ts(ts) and _text_ok(text) and _blocks_ok(blocks)
        if not shape_ok:
            await asyncio.to_thread(self._deny, _OP_UPDATE, INVALID_ARGUMENT, resources)
        await asyncio.to_thread(self._gate, _OP_UPDATE, channel, resources, (ts,))
        client = await self._require_client(_OP_UPDATE, resources)
        safe_text = await self._scrubbed(_OP_UPDATE, resources, text)
        safe_blocks = await self._scrubbed(_OP_UPDATE, resources, blocks)
        try:
            await client.update_message(channel, ts, text=safe_text, blocks=safe_blocks)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_UPDATE,
                "failed",
                resources=resources,
                error=type(exc).__name__,
            )
            raise
        await asyncio.to_thread(
            _audit, self._app_name, _OP_UPDATE, "allowed", resources=resources, error=""
        )

    async def link_thread(self, slot_key: str, channel: str, thread_ts: str) -> None:
        """Route replies in the app's own thread *thread_ts* to its own chat slot *slot_key*.

        ``DashboardState.alink_slack``, after the grant, a configured *channel*, a
        *thread_ts* the gateway posted for this app there, and a live slot under
        *slot_key* that this app owns (``slot._app``). The ownership check and the link's
        in-memory handoff run on the event loop with no await between them, so the slot
        cannot change hands in the gap; the session map's write lands off the loop. Raises
        :class:`AppSlackRefused`, :class:`AppSlackUnavailable` with no dashboard state,
        and what the link raised.
        """
        key_ok = isinstance(slot_key, str) and 0 < len(slot_key) <= MAX_SLOT_KEY_CHARS
        resources = (
            f"slot={slot_key if key_ok else '?'} "
            f"channel={channel if _is_channel(channel) else '?'} "
            f"ts={thread_ts if _is_ts(thread_ts) else '?'}"
        )
        if not key_ok or not _is_channel(channel) or not _is_ts(thread_ts):
            await asyncio.to_thread(self._deny, _OP_LINK, INVALID_ARGUMENT, resources)
        await asyncio.to_thread(self._gate, _OP_LINK, channel, resources, (thread_ts,))
        state = self._state()
        linker = getattr(state, "alink_slack", None)
        getter = getattr(state, "get_slot", None)
        if not callable(linker) or not callable(getter):
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_LINK,
                "failed",
                resources=resources,
                error=SLACK_UNAVAILABLE,
            )
            raise AppSlackUnavailable()
        slot = getter(slot_key)
        if slot is None or getattr(slot, "_app", "") != self._app_name:
            await asyncio.to_thread(self._deny, _OP_LINK, NOT_OWN_SLOT, resources)
        try:
            await linker(slot_key, thread_ts, channel)
        except Exception as exc:
            await asyncio.to_thread(
                _audit,
                self._app_name,
                _OP_LINK,
                "failed",
                resources=resources,
                error=type(exc).__name__,
            )
            raise
        await asyncio.to_thread(
            _audit, self._app_name, _OP_LINK, "allowed", resources=resources, error=""
        )


__all__ = [
    "CHANNEL_NOT_CONFIGURED",
    "CHANNEL_RE",
    "DISPLAY_TYPES",
    "INVALID_ARGUMENT",
    "MAX_BLOCKS",
    "MAX_BLOCKS_BYTES",
    "MAX_SLOT_KEY_CHARS",
    "MAX_TEXT_CHARS",
    "NOT_APPROVED",
    "NOT_DECLARED",
    "NOT_ENABLED",
    "NOT_OWN_MESSAGE",
    "NOT_OWN_SLOT",
    "PERMISSION",
    "SLACK_UNAVAILABLE",
    "TS_RE",
    "AppSlackRefused",
    "AppSlackSDK",
    "AppSlackUnavailable",
    "configured_channels",
    "grant_refusal",
]
