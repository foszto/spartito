"""The board view's front end: its two static files are served, and the page loads them so
that board.js only defines `BoardView` before app.js, which uses it, runs."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from orchestrator.web.app import app

STATIC = Path(__file__).resolve().parent.parent / "src" / "orchestrator" / "web" / "static"


@pytest.fixture
def client() -> TestClient:
    return TestClient(app, base_url="http://localhost")


@pytest.mark.parametrize("name", ["board.js", "board.css"])
def test_the_board_files_are_served(client: TestClient, name: str) -> None:
    response = client.get(f"/static/{name}")

    assert response.status_code == 200
    assert response.content == (STATIC / name).read_bytes()


def test_the_page_loads_board_js_before_app_js_and_its_stylesheet(client: TestClient) -> None:
    page = client.get("/").text
    scripts = re.findall(r'<script src="([^"]+)"></script>', page)
    sheets = re.findall(r'<link rel="stylesheet" href="([^"]+)">', page)

    assert scripts == ["/static/board.js", "/static/app.js"]
    assert sheets == ["/static/app.css", "/static/board.css"]


def test_board_js_exports_only_the_board_view() -> None:
    """One IIFE: no top-level name of its own clashes with app.js (a classic script shares
    the page's global scope)."""
    source = (STATIC / "board.js").read_text()
    top_level = re.findall(r"^(?:const|let|var|function|class)\s", source, re.MULTILINE)

    assert top_level == []
    assert "window.BoardView = { ROUTE, owns, render, navEntry, messageAction };" in source


def test_every_hook_in_app_js_works_without_board_js() -> None:
    """A page whose board.js failed to load keeps every other route: app.js names
    BoardView only behind a check that it exists."""
    source = (STATIC / "app.js").read_text()
    hooks = [line for line in source.splitlines() if "BoardView." in line]

    assert len(hooks) >= 2
    assert all("window.BoardView &&" in line or "if (window.BoardView)" in line for line in hooks)


def test_board_js_builds_task_source_text_without_html() -> None:
    """External ids, statuses, conflict values and source errors come from a task file or a
    tracker: board.js sets them as text, never as HTML, and links only http(s) urls."""
    source = (STATIC / "board.js").read_text()
    assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", source)
    assert "/api/board/${item.id}/resolve" in source
    assert "rel = 'noopener noreferrer'" in source
    assert r"/^https?:\/\/[^\s]+$/i" in source
