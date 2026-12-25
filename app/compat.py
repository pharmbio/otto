"""Compatibility shims for the installed LangGraph stack.

``langgraph-checkpoint-sqlite`` (2.0.x) persists checkpoint *metadata* through
``JsonPlusSerializer.dumps`` / ``.loads``. Newer ``langgraph-checkpoint``
releases (>= 3) dropped those two methods in favour of ``dumps_typed`` /
``loads_typed``. When both are installed together — the common result of
upgrading ``langgraph`` without pinning the sqlite saver — the app breaks in the
two most user-visible ways possible:

  * every turn dies with
    ``AttributeError: 'JsonPlusSerializer' object has no attribute 'dumps'``;
  * every past conversation reads back *empty*, because the read path raises
    and the caller treats "no history" and "could not load history" alike.

Re-adding the two methods with their historical JSON behaviour restores both.
Old rows stay readable (they were written as JSON) and new rows keep the same
format, so nothing is migrated and downgrading again is safe.

``ensure_checkpoint_compat()`` is idempotent and is called by
``app.agent_runner`` on import, before any saver is constructed.
"""

from __future__ import annotations

import json
from typing import Any, Optional

# Human-readable note about what (if anything) was patched, so the UI can say so
# instead of leaving the user guessing why things suddenly work.
_status: Optional[str] = None
_applied = False


def _json_default(obj: Any) -> Any:
    """Last-resort encoder for metadata values JSON can't represent natively."""
    for attr in ("model_dump", "dict"):
        method = getattr(obj, attr, None)
        if callable(method):
            try:
                return method()
            except Exception:  # pragma: no cover - defensive
                break
    return str(obj)


def ensure_checkpoint_compat() -> Optional[str]:
    """Patch the checkpoint serializer if the installed combination needs it.

    Returns a short description of what was patched, or ``None`` when the
    installed versions already agree (the normal case on a clean install).
    """
    global _applied, _status
    if _applied:
        return _status

    _applied = True
    try:
        from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
    except Exception:  # pragma: no cover - langgraph missing entirely
        return None

    needs_dumps = not hasattr(JsonPlusSerializer, "dumps")
    needs_loads = not hasattr(JsonPlusSerializer, "loads")
    if not (needs_dumps or needs_loads):
        return None

    if needs_dumps:

        def dumps(self, obj: Any) -> bytes:
            return json.dumps(obj, default=_json_default).encode("utf-8")

        JsonPlusSerializer.dumps = dumps  # type: ignore[attr-defined]

    if needs_loads:

        def loads(self, data: Any) -> Any:
            if not data:
                return {}
            return self.loads_typed(("json", data))

        JsonPlusSerializer.loads = loads  # type: ignore[attr-defined]

    _status = (
        "Patched JsonPlusSerializer.dumps/loads — langgraph-checkpoint-sqlite is "
        "older than langgraph-checkpoint. Conversation saving works, but pinning "
        "matching versions is the durable fix."
    )
    return _status


def compat_note() -> Optional[str]:
    """The note from the last :func:`ensure_checkpoint_compat` call, if any."""
    return _status
