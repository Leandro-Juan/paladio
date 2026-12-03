"""Tests for Streamable HTTP MCP mounting, lifespan task group, and MCP_ALLOWED_HOSTS."""

from fastapi.testclient import TestClient
from starlette.requests import Request

from app.mcp.auth import get_mcp_allowed_hosts, verify_origin_and_host


def _make_request(host: str | None = None, origin: str | None = None) -> Request:
    headers: list[tuple[bytes, bytes]] = []
    if host is not None:
        headers.append((b"host", host.encode("latin-1")))
    if origin is not None:
        headers.append((b"origin", origin.encode("latin-1")))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/mcp",
        "headers": headers,
    }
    return Request(scope)


def test_mcp_transport_security_allows_bare_and_port_qualified_hosts(monkeypatch):
    from contextlib import asynccontextmanager

    from app.mcp import server
    from fastapi import FastAPI
    from mcp.server.fastmcp import FastMCP

    monkeypatch.setattr(
        server, "get_mcp_allowed_hosts", lambda: ["paladio.example.com", "::1"]
    )
    transport_security = server._build_transport_security()
    assert "[::1]" in transport_security.allowed_hosts
    assert "[::1]:*" in transport_security.allowed_hosts
    assert "http://[::1]" in transport_security.allowed_origins
    assert "http://[::1]:*" in transport_security.allowed_origins
    assert "https://[::1]" in transport_security.allowed_origins
    assert "https://[::1]:*" in transport_security.allowed_origins

    test_mcp = FastMCP(
        name="transport-security-test", transport_security=transport_security
    )
    test_mcp.settings.streamable_http_path = "/mcp"

    @asynccontextmanager
    async def lifespan(_app):
        async with test_mcp.session_manager.run():
            yield

    test_app = FastAPI(lifespan=lifespan)
    test_app.mount("/", test_mcp.streamable_http_app())

    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "1.0"},
        },
    }

    with TestClient(test_app, base_url="http://localhost") as client:

        def post(host: str, origin: str):
            return client.post(
                "/mcp",
                json=initialize,
                headers={
                    "Accept": "application/json, text/event-stream",
                    "Host": host,
                    "Origin": origin,
                },
            )

        assert (
            post("paladio.example.com", "https://paladio.example.com").status_code
            == 200
        )
        assert (
            post("paladio.example.com", "http://paladio.example.com").status_code == 200
        )
        assert (
            post(
                "paladio.example.com:443", "https://paladio.example.com:443"
            ).status_code
            == 200
        )

        bad_host = post("evil.example.com", "https://paladio.example.com")
        assert bad_host.status_code == 421
        assert bad_host.text == "Invalid Host header"

        bad_origin = post("paladio.example.com", "https://evil.example.com")
        assert bad_origin.status_code == 403
        assert bad_origin.text == "Invalid Origin header"


def test_verify_origin_and_host_defaults(monkeypatch):
    monkeypatch.delenv("MCP_ALLOWED_HOSTS", raising=False)
    assert verify_origin_and_host(_make_request(host="localhost:8000")) is True
    assert verify_origin_and_host(_make_request(host="127.0.0.1:8000")) is True
    assert (
        verify_origin_and_host(
            _make_request(
                host="paladio.example.com", origin="https://paladio.example.com"
            )
        )
        is False
    )


def test_verify_origin_and_host_with_mcp_allowed_hosts(monkeypatch):
    monkeypatch.setenv("MCP_ALLOWED_HOSTS", "paladio.example.com, travel.lan:8443")
    hosts = get_mcp_allowed_hosts()
    assert set(hosts) == {
        "localhost",
        "127.0.0.1",
        "0.0.0.0",
        "::1",
        "paladio.example.com",
        "travel.lan",
    }

    assert (
        verify_origin_and_host(
            _make_request(
                host="paladio.example.com", origin="https://paladio.example.com"
            )
        )
        is True
    )
    assert (
        verify_origin_and_host(
            _make_request(host="travel.lan:443", origin="https://evil.example.com")
        )
        is False
    )


def test_mcp_http_initialize_uses_lifespan_session_manager():
    from app.main import app

    with TestClient(app, base_url="http://localhost") as client:
        resp = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
            headers={
                "Accept": "application/json, text/event-stream",
                "Host": "localhost:8000",
            },
        )
    assert resp.status_code == 200, resp.text
    assert "paladio" in resp.text

    # Entering FastAPI lifespan a second time in the same process (pytest TestClient) must succeed.
    with TestClient(app, base_url="http://localhost") as client2:
        resp2 = client2.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
            headers={
                "Accept": "application/json, text/event-stream",
                "Host": "localhost:8000",
            },
        )
    assert resp2.status_code == 200, resp2.text
    assert "paladio" in resp2.text
