"""Tests for running the server locally."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from wahoo_systm_mcp_lambda import __main__ as local


@pytest.fixture(autouse=True)
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_SIGNING_SECRET", "s" * 32)
    monkeypatch.setenv("MCP_ALLOWED_EMAILS", "rider@example.com")
    for name in ("PUBLIC_URL", "HTTP_PORT", "OAUTH_REDIRECT_URIS"):
        monkeypatch.delenv(name, raising=False)


def test_runs_app(capsys: pytest.CaptureFixture[str]) -> None:
    with patch("uvicorn.run") as run:
        local.main()

    run.assert_called_once()
    assert run.call_args.kwargs == {"host": local.HTTP_HOST, "port": local.HTTP_PORT}
    assert "http://localhost:8000/mcp" in capsys.readouterr().err


def test_invalid_settings_exit_with_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("MCP_ALLOWED_EMAILS")

    with pytest.raises(SystemExit) as exc_info:
        local.main()

    assert exc_info.value.code == 1
    assert "MCP_ALLOWED_EMAILS" in capsys.readouterr().err
