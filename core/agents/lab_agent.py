"""The lab agent: the system's one agent, scientist and technician in one.

Its name is **Otto** — that is what the prompt tells it, what the panels call it,
and what the human says. The ids underneath stay as they were: the graph node is
``lab``, this module's agent is ``lab_agent``, and checkpoints and the stage-label
tables key on those.

It replaced the research agent (plans with literature, analyses runs, reports)
and the protocol agent (turns requests into process files) of the two-agent
system. With both roles in one agent there is no request routing, no question
ping-pong between agents, and no classifier: the agent picks its work modes
(answer, plan, build, fix, analyse) from the request and the skills it needs
from the catalogue in its prompt (``prompts.LAB_AGENT_SYSTEM_PROMPT``).

Every final message ends with an exit line (``handoff.py``); ``agent_system``
routes on it.
"""

from __future__ import annotations

from typing import Optional, Sequence

from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware

from core.agents.middleware import agent_middleware
from core.prompts.prompts import LAB_AGENT_SYSTEM_PROMPT
from core.tools.approvals import gate_tool
from core.tools.python_executor import python_executor
from core.tools.read_file import read_file
from core.tools.view_image import view_image

NAME = "lab_agent"


def build_lab_agent(llm, middleware: Optional[Sequence[AgentMiddleware]] = None):
    """Build the lab agent as a ``create_agent`` graph.

    Args:
        llm: Chat model instance.
        middleware: Replaces the default stack (``middleware.agent_middleware``).
            Mainly for tests.
    """
    tools = [gate_tool(read_file), gate_tool(python_executor), gate_tool(view_image)]
    return create_agent(
        model=llm,
        tools=tools,
        system_prompt=LAB_AGENT_SYSTEM_PROMPT,
        middleware=list(middleware) if middleware is not None else agent_middleware(),
        name=NAME,
    )
