"""The lab platform behind the graph: one adapter module, chosen here.

``agents/lab_platform.py`` never names a service. It asks the adapter for the
work the human has just approved, submits it, follows it, and turns the outcome
into a ``PlatformEvent``. Everything that knows about *this* service — its URL,
its endpoints, what a job looks like — lives in the adapter module and nowhere
else.

An adapter is a plain module with six names, plus one optional:

==========================  ==================================================
``NAME``                    what to call the service in a message
``PENDING/FINISHED/FAILED`` the run states ``poll`` reports
``address()``               ``(host, port)`` the sandbox may not reach, or None
``addresses()``             optional: every ``(host, port)`` the sandbox may not reach, for
                            a service that answers on more than one. Given, it replaces
                            ``address()`` for the guard — the washer's simulation GUI is a
                            second port and no more read-only than the service itself.
``jobs_from(approved)``     ``[{"label": str, "source": str, "payload": ...}]`` — the
                            approved artifacts this service can run. ``source`` is the
                            artifact's path, which is what identifies a job; ``label`` is
                            only what to call it in a message. ``[]`` means the service has
                            nothing to do with them, and the human stands in for
                            the platform instead.
``submit(jobs)``            ``([{"label": str, "id": str}], [problem lines], [jobs])``.
                            The only place a run is started: plain code, run
                            after the approval, never from a tool call, and it
                            never retries by itself. The third list is the jobs it
                            did **not** send and that need no edit — a platform with no
                            room, say. They stay the caller's to send again, and each
                            carries a ``note`` saying why it waited. A job that cannot run
                            as it stands, or that may already have started, belongs in
                            ``problems`` and not there: whatever an adapter leaves out of
                            both lists is gone, and a round quietly loses an arm.
``poll(refs)``              ``[{**ref, "state": ..., "detail": str}]``
==========================  ==================================================

Every value crossing this line is a plain dict, because the refs are kept in the
graph state and go through the checkpointer.

To put another service behind the graph — one that takes process files, say —
write a module with those six names and change the import below. The node, the
approval step, the event type and the CLI stay as they are.
"""

from __future__ import annotations

from core.platform import washer_service as adapter

__all__ = ["adapter"]
