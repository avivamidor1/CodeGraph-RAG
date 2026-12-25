"""The batch runner of retrieval-v2's experiment, without a service."""

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from anthropic.types import Message
from langchain_core.messages import HumanMessage, SystemMessage

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "batch_chat.py"
spec = importlib.util.spec_from_file_location("batch_chat", SCRIPT)
assert spec and spec.loader
bc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bc)


def reply(text: str) -> Message:
    return Message.model_validate(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-haiku-5-5",
            "content": [{"type": "text", "text": text}],
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 1000, "output_tokens": 100},
        }
    )


class Batches:
    """Answers each request with its last message in capitals; ``errors`` fail that many times."""

    def __init__(self, errors: int = 0) -> None:
        self.sent: list[list[dict[str, Any]]] = []
        self.errors = errors

    def create(self, requests: list[dict[str, Any]]) -> Any:
        self.sent.append(requests)
        return SimpleNamespace(id=f"batch_{len(self.sent)}")

    def retrieve(self, batch_id: str) -> Any:
        return SimpleNamespace(processing_status="ended")

    def results(self, batch_id: str) -> Any:
        for request in self.sent[int(batch_id.split("_")[1]) - 1]:
            if self.errors:
                self.errors -= 1
                result = SimpleNamespace(type="errored", error="overloaded")
            else:
                said = request["params"]["messages"][-1]["content"]
                result = SimpleNamespace(type="succeeded", message=reply(str(said).upper()))
            yield SimpleNamespace(custom_id=request["custom_id"], result=result)


def batcher(tmp_path: Path, batches: Batches, **kwargs: Any) -> Any:
    client = SimpleNamespace(messages=SimpleNamespace(batches=batches))
    return bc.Batcher(client, tmp_path / "raw.jsonl", poll_s=0, say=lambda _: None, **kwargs)


def params(text: str) -> dict[str, Any]:
    return {"model": "claude-haiku-5-5", "messages": [{"role": "user", "content": text}]}


def test_jobs_share_a_batch_and_a_second_question_waits_for_the_next(tmp_path: Path) -> None:
    batches = Batches()
    b = batcher(tmp_path, batches)

    def job(name: str, again: bool) -> str:
        text = b.call(name, params(name)).content[0].text
        return b.call(name, params(text + "?")).content[0].text if again else text

    jobs = [lambda n=n: job(n, n == "b") for n in ("a", "b", "c")]
    assert b.run(jobs) == ["A", "B?", "C"]
    assert [len(s) for s in batches.sent] == [3, 1]


def test_repeats_of_one_request_are_asked_apart(tmp_path: Path) -> None:
    batches = Batches()
    b = batcher(tmp_path, batches)
    b.run([lambda n=n: b.call(f"case:{n}", params("same")) for n in (1, 2)])
    assert len({r["custom_id"] for r in batches.sent[0]}) == 2


def test_a_second_run_pays_for_nothing(tmp_path: Path) -> None:
    b = batcher(tmp_path, Batches())
    b.run([lambda: b.call("a", params("a"))])
    after = Batches()
    b = batcher(tmp_path, after)
    assert b.run([lambda: b.call("a", params("a")).content[0].text]) == ["A"]
    assert after.sent == []


def test_a_batch_left_open_is_collected_first(tmp_path: Path) -> None:
    batches = Batches()
    b = batcher(tmp_path, batches)
    b._collect = lambda batch_id: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        b.run([lambda: b.call("a", params("a"))])
    b = batcher(tmp_path, batches)
    assert b.run([lambda: b.call("a", params("a")).content[0].text]) == ["A"]
    assert len(batches.sent) == 1


def test_a_failed_request_is_sent_once_more_and_then_given_up(tmp_path: Path) -> None:
    batches = Batches(errors=1)
    b = batcher(tmp_path, batches)
    assert b.run([lambda: b.call("a", params("a")).content[0].text]) == ["A"]
    batches = Batches(errors=9)
    b = batcher(tmp_path, batches)
    ended = b.run([lambda: b.call("b", params("b")), lambda: "no call"])
    assert isinstance(ended[0], bc.BatchError) and ended[1] == "no call"
    assert len(batches.sent) == 2


def test_nothing_is_sent_past_the_cap(tmp_path: Path) -> None:
    def refuse(_: list[dict[str, Any]]) -> None:
        raise RuntimeError("over the cap")

    batches = Batches()
    b = batcher(tmp_path, batches, allow=refuse)
    with pytest.raises(RuntimeError, match="over the cap"):
        b.run([lambda: b.call("a", params("a"))])
    assert batches.sent == []


def test_the_chat_model_sends_the_request_it_would_have_sent(tmp_path: Path) -> None:
    from langchain_anthropic import ChatAnthropic

    batches = Batches()
    b = batcher(tmp_path, batches)
    options: dict[str, Any] = {
        "model": "claude-sonnet-5-6",
        "effort": "medium",
        "thinking": {"type": "adaptive"},
        "max_tokens": 16000,
        "api_key": "test",
    }
    messages = [SystemMessage("rules"), HumanMessage("hello")]
    chat = bc.BatchedChat(**options, batcher=b, label="x")
    (result,) = b.run([lambda: chat.invoke(messages)])
    assert result.text == "HELLO" and result.response_metadata["stop_reason"] == "end_turn"
    assert result.usage_metadata["input_tokens"] == 1000
    sent = batches.sent[0][0]["params"]
    assert sent == ChatAnthropic(**options)._get_request_payload(messages)
    assert sent["output_config"] == {"effort": "medium"} and "betas" not in sent


def test_the_cost_is_the_replies_tokens_at_half_price(tmp_path: Path) -> None:
    b = batcher(tmp_path, Batches())
    b.run([lambda: b.call("a", params("a"))])
    price = {"input": 1.0, "output": 10.0}
    price |= {"cache_read_input_tokens": 0.1, "cache_creation_input_tokens": 1.25}
    assert bc.spent([tmp_path / "raw.jsonl"], {"claude-haiku-5-5": price}) == pytest.approx(0.001)
    assert json.loads((tmp_path / "raw.jsonl").read_text().splitlines()[-1])["ended"] is True
