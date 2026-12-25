"""``ChatAnthropic`` over the Message Batches API (half price), for many runs at once.

Each job runs in a thread of its own. When its model is called, the request waits; once every
job still running waits, their requests go out as one batch, and each job goes on with its
reply. The code around the model is the agent's own, and so are the requests:
``BatchedChat`` changes only how they are sent.

Every reply is written to ``store`` (JSON lines) as it arrives, and so is each batch's id, so
a process that stops loses nothing it paid for: run again, it collects the batch and replays
the stored replies. Imports nothing from ``codegraph``: an older copy of the agent can use it.
"""

import hashlib
import json
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from anthropic.types import Message
from langchain_anthropic import ChatAnthropic

FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


class BatchError(RuntimeError):
    """A request that no batch answered."""


class Batcher:
    """``allow`` sees each batch's requests before they are sent, and raises to stop them."""

    def __init__(
        self,
        client: Any,
        store: Path,
        *,
        allow: Callable[[list[dict[str, Any]]], None] = lambda params: None,
        poll_s: float = 10.0,
        say: Callable[[str], None] = print,
    ) -> None:
        self.batches = client.messages.batches
        self.store = store
        self.allow = allow
        self.poll_s = poll_s
        self.say = say
        self.replies: dict[str, dict[str, Any]] = {}
        self.state = threading.Condition()
        self.waiting: dict[str, dict[str, Any]] = {}
        self.failed: dict[str, str] = {}
        self.running = 0
        self.stopped: BaseException | None = None
        self.asked: Counter[str] = Counter()
        open_batches: dict[str, None] = {}
        for line in store.read_text(encoding="utf-8").splitlines() if store.exists() else ():
            row = json.loads(line)
            if "message" in row:
                self.replies[row["key"]] = row["message"]
            elif row.get("ended"):
                open_batches.pop(row["batch"], None)
            else:
                open_batches[row["batch"]] = None
        for batch in open_batches:  # sent by a process that stopped before reading it
            self._collect(batch)

    def call(self, label: str, params: dict[str, Any]) -> Message:
        """The reply to ``params``; ``label`` tells repeats of one request apart."""
        with self.state:
            self.asked[label] += 1
            text = json.dumps([label, self.asked[label], params], sort_keys=True)
            key = hashlib.sha256(text.encode()).hexdigest()[:48]
            if key not in self.replies:
                self.waiting[key] = params
                self.state.notify_all()
                self.state.wait_for(
                    lambda: key in self.replies or key in self.failed or self.stopped
                )
            if key in self.replies:
                return Message.model_validate(self.replies[key])
            raise BatchError(self.failed.get(key) or f"not sent: {self.stopped}")

    def run(self, jobs: Sequence[Callable[[], Any]]) -> list[Any]:
        """Each job's result, or the exception it ended with, in order."""
        results: list[Any] = [None] * len(jobs)

        def work(i: int, job: Callable[[], Any]) -> None:
            try:
                results[i] = job()
            except Exception as err:
                results[i] = err
            finally:
                with self.state:
                    self.running -= 1
                    self.state.notify_all()

        self.running = len(jobs)
        threads = [
            threading.Thread(target=work, args=(i, j), daemon=True) for i, j in enumerate(jobs)
        ]
        for thread in threads:
            thread.start()
        while True:
            with self.state:
                self.state.wait_for(lambda: len(self.waiting) >= self.running)
                if not self.running:
                    break
                requests = dict(self.waiting)
            try:
                self._send(requests)
            except BaseException as err:
                with self.state:
                    self.stopped = err
                    self.waiting.clear()
                    self.state.notify_all()
                for thread in threads:
                    thread.join()
                raise
            with self.state:
                self.waiting.clear()
                self.state.notify_all()
        return results

    def _send(self, requests: dict[str, dict[str, Any]]) -> None:
        for _ in range(2):  # a request that errored or expired is sent once more
            left = {k: p for k, p in requests.items() if k not in self.replies}
            if not left:
                return
            self.allow(list(left.values()))
            batch = self.batches.create(
                requests=[{"custom_id": k, "params": p} for k, p in left.items()]
            )
            self._write({"batch": batch.id, "requests": len(left)})
            self.say(f"batch {batch.id}: {len(left)} requests")
            self._collect(batch.id)
        self.failed.update(
            {k: "the batch gave no reply" for k in requests if k not in self.replies}
        )

    def _collect(self, batch_id: str) -> None:
        while self.batches.retrieve(batch_id).processing_status != "ended":
            time.sleep(self.poll_s)
        for row in self.batches.results(batch_id):
            if row.result.type != "succeeded":
                self.say(f"  a request {row.result.type}: {getattr(row.result, 'error', '')}")
            elif row.custom_id not in self.replies:
                message = row.result.message.model_dump(mode="json")
                self._write({"key": row.custom_id, "message": message})
                self.replies[row.custom_id] = message
        self._write({"batch": batch_id, "ended": True})

    def _write(self, row: dict[str, Any]) -> None:
        with self.store.open("a", encoding="utf-8") as out:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")


class BatchedChat(ChatAnthropic):
    """The configured chat model; ``batcher`` sends what it would have sent."""

    batcher: Any = None
    label: str = ""

    def _generate(
        self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any
    ) -> Any:
        payload = self._get_request_payload(messages, stop=stop, **kwargs)
        if payload.pop("betas", None) or "fallbacks" in payload:
            raise BatchError("the Batch API takes no server-side fallback: turn it off")
        return self._format_output(self.batcher.call(self.label, payload))


def spent(stores: Sequence[Path], per_mtok: dict[str, dict[str, float]]) -> float:
    """What the stored replies cost, at the Batch API's half price."""
    total = 0.0
    for store in stores:
        for line in store.read_text(encoding="utf-8").splitlines() if store.exists() else ():
            message = json.loads(line).get("message")
            if message:
                usage, price = message["usage"], per_mtok[message["model"]]
                total += (
                    usage["input_tokens"] * price["input"]
                    + usage["output_tokens"] * price["output"]
                    + (usage.get("cache_read_input_tokens") or 0) * price["cache_read_input_tokens"]
                    + (usage.get("cache_creation_input_tokens") or 0)
                    * price["cache_creation_input_tokens"]
                ) / 2e6
    return total
