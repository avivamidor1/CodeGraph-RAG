import pytest

from codegraph_ui import api
from tests.fakes import FakeApi


@pytest.fixture(autouse=True)
def fake_api(monkeypatch: pytest.MonkeyPatch):
    """Every test's UI talks to a fake API (set before the user fixture loads the page)."""
    import httpx

    monkeypatch.setenv("UI_API_URL", "http://api.test")
    monkeypatch.setenv("UI_API_KEY", "cgk_ui-test")
    monkeypatch.delenv("UI_STORAGE_SECRET", raising=False)
    fake = FakeApi()
    monkeypatch.setattr(api, "TRANSPORT", httpx.MockTransport(fake.handler))
    return fake
