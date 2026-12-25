"""Where a runnable artifact lives, and what counts as one.

A process file is the product of one task, so it belongs to that task's output
folder, in its ``processes/`` subfolder -- the same place the agent is told to
write it (``skills/protocol_generating/SKILL.md`` 2). Nothing in the lab's own
``cage2_automation/processes`` library is scanned: those are hand-written examples, and a
human editing one must not send the next ``HANDOFF: done`` to approval.
"""

from __future__ import annotations

from core.agents import artifacts
from core.tools import workspace


def test_the_process_folder_is_inside_the_conversation_scope(output_root) -> None:
    assert artifacts.process_dir() == workspace.output_scope() / "processes"
    assert artifacts.process_dir().is_relative_to(workspace.output_root())


def test_the_process_folder_follows_the_conversation(output_root) -> None:
    workspace.set_conversation("other-task")
    assert artifacts.process_dir().parent.name == "other-task"


def test_a_process_file_written_to_the_scope_is_an_artifact(output_root) -> None:
    baseline = artifacts.snapshot()
    folder = artifacts.process_dir()
    folder.mkdir(parents=True)
    (folder / "wash.py").write_text("x = 1", encoding="utf-8")

    (found,) = artifacts.changed_artifacts(baseline)
    assert found.kind == artifacts.PROCESS
    assert found.path.name == "wash.py"


def test_other_python_the_agent_writes_is_not_an_artifact(output_root) -> None:
    """Only ``processes/``: an analysis script is work, not something to run."""
    baseline = artifacts.snapshot()
    scope = workspace.output_scope()
    (scope / "research").mkdir(parents=True)
    (scope / "research" / "plot.py").write_text("x = 1", encoding="utf-8")
    (scope / "loose.py").write_text("x = 1", encoding="utf-8")

    assert artifacts.changed_artifacts(baseline) == []


def test_the_lab_process_library_is_never_scanned(output_root) -> None:
    """``cage2_automation/processes`` holds the base class and the examples; editing one
    there is not an artifact of any conversation."""
    library = workspace.REPO_ROOT / "cage2_automation" / "processes"
    assert library.is_dir(), "the lab's process library should still be there"
    assert not artifacts.process_dir().is_relative_to(library)

    baseline = artifacts.snapshot()
    (library / "basic_process.py").touch()
    assert artifacts.changed_artifacts(baseline) == []


def test_a_program_anywhere_in_the_scope_is_still_an_artifact(output_root) -> None:
    baseline = artifacts.snapshot()
    scope = workspace.output_scope()
    (scope / "protocol_designs").mkdir(parents=True)
    (scope / "protocol_designs" / "wash_a.prog").write_text("Prime 1", encoding="utf-8")

    (found,) = artifacts.changed_artifacts(baseline)
    assert found.kind == artifacts.PROGRAM
