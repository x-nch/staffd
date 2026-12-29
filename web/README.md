# staffd operator console

Vite + React + TypeScript SPA for the staffd FastAPI server: a dark, dense
operator console for the job ledger, with token-based connect flow.

## Run

```bash
npm install
npm run dev        # http://localhost:5173
```

Build / typecheck:

```bash
npm run build      # tsc && vite build
npm run preview    # serve dist/
```

## Configuration

| Env var | Default | Meaning |
|---|---|---|
| `VITE_API_BASE` | `http://127.0.0.1:4700` | Base URL of the staffd API |

Set it in `web/.env.local` (gitignored) or inline:
`VITE_API_BASE=http://127.0.0.1:4700 npm run dev`.

The staffd server already allows CORS from `http://localhost:5173`, so the app
calls the API origin directly - no dev proxy.

## Auth

Every route except `/health` and `/.well-known/agent-card.json` needs
`Authorization: Bearer <token>` (`STAFFD_API_TOKEN` in the staffd environment).

- With no token stored, a **Connect to staffd** modal opens. *Connect*
  validates the token against `GET /agents` and saves it; *Test* validates
  without saving. "Remember in this browser" stores it in `localStorage` -
  unchecked keeps it in memory only.
- Any 401 from the API clears the stored token and reopens the modal.
- The token chip in the header reopens the modal (and offers Disconnect).

## API types

`src/api/schema.d.ts` is generated from the live OpenAPI document:

```bash
npm run gen:api    # needs staffd running at 127.0.0.1:4700
```

Request bodies come from that schema. staffd's routes return plain dicts, so
OpenAPI does not describe responses - the response contracts in `src/api.ts`
are transcribed from the backend route handlers and the `Job` model.

## Wired vs stub

| Route | Screen | State |
|---|---|---|
| `/` | Jobs board - status pills with counts, undelivered toggle, thread search, dense table, 5s polling | **wired** |
| `/jobs/:id` | Job detail - facts sidebar, prompt/result/error panels, cancel, mark delivered, approval banner + resume/reject (409 detail surfaced) | **wired** |
| `/chat` | Chat - grouped backend picker (staff / local models / opencode), editable thread, history from `/threads/{id}/messages`, background-job cards with polling, sync replies, opencode replies flagged as not persisted | **wired** |
| `/run` | New run - agent chips, thread generator, mode cards (background / sync / stream), SSE event log with Stop, final result panel, inline validation | **wired** |
| `/system` | System - health, schedule, MCP registry with collapsible tools, Prometheus metrics sample; refresh | **wired** |
| `/a2a` | A2A - public agent card as pretty JSON with copy-URL + 200 chip, endpoint contract table | **wired** |
| `/settings` | Settings - masked token, replace/clear, API base, health, confirm-gated `POST /admin/reload` with inline JSON response | **wired** |

## Notes

- The jobs list endpoint does not return the prompt; the table's prompt column
  shows a muted dash and the footer points to the job detail view instead.
- The rail's health dot polls `GET /health` every 30s (green = ok, red =
  unreachable).
- Chat with local models and staff roles is sync-only or background; opencode
  backends are sync-only and their replies are not written to the thread
  checkpoint (the UI says so next to the reply).
- Stream mode uses `POST /run/stream`, which invokes the graph synchronously in a
  worker thread on the sync `SqliteSaver` checkpointer
  (`graph.stream(..., stream_mode=["tasks", "values"])`) and emits
  `agent_started`, `agent_finished`, `tool_called` (tool name only), and `final`
  SSE events; failures arrive as an `error` event. Verified against the live
  `SqliteSaver` regression test `test_run_stream_emits_agent_tool_and_final_events`
  in `tests/test_api.py`.

