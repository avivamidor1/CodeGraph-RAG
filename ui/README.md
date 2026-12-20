# codegraph-ui

The chat UI of CodeGraph RAG (Stage 10.9): a NiceGUI app that talks to the API only over HTTP and SSE, written against the committed contract `../contracts/openapi-v1.json`. It is its own uv project and never imports `codegraph`, so it can be replaced (for example by a Next.js client) without touching the API.

```bash
uv sync
UI_API_URL=http://127.0.0.1:8000 UI_API_KEY=... UI_STORAGE_SECRET=... uv run codegraph-ui
```
