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
- **Models are discovered, not hardcoded.** The registry lists models live from each provider's API, tags each one (chat, image, embedding and so on), caches the result, and keeps working if one provider is down.
- **Agents are stored objects.** Each agent has a name, description, model, system prompt, headshot and an optional voice. Create, edit, delete, search, sort and filter by provider from the workspace.
- **Chat runs through an agent.** A request names an agent; the backend resolves its model and applies its system prompt. If the agent's model has since disappeared from the provider, the API says so clearly instead of crashing.
- **Generated headshots.** Random (aware of the agent's gender and role) or from a written prompt, using an OpenAI image model, with rate limiting on the endpoint.
- **Failures are recoverable.** A failing, unknown or timed-out tool returns an error to the model as text, so a bad path becomes a normal turn, not a crash. A hung model call ends the run with a readable message instead of freezing the chat.
- **Tools run off the event loop,** so one slow tool doesn't stall every other request.
- **Validated requests.** The chat endpoint accepts only `user` and `assistant` text in the history, with size limits, so a client can't forge tool results or replay provider internals.
- **Tests that need no API key.** A scripted `FakeProvider` drives the loop, the chat endpoint, agent routing and both provider adapters. The suite passes on a clean checkout with no keys set.
- **Sandboxed file tool,** restricted to a workspace folder, with tests for `../` and absolute-path escape attempts.
- **Image generation** through the OpenAI adapter, rendered in the chat.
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
        run_loop   model reply -> tool calls -> tool results -> model reply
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
  app/persistence/  database engine and models
  app/media/        headshot generation and storage
  tests/            loop, provider, endpoint, persistence and sandbox tests
frontend/src/       React workspace
```

## Adding a provider

A provider is a class with two methods: `complete(messages, tools, system)` and `list_models()`. It translates the runtime's neutral messages to and from the vendor's format, then gets registered in one dictionary in `providers/registry.py`. The Gemini adapter was written after the OpenAI one, and it is the reason the interface is neutral: provider-specific output (reasoning items, tool-call steps) travels through the loop untouched and is replayed to the same provider on the next turn. Trying a new model means writing one adapter, not changing the loop.

## Design decisions

- **No agent framework.** The loop is short enough to read end to end.
- **Provider code stays out of the runtime.** The loop talks to a small interface, and adapters translate. That is what makes provider swaps and fake providers possible.
- **Models come from the provider, not a constant.** An agent stores a model id; the registry says what exists right now. A model that has been retired shows up as unavailable instead of breaking silently.
- **A step limit is not a timeout.** The step limit stops a looping agent; timeouts stop a single slow call. Model calls and tool runs each have their own timeout, and a timed-out tool is reported to the model as an error, like any other failure.
- **Failures are data.** Tool errors go back to the model, and runaway loops are cut off by the step limit.
- **Permissions belong to the harness,** not the prompt. The first boundary is built (the file sandbox). Per-user and per-model permissions are next.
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
- [ ] ElevenLabs voices: a voice per agent, then speech playback
- [ ] Streaming and real-time voice, with interruption handling
- [ ] Authentication, schema-validated tool arguments and per-user, per-model permissions
- [ ] Retries, cancellation and recovery
- [ ] Server-side conversation storage
- [ ] Execution traces and latency measurements
- [ ] Scenario evaluations and security tests
- [ ] Research track: open-weights experiments, LoRA fine-tuning, and a small model of my own (Luvio Thistle 3B)

## Evaluation plan

| Mode | Purpose |
|---|---|
| Simulated | Deterministic runtime tests without API usage |
| Live text | Reasoning, tool selection and task completion |
| Live voice | Streaming, interruptions and latency |

Controlled synthetic records will give objectively checkable outcomes. Planned metrics: task success, tool accuracy, recovery rate, latency and API usage. No benchmark results are claimed yet.

## Known limitations

- **No authentication.** Anyone who can reach the API can create agents and spend your API credits. The headshot endpoint has an in-memory, per-IP rate limit as a stopgap. Run it locally.
- **No database migrations.** The schema is created on startup, so a schema change means deleting the development database.
- **No retries or cancellation.** Model calls and tools have timeouts, but a timed-out tool's thread can't be killed and finishes in the background.
- **Conversation history lives in the browser** and is resent each turn. Nothing is stored server-side yet. The server validates what the browser