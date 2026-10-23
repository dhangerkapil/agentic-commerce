"""A value that must never be printed, logged, serialized or compared by accident."""

from __future__ import annotations

import hmac


class SecretValue:
    """Holds a secret string. Its repr, str and format say nothing about the contents.

    Equality is constant-time and only against another :class:`SecretValue`, so a secret
    cannot be confirmed by comparing it to a guessed plain string in a log line or a test
    assertion that then prints both sides. ``reveal`` is the one way out, and it is named
    so that every use of it is easy to find.
    """

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        if not isinstance(value, str):
            raise TypeError("SecretValue holds a string")
        self._value = value

    def reveal(self) -> str:
        return self._value

    def __bool__(self) -> bool:
        return bool(self._value)

    def __repr__(self) -> str:
        return "SecretValue(<redacted>)"

    __str__ = __repr__

    def __format__(self, spec: str) -> str:
        return repr(self)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, SecretValue):
            return NotImplemented
        return hmac.compare_digest(self._value.encode("utf-8"), other._value.encode("utf-8"))

    def __hash__(self) -> int:  # pragma: no cover - deliberately unhashable by content
        raise TypeError("SecretValue is not hashable")

    def __reduce__(self) -> tuple:
        raise TypeError("SecretValue cannot be pickled")
