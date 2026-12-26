"""What sandbox code may not reach: the lab platform.

``python_executor`` authorises ``requests``, ``httpx`` and the agent's own
packages (``core/tools/python_executor.py``), so the sandbox resolves
``from core.platform... import y``. A skill could POST a test to the platform
itself, or import the
adapter's ``submit`` and call it. Starting a run is the one thing the human
approves file by file, so it must not be reachable from a tool call — and that
has to hold in code, not in a skill's wording.

While ``sandbox()`` is entered, every connection to the platform's address is
refused unless it comes from ``permitted()``, which only the read client uses.
One wrapper around ``socket.socket.connect`` catches ``requests``, ``httpx`` and
anything else that opens a socket. Outside the sandbox, and for every other
address, nothing changes: the skills that call public APIs keep working.

The address is read from the active adapter at connect time (``active.py``), so
pointing the adapter at another service guards that one instead.
"""

from __future__ import annotations

import socket
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterator

# The sentence a refusal carries, so the model reads why rather than a socket error.
BLOCKED_HINT = "the lab platform is not reachable from python_executor"

MESSAGE = (
    f"Otto: {BLOCKED_HINT}. A run starts only after the human approved the files, "
    "and then the graph submits them. Read the service with the washer_service skill's "
    "WasherReadClient instead."
)


class PlatformBlocked(OSError):
    """Raised in place of connecting: sandbox code reached for the platform."""


_in_sandbox: ContextVar[bool] = ContextVar("otto_in_sandbox", default=False)
_permitted: ContextVar[bool] = ContextVar("otto_platform_read", default=False)


@contextmanager
def sandbox() -> Iterator[None]:
    """Code the model wrote runs in here (``python_executor``)."""
    token = _in_sandbox.set(True)
    try:
        yield
    finally:
        _in_sandbox.reset(token)


@contextmanager
def permitted() -> Iterator[None]:
    """One read request of the platform's read client: allowed through."""
    token = _permitted.set(True)
    try:
        yield
    finally:
        _permitted.reset(token)


def in_sandbox() -> bool:
    """True while model-written code is running (``submit`` refuses then)."""
    return _in_sandbox.get()


# ---------------------------------------------------------------------------- #
# The guard
# ---------------------------------------------------------------------------- #
# ``connect`` is given a resolved address, so "localhost" has to be resolved too
# (it is both 127.0.0.1 and ::1). Cached: this runs on every connect made from
# the sandbox.
_resolved: dict[tuple[str, int], frozenset] = {}


def _addresses(host: str, port: int) -> frozenset:
    key = (host, port)
    if key not in _resolved:
        try:
            _resolved[key] = frozenset(
                info[4][:2] for info in socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
            )
        except OSError:
            _resolved[key] = frozenset({key})
    return _resolved[key]


def _platform_addresses() -> list[tuple[str, int]]:
    """Every address the active adapter claims; imported here to keep the module one-way.

    ``addresses()`` is the optional form, for an adapter whose service is reachable at more
    than one of them — the washer's is, because the simulation's GUI answers on a port of its
    own and is no more read-only than the service. An adapter with only ``address()`` is
    unchanged.
    """
    try:
        from core.platform.active import adapter

        found = getattr(adapter, "addresses", None)
        return list(found()) if found else [one for one in (adapter.address(),) if one]
    except Exception:  # pragma: no cover - a half-configured adapter guards nothing
        return []


def _is_platform(address: object) -> bool:
    if not isinstance(address, tuple) or len(address) < 2:
        return False  # a unix socket is not the platform
    here = tuple(address[:2])
    return any(here in _addresses(*wanted) for wanted in _platform_addresses())


_real_connect = socket.socket.connect


def _connect(self, address):
    if _in_sandbox.get() and not _permitted.get() and _is_platform(address):
        raise PlatformBlocked(MESSAGE)
    return _real_connect(self, address)


def install() -> None:
    """Wrap ``socket.socket.connect`` once."""
    if getattr(socket.socket.connect, "__otto_guard__", False):
        return
    _connect.__otto_guard__ = True  # type: ignore[attr-defined]
    socket.socket.connect = _connect  # type: ignore[method-assign]


install()
