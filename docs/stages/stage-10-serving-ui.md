# Stage 10: Serving and UI

**Status:** Not started. Sub-tasks will be detailed when we reach this stage.

## Goal
A FastAPI backend and a Streamlit UI showing answers with clickable citations, a view of the part of the graph used, the route that was taken, and a link to the Langfuse trace. Package it as a Docker image built with uv, and provide one Compose file (Qdrant and the app) that connects to the existing Langfuse.

## Done when
`docker compose up` starts a working demo.

## What Stage 9 leaves for this stage
- **Keeping the app's index current.** `uv run codegraph index --update --to REF --collection NAME` moves a collection, its chunks file and its code graph to a newer release of the repo in place. It is about 20 s and a few cents per FastAPI release, and the result is equal to a full rebuild (Stage 9). The app should serve a collection of its own: never `QDRANT_COLLECTION`, which stays pinned to the evaluation's commit (0124309). It should load the code graph of the commit that collection's fingerprint names (`data/graph/<repo>-<commit7>.graph.json`).
- **During an update** the collection carries an `update_in_progress` marker, and `HybridRetriever.from_collection` refuses it, so the app should show "updating" instead of failing. The update clears the marker as its last write; a crashed update is resumed by running the same command again.
- **Release checkouts** live in `data/repos/<repo>@<commit7>`. Anything that reads source lines for a citation should read them from the commit the collection was built from, not from the pinned clone.
- **Not automated yet:** scheduled or automated updates (a GitHub Action, or a cron job on each release) are planned for the move to production (the user's decision in Stage 9). The Compose setup should not assume them.

## Sub-tasks
To be detailed when we reach this stage (each with effort: medium or high).
