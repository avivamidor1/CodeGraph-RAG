"""The chat page, in NiceGUI's simulated browser (the ``user`` fixture), against the fake API."""

import asyncio

from nicegui import ui
from nicegui.testing import User

from tests.fakes import TRACE


async def open_page(user: User) -> None:
    """Open the page and wait until it is built (``root`` awaits the browser's connection)."""
    await user.open("/")
    await user.should_see("New conversation", retries=50)


async def until(check, tries: int = 100) -> None:
    for _ in range(tries):
        if check():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("timed out")


async def ask(user: User, question: str) -> None:
    user.find(ui.input).type(question).trigger("keydown.enter")
    await user.should_see("Was this useful?", retries=50)


async def test_the_page_shows_the_served_release_and_examples(user: User, fake_api) -> None:
    await open_page(user)
    await user.should_see("fastapi 0.165.2 @ 0124309")
    await user.should_see("Which functions call get_dependant?")
    assert [r.url.path for r in fake_api.requests] == ["/v1/index"]  # once, not twice


NEWER = {"release": "0.168.4", "commit": "2d6a884" + "0" * 33}


async def test_a_release_that_was_not_measured_is_named(user: User, fake_api) -> None:
    await open_page(user)
    await user.should_not_see("answer quality was measured")
    fake_api.index = NEWER
    await open_page(user)
    await user.should_see("fastapi 0.168.4 @ 2d6a884 · answer quality was measured on 0.165.2")


async def test_the_status_address_says_what_is_served(user: User, fake_api) -> None:
    fake_api.sign_in, fake_api.index = True, NEWER  # no session is needed
    found = (await user.http_client.get("/status")).json()
    assert found == {"state": "ready", "repo": "fastapi", **NEWER}
    fake_api.refuse["/v1/index"] = {"type": "x", "title": "Internal", "status": 500}
    assert (await user.http_client.get("/status")).json()["state"] == "unavailable"


async def test_a_question_streams_steps_then_the_answer(user: User, fake_api) -> None:
    await open_page(user)
    await ask(user, "Who calls get_dependant?")
    await user.should_see("Choosing a route: structural")
    await user.should_see("Querying the code graph: get_callers")
    await user.should_see("answered")
    await user.should_see("citations checked")
    await user.should_see("fastapi/routing.py:540-541")
    await user.should_see("4.2 s · $0.0031")
    assert fake_api.conversations == 1


async def test_a_follow_up_says_what_was_answered_and_can_be_asked_as_written(
    user: User, fake_api
) -> None:
    await open_page(user)
    await ask(user, "Who calls get_dependant?")
    fake_api.rewrite = "Who calls fastapi.dependencies.utils.get_dependant?"
    user.find(ui.input).type("Who calls it?").trigger("keydown.enter")
    await user.should_see(
        "Answered as: Who calls fastapi.dependencies.utils.get_dependant?", retries=50
    )
    assert fake_api.conversations == 1  # the same conversation
    before = len(fake_api.bodies("/turns/stream"))
    user.find(kind=ui.button, content="Ask my words instead").click()
    await until(lambda: len(fake_api.bodies("/turns/stream")) > before)
    bodies = fake_api.bodies("/turns/stream")
    assert bodies[-1] == {"question": "Who calls it?", "standalone": True}


async def test_a_citation_opens_the_source_at_the_served_commit(user: User, fake_api) -> None:
    await open_page(user)
    await ask(user, "Who calls get_dependant?")
    user.find(kind=ui.chip, content="fastapi/routing.py:540-541").click()
    await user.should_see("Open on GitHub at this commit", retries=50)
    source = [r for r in fake_api.requests if r.url.path == "/v1/source"][-1]
    assert dict(source.url.params) == {
        "path": "fastapi/routing.py",
        "start": "540",
        "end": "541",
        "context": "5",
    }


async def test_a_graph_node_opens_its_source(user: User, fake_api) -> None:
    from types import SimpleNamespace

    from nicegui import ElementFilter

    from codegraph_ui import answer

    clicks = []
    real = answer.ui.echart
    answer.ui.echart = lambda *a, on_point_click, **k: clicks.append(on_point_click) or real(*a)
    try:
        await open_page(user)
        await ask(user, "Who calls get_dependant?")
    finally:
        answer.ui.echart = real
    with user:
        assert list(ElementFilter(kind=ui.echart))
        await clicks[0](SimpleNamespace(name="fastapi.dependencies.utils.get_dependant"))
    await user.should_see("fastapi/dependencies/utils.py:265-340", retries=50)
    assert [r.url.path for r in fake_api.requests].count("/v1/source") == 1


async def test_feedback_goes_to_the_answers_trace(user: User, fake_api) -> None:
    await open_page(user)
    await ask(user, "Who calls get_dependant?")
    user.find("thumb_up").click()
    await user.should_see("Thanks for the feedback.", retries=50)
    assert fake_api.bodies("/v1/feedback") == [{"trace_id": TRACE, "value": 1}]


async def test_a_refusal_is_explained(user: User, fake_api) -> None:
    from tests.fakes import problem

    fake_api.turn_problem = problem("rate-limited", 429, retry_after=7)
    await open_page(user)
    user.find(ui.input).type("Who calls get_dependant?").trigger("keydown.enter")
    await user.should_see("Too many requests for now. Try again in 7 s.", retries=50)


async def test_a_new_conversation_starts_fresh(user: User, fake_api) -> None:
    await open_page(user)
    await ask(user, "Who calls get_dependant?")
    user.find("New conversation").click()
    await user.should_see("New conversation.")
    await ask(user, "What does Depends do?")
    assert fake_api.conversations == 2


async def test_an_unreachable_api_is_said_plainly(user: User, fake_api) -> None:
    fake_api.down = True
    await user.open("/")
    await user.should_see("The API is not reachable.", retries=50)
