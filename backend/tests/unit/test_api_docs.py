"""
The API docs are off unless switched on.

/docs, /redoc and /openapi.json list every route, parameter and model: a
map for anyone probing the API. Production routed /docs and /openapi.json
to the backend until 10 Dec.
"""
from __future__ import annotations

import importlib

import pytest
from fastapi.testclient import TestClient

from conversa.core.config import settings


def _app(monkeypatch, on: bool):
    monkeypatch.setattr(settings, "api_docs", on)
    import app.main as main
    return importlib.reload(main).app


@pytest.fixture(autouse=True)
def restore(monkeypatch):
    yield
    monkeypatch.undo()
    import app.main as main
    importlib.reload(main)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_off_by_default(monkeypatch, path):
    assert settings.model_fields["api_docs"].default is False
    client = TestClient(_app(monkeypatch, False))
    assert client.get(path).status_code == 404


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_on_when_switched_on(monkeypatch, path):
    client = TestClient(_app(monkeypatch, True))
    assert client.get(path).status_code == 200


def test_production_never_routes_them():
    from pathlib import Path
    here = Path(__file__).resolve()
    found = [p / "infra/docker/docker-compose.prod.yml" for p in here.parents]
    found = [f for f in found if f.exists()]
    if not found:
        pytest.skip("infra/ is not in this checkout (the dev container mounts backend/ only)")
    compose = found[0].read_text()
    rule = next(line for line in compose.splitlines() if "routers.backend.rule" in line)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert path not in rule
    assert 'API_DOCS: "false"' in compose
