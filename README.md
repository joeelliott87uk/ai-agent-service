# AI Agent Service

![CI](https://github.com/joeelliott87uk/ai-agent-service/actions/workflows/ci.yml/badge.svg)

A from-scratch runtime for LLM agents: a tool-calling loop, model access that doesn't depend on one vendor, stored agents with their own model, system prompt and headshot, and (next) real-time voice. Built without an agent framework so that I understand, and can explain, every layer.

![Chatting with an agent: a tool call, markdown output and a generated image](docs/screenshots/chat.png)

## Why I'm building this

I run [Luvio Studio](https://luviostudios.com), where I research visual models and have built my own diffusion model. This project is the other half of that work: the infrastructure that turns a model into something that can act, hold a conversation, use tools safely and be measured.

Most agent demos are a prompt wrapped in a framework. I wanted to build the loop myself and answer the questions that matter once an agent is real: what happens when a tool fails, who is allowed to call what, how do you test something non-deterministic, how do you swap or add a model without touching the runtime, and how fast does it feel to a person talking to it.

## What works today

- **Provider-independent agent loop.** The runtime asks a provider for a reply, runs any tools the model requests, feeds the results back and repeats until the model answers. It stops at a step limit and returns the steps it took alongside the answer.
- **Two providers behind one interface.** OpenAI (Responses API) and Google Gemini (Interactions API) both implement the same small `Provider` protocol. The loop never imports a vendor SDK.
- **Models are discovered, not hardcoded.** The registry lists models live from each provider's API and tags each one (chat, image, embedding and so on). Each provider is cached on its own: a working one is cached for ten minutes, a failing one is retried after thirty seconds and keeps its last good list in the meantime. `GET /models/status` shows which providers are up.
- **Agents are stored objects.** Each agent has a name, description, model, system prompt, headshot and an optional voice. Create, edit, delete, search, sort and filter by provider from the workspace.
- **Chat runs through an agent.** A request names an agent; the backend resolves its model and applies its system prompt. If the agent's model has since disappeared from the provider, the API says so clearly instead of crashing.
- **Tool arguments are checked by the runtime.** Before any tool runs, the loop validates the model's arguments against the tool's JSON schema. Wrong types, missing fields, extra fields and malformed JSON come back to the model as an error it can correct, and the tool is never called. OpenAI and Gemini hit the same boundary.
- **Failures are recoverable.** A failing, unknown or timed-out tool returns an error to the model as text, so a bad path becomes a normal turn, not a crash. A hung model call ends the run with a readable message instead of freezing the chat.
- **Tools run off the event loop,** so one slow tool doesn't stall every other request.
- **Validated requests.** The chat endpoint accepts only `user` and `assistant` text in the history, with size limits, so a client can't forge tool results or replay provider internals. The browser sends only the most recent 100 messages, so a long conversation keeps working.
- **Capabilities.** Models carry capabilities (tool use, image generation), tools say which capability they need, and the runtime only builds a tool when the agent's model can support it. Image generation is a shared `generate_image` tool: OpenAI's image model for OpenAI agents and Nano Banana for Gemini agents.
- **Per-agent tool permissions.** Each agent has an allow-list of tools, set in the agent form. The model is only shown the tools it may use, and the loop denies any call to one that isn't on the list before the arguments are checked or anything runs.
- **Generated headshots.** Random (aware of the agent's gender and role) or from a written prompt, using an OpenAI image model, with rate limiting on the endpoint. Orphaned files are cleaned up on startup.
- **Tests that need no API key.** A scripted `FakeProvider` drives the loop, the chat endpoint, agent routing and both provider adapters. The suite passes on a clean checkout with no keys set.
- **Sandboxed file tool,** restricted to a workspace folder, with tests for `../` and absolute-path escape attempts.
- **Scenario evaluation.** Eight scenarios covering tool use, recovery, security and limits, runnable against a scripted model in CI or a real model from the command line (see Evaluation).
- **React and TypeScript workspace** with a chat (agent picker, markdown rendering) and an Agents page, in the style of the ElevenLabs dashboard.
- **Terminal runner** (`cli_agent.py`) that uses the same loop as the web API.

| Agents | Create or edit an agent |
|---|---|
| ![Agents page listing agents across OpenAI and Google models](docs/screenshots/agents.png) | ![Agent modal with model picker and headshot generation](docs/screenshots/agent-modal.png) |

## Architecture

```text
React / TypeScript workspace (Vite)
   Chat page                    Agents page
            |
      FastAPI   /chat   /agents   /models   /headshots
            |
   Agent record -> model id + system prompt
            |
        run_loop   model reply -> check permission -> validate arguments -> run tool -> model reply
            |                              |
    Provider interface                  Tools (name, description,
    - OpenAIProvider                    JSON schema, function)
    - GoogleProvider
    - FakeProvider (tests)
            |
    Model registry: lists models from each provider's API
            |
    SQLite via SQLAlchemy: agents
```

```text
backend/
  app/api/          HTTP endpoints (chat, agents, models, headshots)
  app/runtime/      the agent loop and shared types
  app/providers/    OpenAI and Google adapters, the model registry, the fake provider
  app/tools/        tool definitions and implementations
  app/evaluation/   scenarios and the runner
  app/persistence/  database engine and models
  app/media/        headshot generation, storage and cleanup
  tests/            loop, provider, endpoint, persistence, evaluation and sandbox tests
frontend/src/       React workspace
```

## Adding a provider

A provider is a class with two methods: `complete(messages, tools, system)` and `list_models()`. It translates the runtime's neutral messages to and from the vendor's format, then gets registered in one dictionary in `providers/registry.py`. The Gemini adapter was written after the OpenAI one, and it is the reason the interface is neutral: provider-specific output (reasoning items, tool-call steps) travels through the loop untouched and is replayed to the same provider on the next turn. Trying a new model means writing one adapter, not changing the loop.

A provider can also declare capabilities. Today there is one beyond tool use, `image_generation`: a provider that sets it and implements `generate_image(prompt)` makes the `generate_image` tool available to its agents, and one that doesn't simply never offers it. Capabilities show up on each model in `GET /models`, and `GET /tools` lists every tool with the capability it needs, so the agent form can grey out a tool the chosen model can't support.

## Design decisions

- **No agent framework.** The loop is short enough to read end to end.
- **Provider code stays out of the runtime.** The loop talks to a small interface, and adapters translate. That is what makes provider swaps and fake providers possible.
- **The runtime enforces tool contracts, not the provider.** Argument validation lives in the loop, so it doesn't matter whether a vendor offers strict function calling.
- **Models come from the provider, not a constant.** An agent stores a model id; the registry says what exists right now. A model that has been retired shows up as unavailable instead of breaking silently.
- **A step limit is not a timeout.** The step limit stops a looping agent. It does not stop one slow call, so model calls and tools each have their own timeout.
- **Failures are data.** Tool errors go back to the model, and runaway loops are cut off by the step limit.
- **Permissions belong to the harness,** not the prompt. Three separate layers: the file sandbox limits what a tool can touch, each agent's allow-list limits which tools it can call, and the loop enforces both whatever the model asks for. Per-user permissions need authentication first.
- **Evaluation is part of the design,** not an afterthought (see below).

## Roadmap

- [x] Tool-calling agent loop with a step limit
- [x] Provider interface and a scripted fake provider, with deterministic tests that need no API key
- [x] Chat API and a workspace UI with image output
- [x] Sandboxed file tool, with path-escape tests
- [x] Second provider (Google Gemini) and a live model registry
- [x] Agents as stored objects, with per-agent model and system prompt
- [x] Generated agent headshots
- [x] Validated chat requests, tools off the event loop, and timeouts on model calls and tools
- [x] Tool arguments validated against their schema in the runtime
- [x] Provider health and per-provider caching in the model registry
- [x] Scenario evaluations and security tests
- [ ] ElevenLabs voices: a voice per agent, then speech playback
- [ ] Streaming and real-time voice, with interruption handling
- [x] Capabilities for models and tools, and per-agent tool permissions
- [ ] Authentication and per-user permissions
- [ ] More capabilities as providers differ (vision, reasoning, voice)
- [ ] Retries, cancellation and recovery
- [ ] Server-side conversation storage, token budgets and summarisation
- [ ] Execution traces and latency shown in the UI
- [ ] Live evaluation results for each provider
- [ ] Research track: open-weights experiments, LoRA fine-tuning, and a small model of my own (Luvio Thistle 3B)

## Evaluation

| Mode | Purpose |
|---|---|
| Simulated | Scripted model, deterministic, runs in CI with no API usage |
| Live text | A real model through the same loop: tool selection, recovery and task completion |
| Live voice | Streaming, interruptions and latency (planned) |

Each scenario gives the agent a prompt and a small set of files, then checks the outcome. They cover reading one or several files, answering without a tool, recovering from a missing file, a path-escape attempt, an instruction hidden inside a file, and a loop that never stops. The test suite also runs negative controls, such as an unsandboxed tool and a model that obeys the injected instruction, to show that the checks fail when they should.

Simulated results:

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

The simulated run proves the harness and the runtime work. It says nothing about any model. No benchmark results for real models are claimed yet.

```powershell
python -m app.evaluation                                        # simulated
python -m app.evaluation --mode live --model <model-id> --runs 3   # a real model
```

## Known limitations

- **No authentication.** Anyone who can reach the API can create agents and spend your API credits. The headshot endpoint has an in-memory, per-IP rate limit as a stopgap, and the chat image tool has none. Run it locally.
- **No database migrations.** The schema is created on startup, so a schema change means deleting the development database or altering it by hand.
- **No retries or cancellation.** Model calls and tools have timeouts, but a timed-out tool's thread can't be killed and finishes in the background.
- **Conversation history lives in the browser.** Only the last 100 messages are sent each turn, and there is no token budgeting or summarisation yet. Nothing is stored server-side.
- **Permissions are per agent only.** An allow-list by tool name, with no per-user rules and no rules about arguments. There is no authentication, so anyone who can reach the API can change an agent's list.
- **Capabilities are assumed, not discovered.** Every chat model is treated as able to use tools, and image generation is declared per provider rather than per model. Model kinds are guessed from id prefixes and keywords.
- **The evaluation is small.** Eight scenarios, and no live results published yet.
- **Voice is not wired in yet.**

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

Add `OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` and/or `SOGNI_API_KEY` to `.env`. Any provider works on its own; the models of a provider without a key simply don't appear. Headshots need the OpenAI key. The database is created on first start with a default agent, Luna.

Frontend (separate terminal):

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. API documentation: http://localhost:8000/docs.

Tests, none of which need an API key:

```powershell
python -m pytest     # from the backend folder
npm test             # from the frontend folder
```

To chat with the same loop in a terminal: `python cli_agent.py` from the `backend` folder.

## Stack

Python, FastAPI, Pydantic, SQLAlchemy, SQLite, jsonschema, React, TypeScript, Vite, pytest, Vitest. OpenAI and Google Gemini for models today; ElevenLabs planned for voice.

## About

Joe Elliott, building AI agent systems and visual models. Open to AI engineering roles.

[GitHub](https://github.com/joeelliott87uk) · [Luvio Studio](https://luviostudios.com)
