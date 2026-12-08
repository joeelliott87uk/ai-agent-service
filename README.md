# AI Agent Service
 
A from-scratch runtime for LLM agents: tool calling, conversation state, permissions and (next) real-time voice. Built without an agent framework so that I understand, and can explain, every layer.
 
![The chat workspace: tool calls, image generation and a sandboxed file tool](docs/screenshots/chat.png)
 
## Why I'm building this
 
I run [Luvio Studio](https://luviostudios.com), where I research visual models and have built my own diffusion model. This project is the other half of that work: the infrastructure that turns a model into something that can act, hold a conversation, use tools safely and be measured.
 
Most agent demos are a prompt wrapped in a framework. I wanted to build the loop myself and answer the questions that matter once an agent is real: what happens when a tool fails, who is allowed to call what, how do you test something non-deterministic, and how fast does it feel to a person talking to it.
 
## What works today
 
- **Provider-independent agent loop.** The runtime asks a provider for a reply, runs any tools the model requests, feeds the results back and repeats until the model answers. It stops at a step limit, and returns the steps it took alongside the answer.
- **Failures are recoverable.** A failing or unknown tool returns an error to the model as text, so a bad path becomes a normal turn and not a crash.
- **Tests that need no API key.** A scripted `FakeProvider` drives the loop through a direct answer, a tool call followed by an answer, and a runaway agent hitting the step limit. The `/chat` endpoint is tested the same way.
- **Sandboxed file tool.** The file reader is restricted to a workspace folder, with tests for `../` and absolute-path escape attempts.
- **Image generation** through the OpenAI adapter, rendered in the chat UI.
- **Chat API (FastAPI)** with conversation history sent per request.
- **React and TypeScript workspace** with a chat UI and an application shell inspired by the ElevenLabs dashboard.
- **Terminal runner** (`cli_agent.py`) that uses the same loop as the web API.
## Architecture
 
```text
React / TypeScript workspace (Vite)
            |
      FastAPI  POST /chat
            |
        run_loop   model reply -> tool calls -> tool results -> model reply
            |                              |
   Provider interface                Tools (name, description,
   - OpenAIProvider                   JSON schema, function)
   - FakeProvider (tests)
            |
   Conversation state (SQLAlchemy, in progress)
```
 
```text
backend/
  app/api/          HTTP endpoints
  app/runtime/      the agent loop and shared types
  app/providers/    OpenAI adapter and the scripted fake provider
  app/tools/        tool definitions and implementations
  app/persistence/  database engine and models
  tests/            loop, endpoint and sandbox tests
frontend/src/       React workspace
```
 
## Design decisions
 
- **No agent framework.** The loop is short enough to read end to end.
- **Provider code stays out of the runtime.** The loop talks to a small interface. Adapters translate to and from each vendor's format, which is what makes provider swaps and fake providers possible.
- **Failures are data.** Tool errors go back to the model, and runaway loops are cut off by a step limit.
- **Permissions belong to the harness,** not the prompt. The first boundary is built (the file sandbox). Per-user and per-model permissions are next.
- **Evaluation is part of the design,** not an afterthought (see below).
## Roadmap
 
- [x] Tool-calling agent loop with a step limit
- [x] Provider interface and a scripted fake provider, with deterministic loop tests that need no API key
- [x] Chat API with conversation history
- [x] Workspace UI with image output
- [x] Sandboxed file tool, with path-escape tests
- [ ] Schema-validated tool arguments and per-user, per-model permissions
- [ ] Agents as stored objects: create, list and delete from the workspace
- [ ] Timeouts, retries, cancellation and recovery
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
 
- Only one provider (OpenAI) is wired to the loop so far.
- Conversation history lives in the browser and is resent each turn. Nothing is stored server-side yet.
- Timeouts, retries and cancellation are not implemented.
- Voice is not wired in yet.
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
 
Run the tests (no API key needed): `python -m pytest` from the `backend` folder.
 
To chat with the same loop in a terminal: `python cli_agent.py` from the `backend` folder.
 
## Stack
 
Python, FastAPI, SQLAlchemy, React, TypeScript, Vite, pytest. OpenAI for models today; ElevenLabs planned for voice.
 
## About
 
Joe Elliott, building AI agent systems and visual models. Open to AI engineering roles.
 
[GitHub](https://github.com/joeelliott87uk) · [Luvio Studio](https://luviostudios.com)
 