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

Everything below is in this repository and runs. The backend suite (805 tests) and the frontend suite (160 tests) pass on a clean checkout with no API keys, once Playwright's Chromium is installed. What those tests do and do not prove is set out under [Tests](#tests). What happened when a real model ran four whole jobs on it, including where the result fell short, is under [Live runs with a real model](#live-runs-with-a-real-model).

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
- **An editor for the owner.** A project opens on its files: a tree down the left, and the files that are open in tabs in Monaco, the editor inside VS Code, served from this app and never from the internet. Ctrl+S saves and Ctrl+P finds a file by name. A file is saved byte for byte, line endings included, and never over a version that changed on disk since it was opened: the owner is shown both and chooses ([`components/ProjectFiles.tsx`](frontend/src/components/ProjectFiles.tsx)). Files and folders can be made, renamed, moved and deleted from the tree. A lock moves with what it is on, and what is deleted is kept for a week and can be put back. Ctrl+Shift+P lists everything that can be done, and the editor's theme, text size and autosave are the owner's settings.
- **Projects.** The Code page lists them, opens a folder as one, and sets who is let in and what is locked ([`pages/Code.tsx`](frontend/src/pages/Code.tsx)). A project is a folder the owner opens. It belongs to the owner and not to any agent, so it is there before an agent is, and any number of their agents can be let into it. An agent that is let in works there under the trusted-folder rules. Closing a project never touches the folder.
- **Locked files.** In a project the owner can lock any file or folder, such as model weights or a frozen dataset. Agents can read what is locked and can never change, move or delete it: the file tools refuse, a command in the sandbox sees it mounted read-only with every folder above it pinned in place, builders' copies carry the same locks, and going back to a checkpoint leaves it alone. See [`runtime/locks.py`](backend/app/runtime/locks.py) and [`test_projects.py`](backend/tests/test_projects.py), which makes the same mounts for real and lets a command do its worst.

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
- **The app's figures read low in live runs.** Against the providers' own accounts the app showed less than was charged, and a run cut off part-way showed no cost at all. The numbers are under [Live runs with a real model](#live-runs-with-a-real-model).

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

**No benchmark results for real models are published here yet.** The suite, its checks and its reports are built and tested. The numbers are not in this repository, so I make no claim about which model is best or whether a team beats one agent. The four jobs below are observed runs, not benchmark results.

### Live runs with a real model

On 11 Dec 2026 I ran four jobs end to end with one agent, MacKenzie, on `gpt-6.2-astra` at low reasoning. Each built a site for a fictional personal trainer, Greg Temple Fitness, in a trusted folder. This is one model at one reasoning setting on one brief, judged by me, so it is a record of what happened and not a comparison.

**The harness now carries a job from brief to a clean, working site with helpers and pictures, and the site it produced is not good enough.** My verdict on the final build: poorly designed, boxy and blocky, like a child's first attempt, with copy that is plainly AI-written. The last job took the longest and was not worth it.

| Job | Asked for | Time | Spend | Result |
|---|---|---|---|---|
| 1 | A complete site from a written proposal | 14m 25s, 35 steps | App: $1.77. Accounts not read | 11 pass, 5 partly, 0 fail. A 426 MB folder, a zip nobody wanted, and a page that lost its styles when double-clicked |
| 2 | The same site, delivered as asked | 5m 11s | App: $0.91. Accounts: $0.94 and £0.24 | A clean 700 KB flat site that opens from a file. Did not match the inspiration site |
| 3 | Closer to the inspiration site, plus a calorie calculator in the hero leading to a results page | Two runs, one cut off | App: $1.20. Accounts: $2.00 | Calculator correct (2,217 for the test person), nothing sent or stored. I approved the Home page |
| 4 | A Studio page with six photographs, six 600-word articles, a four-week plan builder and an independent review | About 20 minutes | Accounts: $2.65 and £0.28. App figure not recorded | Everything asked for was delivered and works. Poorly designed, tell-tale AI copy, not worth the time |

"App" is the figure the app showed. "Accounts" is what the OpenAI (dollars) and Google (pounds) accounts were charged.

**Job 4, checked independently.** Every countable requirement passed, and the check found nothing the agent had hidden or misreported.

- **Folder:** 14 pages, three stylesheets, two scripts, a README and 24 images, 1.9 MB. No plan note, audit script, zip or helper copies.
- **Opens from a file:** five pages opened at 1,440 and 390 wide with no failed requests and no root-relative links.
- **Articles:** 584 to 602 words each.
- **Planner:** builds four weeks and prints to exactly four A4 sheets. The agent could not make this check itself.
- **Review:** the independent reviewer found three real faults the builders missed: a focus outline at 2.20 to 1 contrast, missing sharing metadata, and a calculator with no bounds. All three were fixed.
- **Wide screen:** the look at 2,560 wide caught hero frames cutting into faces. Fixed.

**Why the site disappointed.** The harness checks whether work is complete and correct. Nothing in it checks whether the work is good, and the model at low reasoning does not supply that judgement itself.

- **Design.** Every section is a flat beige slab between ruled lines. The same three-column block with a numbered label appears on Home twice. One heading style is used throughout. The Studio page is four identical photo-and-caption pairs. The planner's main button is nearly invisible. The brief asked for dark and moody, and five of the six photographs are bright.
- **Copy.** The headings follow one pattern: "You don't need to start over", "Make room for ordinary weeks", "The kit earns its place". Paragraphs are reassuring and say little. The testimonials are invented and read that way.
- **Substance.** A new lifter's plan is one set of six squats. It meets the brief and would help nobody.
- **The long job.** Job 4 took about four times as long as job 2 and added volume: more pages built to the same weak standard. Three helpers made it bigger, not better.
- **The reviewer.** It was asked to audit links, contrast, logic and weight, and did. Nobody was asked whether the site looks professional or reads like a person wrote it.
- **The research was not used.** Ten common complaints about AI-built websites were collected before job 4. The rule drafted from them was left out of the brief, and the site shows most of them.

**What was seen working.** Each of these happened in a real run, not only in a test.

- The agent asks before building and lists its assumptions on the workflow card.
- It proposes its own workflow, and each phase card shows the files and pictures made in that phase.
- Work lands in the trusted folder as a flat site that opens on a double-click, with no zip and no clutter.
- It looks at public pages and at its own pages at phone, desktop and wide-screen widths.
- Images: a number approved once and never passed, a shape per picture, the same person and room across six pictures, and phone versions cut with the crop tool.
- Helpers: three recruited unprompted in one job, two working at the same time on files of their own, and a reviewer held back until the site was integrated.
- It states what it could not verify.

**Faults.** Eighteen were recorded. Ten were fixed the same day and eight are open.

| Fixed on 11 Dec 2026 | Fix |
|---|---|
| Three standard tools (start server, server logs, screenshot app) had never run: a wrapped async call was never awaited | The loop now finishes the call. Two tests call tools the way the loop does |
| Screenshots failed at once on Windows under reload | The browser runs on its own thread and loop |
| The agent never looked at its own pages | A standing instruction to look at three widths |
| The phase card showed no work | The card lists files and picture thumbnails |
| The agent built a cautious "review edition" | An assumptions box on the workflow card |
| The agent zipped the site | No share tool or zip wording in a trusted folder |
| 426 MB of tooling and caches, too many folders, root-relative links | Caches kept outside the folder, the simplest structure, relative paths |
| No control of image shape, crops done by shell | A shape setting and a crop tool |
| The shell's limits were not told to the agent | The tool description states them |

Open:

- Approval cards stack, and the second is cut off.
- Helpers are invisible: no board, "Delegated to" names nobody, their steps and approval cards carry the lead's name, and their reports cannot be read.
- The lead stands still while helpers work (not confirmed in code).
- "Thinking" says nothing useful, and its timer is the run clock.
- Raw asterisks in replies, and the phase tracker wraps.
- Files written by a shell command or a script are not named in the feed.
- Phases reach the workflow card as one block of text.

Also noted in job 4:

- The look tool cannot open a file directly, so a plain site needs a server and an approval.
- Nothing can show a page as it prints or walk it by keyboard. The lead and the reviewer both went hunting for a PDF tool.
- The reviewer searched the sandbox for a browser before using the tool it had.
- Phase-card thumbnails are all cut to one shape.
- Integration in phase 2 was done without looking at a page.
- Wanted: drag-and-drop of the user's own photographs on the image card.

**Cost.** The app understates real spend, so the account readings are the record.

- Job 3 cost $2.00 on the account against $1.20 in the app. A run cut off part-way showed no cost at all.
- Runs with many screenshots read low.
- Job 4's six images cost £0.28 on Google, about 4.7p an image, which is close to the app's $0.04. Google appears to hold an estimate and adjust it later, so that reading may still move.
- Jobs 2 to 4 together cost $5.59 on OpenAI and £0.48 on Google.

**What the runs say.**

1. **The gap is taste, not plumbing.** By job 4 the harness did what it was built to do. The output was still poor, because nothing in the run holds the work to a standard of design or writing.
2. **More agents multiplied the weakness.** Helpers and a reviewer added pages and checks of the same kind. A longer job needs a higher bar, not only more hands.
3. **A review is only as good as its question.** The reviewer answered exactly what it was asked, and was never asked the question I asked on sight.
4. **"Built" was not the same as "works".** Three standard tools had passing tests and had never run. Only a live run found it.
5. **Low reasoning was the only setting tried.** Whether a higher setting or another model closes the quality gap is not known.
6. **The app's money figures cannot be trusted yet.**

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

- **How any real model behaves.** Every test uses a scripted model. They prove the harness does the right thing with a given reply, not that a model gives good replies. The only evidence of that here is the four [live runs](#live-runs-with-a-real-model), and it is mixed.
- **That the Docker sandbox holds.** The tests check the flags passed to Docker, with Docker itself faked. No test attempts an escape from a real container.
- **Real error shapes from OpenAI and Anthropic.** Sorting a provider error into retry, pause or stop is tested with Google's and Sogni's errors only.
- **Recovering runs at startup and automatic resuming** have no tests yet.
- **Rolling back, branching a run and the dev server** are each exercised once, inside the whole-job test, and have no tests of their own. The Anthropic adapter is tested for how it handles thinking and for the whole job, not beyond that.
- **Sign-in itself** (the login route, the lockout, session expiry) is not tested directly. The ownership checks behind it are.
- **Anything under load.** One user, one server process.

## Known limitations

- **One server process.** Pending approvals, background jobs and the login lockout are held in memory, so they do not survive a restart and would not work across several workers. Run steps and checkpoints are in the database and do survive.
- **Replies are not streamed word by word.** What an agent is doing and what it is waiting on are sent to the page as they happen ([`api/stream.py`](backend/app/api/stream.py)), and the page asks instead only while that connection is down. The reply itself still appears whole.
- **Voice is not wired in.** An agent can store a voice id and nothing uses it yet.
- **Accounts are basic.** No roles, invitations, password-change page or two-factor sign-in. Cross-site request protection is the SameSite cookie and nothing more.
- **No migration tool.** New tables and nullable columns are added at startup. Anything else is altered by hand.
- **A timed-out tool running in a thread cannot be killed** and finishes in the background. Commands in the sandbox are killed properly.
- **Locks have edges.** A lock applies to every command started after it is set: a dev server that was already running keeps the folder as it was mounted when it started. The read-only mounts are checked in the tests with the same kernel mechanism Docker uses, and have not yet been run on Docker Desktop for Windows. A builder's copy of a project still copies locked files in full, which is slow when they are large.
- **Snapshots cover files only.** A pull request already opened, or anything else done outside the workspace, cannot be taken back.
- **Model kinds are guessed** from id prefixes and keywords when a provider does not say.
- **Nothing judges quality.** The harness checks that work is complete and correct. No step holds design or writing to a standard, and in the live runs it showed.
- **Cost figures read low.** In live runs the app showed less than the providers' accounts charged ($1.20 against $2.00 on one job), and a run cut off part-way showed no cost. Since then a run is billed as it goes, and a request over the size at which a model charges more is billed at that dearer price. Neither has been checked against a provider's account yet.
- **Helpers are hard to follow.** They have no board, their steps and approval cards carry the lead's name, and their reports cannot be read in the workspace.
- **No published benchmark results for real models.** The four live runs under Evaluation are one model at one reasoning setting.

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

On Windows, double-click `start.bat`. It brings the packages up to date, starts the backend and the page, opens the service in a window of its own, and puts an icon for itself on the desktop. When the service is already running it only opens the window. After an update, run `start.bat restart`. By hand:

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

Each project folder has its own environment, kept in a Docker volume between commands and between jobs, so `pip install` and `npm install -g` are done once and nothing is written into the project for them. A project can run several servers together (`start_server`), such as a frontend, an API and a database from a ready-made image (`postgres`, `mysql`, `mariadb`, `redis`, `mongo`; `SERVICE_IMAGES` in `.env` changes the list). They share a private network and reach each other by name. Servers stop after four hours unless `SERVER_LIFETIME_SECONDS` says otherwise. `docker volume ls` shows the environments as `agent-env-…`; removing one makes the next command start clean.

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
