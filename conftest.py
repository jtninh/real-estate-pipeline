"""Keep tests off the network and away from the operator's saved credentials."""

import socket

import pytest


@pytest.fixture(autouse=True)
def isolate_credentials(tmp_path, monkeypatch):
    import radar
    import sheets

    def offline(*args, **kwargs):
        pytest.fail("Unexpected network connection in offline test")

    monkeypatch.setattr(socket.socket, "connect", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)
    monkeypatch.setattr(sheets, "TOKEN_PATH", tmp_path / "auth" / "token.json")
    for model in (radar.Settings, sheets.SheetSettings):
        monkeypatch.setitem(model.model_config, "env_file", None)
        for field in model.model_fields:
            monkeypatch.delenv(field.upper(), raising=False)
