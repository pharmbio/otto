# Otto: system description

A LangGraph agent that turns a scientist's request into validated files the lab's
robots can run, and then runs them. This system is designed with a person in the loop at four specific points.

This document covers the whole system: the agent graph, where the human
decides, and how Otto talks to the BlueWasher interface service that executes wash tests
on real hardware.

**Note:** The BlueWasher interface is temporal for now. It will be change to the main orchestrator, where the agent can even submit the process file later (long-term goal)

| **Agent**           | `lab agent` — scientist and technician in the same prompt                                                                                                                     |
| ------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Model**           | `Qwen/Qwen3.8-27B` on SciLifeLab's Open LLM service, an OpenAI-compatible endpoint[^1]                                                                                        |
| **Human gates**     | at: tool call, question, artifact approval, submit job to platform                                                                                                            |
| **Lab platform**    | BlueWasher interface service `0.1.0`, default at `http://localhost:8100` (assumption: everything runs locally on one computer, url need to be replaced if deployed elsewhere) |
| **Transport to it** | HTTP/JSON, communicate via Platform API only                                                                                                                                  |
| **Service address** | `WASHER_SERVICE_URL`, default `http://localhost:8100`                                                                                                                         |
| **Persistence**     | SQLite checkpoints, `thread_id == conversation_id`                                                                                                                            |

**Contents** — [The system at a glance](#-the-system-at-a-glance) · [The graph](#-the-graph) ·
[Inside the one agent](#-inside-the-one-agent) · [The HANDOFF flags](#-the-handoff-flags) ·
[The four human gates](#-the-four-human-gates) · [Two mechanisms](#-two-mechanisms-and-why-both-exist) ·
[When to ask at all](#-when-the-agent-should-ask-at-all) · [The service API](#-the-service-api-surface) ·
[The read path](#-the-read-path) · [The three locks](#-the-three-locks-on-the-submit-path) ·
[From `.prog` to a wash test](#-from-a-prog-file-to-a-wash-test) · [The submit path](#-the-submit-path-end-to-end) ·
[A batch bigger than the platform](#-a-batch-bigger-than-the-platform) ·
[Run lifecycle](#-the-lifecycle-of-one-run) · [What comes back](#-what-comes-back-to-the-agent) ·
[The journal](#-the-submission-journal) · [Replacing the service](#-replacing-the-service) ·
[What survives](#-what-survives) · [Where each rule lives](#-where-each-rule-lives)

---

## The system at a glance

Everything the agent does with the lab platform belongs to one of **two paths**:

- the **read path**: this is decided by the agent. It may call it whenever it likes
- the **submit path**: this is decided by the deterministic process. It runs only after a human has approved

```mermaid
flowchart LR
    accTitle: Read Path And Submit Path
    accDescr: The agent's own path reaches only the service's read endpoints, while the submit path starts at a human approval and runs outside the sandbox, and a guard refuses every other route from the sandbox to the service.

    subgraph read_lane ["🔍 Read path · the agent's own, no approval"]
        direction LR
        llm[🧠 lab agent] --> sandbox[⚙️ python_executor] --> client[📦 WasherReadClient]
    end

    subgraph submit_lane ["🚀 Submit path · only after approval"]
        direction LR
        approve[👤 human_approval] --> platform_node[🔌 lab_platform] --> submit[📦 submit and poll]
    end

    subgraph service ["☁️ Interface service"]
        direction TB
        reads[🌐 GET endpoints]
        writes[🚀 POST /tests]
    end

    llm -.->|"HANDOFF: done"| approve
    client --> reads
    submit --> writes
    submit -.->|"poll"| reads
    sandbox -.->|"🛡️ refused"| writes
    writes --> washer[🖥️ BlueWasher on cage2]

    classDef guarded fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef human fill:#dbeafe,stroke:#2563eb,stroke-width:2px,color:#1e3a5f
    classDef plant fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d

    class writes guarded
    class approve human
    class washer plant
```

Nothing in a prompt or a skill enforces the split between reading and writing. It is enforced in code, in three independent places: [The three locks](#-the-three-locks-on-the-submit-path).

---

## The graph

Five nodes. The agent decides *what kind of work* a request needs; the graph only ever
asks two things — **is the agent finished**, and **is there something on disk to approve**.

```mermaid
flowchart LR
    accTitle: How The Graph Routes The Agent
    accDescr: After every turn the agent's exit line is read and sends the conversation to the human, to the approval screen, to the lab platform, to a reminder, or to the end.

    start([▶️ START]) --> lab[🧠 lab agent]
    lab --> flag{🏁 Exit line?}

    flag -->|"human · stopped early · 3rd reminder"| ask[👤 ask_human]
    flag -->|"no exit line"| nudge[🔄 nudge]
    flag -->|"done"| pending{📋 Anything pending?}

    pending -->|"files changed"| approval[📋 human_approval]
    pending -->|"run active"| platform[🔌 lab_platform]
    pending -->|"neither"| finish([🏁 END])

    nudge --> lab
    ask -->|"answer"| lab
    approval -->|"revise"| lab
    approval -->|"approve"| platform
    platform -->|"finished / error"| lab

    ask -->|"end"| finish
    approval -->|"end"| finish
    platform -->|"end"| finish

    classDef agent fill:#dbeafe,stroke:#2563eb,stroke-width:2px,color:#1e3a5f
    classDef human fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12
    classDef plant fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d
    classDef choice fill:#f3f4f6,stroke:#6b7280,stroke-width:2px,color:#1f2937

    class lab agent
    class ask,approval human
    class platform plant
    class flag,pending choice
```

The two diamonds are the decisions inside `_route_after_lab`, not nodes of the graph:
the graph has five nodes, and the routing is a conditional edge off `lab`.

Three things in that picture are worth saying out loud:

- **The agent cannot route itself to approval.** Whether `HANDOFF: done` goes to the
  approval screen, to the platform or straight to `END` is decided by the **disk** and by
  `run_active`, never by the text of the agent's message.
- **Reaching `END` is not special.** It just means nothing is pending; the next request
  starts at `lab` again with the whole conversation still in the checkpoint.
- **`error` from the platform does not end the run.** `run_active` is set at approval (True) and
  cleared when the run finishes (False) or ends; an error leaves it True, so a fix that changes no
  file still has somewhere to report to.`run_active` is a parameters to track if the run has finished or not, to decide should we goes to the ends after Lab Agent set the flag done.

---

## Inside the one agent

`build_lab_agent` is a plain `create_agent` with three tools, one prompt and a middleware
stack.

|                |                                                                                                   |
| -------------- | ------------------------------------------------------------------------------------------------- |
| **Tools**      | `read_file`, `python_executor`, `view_image` — each wrapped in `gate_tool(...)`                   |
| **Work modes** | ANSWER, PLAN, BUILD, FIX, ANALYSE — **prompt-only**; the graph has never heard of them            |
| **Skills**     | 9 skill folders in 4 groups; there is no loader tool, the agent opens `SKILL.md` with `read_file` |
| **Exit line**  | every final message ends with `HANDOFF: done` or `HANDOFF: human`, alone on the last line         |

The absence of machinery is the design, because we want the agent's flexibility and decision here. Work modes, the plan file, which skill to read, when to ask — all of that lives in the system prompt, where it can be changed by editing prose. What lives in code is only what must not be ignorable: the exit-line routing, the limits, and the approval gates.

### One activation, hook by hook

```mermaid
flowchart TB
    accTitle: Middleware Hooks Across One Activation
    accDescr: An activation snapshots the artifacts, then loops through the call limit, the context view, the model, the handoff fixer and the tool gates, and writes the work log when the agent stops.

    enter([▶️ Activation starts])

    subgraph once_before ["📸 before_agent"]
        snap[📸 Snapshot the artifacts]
    end

    subgraph per_call ["🔄 Once per model call"]
        direction TB
        limit[🛡️ Call limit check] --> view[🔍 Build the context view]
        view --> images[🖼️ Attach recent pictures]
        images --> model[🧠 Model call]
        model --> handoff[🏁 Settle the exit line]
    end

    subgraph per_tool ["🔧 Once per tool call"]
        direction TB
        repeat[🛡️ Repeated-call guard] -->|"not a repeat"| gate[👤 Approval gate]
        gate -->|"approved"| run_tool[⚙️ Tool runs]
    end

    subgraph once_after ["📝 after_agent"]
        worklog[📝 Rewrite work_log.ipynb]
    end

    enter --> snap --> limit
    handoff -->|"tool calls"| repeat
    handoff -->|"no tool calls"| worklog

    repeat -.->|"3rd identical call"| result[📥 Tool result]
    gate -.->|"declined, as text"| result
    run_tool --> result
    result --> limit

    classDef guard fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12
    classDef human fill:#dbeafe,stroke:#2563eb,stroke-width:2px,color:#1e3a5f

    class limit,repeat guard
    class gate human
```

| Middleware               | Hook              | What it is for                                                                                                                                                                                                     |
| ------------------------ | ----------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ModelErrorMiddleware`   | `wrap_model_call` | **must stay outermost.** A failed model call ends the turn with a message instead of failing the node — LangGraph checkpoints at node boundaries, so an exception would discard everything the activation had done |
| `SnapshotMiddleware`     | `before_agent`    | records the artifact baseline when none is stored, so the graph can tell afterwards what was written                                                                                                               |
| `CallLimitMiddleware`    | `before_model`    | 80 model calls per activation, then a tagged stop message. Each call is three graph steps, against a recursion limit of 300                                                                                        |
| `RepeatedCallMiddleware` | `wrap_tool_call`  | refuses the 3rd byte-identical call in a row without running it                                                                                                                                                    |
| `ContextViewMiddleware`  | `wrap_model_call` | the model sees a filtered view of the history, never the whole of it. Request-only — state is untouched                                                                                                            |
| `ImageViewMiddleware`    | `wrap_model_call` | puts the newest `view_image` pictures in front of the model; no image bytes reach the checkpoint                                                                                                                   |
| `HandoffMiddleware`      | `after_model`     | makes the exit line and the tool calls of one message agree                                                                                                                                                        |
| `WorkLogMiddleware`      | `after_agent`     | rewrites `work_log.ipynb` from the stored messages                                                                                                                                                                 |

The `RepeatedCallMiddleware` was there because repeated-call guard was written after one byte-identical `python_executor` call was re-sent 22 times in a single run, and 107 times in another (We observed this with Qwen3.8-27B  model).
### What the model actually sees

The state always keeps every message, however, one model call is given a filtered view:

1. **the spine, always**: every human message, every platform event, every final message
   of the agent, every exit line;
2. **tool traffic of the current task segment only**: a  task segment starts at a new request
   or a platform event; answers, revisions and reminders continue it;
3. **a carry-over note** naming the skill files read in the previous segment, so the agent
   re-reads only what it needs.

A 60k-token estimate acts as a safety boundary within the segment, hiding its oldest
activations first and never the current one. Everything hidden is still in
`work_log.ipynb`, written deterministically.

---

## The HANDOFF flags

**Every** final message of the agent ends with an exit line. It is the only part of the agent's text the graph reads, and the only way the agent influences where the turn goes next.

| Flag             | Constant        | What the agent means                                                                                                     | Written when                                                                                      |
| ---------------- | --------------- | ------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------- |
| `HANDOFF: done`  | `DONE_HANDOFF`  | the task is finished: an answer, a report, a plan, a validated process file, a fix, or instructions for the operator     | the work is handed over. If files were written, the human is shown them next                      |
| `HANDOFF: human` | `HUMAN_HANDOFF` | something only the human can give: a fact that cannot be looked up or measured, or a choice that changes what gets built | and **never** for permission to run what is already built — the approval step asks that by itself |
| *(none)*         | —               | nothing. The model stopped mid-thought — "I'll now write the file", and no tool call                                     | an early stop, not a finish                                                                       |

### Which flag goes to which node

`_route_after_lab` tests these in order and takes the first that matches. Three of the
rows look at more than the flag, which is why one `HANDOFF: done` can land in three
different places.

| #   | Flag on the last message                           | Extra condition                       | → Node           | What happens there                                                         |
| --- | -------------------------------------------------- | ------------------------------------- | ---------------- | -------------------------------------------------------------------------- |
| 1   | `HANDOFF: human`                                   | —                                     | `ask_human`      | the human answers (→ back to `lab`) or ends the turn                       |
| 2   | `HANDOFF: done`                                    | artifacts changed on disk             | `human_approval` | the approval screen: approve → `lab_platform`, revise → `lab`, end → `END` |
| 3   | `HANDOFF: done`                                    | no artifact change, `run_active` true | `lab_platform`   | a run is still in flight, or paused at a failed step                       |
| 4   | `HANDOFF: done`                                    | neither of those                      | `END`            | nothing pending. The conversation stays open for the next request          |
| 5   | none, message tagged `call_limit` or `model_error` | —                                     | `ask_human`      | the turn ended early; the intro says which of the two it was               |
| 6   | none                                               | 3 reminders already in a row          | `ask_human`      | the agent is not getting it; the human decides                             |
| 7   | none                                               | fewer than 3                          | `nudge`          | a reminder goes back and the agent continues                               |

Row 2-4 are important, we set these rules to be deterministic, so that **the agent cannot choose it by mistake.** `changed_artifacts` compares the disk against the baseline, so whether `done` means "approve this" or "we are finished" is settled by whether a process file or a `.prog` was written.

### A flag sent together with tool calls (errors mode that need to resolve)

During runs, we often see the contradiction between the flag sent and the tool calling (mistake made by agent). To solve that, we implemented `stop_at_handoff`, which runs after **every** model call, before any routing, because an agent subgraph only ends on a message that makes no tool calls. The two flags need opposite treatment:

| Flag             | Sent with tool calls                     | What is dropped     | Why                                                                                       |
| ---------------- | ---------------------------------------- | ------------------- | ----------------------------------------------------------------------------------------- |
| `HANDOFF: human` | the question is the point                | the **tool calls**  | without this, a recorded run asked a question, kept reading files, and answered it itself |
| `HANDOFF: done`  | an agent still calling tools is not done | the **marker line** | the exit that counts is the one on the message that finally calls nothing                 |

Doing this means by the time `_route_after_lab` reads a flag, the flag and the tool calls already agree.
### The reminder ladder

A message with no flag is an early stop. `nudge_node` sends `NUDGE_TEXT` tagged `nudge`
and the agent continues from where it was. The count is derived from the messages, so
there is nothing to reset: a marker, or any human message that is not a reminder, ends the
run of reminders. After `NUDGE_LIMIT` (3) in a row, row 6 applies and the human is asked
instead of a fourth reminder going out.

---

## The four human gates

There are four gates, with two different mechanisms:

```mermaid
stateDiagram-v2
    accTitle: Where A Conversation Waits For A Person
    accDescr: A turn moves between the agent working, three kinds of pause for the human, and the platform, with every pause able to end the turn.

    [*] --> Working: 📥 Request

    Working --> ToolGate: 🔧 Tool call
    ToolGate --> Working: ✅ Approved or declined

    Working --> Asking: ❓ HANDOFF human
    Asking --> Working: ✏️ Answer

    Working --> Approving: 📋 Files changed
    Approving --> Working: ✏️ Revise
    Approving --> Platform: ✅ Approve

    Platform --> Working: 📤 Platform event
    Platform --> Waiting: ⏰ 15 min with no end
    Waiting --> Platform: 🔄 Keep waiting

    Working --> [*]: 🏁 Done
    Asking --> [*]: 🏁 End
    Approving --> [*]: 🏁 End
    Waiting --> [*]: 🏁 Stop following

    note right of ToolGate
        🔒 In-thread, not checkpointed
    end note

    note right of Approving
        🔒 LangGraph interrupt
        Survives a restart
    end note
```

| Gate | Who initiates | Asked about | A refusal means | Mechanism |
| --- | --- | --- | --- | --- |
| **1. Tool call** | the model, implicitly | one call of `read_file`, `python_executor` or `view_image` | text back to the model: "the user declined… do not retry this exact call", plus any instructions typed | in-thread handler |
| **2. Question** | the agent, explicitly | whatever it asked, or why it stopped | the turn ends without an answer | `interrupt` |
| **3. Artifact approval** | **the disk** | the process files and `.prog` programs written since the human last saw them | `revise` sends the files back with instructions; `end` closes the turn | `interrupt` |
| **4. Platform** | the platform node | what happened to files no service can run, or whether to keep waiting on a slow run | the turn ends; nothing is cancelled | `interrupt` |

### Gate 1 — the tool call

Every tool the agent has goes through `gate_tool(...)`, which replaces the tool's callable
with one that asks first. 

```mermaid
sequenceDiagram
    accTitle: A Tool Call Is Approved Or Declined
    accDescr: The gated tool asks the registered handler before running, and a decline returns a short text to the model instead of raising.

    participant agent as 🧠 lab agent
    participant gate as 🛡️ gate_tool
    participant cli as 👤 CLI handler
    participant tool as ⚙️ Real tool

    agent->>gate: python_executor(code=…)
    gate->>cli: request_approval(name, args)

    alt 🔁 Already allowed this session
        cli-->>gate: ✅ approve
    else ❓ Ask
        cli-->>agent: 📋 Permission panel
        Note over cli: once · always · no
        cli-->>gate: ✅ or ❌ with feedback
    end

    alt ✅ Approved
        gate->>tool: Run it
        tool-->>agent: Result
    else ❌ Declined
        gate-->>agent: "⛔ The user declined…"
    end
```

Four properties that are important:

- **A decline is data, not an error.** The model receives a short message and can change
  course — it never sees an exception.
- **"Don't ask again" is per tool, per session.** It lives in the CLI object's
  `_always_allow` set; nothing is written to disk, so a new session asks again.
- **Escape declines.** Cancelling the picker is treated as "no", and an exception from the
  prompt (Ctrl-C) is caught and treated as a decline, so the run stays alive.
- **No handler registered means auto-approve.** Notebooks, tests and scripted runs are
  never blocked. That is convenience for non-interactive callers, which is also why this
  gate alone is **not** a safety boundary — see
  [What this gate cannot do](#what-this-gate-cannot-do).

Parallel tool calls arrive here from several worker threads at once, so the handler is
held under a lock: without it, two threads would open a `rich` live picker at the same
time.

### Gate 2 — the question

`question_node` pauses on whatever the agent's last message was. The intro text names the
reason, because the four reasons need different answers from the human:

| Reason                   | The human is told                                                                              |
| ------------------------ | ---------------------------------------------------------------------------------------------- |
| `HANDOFF: human`         | "The agent asked you a question (above). Your answer:"                                         |
| 3 reminders in a row     | "The agent stopped N times in a row without saying whether it is finished or needs you"        |
| out of model calls       | "The agent used up its model calls for this activation without finishing"                      |
| the model service failed | "The agent's model service did not answer, so the turn ended early. Its work so far is saved." |

Answering sends a message tagged `answer` back to the agent; picking "end" stops the turn.
An empty answer is not silence — it becomes *"(No answer given. Go ahead with the defaults
you proposed.)"*, which is why the prompt insists the agent asks every question **with the
default it would use**.

### Gate 3 — artifact approval

The one gate the agent cannot trigger and cannot avoid. After `HANDOFF: done`, the graph
compares the disk against a baseline:

- process files in `cage2_automation/processes/*.py`
- BlueWasher programs, `*.prog` in the conversation's output folder

Anything new or newer than the baseline goes on the screen. "Changed" means *changed since
the human last saw the files*, however many questions and reminders came in between. A
deleted file is not an artifact to approve, so deletions are ignored.

```mermaid
sequenceDiagram
    accTitle: Artifact Approval Through Interrupt And Resume
    accDescr: The approval node checks each changed file, freezes its bytes, interrupts the graph for the human, and the CLI resumes it with the chosen option.

    participant agent as 🧠 lab agent
    participant node as 📋 human_approval
    participant disk as 💾 Disk
    participant human as 👤 Human

    agent->>node: HANDOFF: done
    node->>disk: Changed since the baseline?
    disk-->>node: 2 files
    node->>node: 🔍 Validator / linter per file
    node->>node: 📝 Freeze each file's bytes
    Note over node: 💾 interrupt — the state is checkpointed here
    node-->>human: 📋 Files, checks, platform note

    alt ✅ Approve
        human-->>node: Command(resume)
        Note over node: approved_artifacts = frozen bytes<br/>baseline reset · run_active true
    else ✏️ Revise
        human-->>node: Command(resume) + instructions
        Note over node: Baseline kept — the files come back
    else 🏁 End
        human-->>node: Command(resume)
        Note over node: Baseline reset, nothing submitted
    end
```

What the screen carries, and why each part is there:

| Shown                                   | Comes from                        | Why                                                                                                                                                                      |
| --------------------------------------- | --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| each file's path and kind               | `changed_artifacts`               | what is being approved                                                                                                                                                   |
| a process file's validator layers       | `process_validate`                | parse, static checks, then a real schedule. It stops at the first failure, so a broken file shows fewer lines and `ALL LAYERS PASSED` appears only when all three passed |
| a program's linter verdict and duration | `prog_lint`                       | `[PASS] linter, ~98 s per plate`                                                                                                                                         |
| a note from the platform                | the adapter's optional `describe` | what approving would *do* — e.g. "2 wash tests, 1 free now… 1 start now; the other 1 go in as those finish"                                                                                 |


Three mechanics behind it:

1. **The bytes are frozen here, not at submission.** `approved_artifacts` holds the text
   read when the screen opened, so editing a file afterwards cannot change what runs.
2. **The baseline moves on `approve` and `end`, and stays on `revise`** — so a revised
   file is shown again even if the agent left it untouched.
3. **The node re-runs from the top on resume.** LangGraph replays a node after
   `interrupt`, so the validator would run twice per pause; results are cached per file
   version because a CP-Solver pass takes seconds.

### Gate 4 — the platform

Two different pauses, both in `lab_platform`:

- **the stand-in.** When no service can run the approved files — a process file, which the
  orchestrator starts by hand — the human answers *for* the platform (similar to pseudo node as before): run finished, step
  error, or end. The agent gets the same `[Lab platform]` message either way, so nothing
  the agent builds loses its outcome channel.
- **the wait.** Polling blocks the turn — one status request every 5 s, for up to 900 s.
  A run can outlive any budget we pick, so at that deadline the human chooses to keep
  waiting (another 900 s) or to stop following. Stopping cancels nothing — it only ends
  Otto's attention, because the service has no cancel endpoint.

---

## 🔒 Two mechanisms, and why both exist

|                 | In-thread handler (gate 1) | `interrupt` / `Command(resume=…)` (gates 2–4)     |
| --------------- | -------------------------- | ------------------------------------------------- |
| Where it pauses | inside the tool, mid-node  | at a node boundary                                |
| Checkpointed    | no                         | **yes** — the pause survives closing the terminal |
| Resumes with    | a return value             | `Command(resume={"choice", "message"})`           |
| Node re-runs    | —                          | yes, from the top                                 |
| Good for        | many small, fast decisions | few decisions that must not be lost               |

The split is a cost trade. A tool-call prompt happens dozens of times per activation and
must be cheap; an approval happens once and must survive a crash. Asking the second kind
the first way would lose it on a restart; asking the first kind the second way would
checkpoint the graph dozens of times a turn.

### What this gate cannot do

The tool-call gate is a **convenience and a speed bump, not a boundary**. The CLI offers
"don't ask again", a tired human approves by reflex, and a non-interactive caller is
auto-approved by design. So anything that must never happen without a person cannot rely
on it.

That is exactly why starting a run on real hardware is built the other way round: not as a
tool the agent calls and the human waves through, but as **plain code the graph runs after
gate 3**, with the sandbox physically unable to reach the service. The general rule:

> ⚠️ **If the model must not be able to do something, do not give it the ability and ask
> it not to.** Put the action outside the model's reach and let approved, plain code
> perform it.

---

## 🧭 When the agent should ask at all

Gates are only half of it. The other half is the prompt's instruction to **not** use them:

> A gap you can fill with a reasoned, conservative choice is an assumption, not a
> question: make it, mark it `[assumption]`, and say what would change it. Ask the human
> only when the answer is theirs alone, no reasonable default exists, and a wrong guess
> would waste samples or invalidate the result.

And, specifically about approval:

> `HANDOFF: human` is **not for permission to run what you have already built.** The
> approval step asks that by itself, with the files in front of the human.

Both rules point the same way. A question costs a round trip and arrives without the
files; the approval screen arrives *with* them, with the validator's verdict and the
platform's note attached. An agent that asks "shall I submit this?" has turned a good gate
into a worse one.

---

## 🌐 The service API surface

Four endpoints, all of them in the service's own `/openapi.json`.[^2] This table is the
**whole** of what Otto knows about the BlueWasher interface service.

| Method | Path                     | Sent                                    | Returned                                                                  |
| ------ | ------------------------ | --------------------------------------- | ------------------------------------------------------------------------- |
| `GET`  | `/capacity`              | —                                       | `{max_parallel, active, free}`                                            |
| `POST` | `/tests`                 | `{protocol, n_washes, coverage_checks}` | `201 {run_id}`                                                            |
| `GET`  | `/tests/{run_id}`        | —                                       | `{run_id, status, request, submitted_at, started_at, finished_at, error}` |
| `GET`  | `/tests/{run_id}/result` | —                                       | `{run_id, images: [{after_wash, image_url}]}`                             |

Schema details that matter on our side:

| Field | Rule |
| --- | --- |
| `protocol` | the BlueWasher program text, non-empty |
| `n_washes` | integer ≥ 1 — how often the program is applied to the one plate |
| `coverage_checks` | wash numbers after which a coverage image is taken. The service **normalises** them: `0` (before the first wash) and `n_washes` (after the last) are always done and added if missing |
| `status` | one of `waiting`, `running`, `finished`, `failed` |
| `active` | runs that are *waiting or running* — not just the ones on the hardware |
| `free` | how many further tests the service accepts **right now** |

Documented refusals of `POST /tests`: **409** when there is no free capacity, **422** when
`n_washes` is above the service's configured maximum.

> ⚠️ **Depend on the API, never on the source.** The service is unfinished and keeps
> changing. A belief about *how it is built* can go quietly false, and what the agent is
> then told about a plate would be wrong. The adapter therefore reports only facts the
> answer carries; where the answer is silent, it says so and hands the question to the
> human. Three concrete consequences: Otto strips its own run header instead of trusting
> the service to ignore comments; a failed run gets the plate warning unconditionally
> instead of matching on the service's wording; and an empty image list is reported as a
> fact, not explained with a cause we cannot see.

---

## 🔍 The read path

The agent reads the service from inside `python_executor`, through one object:
`WasherReadClient`. The class *is* the allow-list — it has three methods, each a `GET` on
one path of `READ_PATHS`, no generic request method and no way to pass a URL in:

```python
READ_PATHS = (
    re.compile(r"^/capacity$"),
    re.compile(r"^/tests/[A-Za-z0-9_-]{1,64}$"),
    re.compile(r"^/tests/[A-Za-z0-9_-]{1,64}/result$"),
)
```

A run id that does not match `^[A-Za-z0-9_-]{1,64}$` is refused before any request leaves
the process. Timeouts are `(5 s connect, 30 s read)`.

```mermaid
sequenceDiagram
    accTitle: Agent Reads The Service
    accDescr: The agent runs a snippet in the sandbox that uses the read client to ask for capacity and run status, with every failure arriving as a single WasherError.

    participant agent as 🧠 lab agent
    participant executor as ⚙️ python_executor
    participant client as 📦 WasherReadClient
    participant svc as ☁️ Interface service

    agent->>executor: Run snippet
    executor->>client: capacity()
    client->>svc: GET /capacity
    svc-->>client: 200 {max_parallel, active, free}
    client-->>executor: dict

    executor->>client: run_status(run_id)
    client->>svc: GET /tests/{run_id}

    alt ✅ Known run
        svc-->>client: 200 RunInfo
    else ❌ Unknown id
        svc-->>client: 404
        client-->>executor: ⚠️ WasherNotFound
    end

    executor-->>agent: Text output
    Note over agent,svc: 🔒 No method here can start, change or cancel a run
```

Every failure — unknown id, a result asked for too early, a bad id, the service down —
surfaces as one `WasherError` subclass, so a skill catches one type and reports which it
was rather than retrying in a loop.

---

## 🛡️ The three locks on the submit path

`requests`, `httpx` **and** `Otto` itself are all on the sandbox's import allow-list, so
a snippet could in principle POST a test by hand, or import `submit` and call it. Wording
in a skill cannot stop that. Three mechanisms do, and each one alone is sufficient:

```mermaid
flowchart LR
    accTitle: Three Code Locks Around Submission
    accDescr: Every route from model-written code to the submit endpoint meets one of three independent locks, while the only route that reaches it starts at the human approval and runs outside the sandbox.

    subgraph from_model ["🧠 Routes open to model-written code"]
        direction TB
        by_client[📦 Import the read client]
        by_socket[🌐 POST it by hand with requests or httpx]
        by_submit[📦 Import submit and call it]
    end

    lock_1{{"🔒 No write method"}}
    lock_2{{"🔒 egress socket guard"}}
    lock_3{{"🔒 submit refuses in the sandbox"}}

    by_client --> lock_1
    by_socket --> lock_2
    by_submit --> lock_3

    lock_1 --> blocked[❌ Refused, with the reason as text]
    lock_2 --> blocked
    lock_3 --> blocked

    approved[👤 Human approved the files] --> plain[⚙️ Plain code, outside the sandbox]
    plain --> post[🚀 POST /tests]

    classDef guard fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12
    classDef stop fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef ok fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d

    class lock_1,lock_2,lock_3 guard
    class blocked stop
    class post ok
```

| Lock                   | Where              | What it does                                                                                                                                                                                                                                                                                     |
| ---------------------- | ------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| **1. No write method** | `WasherReadClient` | the only client the skill offers is read-only, and it validates the path against `READ_PATHS`                                                                                                                                                                                                    |
| **2. Address guard**   | `egress.py`        | wraps `socket.socket.connect` once. While `python_executor` runs, any connection to the platform's address is refused unless it comes from `permitted()`, which only the read client enters. Catches `requests`, `httpx` and anything else that opens a socket; every other address is untouched |
| **3. Sandbox check**   | `submit()`         | raises `PlatformBlocked` outright when `egress.in_sandbox()`                                                                                                                                                                                                                                     |

The guard resolves the address from the **active adapter** at connect time, so pointing
Otto at a different service guards that one instead — no second place to update. The
refusal arrives as readable text (`"the lab platform is not reachable from
python_executor…"`), so the model learns the rule rather than seeing a socket error.

---

## 📦 From a `.prog` file to a wash test

A wash test is one BlueWasher program **plus two numbers**. The agent has no tool that
takes those numbers, so it writes them into the program's header as a comment line:

```
# washer-run: n_washes=4 coverage_checks=2
setsuctionrotor
suctionpumpon
rackhome
rackwaitready
doorclose
rotormoveendless 1200 1000 600 600 1
wait 5000
stopcentrifugation
rotorwaitforpos
dooropen
rackposout
rackwaitready
suctionpumpoff
```

`jobs_from(approved)` turns each approved artifact of kind `program` into a job, and
`_payload()` does the translation:

| Step                 | Rule                                                                                                                                         |
| -------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| Find the header      | no `# washer-run:` line → **not a job**, and the human stands in for the platform instead                                                    |
| Parse the fields     | `n_washes` must be ≥ 1; `coverage_checks` must be unique and within `0..n_washes`; anything else → not a job                                 |
| **Strip the header** | the line is Otto's metadata, not a washer command. It is removed here, so the washer never sees it whatever the service does with comments |
| Build the body       | `{"protocol": <program without the header>, "n_washes": 4, "coverage_checks": [2]}`                                                          |

A program the service would reject is never turned into a job, so a malformed header
degrades to "the human answers for the platform" rather than to a 422.

---

## 🚀 The submit path, end to end

This is the only sequence in which `POST /tests` is ever sent. Note where the human sits
and where the LLM does **not** appear.

```mermaid
sequenceDiagram
    accTitle: Approved Program Reaches The Washer
    accDescr: After the agent finishes, the approval node freezes the file bytes and asks the adapter to describe the work, the human approves, and plain code lints, submits and polls the run before one event goes back to the agent.

    participant human as 👤 Human at the CLI
    participant graph_nodes as 🔌 Graph nodes
    participant adapter as 📦 washer_service
    participant svc as ☁️ Interface service
    participant washer as 🖥️ BlueWasher

    Note over graph_nodes: 🧠 Agent wrote the .prog and ended with HANDOFF: done

    graph_nodes->>graph_nodes: 📝 Freeze the file bytes
    graph_nodes->>adapter: describe(jobs)
    adapter->>svc: GET /capacity
    svc-->>adapter: {free: 3}
    adapter-->>graph_nodes: "2 wash tests, 3 free now"
    graph_nodes-->>human: 📋 Approval screen

    human->>graph_nodes: ✅ Approve

    Note over graph_nodes,adapter: 🔒 From here it is plain code — no model call
    graph_nodes->>adapter: submit(jobs)
    adapter->>adapter: 🔍 Lint each program
    adapter->>svc: GET /capacity
    svc-->>adapter: {free}
    adapter->>adapter: 📝 Journal "in_flight"
    adapter->>svc: POST /tests {protocol, n_washes, coverage_checks}

    alt ✅ Accepted
        svc-->>adapter: 201 {run_id}
        adapter->>adapter: 📝 Journal "accepted"
        svc->>washer: Install program, run the test
        loop ⏰ Every 5 s until it ends
            adapter->>svc: GET /tests/{run_id}
            svc-->>adapter: {status}
        end
        adapter->>svc: GET /tests/{run_id}/result
        svc-->>adapter: {images: [...]}
    else 🕒 Platform full
        Note over adapter: GET /capacity said 0 free, so no POST was sent
        adapter->>adapter: 🧺 Keep the job in the queue
    else ❌ Refused on its merits (422)
        svc-->>adapter: 4xx {detail}
        adapter->>adapter: 📝 Journal "rejected"
    else ⚠️ No answer within 30 s
        adapter->>adapter: 📝 Journal "unknown", stop the batch
    end

    adapter-->>graph_nodes: refs + problems + deferred
    Note over graph_nodes: 🔁 A queued job goes in as each slot frees, until none are left — see the next section
    graph_nodes-->>human: 📤 [Lab platform] message to the agent
```

Five properties of this sequence are deliberate:

1. **The bytes are frozen at approval** (gate 3), not read from disk here.
2. **Only a linter `PASS` is sent.** `PROVISIONAL` means a `<TODO>` placeholder is still
   in the text; the washer would run it as written, skipping the line and washing on
   regardless, so it is treated as not deployable.
3. **The free count is read before the first POST.** The node offers its queue again
   every few seconds, and a POST that can only come back `409` is a round trip and a
   journal line for nothing. A line in the journal therefore means something went to the
   washer, not that Otto asked whether it could.
4. **The journal is written before the request, not after.** An answer that never comes
   still leaves a record.
5. **Submitting takes the job out of the list it came from.** `approved_artifacts` is
   cleared on every exit, and a job the service accepted is gone from the backlog before
   the next pass can see it, so re-entering the node cannot send the same job twice.

### What the human sees before approving

`describe(jobs)` is an **optional** seventh name on the adapter contract, and it exists so
the approval screen can say that a batch is bigger than the platform will take. The node
holds what does not fit (next section), so no arm is lost — but the round arrives in
passes, and the plates at the back of it wait in the hotel for their turn.

```
BlueWasher interface service: 2 wash tests, 1 free now.
  washopt_r2_800.prog: 4 washes, coverage checks 2
  washopt_r2_1200.prog: 4 washes, coverage checks 2
  1 start now; the other 1 go in as those finish. The service queues nothing, so Otto
  holds them and follows the whole batch.
```

---

## 🧺 A batch bigger than the platform

The washer runs **three** tests at a time and keeps no queue at all. Approve *n* arms and
the service takes three and has nowhere to put the other *n* − 3. **The node is that
queue, and it holds it to the end.** It submits what fits, follows those runs, offers the
rest again as slots free, and does not return to the agent while a job is still owed one.
Seven arms are one approval, one visit to the node, one `[Lab platform]` message:
`runs: 7 of 7 finished`.

The division of labour is the point. The agent decides what to build; the human decides
what to approve; what happens to an approved batch after that is the node's, and no model
call is part of it. The agent cannot reorder the queue, cannot drop from it, cannot hurry
it, and is not asked.

Nothing else would keep an unplaced job. The approval gate compares file mtimes against
`artifact_snapshot`, and that baseline is stamped the moment the human approves — so an
approved job dropped in this node is a plate that never gets washed, with nothing on
screen to say so.

The one fact that makes sending it again safe is in the service, not in Otto: `POST /tests`
raises the 409 *before* it stores the run and enqueues it (`app.py:55`). A 409 therefore
proves nothing started, which is what separates a job worth sending again from one that is
not.

### Where a queued job lives

While the node is working, the queue is a local list inside the drain loop. It reaches the
graph state only on the one exit that can leave work behind — the human stopping the wait —
where it is written to **`platform_backlog`**, a plain list in `AgentGraphState`. Plain
means LangGraph *replaces* it on every write, so the value is always the complete list of
jobs still owed a slot, never an accumulation. Either way the job carries the text frozen
at approval, so whatever reaches the washer is the bytes the human approved, however long
it waited and whatever happened to the file meanwhile.

### What decides a job stays in the queue

`submit` sorts every job into exactly one of these, and that classification *is* the
control:

| Outcome | Goes to | Offered again? | Why |
| --- | --- | --- | --- |
| `201` with a run id | `refs` | no | it is running |
| no free slot — read from `GET /capacity`, or a `409` | **`deferred` → the queue** | **yes** | nothing started, and a slot is only a matter of time |
| never attempted, because the batch stopped before it | **`deferred` → the queue** | **yes** | it never left |
| linter `FAIL` / `PROVISIONAL`, or `422` | `problems` | no | the bytes have to change first, so it belongs back with the agent |
| no answer within 30 s | `problems` | **no** | it may already be running, and there is no run list to check against |

A job stays in the queue only when the adapter can prove nothing started. That is the whole
safety rule, and it is why a lost answer is the one case deliberately *dropped* rather than
retried — the same reasoning as [Why `unknown` stops everything](#why-unknown-stops-everything).

### What keeps it moving

Two things, both plain code, neither of them a model call:

```mermaid
flowchart TB
    accTitle: How The Queue Drains Inside One Node Visit
    accDescr: submit sorts each job into accepted, queued or dropped. The node follows the accepted runs and offers the queue again each time a run ends or, when nothing of its own is running, once every poll interval. It returns only when the queue is empty and nothing is in flight, or when the human stops the wait.

    job["📄 Approved batch"] --> submit{{"⚙️ submit(jobs)"}}

    submit -->|"✅ 201 run_id"| refs["🏃 Followed to the end"]
    submit -->|"🕒 no free slot"| keep["🧺 Stays in the queue"]
    submit -->|"❌ linter FAIL, 422"| drop["🛑 problems — the agent changes it"]
    submit -->|"⚠️ no answer"| hold["🛑 problems — a human checks the washer"]

    refs --> ends["🏁 That run ends"]
    ends -->|"⏱️ its slot just freed"| submit
    keep -->|"⏱️ every 5 s while nothing of ours runs"| submit

    ends --> empty{"🧺 empty and nothing in flight?"}
    empty -->|"yes"| report["📤 One [Lab platform] event → the agent"]
    empty -->|"no, and the budget ran out"| ask["👤 Keep waiting, or stop?"]
    ask -->|"keep waiting"| submit
    ask -->|"stop"| report

    classDef keepc fill:#fef9c3,stroke:#ca8a04,stroke-width:2px,color:#713f12
    classDef stop fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#7f1d1d
    classDef ok fill:#dcfce7,stroke:#16a34a,stroke-width:2px,color:#14532d

    class keep,ask keepc
    class drop,hold stop
    class refs,report ok
```

- **A run of ours ends.** Its slot is free, so the queue is offered straight away — no
  sleep, no poll in between. This is the ordinary case: seven arms go in over three passes
  driven entirely by the runs finishing.
- **Nothing of ours is running.** Then only the service can move things on, so the queue is
  offered once every `POLL_INTERVAL`. That costs one `GET /capacity` per pass and nothing
  else: `submit` reads the free count before it posts, so a job that cannot be placed is
  never POSTed and never journalled. A `409` is left as the fallback for the race where the
  count was right when read and wrong a moment later.

### The two waiting budgets

Polling blocks the turn, so the node distinguishes what it is waiting *on*:

| Waiting on | Budget | Why |
| --- | --- | --- |
| a run of ours to end | `POLL_DEADLINE` = 900 s | it frees its own slot, and a run can outlive any budget we pick |
| a slot, with nothing of ours running | `SLOT_DEADLINE` = 120 s | that room is someone else's to give back, and it may never come |

When a budget runs out the human gets the `platform_wait` question — *keep waiting*, or
*stop following* — with the queue named in it. Answering **keep waiting** settles it for the
rest of the batch: the node switches to the long budget and does not ask again every two
minutes.

### Across visits

The node only hands work back when the human stops the wait. Then `platform_backlog` (and
`platform_refs`, for runs still going) survive in the checkpoint, and a non-empty backlog
keeps `run_active` set — which is what routes the agent's next `HANDOFF: done` to
`lab_platform` instead of to `END`:

```python
if marker == DONE_HANDOFF:
    if changed_artifacts(...): return "human_approval"   # a new file takes priority
    if state.get("run_active"): return "lab_platform"    # the queue's way back in
    return END
```

If the agent wrote a new file in that turn, the approval gate wins the route — and the
queue then travels with the newly approved batch, since the node merges the two.

### What stops it going twice

Three independent locks, in the same spirit as the [three locks on the submit
path](#-the-three-locks-on-the-submit-path):

| Lock                                            | Where                                           | What it does                                                                                                                                                                                          |
| ----------------------------------------------- | ----------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **1. The list is reassigned, not appended to**  | `backlog = adapter.submit(backlog)[2]`          | a job the service accepted is out of the list before the next feed can see it                                                                                                                         |
| **2. `approved_artifacts` is always cleared**   | `_done`                                         | the artifacts can never re-enter as jobs; the backlog is the single carrier, so exactly one copy of each pending job exists in the state                                                              |
| **3. A re-approval replaces, never duplicates** | `_merge`, keyed on the artifact's `source` path | approving a revised program swaps it for its backlog entry rather than queueing beside it — and the path, not the file name, is the key, so two programs called `wash.prog` in two folders stay apart |

### How it ends

Normally the queue empties and every run ends, and the node returns one event with
`run_active` false — the agent's next `done` goes to `END`. The only other way out is the
human stopping the wait: then the queue and the runs still going stay in the checkpoint,
`run_active` stays true, and the next `done` re-enters the node and picks them up. Nothing
clears a queued job but sending it.

### What this does not control

- **A platform that stays full.** The node waits, and after `SLOT_DEADLINE` it is the
  human's call, not the agent's. There is no automatic give-up and no automatic give-in.
- **No expiry.** A program approved on Monday can reach the washer on Friday if the human
  keeps saying *keep waiting* or keeps resuming. The approval is still valid by the state's
  logic; whether it is still valid in the lab is a question the state cannot answer.
- **A blocked turn.** `RUN_LOCK` is process-global, so while the node waits on slots no
  other conversation can run a turn. That is what `SLOT_DEADLINE` is short for.

---

## 🔄 The lifecycle of one run

```mermaid
stateDiagram-v2
    accTitle: Wash Run Lifecycle As Otto Sees It
    accDescr: A submission is either accepted, deferred because the platform is full, refused on its merits, lost without an answer, or never sent. A deferred submission is offered again; an accepted run waits, runs, and ends finished, failed or forgotten.

    [*] --> Submitting: 🚀 POST /tests

    Submitting --> Accepted: ✅ 201 run_id
    Submitting --> Queued: 🕒 No free slot
    Submitting --> Refused: ❌ 422 invalid, or the linter stopped it
    Submitting --> NotSent: 🔌 No connection
    Submitting --> Unknown: ⚠️ No answer in 30 s

    state Accepted {
        [*] --> Waiting
        Waiting --> Running: ▶️ Slot freed
        Running --> Finished: ✅ Every step done
        Running --> Failed: ❌ Step error
        Waiting --> Forgotten: ⚠️ 404 on poll
        Running --> Forgotten: ⚠️ 404 on poll
    }

    Accepted --> [*]: 🏁 One platform event
    Queued --> Submitting: 🔁 A slot frees; the node keeps offering it
    NotSent --> Submitting: 🔁 Same — nothing left, so it is safe to send
    Refused --> [*]: 🏁 Reported in note; its bytes have to change
    Unknown --> [*]: 🏁 Reported in note, batch stopped

    note right of Queued
        🕒 Read from GET /capacity, or a 409 raised
        before the run is stored: nothing started
    end note

    note right of Unknown
        ⚠️ Never resubmitted automatically
        No run list, no idempotency key
    end note
```

`poll()` maps every answer the service can give onto the three states the graph
understands:

| Service answers            | Otto state | What the agent is told                                                           |
| -------------------------- | ------------ | -------------------------------------------------------------------------------- |
| `waiting` / `running`      | `pending`    | keep polling                                                                     |
| `finished`                 | `finished`   | the images, or the fact that there are none                                      |
| `failed`                   | `failed`     | the service's own `error` text **plus** the plate warning                        |
| `404` on a run it accepted | `failed`     | it may have run, run in part, or never started — someone must look at the washer |
| any other status           | `failed`     | "not a state this adapter knows… treat the run as unfinished"                    |
| connection refused         | `pending`    | the service being down says nothing about the run, so keep waiting               |

The last two rows are the forward-compatibility hinges. A status this adapter has never
heard of does not crash the node and does not get guessed at — it stops and asks.

---

## 📤 What comes back to the agent

Whatever happened, the agent receives exactly **one** `[Lab platform]` message. The status
travels in the message's metadata, never in its text, so a human typing `[Lab platform]`
into the chat is a request and not an event.

| Field             | Carries                                                                  |
| ----------------- | ------------------------------------------------------------------------ |
| `status`          | `finished` or `error`                                                    |
| `runs`            | how a batch of more than one came out: `"2 of 3 finished, 1 failed"`     |
| `process`         | the program labels submitted                                             |
| `device_response` | the failed runs, one line each (error only)                              |
| `results`         | the finished runs, one line each                                         |
| `note`            | entries that never started: refused, stopped by the linter, or `unknown` — plus the jobs still waiting for a slot, and what not to do about them |

A finished round with one failure looks like this:

```
[Lab platform]
status: error
runs: 2 of 3 finished, 1 failed
process: washopt_r2_800.prog, washopt_r2_1200.prog, washopt_r2_1600.prog
device_response: washopt_r2_1600.prog (run-c3): Err=25 RACK_TIMEOUT — the wash stopped
  part-way, so the plate is in an unknown state: it may be mid-cycle, still wet, or still
  in the washer. Someone has to look at it before it is used or washed again.
results: washopt_r2_800.prog (run-a1): finished, and the result carries no images, so
  there is nothing here to measure retention or the empty-well check from...
```

Two choices worth naming:

- **`runs:` exists because one status cannot describe a batch.** A part-failed round reads
  as `error`, which sounds like "go and fix something", while the runs that did finish hold
  the data the round was for. Counting against what was *submitted* — not against what the
  platform accepted — is what keeps a silently-dropped arm visible.
- **`error` does not end the run**, as the graph section above explains.

### Images

A finished run frequently returns `images: []`. The adapter reports that as the fact it
is — the run worked, the result carries no pictures — and explicitly tells the agent not to
treat it as a failed wash and not to invent the numbers. It does not explain *why* the list
is empty, because the API does not say. The measurements, if they exist, are the human's to
supply.

---

## 📝 The submission journal

Every attempt is appended to `outputs/<conversation_id>/washer_submissions.jsonl`,
written **before** the request goes out. It is the only record that survives a lost answer.

```json
{"submission_id": "9f2c81a0b4e7", "label": "washopt_r2_800.prog",
 "sha256": "4b1e…", "n_washes": 4, "coverage_checks": [2], "state": "in_flight"}
{"submission_id": "9f2c81a0b4e7", "label": "washopt_r2_800.prog",
 "sha256": "4b1e…", "n_washes": 4, "coverage_checks": [2], "state": "accepted", "run_id": "run-a1"}
```

| `state` | Meaning |
| --- | --- |
| `in_flight` | written before the POST; a line with no follow-up means the process died mid-request |
| `accepted` | the service returned a `run_id` |
| `no_capacity` | a `409` lost the race with `GET /capacity`: nothing was sent, and the job stays in the queue. Rare — the free count is read before any POST, so a full platform normally leaves no line here at all |
| `rejected` | the service answered 4xx/5xx on this request's merits; the batch continues with the next job |
| `unreachable` | no connection was made, so nothing was sent; the batch stops |
| `unknown` | sent, no answer; it may or may not have been accepted. **The batch stops** |

The `sha256` is of the exact `protocol` text posted, so a journal line can be matched
against a program file later.

### Why `unknown` stops everything

The service has no endpoint that lists runs and no idempotency key. A second POST after a
lost answer could therefore wash the same plate twice, and no later request could tell
whether it had. So `submit` stops, says which submission is in doubt, and the agent is
instructed never to resend on its own initiative — the human checks the service first.

---

## 🔁 Replacing the service

The graph node names no service. Everything specific to this one lives in the adapter, and
`active.py` is the single import that chooses it:

```python
from core.platform import washer_service as adapter
```

A replacement is a plain module with six names, plus one optional:

| Name                              | Contract                                                                                       |
| --------------------------------- | ---------------------------------------------------------------------------------------------- |
| `NAME`                            | what to call the service in a message                                                          |
| `PENDING` / `FINISHED` / `FAILED` | the run states `poll` reports                                                                  |
| `address()`                       | `(host, port)` the sandbox may not reach, or `None`                                            |
| `jobs_from(approved)`             | `[{"label", "source", "payload"}]`; `[]` means "nothing here is mine", and the human stands in |
| `submit(jobs)`                    | `([{"label", "id"}], [problem lines], [jobs it did not send])` — the only place a run starts; the third list is what the node keeps offering |
| `poll(refs)`                      | `[{**ref, "state": ..., "detail": str}]`                                                       |
| `describe(jobs)` *(optional)*     | what approving this batch would mean, for the approval screen                                  |

Every value crossing that line is a plain dict, because refs live in the graph state and
pass through the checkpointer. Swapping the import changes the service **and** the address
`egress` guards; the node, the approval step, the event type and the CLI stay as they are.

---

## 💾 What survives

| Thing | Where it lives | Survives a restart |
| --- | --- | --- |
| messages, approvals, refs | `persistence/agent_checkpoints.sqlite`, `thread_id == conversation_id` | ✅ |
| a pending `interrupt` | the same checkpoint | ✅ — `/resume` reopens the same question |
| `run_active`, `approved_artifacts`, `artifact_snapshot`, `platform_backlog` | graph state | ✅ |
| the hidden part of the history | `outputs/<conversation_id>/work_log.ipynb` | ✅ |
| the submission record | `outputs/<conversation_id>/washer_submissions.jsonl` | ✅ |
| "don't ask again" for a tool | the CLI object | ❌ by design |
| an in-flight tool call | — | ❌ |

---

## 📚 Where each rule lives

| File | Responsibility |
| --- | --- |
| [`core/agents/agent_system.py`](core/agents/agent_system.py) | the graph: nodes, edges, routing, state schema |
| [`core/agents/lab_agent.py`](core/agents/lab_agent.py) | the one agent: model, tools, prompt, middleware |
| [`core/agents/middleware.py`](core/agents/middleware.py) | the eight middlewares and their order |
| [`core/agents/handoff.py`](core/agents/handoff.py) | exit lines, and making them mean what they say |
| [`core/agents/human_approve.py`](core/agents/human_approve.py) | `ask_human`, the question node, the reminder, the approval node |
| [`core/agents/artifacts.py`](core/agents/artifacts.py) | what counts as approvable, and the baseline |
| [`core/agents/lab_platform.py`](core/agents/lab_platform.py) | the platform gates, the polling loop, the one event back |
| [`core/agents/platform_event.py`](core/agents/platform_event.py) | the one event type the agent ever receives |
| [`core/agents/context.py`](core/agents/context.py) | what the model sees of the history |
| [`core/tools/approvals.py`](core/tools/approvals.py) | `gate_tool` and the approval handler |
| [`core/platform/active.py`](core/platform/active.py) | the adapter contract, and the one import that swaps the service |
| [`core/platform/washer_service.py`](core/platform/washer_service.py) | this service: read client, run header, submit, poll, journal |
| [`core/platform/egress.py`](core/platform/egress.py) | the socket guard that keeps the sandbox off the submit path |
| [`core/prompts/prompts.py`](core/prompts/prompts.py) | work modes, the exit lines, decide-rather-than-ask |
| [`skills/washer_service/SKILL.md`](skills/washer_service/SKILL.md) | what the agent reads about the service at runtime |
| [`app/cli.py`](app/cli.py) | both prompts: the permission panel and the interrupt picker |
| [`app/agent_runner.py`](app/agent_runner.py) | checkpoints, the event stream, `Command(resume=…)` |

<details>
<summary>📋 Checking any of this for yourself</summary>

```bash
# The wiring, which is the only authority on routing
sed -n '1,30p' core/agents/agent_system.py   # the picture, as a docstring
grep -n "add_node\|add_edge\|add_conditional" core/agents/agent_system.py

# The service's own API surface — the only thing Otto is allowed to depend on
curl -s http://localhost:8100/openapi.json | python3 -m json.tool
curl -s http://localhost:8100/capacity

# Every gate and the adapter have tests; none of them contacts a live service
uv run python -m pytest -q
```

</details>

---

[^1]: SciLifeLab Open LLM service: https://openllm.scilifelab.se — an OpenAI-*compatible* Chat Completions endpoint, which is why `langchain-openai` is the client; there is no OpenAI account involved.
[^2]: BlueWasher interface service, OpenAPI document: `http://localhost:8100/openapi.json`; browsable docs at `http://localhost:8100/docs`.
