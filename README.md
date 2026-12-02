# AI Agent Service

A modular AI agent runtime for real-time conversations, tool execution, persistent memory and voice interaction.

## Purpose

Research how language models become reliable, observable and responsive agents. Build the execution runtime directly, without a high-level agent framework, and evaluate architectural decisions with repeatable experiments.

## Proposed architecture

```text
React / TypeScript workspace
          |
    FastAPI REST / WebSocket API
          |
          +-- Agent execution loop
          +-- Model provider adapters
          +-- Tool registry and permissions
          +-- Conversation state and memory
          +-- Streaming and cancellation
          +-- Evaluation and event tracing
          |
        MySQL
```

The runtime runs locally; external model and speech APIs provide inference without dedicated local GPU hardware.

## Roadmap

- [ ] Provider-independent asynchronous agent runtime
- [ ] Validated tool calls and permission boundaries
- [ ] Persistent conversations and execution state
- [ ] Timeouts, retries, cancellation and recovery
- [ ] Streaming voice and interruption handling
- [ ] Execution traces and latency measurements
- [ ] Automated scenario evaluations and security tests
- [ ] Comparative architecture experiments

## Evaluation

| Mode | Purpose |
|---|---|
| Simulated | Deterministic runtime tests without API usage |
| Live text | Reasoning, tool selection and task completion |
| Live voice | Streaming, interruptions and latency |

Controlled synthetic records will provide objectively verifiable outcomes. Planned metrics include task success, tool accuracy, recovery rate, latency and API usage. No benchmark results are claimed yet.

## Technology

React, TypeScript, Vite, Python, FastAPI, MySQL, pytest. OpenAI and ElevenLabs are proposed initial model and voice providers.

## Local development

Backend (PowerShell):

```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```

Frontend (separate terminal):

```powershell
cd frontend
npm install
npm run dev
```

Open http://localhost:5173. API documentation: http://localhost:8000/docs.

## Status

Version 1: initial project scaffold. Agent execution, database persistence, voice integration and evaluations are planned, not implemented.

## Author

Joe Elliott — AI engineering and intelligent systems research.

[GitHub](https://github.com/joeelliott87uk) · [Luvio Studio](https://luviostudios.com)
