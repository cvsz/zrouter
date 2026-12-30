"""Offline Flask adapter regressions with synthetic HTTP input only."""

import importlib
from unittest.mock import Mock

import pytest

AUTH = {"Authorization": "Bearer synthetic-web-test"}


@pytest.fixture
def web(monkeypatch):
    monkeypatch.setenv("WEB_HOST", "127.0.0.1")
    monkeypatch.delenv("ROUTER_TOKEN", raising=False)
    monkeypatch.delenv("ROUTER_TOKEN_FILE", raising=False)
    app = importlib.import_module("web_app")
    monkeypatch.setattr(app, "_token", "synthetic-web-test")
    router = Mock()
    get_router = Mock(return_value=router)
    monkeypatch.setattr(app, "_get_router", get_router)
    return app.app.test_client(), router, get_router


def test_livez_public_only_returns_liveness(web):
    client, _, get_router = web
    response = client.get("/livez")
    assert response.status_code == 200
    assert response.json == {"ok": True}
    assert client.get("/health").status_code == 401
    get_router.assert_not_called()


@pytest.mark.parametrize("uri", ["/v1/chat/completions", "/v1/embeddings"])
@pytest.mark.parametrize("body", [b"bad JSON", b"[]"])
def test_malformed_body_rejected_before_router(web, uri, body):
    client, _, get_router = web
    response = client.post(
        uri, data=body, content_type="application/json", headers=AUTH
    )
    assert response.status_code == 400
    get_router.assert_not_called()


@pytest.mark.parametrize("uri", ["/v1/chat/completions", "/v1/embeddings"])
def test_oversized_request_rejected_before_router(web, monkeypatch, uri):
    client, _, get_router = web
    monkeypatch.setitem(client.application.config, "MAX_CONTENT_LENGTH", 16)
    response = client.post(uri, json={"input": "x" * 32}, headers=AUTH)
    assert response.status_code == 413
    get_router.assert_not_called()


def test_stream_closes_upstream_on_consumption(web):
    client, router, _ = web
    stream = Mock()
    stream.iter_lines.return_value = [b"data: [DONE]"]
    router.open_chat_stream.return_value = (stream, "synthetic-model", "synthetic-key")
    response = client.post(
        "/v1/chat/completions", json={"stream": True, "messages": []}, headers=AUTH
    )
    assert response.status_code == 200
    assert response.data == b"data: [DONE]\n\n"
    stream.close.assert_called_once()
