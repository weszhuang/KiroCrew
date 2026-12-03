"""Credential redaction of every relayed text and JSON body.

A relayed pane reaches the remote on the manager-held owner session, so a remote
handler that returns stored text without a credential scan (an editor read, a
stored definition) would hand a live credential to the capability holder. Rather
than find each such handler, the relay itself runs the repository's credential
redaction (:func:`kiro_crew.security.redaction.redact_credentials`) over every
text and JSON body before it leaves the hub, whatever the remote owner's redaction
switch says.

The body is buffered up to :data:`SCAN_MAX_BYTES`; a larger one is refused rather
than passed unscanned or buffered without limit. Binary bodies and streams
(``text/event-stream``, NDJSON) are not touched: a stream cannot be held whole,
and its frames are the chat transcript the remote already redacts per audience.
"""

from __future__ import annotations

from typing import Any

from kiro_crew.security.redaction import redact_credentials
from kiro_crew.security.redaction_switch import always_scan

#: The largest text or JSON body the relay scans. A dashboard read is far below
#: it (file reads are capped well under it on the remote).
SCAN_MAX_BYTES = 8 * 1024 * 1024

#: Text types that are streams, never held whole.
_STREAM_TYPES = frozenset({"text/event-stream", "application/x-ndjson", "application/jsonl"})


def scans_body(content_type: str | None) -> bool:
    """Whether a body of *content_type* is scanned: ``text/*``, ``application/json``
    and any ``+json`` type, minus the stream types."""
    ct = (content_type or "").split(";")[0].strip().lower()
    if not ct or ct in _STREAM_TYPES:
        return False
    return ct.startswith("text/") or ct == "application/json" or ct.endswith("+json")


class BodyTooLarge(Exception):
    """The body passed :data:`SCAN_MAX_BYTES` and was not relayed."""


async def read_bounded(body_iter: Any, limit: int | None = None) -> bytes:
    """The whole body of *body_iter*, or :class:`BodyTooLarge` once it passes
    *limit* (default :data:`SCAN_MAX_BYTES`). Reading stops at the first chunk past
    the limit, so the hub never holds more than *limit* plus one chunk."""
    if body_iter is None:
        return b""
    if limit is None:
        limit = SCAN_MAX_BYTES
    chunks: list[bytes] = []
    total = 0
    async for chunk in body_iter.iter_chunked(65536):
        total += len(chunk)
        if total > limit:
            raise BodyTooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def redact_body(raw: bytes) -> bytes:
    """*raw* with every credential the redaction table reads masked.

    Decoded as UTF-8 with ``surrogateescape``, so bytes that are not UTF-8 survive
    unchanged and the text around them is still scanned."""
    text = raw.decode("utf-8", errors="surrogateescape")
    # In full whatever scope the hub request runs in: the owner's redaction switch
    # governs what the owner reads, never what a capability holder receives.
    with always_scan():
        cleaned, _warnings = redact_credentials(text)
    if cleaned == text:
        return raw
    return cleaned.encode("utf-8", errors="surrogateescape")
