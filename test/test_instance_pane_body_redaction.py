"""The relay's text-body credential pass: what it scans, its bound, its bytes."""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew.dashboard.instance_pane_body_redaction import (
    BodyTooLarge,
    read_bounded,
    redact_body,
    scans_body,
)
from kiro_crew.testing.synthetic_credentials import github_classic


class _Body:
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.read = 0

    async def iter_chunked(self, _size: int):
        for chunk in self.chunks:
            self.read += 1
            yield chunk


@pytest.mark.parametrize(
    "content_type",
    ["text/plain", "text/html; charset=utf-8", "application/json", "application/vnd.x+json"],
)
def test_text_and_json_bodies_are_scanned(content_type: str) -> None:
    assert scans_body(content_type) is True


@pytest.mark.parametrize(
    "content_type",
    [
        None,
        "",
        "application/octet-stream",
        "image/png",
        "text/event-stream",
        "application/x-ndjson",
    ],
)
def test_binary_and_stream_bodies_are_not_scanned(content_type: str | None) -> None:
    assert scans_body(content_type) is False


def test_a_body_is_read_whole_under_the_limit() -> None:
    assert asyncio.run(read_bounded(_Body(b"ab", b"cd"), limit=4)) == b"abcd"
    assert asyncio.run(read_bounded(None)) == b""


def test_reading_stops_at_the_first_chunk_past_the_limit() -> None:
    body = _Body(b"abc", b"def", b"ghi")
    with pytest.raises(BodyTooLarge):
        asyncio.run(read_bounded(body, limit=4))
    assert body.read == 2, "nothing after the chunk that crossed the limit is read"


def test_a_stored_credential_is_masked() -> None:
    secret = github_classic()
    out = redact_body(f'{{"content": "deploy with {secret}"}}'.encode())
    assert secret.encode() not in out
    assert out.startswith(b'{"content": "deploy with ')


def test_a_clean_body_is_returned_as_is_and_non_utf8_bytes_survive() -> None:
    clean = b"plain \xff text"
    assert redact_body(clean) is clean
    secret = github_classic()
    out = redact_body(b"\xff " + secret.encode())
    assert out.startswith(b"\xff ") and secret.encode() not in out
