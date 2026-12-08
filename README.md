# AI Agent Service

A from-scratch runtime for LLM agents: tool calling, conversation state, permissions and (next) real-time voice. Built without an agent framework so that I understand, and can explain, every layer.

![The chat workspace, with an agent generating an image](docs/screenshots/chat.png)

## Why I'm building this

I run [Luvio Studio](https://luviostudios.com), where I research visual models and have built my own diffusion model. This project is the other half of that work: the infrastructure that turns a model into something that can act, hold a conversation, use tools safely and be measured.

Most agent demos are a prompt wrapped in a framework. I wanted to build the loop myself and answer the questions that matter once an agent is real: what happens when a tool fails, who is allowed to call what, how do you test something non-deterministic, and how fast does it feel to a person talking to it.

## What works today

- **Agent loop with tool calling.** The model can ask for a tool, the runtime executes it, feeds the result back and continues until it has an answer. Tool errors are returned to the model as text, so a bad file path becomes a recoverable event, not a crash.
- **Tools:** a file reader and image generation.
- **Chat API (FastAPI)** with conversation history sent per request, and generated images returned alongside text.
- **React and TypeScript workspace** with a chat UI that renders generated images, and an application shell inspired by the ElevenLabs dashboard.
- **Terminal runner** (`cli_agent.py`) that uses the same loop as the web API.
- **Tools:** a sandboxed file reader (restricted to a workspace folder, with tests for path-escape attempts) and image generation.

## Architecture

```text
React / TypeScript workspace (Vite)
            |
      FastAPI  POST /chat
            |
   agent_turn  ->  model call -> tool calls -> tool results -> model call
            |                          |
   Provider adapter (OpenAI)     Tool registry
            |
   Conversation state (SQLAlchemy, in progress)
```

```text
backend/
  app/api/          HTTP endpoints
  app/runtime/      the agent loop and shared types
  app/providers/    model provider adapters
  app/tools/        tool definitions and implementations
  app/persistence/  database engine and models
frontend/src/       React workspace
```

## Design decisions

- **No agent framework.** The loop is about fifty lines I can read end to end.
- **Provider code stays out of the runtime.** Adapters own the vendor-specific details, which is what makes provider swaps and fake providers possible.
- **Failures are data.** A failing tool returns its error to the model instead of ending the run.
- **Permissions belong to the harness,** not the prompt. Access to tools and models is meant to be set per user and per model.
- **Evaluation is part of the design,** not an afterthought (see below).

## Roadmap

- [x] Tool-calling agent loop
- [x] Chat API with conversation history
- [x] Workspace UI with image output
- [ ] Provider interface and a scripted fake provider, with deterministic loop tests that need no API key
- [ ] Sandboxed, schema-validated tools and per-user, per-model permissions
- [ ] Agents as stored objects: create, list and delete from the workspace
- [ ] Step limits, timeouts, retries, cancellation and recovery
- [ ] Streaming and voice (ElevenLabs), with interruption handling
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

- The loop currently supports a single round of tool calls per turn, and has no step limit yet.
- The loop still reads OpenAI response objects directly. Making it provider-independent is the next piece of work.
- Persistence and voice are not wired in yet.

## Run it locally

Backend (PowerShell):

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
copy .env.example .env   # then add your OPENAI_API_KEY
python -m uvicorn main:app --reload
```

Frontend (separate terminal):

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. API documentation: http://localhost:8000/docs.

To chat with the same loop in a terminal: `python cli_agent.py` from the `backend` folder.

## Stack

Python, FastAPI, SQLAlchemy, React, TypeScript, Vite, pytest. OpenAI for models today; ElevenLabs planned for voice.

## About

Joe Elliott, building AI agent systems and visual models. Open to AI engineering roles.

[GitHub](https://github.com/joeelliott87uk) · [Luvio Studio](https://luviostudios.com)
