# Otto: AI agent for close-loop experimental validation 

In this system, there is one lab agent, **Otto**, who does the science and the process files. It ends every final
message with an exit line: `HANDOFF: done` (finished) or `HANDOFF: human` (a
question). The graph routes on that line and on what is on disk.

```mermaid
flowchart LR
    user["User's request"]:::input --> lab["Otto (lab agent)"]:::agent

    lab -.->|"HANDOFF: human"| ask["ask_human"]:::gate
    ask -.->|"answer"| lab
    ask -.->|"end"| end1((_END_)):::terminal

    lab -.->|"no exit line"| nudge["nudge"]:::router
    nudge --> lab
    lab -.->|"no exit line, 3 reminders in a row<br/>or out of model calls"| ask

    lab -.->|"done + process file / program changed"| approval["human_approval"]:::gate
    lab -.->|"done + run active"| platform["lab_platform"]:::gate
    lab -.->|"done"| end2((_END_)):::terminal

    approval -.->|"revise + the message"| lab
    approval -.->|"end"| end3((_END_)):::terminal
    approval -.->|"approve"| platform

    platform -.->|"status: finished"| lab
    platform -.->|"status: error"| lab
    platform -.->|"end"| end4((_END_)):::terminal

    classDef input fill:#e6eefa,stroke:#2f4f8f,stroke-width:2px,color:#000
    classDef router fill:#efeaf5,stroke:#6a5a9c,stroke-width:2px,color:#000
    classDef agent fill:#7ba3d9,stroke:#4a78b5,color:#fff
    classDef gate fill:#f2e1e1,stroke:#c0392b,stroke-width:1.5px,color:#000
    classDef terminal fill:#efeaf5,stroke:#6a5a9c,stroke-width:2px,color:#000
```


## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12 (uv will fetch 3.12 itself
if you don't have it). From this directory:

```bash
uv sync                      # creates ./.venv from pyproject.toml + uv.lock (~900 MB)
uv run python otto.py      # the web GUI on http://localhost:8080, and opens a browser
uv run python otto.py --tui    # the terminal app instead
```

`uv sync` installs the agent runtime (langchain / langgraph / rich), the lab stack
that the three validation layers need (`pythonlab`, `labscheduler[cpsolver]`,
`laborchestrator`), the libraries `python_executor` authorises inside the sandbox
(pandas, numpy, rdkit, scikit-learn, ...), and this project itself, so `app`, `core`,
`web`, `skills` and `cage2_automation` import from any working directory — which is what the
validator needs when it exec's a process file.

Put `OPENLLM_API_KEY=...` in `.env` at this directory's root; `agent_runner` loads it
on import. The key is for SciLifeLab's [Open LLM service](https://openllm.scilifelab.se),
which serves the `Qwen/Qwen3.8-27B` model Otto runs on — register there if you have
no key. Everything else about the service (base URL, model id, temperature) is a
constant in `backend/chat_models.py`.

Verify the validator (layer 3 needs the CP-Solver, i.e. ortools):

```bash
uv run python skills/protocol_generating/scripts/validation.py \
    cage2_automation/processes/usual_process.py cage2_automation/platform_config.yaml
# -> ALL LAYERS PASSED
uv run pytest
```

Without uv: `pip install -r requirements.txt` installs the same resolution, pinned
(it is exported from `uv.lock`, so regenerate it with
`uv export --no-dev --format requirements-txt --no-hashes -o requirements.txt`
after changing a dependency). `pip install -e .` works too, given the three GitLab
indexes `pyproject.toml` names.

### Not included in `uv sync`

The SiLA device servers and the status database are a separate concern, and no
part of this tree: Otto reaches the lab platform over HTTP
(`core/platform/`), so it needs neither. They live in the upstream
[automation template](https://gitlab.com/OpenLabAutomation/adaption-template).

One optional extra is declared here:

```bash
uv pip install -e '.[mip]'   # labscheduler MIP-Solver (needs SCIP)
```

## Running the GUI in Docker

Same GUI, same files, no Python on the host. `docker-compose.yml` holds one
service, so no command here needs to name it.

```bash
docker compose up --build     # first time, and after changing code
docker compose up             # every day after that
```

Open <http://localhost:8080>. `Ctrl-C` stops it. The first build takes a few
minutes (it installs the whole lab stack); later ones reuse the layers unless
`pyproject.toml` changed.

Two things have to be in `.env` beside the repo, and Docker Compose picks both up
on its own — which is what keeps the commands above that short:

```
OPENLLM_API_KEY=...        # the model credential, the same one the host app uses
OTTO_UID=501             # from `id -u`  — who owns the files the agent writes
OTTO_GID=20              # from `id -g`
```

Leave the two ids out and the container runs as root, which still works — but
every file the agent writes lands on your disk owned by root.

**When to rebuild.** `outputs`, `persistence`, `skills` and `cage2_automation` are bind-mounted,
so conversations, the files each task writes, the skill pages and everything about
the lab stay in your checkout and survive `docker compose down` — edit a skill or a
process in the library and the running container sees it. The agent's own source
(`app`, `core`, `web`, `backend`) is baked into the image, so changing that needs
`--build` again.

**In the background.** `docker compose up -d` leaves it running, `docker compose
logs -f` watches it, `docker compose stop` stops it.

**One at a time.** The container and `uv run python otto.py` on the host share one
conversation database, and only one of them may hold it. The second to start waits
about 25 seconds, then names who has it and exits — so swapping between them needs
nothing from you but stopping the first. A process that was killed outright leaves
its claim behind; it goes stale after 20 seconds and the next start takes it over.

**Settings.**

| Variable | Default | What it does |
| --- | --- | --- |
| `OTTO_WEB_PORT` | `8080` | the port on *your* machine; the container always listens on 8080 |
| `WASHER_SERVICE_URL` | `http://host.docker.internal:8100` | the BlueWasher interface service, by default the one running on the host |
| `OTTO_UID` / `OTTO_GID` | `0` (root) | who owns the files the agent writes |

```bash
OTTO_WEB_PORT=9000 docker compose up      # same GUI on :9000
```

## SiLA-Server Ports

| ServerName | Port |
| --- | --- |
| PF | 50052 |
| BCReader | 50053 |
| BlueWasher | 50054 |
| Washer | 50055 |
| Cytomat1 | 50056 |
| Cytomat2 | 50057 |
| Echo | 50058 |
| MultiFlow | 50059 |
| Sealer | 50060 |
| Squid | 50061 |
| Ot2Controller | 50065 |
| Scheduler | 50066 |
