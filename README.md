# Otto: AI agent for close-loop experimental validation

Otto is an AI agent for our Cage2 lab automation platform. It searches the
literature and public databases, designs the experiment, and writes artifacts that a run
needs, i.e. a pythonlab process file, a BlueWasher .prog program, which are checked against the platform's own configuration and scheduler. When the results come back, it analyses
and picks its own next step. Interaction with human sits between Otto's communication with the lab platform (with a deterministic pipeline). Nothing reaches the real device until a human has approved it.

```mermaid
flowchart LR
    otto["Otto<br/>the lab agent"]:::agent
    human(["Human<br/>scientist · operator"]):::human
    platform(["Lab platform<br/>robots · scheduler"]):::platform

    otto   -- "question · brief · process file" --> human
    human  -- "request · answer · revision"     --> otto
    human  -- "approved run"                    --> platform
    platform -. "finished · error · results"    .-> otto

    classDef agent fill:#7ba3d9,stroke:#4a78b5,stroke-width:2px,color:#fff
    classDef human fill:#e6eefa,stroke:#2f4f8f,stroke-width:3px,color:#000
    classDef platform fill:#f2e1e1,stroke:#c0392b,stroke-width:2px,color:#000
```

More details about the what the agent decides and what is deterministic could be found at [system description](system_description.md).

## Setup

```bash
git clone git@github.com:pharmbio/otto.git
cd otto
cp .env.example .env        # then open it and fill in OPENLLM_API_KEY
printf 'OTTO_UID=%s\nOTTO_GID=%s\n' $(id -u) $(id -g) >> .env   # for Docker
```

Otto is run with`Qwen/Qwen3.8-27B`, temp=1.0 (default, could be changed later) from SciLifeLab's [Open LLM service](https://openllm.scilifelab.se) . You could get an API key by registering an account there. 

The last line is for Docker set up. It tells the container who you are. Leave it
out, the container runs as root, which is okay. Every file the agent
writes lands on your disk owned by root.

## Running Otto with Docker

```bash
docker compose up --build     # first time, and after changing the agent's source
docker compose up             # every day after that
```

Open <http://localhost:8080> to access Otto. 

The first build takes a few minutes (it installs the whole lab stack); later ones reuse the layers unless `pyproject.toml` changed.

**When to rebuild.** The agent's own source
(`app`, `core`, `web`, `backend`) is baked into the image, so changing that needs
`--build` again.

**When not rebuild.**`outputs`, `persistence`, `skills` and `cage2_automation` are bind-mounted, so conversations, the files each task writes, the skill pages and everything about
the lab stay in your checkout and survive `docker compose down`.

**Settings.** All of them live in `.env`, and all have a default:

| Variable                | Default                            | What it does                                                             |
| ----------------------- | ---------------------------------- | ------------------------------------------------------------------------ |
| `OTTO_WEB_PORT`         | `8080`                             | the port on *your* machine; the container always listens on 8080         |
| `WASHER_SERVICE_URL`    | `http://host.docker.internal:8100` | the BlueWasher interface service, by default the one running on the host |
| `OTTO_UID` / `OTTO_GID` | `0` (root)                         | who owns the files the agent writes                                      |

## Running it with uv

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12.

```bash
uv sync                      # creates ./.venv from pyproject.toml + uv.lock
uv run python otto.py        # the web GUI on http://localhost:8080

# or
#uv run python otto.py --tui  # the terminal app instead
```

### Not included in `uv sync`

The SiLA device servers and the status database are a separate concern, and no
part of this tree: Otto reaches the lab platform over HTTP
(`core/platform/`), so it needs neither. They live in the upstream
[automation template](https://gitlab.com/OpenLabAutomation/adaption-template).

One optional extra is declared here:

```bash
uv pip install -e '.[mip]'   # labscheduler MIP-Solver (needs SCIP)
```
