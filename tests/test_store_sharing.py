"""Sharing one conversation store between the host app and the container.

Two things make that safe, and nothing else does: the database never runs in
WAL mode, and only one front end holds it at a time. Both are pinned here —
the loss on 2026-12-25 is what they exist to prevent.
"""

from __future__ import annotations

import json
import os
import time

import pytest

from app import agent_runner, db_lock


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A temp persistence directory, as agent_runner sees it."""
    monkeypatch.setattr(agent_runner, "PERSISTENCE_DIR", tmp_path)
    monkeypatch.setattr(agent_runner, "DB_PATH", tmp_path / "agent_checkpoints.sqlite")
    monkeypatch.setattr(agent_runner, "_read_checkpointer", None)
    monkeypatch.setattr(agent_runner, "_app_checkpointer", None)
    yield tmp_path
    db_lock.release()


def journal_of(conn) -> str:
    return conn.execute("PRAGMA journal_mode").fetchone()[0].lower()


# ---------------------------------------------------------------------------- #
# Journal mode
# ---------------------------------------------------------------------------- #
def test_a_plain_connection_does_not_use_wal(store):
    assert journal_of(agent_runner._open(agent_runner.DB_PATH)) == "delete"


def test_the_checkpointer_does_not_leave_the_database_in_wal(store):
    """SqliteSaver.setup() sets WAL; _saver runs it, then puts the mode back."""
    saver = agent_runner._saver(agent_runner.DB_PATH)
    assert journal_of(saver.conn) == "delete"
    assert saver.is_setup, "setup must have run, or langgraph would set WAL later"


def test_no_side_files_are_left_beside_the_database(store):
    """A -wal is exactly what cannot cross a bind mount; there must not be one."""
    saver = agent_runner._saver(agent_runner.DB_PATH)
    saver.conn.execute("CREATE TABLE IF NOT EXISTS t (a)")
    saver.conn.execute("INSERT INTO t VALUES (1)")
    saver.conn.commit()
    assert not list(store.glob("*-wal"))
    assert not list(store.glob("*-shm"))


def test_a_committed_row_is_in_the_database_file_itself(store):
    """What the rollback journal buys: another process reads it immediately."""
    import sqlite3

    writer = agent_runner._open(agent_runner.DB_PATH)
    writer.execute("CREATE TABLE t (a)")
    writer.execute("INSERT INTO t VALUES ('committed')")
    writer.commit()

    fresh = sqlite3.connect(str(agent_runner.DB_PATH))
    assert fresh.execute("SELECT a FROM t").fetchone() == ("committed",)


# ---------------------------------------------------------------------------- #
# One writer at a time
# ---------------------------------------------------------------------------- #
def test_claiming_writes_a_record_naming_this_process(store):
    db_lock.claim(store, "The terminal app")
    record = json.loads((store / db_lock.LOCK_NAME).read_text())
    assert record["label"] == "The terminal app"
    assert record["pid"] == os.getpid()
    assert record["where"]


def test_our_own_claim_does_not_block_us(store):
    db_lock.claim(store, "The web GUI on port 8080")
    assert db_lock.holder(store) is None


def test_a_second_front_end_is_refused_and_told_who_has_it(store):
    db_lock.claim(store, "The web GUI on port 8080")
    foreign = json.loads((store / db_lock.LOCK_NAME).read_text())
    foreign.update(pid=999999, where="a container")
    (store / db_lock.LOCK_NAME).write_text(json.dumps(foreign))

    with pytest.raises(db_lock.StoreInUse) as refused:
        db_lock.claim(store, "The terminal app")
    message = str(refused.value)
    assert "The web GUI on port 8080" in message
    assert "a container" in message
    assert "999999" in message


def test_a_claim_nobody_refreshed_is_taken_over(store):
    """A process that was killed must not lock the store out for ever."""
    (store / db_lock.LOCK_NAME).write_text(json.dumps({
        "label": "An Otto that died", "where": "a container", "pid": 999999,
        "beat": time.time() - db_lock.STALE_AFTER - 5,
    }))
    db_lock.claim(store, "The web GUI on port 8080")   # does not raise
    assert json.loads((store / db_lock.LOCK_NAME).read_text())["pid"] == os.getpid()


def test_releasing_frees_the_store(store):
    db_lock.claim(store, "The web GUI on port 8080")
    db_lock.release()
    assert not (store / db_lock.LOCK_NAME).exists()


def test_a_damaged_claim_file_does_not_wedge_the_store(store):
    (store / db_lock.LOCK_NAME).write_text("{not json")
    assert db_lock.holder(store) is None
    db_lock.claim(store, "The terminal app")


def test_release_without_a_claim_is_harmless(store):
    db_lock.release()
    db_lock.release()


def test_a_claim_that_frees_up_while_we_wait_is_taken(store):
    """A holder shutting down, or one killed, should not need a second attempt."""
    import threading

    (store / db_lock.LOCK_NAME).write_text(json.dumps({
        "label": "The web GUI on port 8080", "where": "a container", "pid": 999999,
        "beat": time.time(),
    }))
    threading.Timer(0.5, lambda: (store / db_lock.LOCK_NAME).unlink()).start()

    seen: list = []
    db_lock.claim(store, "The terminal app", wait=5.0, on_wait=seen.append)
    assert seen, "the wait should have been announced once"
    assert json.loads((store / db_lock.LOCK_NAME).read_text())["pid"] == os.getpid()


def test_waiting_still_gives_up_and_names_the_holder(store):
    (store / db_lock.LOCK_NAME).write_text(json.dumps({
        "label": "The web GUI on port 8080", "where": "a container", "pid": 999999,
        "beat": time.time(),
    }))
    with pytest.raises(db_lock.StoreInUse):
        db_lock.claim(store, "The terminal app", wait=1.5)
