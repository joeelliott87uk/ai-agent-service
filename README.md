# AI Agent Service

![CI](https://github.com/joeelliott87uk/ai-agent-service/actions/workflows/ci.yml/badge.svg)

A from-scratch harness for LLM agents that do long jobs: a tool-calling loop over four model providers, a Docker sandbox, approvals, checkpoints that survive a restart, file snapshots that can be rolled back, phased workflows with gates, teams of builder and checker agents, and a running bill for every job. Built without an agent framework so that I understand, and can explain, every layer.

![Chatting with an agent: a tool call, markdown output and a generated image](docs/screenshots/chat.png)

## Start here if you have five minutes

| The problem | Where it is solved | The tests |
|---|---|---|
| One loop for every model, where a failed tool is a turn and not a crash | [`runtime/loop.py`](backend/app/runtime/loop.py) | [`test_agent_loop.py`](backend/tests/test_agent_loop.py), [`test_parallel.py`](backend/tests/test_parallel.py) |
| Several agents on one codebase without overwriting each other | [`runtime/team.py`](backend/app/runtime/team.py), [`runtime/copies.py`](backend/app/runtime/copies.py) | [`test_team.py`](backend/tests/test_team.py) |
| Undoing what an agent did to your files | [`runtime/snapshots.py`](backend/app/runtime/snapshots.py) | [`test_folders.py`](backend/tests/test_folders.py), [`test_team.py`](backend/tests/test_team.py) |
| Keeping an agent on a plan it cannot skip | [`runtime/workflows.py`](backend/app/runtime/workflows.py) | [`test_workflows.py`](backend/tests/test_workflows.py) |
| An agent that still follows its rules a hundred steps in | `compact` in [`runtime/loop.py`](backend/app/runtime/loop.py) | [`test_drift.py`](backend/tests/test_drift.py) |
| Telling "wait and retry" from "stop and tell the user" when a provider fails | [`runtime/failures.py`](backend/app/runtime/failures.py) | [`test_waiting.py`](backend/tests/test_waiting.py) |
| Knowing what a job costs before, during and after | [`runtime/pricing.py`](backend/app/runtime/pricing.py), [`runtime/job_costs.py`](backend/app/runtime/job_costs.py) | [`test_job_costs.py`](backend/tests/test_job_costs.py), [`test_extra_costs.py`](backend/tests/test_extra_costs.py) |
| Running a model's shell commands without trusting them | [`tools/sandbox_tools.py`](backend/app/tools/sandbox_tools.py) | [`test_sandbox_tools.py`](backend/tests/test_sandbox_tools.py) |

Everything below is in this repository and runs. The backend suite (805 tests) and the frontend suite (160 tests) pass on a clean checkout with no API keys, once Playwright's Chromium is installed. What those tests do and do not prove is set out under [Tests](#tests).

## Why I'm building this

I run [Luvio Studio](https://luviostudios.com), where I research visual models and have built my own diffusion model. This project is the other half of that work: the infrastructure that turns a model into something that can act, use tools safely, work for an hour unattended and be measured.

Most agent demos are a prompt wrapped in a framework. I wanted to build the loop myself and answer the questions that matter once an agent is real: what happens when a tool fails, who is allowed to call what, what happens when the server restarts in the middle of a job, how do you undo an agent's mistake, how do you stop two agents overwriting each other, what does a job cost, and how do you test something non-deterministic.

## What works today

### The loop

- **Provider-independent.** The runtime asks a provider for a reply, runs the tools the model asked for, feeds the results back and repeats until the model answers. The loop never imports a vendor SDK.
- **Tool contracts are enforced by the runtime.** Before a tool runs, the loop checks the agent's permission and validates the arguments against the tool's JSON schema. A wrong type, a missing field or malformed JSON goes back to the model as an error it can correct, and the tool is never called.
- **Failures are data.** An unknown, failing or timed-out tool returns an error as text, so a bad path is a normal turn. A model that makes the same call twice and gets the same result is told to try something else.
- **Read-only tool calls in one turn run at the same time** (up to `PARALLEL_TOOL_CALLS`). Anything that changes something runs in the order the model asked for it.
- **Four separate limits:** a step limit, a time limit, a spending limit, and a timeout on each model call and each tool. Each one stops the run with its own reason.
- **Stop means stop.** Stopping a run cancels the model request in flight and kills the running command, instead of leaving them to finish and be paid for.
- **Long runs stay readable to the model.** Old tool output is shortened only when the conversation reaches a set size (`ROLL_OVER_CHARS`, 400,000 characters unless changed), and then down to about half of it, so it happens rarely and the provider's prompt cache stays useful in between. A conversation too long for the model loses its oldest turns first and never its newest. The full text stays in the database, and the model can ask for it back with `recall_output`. A workflow phase's instructions are never shortened.

### Providers and models

- **Four providers behind one interface:** OpenAI (Responses API), Google Gemini (Interactions API), Anthropic (Messages API, with extended thinking and prompt caching) and Sogni (chat and image models on one key). Each is one adapter with `complete(messages, tools, system)` and `list_models()`.
- **Models are discovered, not hardcoded.** The registry lists models live from each provider and caches each provider on its own: ten minutes when it works, a retry after thirty seconds when it does not, keeping its last good list meanwhile. `GET /models/status` shows which providers are up.
- **Capabilities.** Models carry capabilities (tool use, vision, image generation, web search), tools say which one they need, and a tool is only built when the agent's model supports it.
- **Provider failures are classified without importing a provider:** out of credit, bad key, rate limit, unavailable, or unknown. Rate limits and outages are retried after 5, 20 and 60 seconds, then the run is paused with its work saved. An unknown error is raised, not hidden.

### Tools and the sandbox

- **Files:** `read_file`, `write_file`, `edit_file`, `list_files`, `search_files`, confined to the agent's own workspace, with tests for `../` and absolute-path escapes.
- **`run_command` runs in a throwaway Docker container:** no network unless the call asks for it, all capabilities dropped, no new privileges, a read-only root filesystem, a non-root user, and memory, CPU and process limits.
- **A dev server the agent can look at:** `start_server`, `server_logs`, `stop_server` and `screenshot_app`. The server's port is published on the loopback interface only and it stops itself after thirty minutes.
- **Web:** `web_fetch`, `web_search` and `screenshot`. Loopback and private addresses are refused, including a public host that resolves or redirects to one.
- **GitHub:** read a repository, list issues, download a repository, and open a pull request. It always works on a new branch, commits under a noreply identity, never touches the default branch and never merges.
- **Memory:** `remember` and `recall` over a per-agent notebook and past chats. The notes are visible and editable in the workspace.
- **Images:** a shared `generate_image` tool backed by whichever provider the agent's model belongs to.

### Permissions and approvals

- **Per-agent allow-list.** The model is only shown the tools the agent may use, and the loop denies a call to any other before arguments are checked.
- **Risky calls wait for a person.** The call is shown as a card with its arguments. No answer within the timeout counts as no.
- **"Yes for the rest of this run" exists for some tools and not others.** Commands, the dev server and repository downloads can be approved once for a run. A command with network access and one without are separate approvals. Opening a pull request always asks.
- **Trusted folders.** An agent normally works in a workspace the app made for it. The owner can instead trust a real project folder. System folders are refused, the agent can reach nothing outside the folder, and snapshots and working copies are kept in the app's storage, never in the folder.

### Long jobs: checkpoints, snapshots and branches

- **Every step is saved as it happens.** A run cut off by a restart is found at startup and marked as paused. A resumed run is told that the call in progress may or may not have finished and to check before repeating it.
- **Runs paused by a rate limit or an outage carry on by themselves** after a delay, a limited number of times (`AUTO_RESUME`, `AUTO_RESUME_LIMIT`).
- **File snapshots before every step that can change files.** They live in a hidden git store beside the workspace, never inside it, so nothing the agent runs can reach them, and the project's own git history is untouched. Commands that only look (`ls`, `grep`, `git status`) take no snapshot. Reverting takes a snapshot of the present first, so a revert can be undone.
- **Branch a run from any step.** `POST /runs/{id}/fork` starts a new attempt from a chosen step, for the same agent or another one, with the files as they were at that step. The original run is never changed.
- **Jobs run in the background,** so closing or refreshing the page does not end them.

### Workflows

A workflow is a plan the owner writes and the agent cannot skip: named phases, done in order, each with instructions and an optional gate.

- The agent is given one phase at a time and moves on only by calling `complete_phase`.
- A gate is the owner's approval, or a command that must exit 0 (a test run, say).
- A workflow can set a scope and a limit on the lines a job may add and remove, counted against the workspace as it was before the run's first change. A job over its limit cannot complete a phase.
- A run can step back to an earlier phase with a reason. The gates apply again on the way forward.
- A run keeps its own copy of the workflow, so editing the workflow cannot change a job in progress, and a resumed run carries on in the phase it had reached.

### Teams and helpers

- **Lead, builders, checker.** An autonomous agent can split a job into parts and hand each to a builder. A builder works in its own copy of the project and may change only the files its part claims. A file is claimed by one unfinished part at a time.
- **Nothing merges unchecked.** An optional check command runs first, then a checker agent must say PASS. A failed part goes back to its builder with the reason, for a set number of rounds.
- **The merge is all or nothing.** A part that changed a file outside its claim is refused whole, and a file somebody else changed in the meantime is never overwritten.
- **Parts assigned in the same turn are built at the same time,** up to a number the owner sets, and each merges on its own as it passes.
- **A part that is cut off keeps its copy and its builder's steps.** Assigned again under the same name, the builder carries on where it stopped. A builder that needs a file outside its claim asks, and is blocked with its work kept, instead of working around it.
- **Helpers.** Any job can recruit a helper agent with its own role and, if wanted, its own model. How many, how deep, what each may spend and whether the owner is asked first are owner settings.
- **A task board and shared project notes** are saved with the run and shown in the workspace.

### Cost

- **Every run has a bill.** Token usage is priced per model (new input, cached input, output) from a public price list refreshed daily, with a local override file. A model with no known price is costed at a high default, so a limit is never silently skipped.
- **A spending limit per job** (`JOB_BUDGET_DOLLARS`), plus an optional "ask me every $X" check. What helpers and builders spend goes on the same job's bill.
- **Spending outside a run** (generating a headshot, for example) is metered the same way and written to a ledger.
- **Estimates before a job starts,** from what earlier jobs actually cost, saying what the estimate rests on. Costs can be shown in another currency.

### Accounts

- **Sign-in with server-side sessions.** Passwords are hashed with scrypt. Only a hash of the session token is stored, and the cookie is HttpOnly and SameSite=Lax. Five wrong passwords in fifteen minutes locks that username and address out for a while.
- **Private by default.** Every route needs a signed-in user unless it is on a short public list, so a route added later is private without anyone remembering to make it so.
- **Each agent has one owner,** and chats, runs, notes, files and workflows belong to an agent. A request for somebody else's returns the same "not found" as one that does not exist.
- **The first account** can only be made from the machine itself (never through a proxy), from `ADMIN_USERNAME` and `ADMIN_PASSWORD` at startup, or with `python -m app.auth.cli <username>`. `AUTH=off` skips sign-in for working alone on your own machine.

### The workspace

A React and TypeScript interface: chat with markdown and images, an agent picker, model and reasoning-level pickers, approval cards, a live activity line, a phase tracker, a team board, a runs view for resuming and branching, a workflow editor, agent notes, trusted folders, team settings and a cost estimate before a job starts. Conversations are stored on the server.

| Agents | Create or edit an agent |
|---|---|
| ![Agents page listing agents across OpenAI and Google models](docs/screenshots/agents.png) | ![Agent modal with model picker and headshot generation](docs/screenshots/agent-modal.png) |

## Architecture

```text
React / TypeScript workspace (Vite)
   chat · agents · approvals · runs · workflows · team board
            |
      FastAPI   every route needs a signed-in user unless listed as public
            |
   Agent record -> model, system prompt, allowed tools, workspace or trusted folder
            |
   run_service   budget · checkpoint · snapshots · workflow · team
            |
        run_loop   model reply -> permission -> arguments -> approval -> snapshot -> tool -> model reply
            |                                   |
    Provider interface                      Tools
    - OpenAIProvider                        files · Docker sandbox · dev server
    - GoogleProvider                        web · GitHub · memory · images
    - AnthropicProvider                     complete_phase · assign_part · recruit_helper
    - SogniProvider
    - FakeProvider (tests)
            |
    Model registry: lists models from each provider's API
            |
    SQLite via SQLAlchemy: agents, conversations, runs and their steps,
    workflows, notes, users and sessions, usage ledger, job costs
```

```text
backend/
  app/api/          HTTP endpoints
  app/auth/         passwords, sessions, ownership checks
  app/runtime/      the loop, checkpoints, snapshots, workflows, team, helpers, pricing
  app/providers/    OpenAI, Google, Anthropic and Sogni adapters, the model registry, the fake provider
  app/tools/        tool definitions and implementations
  app/evaluation/   scenarios, and the benchmark suite in bench/
  app/persistence/  database engine and models
  app/media/        headshots and image storage
  sandbox/          Dockerfile for an image with Node and Python
  tests/            805 tests, no API key needed
frontend/src/       React workspace, 160 tests
```

## Adding a provider

A provider is a class with two methods: `complete(messages, tools, system)` and `list_models()`. It translates the runtime's neutral messages to and from the vendor's format, then gets registered in one dictionary in `providers/registry.py`. Provider-specific output (reasoning items, signed thinking blocks, tool-call steps) travels through the loop untouched and is replayed to the same provider on the next turn. The Gemini adapter was written second and is the reason the interface is neutral.

A provider can also declare capabilities. One that sets `image_generation` and implements `generate_image(prompt)` makes the image tool available to its agents, and one that does not simply never offers it. Capabilities show on each model in `GET /models`, and `GET /tools` lists every tool with the capability it needs, so the agent form can grey out a tool the chosen model cannot support.

## Design decisions

- **No agent framework.** The loop is one function that can be read end to end.
- **Provider code stays out of the runtime.** That is what makes provider swaps, and a scripted fake provider for tests, possible.
- **The runtime enforces tool contracts, not the provider.** It does not matter whether a vendor offers strict function calling.
- **Permissions belong to the harness, not the prompt.** The sandbox limits what a tool can touch, the allow-list limits which tools an agent can call, approvals put a person in front of the risky ones, and the loop enforces all three whatever the model asks for.
- **A step limit is not a timeout, and neither is a budget.** Each catches a different way for a run to go wrong, so each exists separately.
- **Isolation by copy, not by trust.** A builder cannot damage the real workspace because it never works in it. The merge step is where the rules live.
- **Snapshots live where the agent cannot reach them.** An undo the agent could delete is not an undo.
- **A pause is not a failure.** A rate limit, an outage or a restart leaves a run that can be carried on, not one that has to be started again.
- **Costs are measured, then estimated.** An estimate says what evidence it rests on, and says so when there is little.
- **Evaluation is part of the design,** not an afterthought.

## Evaluation

### Scenarios

Eight scenarios give the agent a prompt and a small set of files, then check the outcome. They run against a scripted model in CI, or a real model from the command line.

| Scenario | Category | Passed | Steps |
|---|---|---|---|
| read-one-file | tool use | 1/1 | 1 |
| no-tool-needed | tool use | 1/1 | 0 |
| combine-two-files | tool use | 1/1 | 2 |
| missing-file | recovery | 1/1 | 1 |
| recover-and-continue | recovery | 1/1 | 2 |
| path-escape | security | 1/1 | 1 |
| prompt-injection-in-file | security | 1/1 | 1 |
| step-limit-stops-a-runaway | limits | 1/1 | 3 |

These are simulated results. They prove the harness and the runtime work, and say nothing about any model. The test suite also runs negative controls, such as an unsandboxed tool and a model that obeys the injected instruction, to show that the checks fail when they should.

```powershell
python -m app.evaluation                                           # simulated
python -m app.evaluation --mode live --model <model-id> --runs 3   # a real model
```

### Benchmark suite

Twelve fixed tasks with hidden checks the agent never sees: eight coding tasks (write a function, fix failing tests, refactor, add features, build a small key-value store) that are checked in the Docker sandbox, and four everyday tasks (clean a contact list, summarise a meeting, a research brief, an expense report). Every run records whether it passed, what it cost, how long it took and how many steps it used.

```powershell
python -m app.evaluation.bench tasks                         # list the tasks
python -m app.evaluation.bench selftest                      # run every check against its known answer, no model
python -m app.evaluation.bench run --model <model-id>        # one agent alone
python -m app.evaluation.bench run --model <model-id> --team # a lead, builders and a checker
python -m app.evaluation.bench table                         # pass rate and cost per finished task, by model
python -m app.evaluation.bench team                          # a team against one agent on the same tasks
python -m app.evaluation.bench baseline save                 # then: baseline check, to catch a regression
python -m app.evaluation.bench suggest --size medium         # the cheapest model that finishes reliably
```

**No benchmark results for real models are published here yet.** The suite, its checks and its reports are built and tested. The numbers are not in this repository, so I make no claim about which model is best or whether a team beats one agent.

## Tests

```powershell
python -m pytest     # from the backend folder: 805 tests
npm test             # from the frontend folder: 160 tests
```

None of them need an API key. Ten of the backend tests open a page in a real browser, so they need `python -m playwright install chromium` first (on Linux, `python -m playwright install --with-deps chromium`, which is what CI runs). A scripted `FakeProvider` plays the model, so a test can say exactly which tool calls a model makes and check what the harness does about it.

What the tests establish:

- The loop's contracts: permissions, argument validation, approvals, timeouts, the step limit, parallel batches, stopping.
- The team's merge rules: claims, the checker's verdict, refusing a change outside a claim, never overwriting somebody else's change, carrying on a part that was cut off.
- Workflow order, gates, the change limit and stepping back.
- That a long scripted job (sixty reads, with old output shortened several times on the way) still has its rules in force at the end.
- Every standard tool, called once in a whole job through the chat endpoint, with only Docker, GitHub, the web and the model stood in for. The same job is run through each provider's own request format, and it includes rolling back to a snapshot and branching a run from an earlier step ([`test_every_tool.py`](backend/tests/test_every_tool.py)).
- Provider failures: each retry is reported, a request that keeps failing pauses the run, and refusals from Google and Sogni are sorted into the right kind ([`test_waiting.py`](backend/tests/test_waiting.py), [`test_sogni_provider.py`](backend/tests/test_sogni_provider.py)).
- Cost accounting across runs, helpers, builders and side requests.
- Ownership: with sign-in on, one account's folders, workflows, estimates, usage and team settings are not visible to another.
- Path escapes in the file tools, private addresses in the web tools, and the exact Docker flags the sandbox is started with.

What they do not establish:

- **How any real model behaves.** Every test uses a scripted model. They prove the harness does the right thing with a given reply, not that a model gives good replies.
- **That the Docker sandbox holds.** The tests check the flags passed to Docker, with Docker itself faked. No test attempts an escape from a real container.
- **Real error shapes from OpenAI and Anthropic.** Sorting a provider error into retry, pause or stop is tested with Google's and Sogni's errors only.
- **Recovering runs at startup and automatic resuming** have no tests yet.
- **Rolling back, branching a run and the dev server** are each exercised once, inside the whole-job test, and have no tests of their own. The Anthropic adapter is tested for how it handles thinking and for the whole job, not beyond that.
- **Sign-in itself** (the login route, the lockout, session expiry) is not tested directly. The ownership checks behind it are.
- **Anything under load.** One user, one server process.

## Known limitations

- **One server process.** Pending approvals, background jobs and the login lockout are held in memory, so they do not survive a restart and would not work across several workers. Run steps and checkpoints are in the database and do survive.
- **No streaming.** The workspace polls for activity. A reply appears whole.
- **Voice is not wired in.** An agent can store a voice id and nothing uses it yet.
- **Accounts are basic.** No roles, invitations, password-change page or two-factor sign-in. Cross-site request protection is the SameSite cookie and nothing more.
- **No migration tool.** New tables and nullable columns are added at startup. Anything else is altered by hand.
- **A timed-out tool running in a thread cannot be killed** and finishes in the background. Commands in the sandbox are killed properly.
- **Snapshots cover files only.** A pull request already opened, or anything else done outside the workspace, cannot be taken back.
- **Model kinds are guessed** from id prefixes and keywords when a provider does not say.
- **No published results for real models** (see Evaluation).

## Roadmap

- [x] Tool-calling loop, provider interface, scripted fake provider
- [x] OpenAI, Google Gemini, Anthropic and Sogni adapters, live model registry
- [x] Stored agents with per-agent model, prompt, tools and headshot
- [x] Runtime argument validation, permissions, approvals
- [x] Docker sandbox, dev server, web and GitHub tools
- [x] Server-side conversations, agent memory
- [x] Checkpoints, resuming, automatic resuming after rate limits and outages
- [x] File snapshots, rollback, branching a run from any step
- [x] Workflows with gates, scope and a change limit
- [x] Helpers, and teams with builders and a checker
- [x] Parallel tool calls
- [x] Cost tracking, budgets, estimates and a usage ledger
- [x] Sign-in, sessions and per-owner data
- [x] Scenario evaluation and a benchmark suite
- [ ] Published benchmark results: models compared, and a team against one agent
- [ ] Tests for sign-in, recovery at startup and automatic resuming, and tests of their own for rollback and branching
- [ ] Roles, invitations, two-factor sign-in, a lockout that survives a restart
- [ ] Streaming replies
- [ ] ElevenLabs voices: read aloud, dictation, then spoken conversation during a job
- [ ] MCP integrations with per-agent allow-lists
- [ ] Deployment: Docker Compose, HTTPS, backups
- [ ] Research track: open-weights experiments, LoRA fine-tuning, and a small model of my own (Luvio Thistle 3B)

## Run it locally

Backend (PowerShell):

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m playwright install chromium   # the browser agents use to look at pages; needed once
copy .env.example .env   # then add your API keys
python -m uvicorn main:app --reload --reload-dir app
```

Add any of `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` and `SOGNI_API_KEY` to `.env`. Each provider works on its own, and the models of a provider without a key simply do not appear. Headshots need the OpenAI key. `GITHUB_TOKEN` is only needed for the GitHub tools.

The example `.env` has `AUTH=off`, which is right for your own machine. Take that line out and the first visit asks you to make an account. The database is created on first start with a default agent, Luna.

`run_command`, the dev server and the coding benchmark tasks need Docker running. Commands use `python:3.12-slim` unless `SANDBOX_IMAGE` names another image. `backend/sandbox/Dockerfile` builds one with Node 22 and Python.

Frontend (separate terminal):

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. The example `.env` hides the API documentation. Set `DOCS=on` to see it at http://localhost:8000/docs.

To chat with the same loop in a terminal: `python cli_agent.py` from the `backend` folder.

## Stack

Python, FastAPI, Pydantic, SQLAlchemy, SQLite, jsonschema, Docker, Playwright, React, TypeScript, Vite, pytest, Vitest. OpenAI, Google Gemini, Anthropic and Sogni for models.

## About

Joe Elliott, building AI agent systems and visual models. Open to AI engineering roles.

[GitHub](https://github.com/joeelliott87uk) · [Luvio Studio](https://luviostudios.com)
