"""The UI's entry point: ``uv run codegraph-ui`` (or this file, for NiceGUI's test plugin)."""

from nicegui import ui

from codegraph_ui.page import ChatPage
from codegraph_ui.settings import UiSettings

SETTINGS = UiSettings.from_env()


async def root() -> None:
    await ui.context.client.connected()  # app.storage.tab needs the live connection
    await ChatPage(SETTINGS).build()


def run() -> None:
    ui.run(
        root,
        title=SETTINGS.title,
        host=SETTINGS.host,
        port=SETTINGS.port,
        storage_secret=SETTINGS.storage_secret or None,
        reload=False,
        show=False,
        show_welcome_message=False,
        favicon="🔎",
    )


def main() -> None:
    run()


if __name__ in {"__main__", "__mp_main__"}:
    run()
