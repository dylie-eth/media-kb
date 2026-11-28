"""Video status enum and the transition table (data, not ifs)."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Final

from mkb.core.errors import IllegalTransition


class Status(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    DONE = "done"
    RETRY = "retry"
    DEAD = "dead"
    GONE = "gone"


TRANSITIONS: Final[Mapping[Status, frozenset[Status]]] = {
    Status.PENDING: frozenset({Status.PROCESSING}),
    Status.PROCESSING: frozenset({Status.DONE, Status.RETRY, Status.DEAD, Status.GONE, Status.PENDING}),
    Status.RETRY: frozenset({Status.PENDING, Status.DEAD}),
    Status.DONE: frozenset({Status.PENDING}),
    Status.DEAD: frozenset({Status.PENDING}),
    Status.GONE: frozenset(),
}
TERMINAL: Final = frozenset({Status.DONE, Status.DEAD, Status.GONE})


def check_transition(frm: Status, to: Status) -> None:
    if to not in TRANSITIONS[frm]:
        raise IllegalTransition(f"{frm} -> {to}")
