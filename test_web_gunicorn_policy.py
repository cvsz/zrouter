"""Ensure Gunicorn uses the actual configured bind for auth decisions."""

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def _load_config():
    path = Path(__file__).with_name("gunicorn.conf.py")
    spec = importlib.util.spec_from_file_location("zrouter_gunicorn_config", path)
    assert spec is not None and spec.loader is not None
    config = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(config)
    return config


@pytest.fixture(autouse=True)
def _no_real_router_credentials(monkeypatch):
    monkeypatch.delenv("ROUTER_TOKEN", raising=False)
    monkeypatch.delenv("ROUTER_TOKEN_FILE", raising=False)


@pytest.mark.parametrize("address", [("0.0.0.0", 8000), ("::", 8000)])
def test_gunicorn_rejects_public_actual_bind_without_token(monkeypatch, address):
    monkeypatch.setenv("WEB_HOST", "127.0.0.1")
    config = _load_config()
    server = SimpleNamespace(cfg=SimpleNamespace(address=[address]), log=Mock())
    with pytest.raises(RuntimeError, match="ROUTER_TOKEN"):
        config.on_starting(server)


def test_gunicorn_allows_loopback_without_token():
    config = _load_config()
    server = SimpleNamespace(
        cfg=SimpleNamespace(address=[("127.0.0.1", 8000)]), log=Mock()
    )
    config.on_starting(server)


def test_gunicorn_allows_public_bind_with_token(monkeypatch):
    monkeypatch.setenv("ROUTER_TOKEN", "synthetic-test-only")
    config = _load_config()
    server = SimpleNamespace(
        cfg=SimpleNamespace(address=[("0.0.0.0", 8000)]), log=Mock()
    )
    config.on_starting(server)
