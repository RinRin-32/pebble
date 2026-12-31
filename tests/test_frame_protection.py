"""Other sites must not be able to show pebble's pages in a frame."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route
from starlette.testclient import TestClient

from pebble.console import server as console
from pebble.core.preview import preview_response_headers
from pebble.core.web_helpers import FrameProtectionMiddleware

_OURS = {"content-security-policy": "frame-ancestors 'self'", "x-frame-options": "SAMEORIGIN"}


def _framing(headers: Any) -> dict[str, str]:
    return {name: headers[name] for name in _OURS if name in headers}


def _served(response: Response) -> dict[str, str]:
    async def page(_request: Any) -> Response:
        return response

    app = Starlette(routes=[Route("/", page)], middleware=[Middleware(FrameProtectionMiddleware)])
    return _framing(TestClient(app).get("/").headers)


def test_a_page_gets_both_headers() -> None:
    assert _served(HTMLResponse("<p>hi")) == _OURS


@pytest.mark.parametrize(
    "headers",
    [
        # MCP pages: 'self' beside it would win over DENY in a browser.
        {"x-frame-options": "DENY"},
        {"content-security-policy": "sandbox"},
        {
            k.lower(): v
            for k, v in preview_response_headers(
                "text/html", "p.html", allow_remote_assets=False
            ).items()
            if k == "Content-Security-Policy"
        },
    ],
)
def test_a_stricter_page_stays_as_it_is(headers: dict[str, str]) -> None:
    assert _served(HTMLResponse("<p>hi", headers=headers)) == headers


def test_only_pages_get_them() -> None:
    assert _served(JSONResponse({})) == {}
    # The PDF viewer in the preview pane has no policy on purpose.
    assert _served(Response(b"%PDF", media_type="application/pdf")) == {}


def _node_app(upstream: httpx.Response, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """The console's proxy routes behind its real middleware, without the login."""

    async def get(*_args: Any, **_kw: Any) -> httpx.Response:
        return upstream

    monkeypatch.setattr(console, "_proxy_auth_headers", lambda _request: {})
    stack = [m for m in console._build_console_middleware() if m.cls is FrameProtectionMiddleware]
    assert len(stack) == 1
    app = Starlette(
        routes=[
            Route("/node/{node_id}/", console.proxy_index),
            Route("/node/{node_id}/{path:path}", console.proxy_non_api),
        ],
        middleware=stack,
    )
    app.state.proxy_client = MagicMock(get=get)
    app.state.collector = SimpleNamespace(
        get_node_detail=lambda _node_id: {"server_url": "http://n:1"}
    )
    return TestClient(app)


@pytest.mark.parametrize(
    ("path", "sent", "arrives"),
    [
        ("/node/n1/", _OURS, _OURS),
        ("/node/n1/docs", _OURS, _OURS),
        ("/node/n1/page", {}, _OURS),
        ("/node/n1/page", {"x-frame-options": "DENY"}, {"x-frame-options": "DENY"}),
        (
            "/node/n1/page",
            {"content-security-policy": "sandbox"},
            {"content-security-policy": "sandbox"},
        ),
    ],
)
def test_through_the_node_proxy(
    path: str, sent: dict[str, str], arrives: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = httpx.Response(
        200,
        content=b"<body>page",
        headers={"content-type": "text/html", **sent},
        request=httpx.Request("GET", "http://n:1/"),
    )
    resp = _node_app(upstream, monkeypatch).get(path)
    assert resp.status_code == 200 and _framing(resp.headers) == arrives


def test_the_console_and_the_node_send_them() -> None:
    from pebble import server as node

    app = console.create_app(collector=MagicMock(), jwt_secret="x" * 40)
    client = TestClient(app)
    for path in ("/", "/docs"):
        assert _framing(client.get(path).headers) == _OURS, path
    assert node._build_middleware()[0].cls is FrameProtectionMiddleware
    assert node._build_middleware(["https://x.example"])[0].cls is FrameProtectionMiddleware
