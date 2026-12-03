"""The header the pane relay sets on every request it forwards to a remote.

Its own leaf module (no imports) so the remote's owner-view seams can read it
without importing the relay route.
"""

from __future__ import annotations

from typing import Any

#: Present on a request the pane relay forwarded for a capability holder. Every
#: site that decides "the machine owner sees this unredacted" also asks
#: :func:`relayed_by_pane`, so a relayed pane always reads credential-redacted.
PANE_RELAY_MARKER = "X-Kirocrew-Pane-Relay"


def relayed_by_pane(request: Any) -> bool:
    """Whether *request* came through the pane relay. The marker can only take an
    owner's unredacted view away, so a caller that sends it unasked only redacts
    its own view. A request with no readable headers is not relayed."""
    headers = getattr(request, "headers", None)
    try:
        value = headers.get(PANE_RELAY_MARKER) if headers is not None else None
        # Only a real header value counts: a stand-in mapping that answers every
        # lookup with an object is not a relayed request.
        return isinstance(value, str) and bool(value)
    except Exception:
        return False


#: The approval answers that decide one call and nothing after it. Every other
#: answer (trusting a tool, command or base, "always allow", yolo) leaves a
#: standing grant that outlives the pane capability.
ONE_CALL_APPROVALS = frozenset(
    {"approved", "rejected", "rejected_once", "approve", "reject", "reject_once"}
)

#: The refusal code for a standing approval sent through the pane relay.
STANDING_APPROVAL_REFUSED = "relayed_pane_one_call_only"


def refuses_standing_approval(request: Any, action: Any) -> bool:
    """Whether *action* is an approval answer a relayed pane may not give: any
    answer that grants past the one call it decides."""
    return relayed_by_pane(request) and action not in ONE_CALL_APPROVALS
