"""API environment regeneration retains shared and application settings."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from dotenv import dotenv_values
from pytrain import PyTrainExitStatus

from src.pytrain_api.pytrain_api import PyTrainApi


def test_write_env_preserves_unrelated_settings_and_merges_shared(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for key in ("OPENAI_API_KEY", "LIONEL_API_KEY", "CUSTOM_APP_SETTING"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("CONFIG_CACHE_DIR", raising=False)
    monkeypatch.setenv("PYTRAIN_CACHE_DIR", str(tmp_path / "cache"))
    local = tmp_path / ".env"
    local.write_text("# Keep this comment\nCUSTOM_APP_SETTING=keep\nOPENAI_API_KEY=old\n")
    shared = tmp_path / "cache/config/shared.env"
    shared.parent.mkdir(parents=True)
    shared.write_text("OPENAI_API_KEY=shared-key\nLIONEL_API_KEY=lionel-key\n")
    from src.pytrain_api import endpoints

    monkeypatch.setattr(endpoints, "create_secret", lambda: "new-secret")
    monkeypatch.setattr(endpoints, "create_api_token", lambda **kwargs: "new-token")
    PyTrainApi.write_env()
    values = dotenv_values(local)
    assert values["CUSTOM_APP_SETTING"] == "keep"
    assert values["OPENAI_API_KEY"] == "shared-key"
    assert values["LIONEL_API_KEY"] == "lionel-key"
    assert values["SECRET_KEY"] == "new-secret"
    assert values["API_TOKEN"] == "new-token"
    assert local.read_text().startswith("# Keep this comment\n")
    assert local.with_name(".env.bak").is_file()


def test_shared_only_env_still_initializes_api_settings_before_restart(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("OPENAI_API_KEY=shared-key\nLIONEL_API_KEY=lionel-key\n")
    monkeypatch.setattr(PyTrainApi, "_instance", None)
    args = SimpleNamespace(token=False, secret=False, env=False)
    parser = SimpleNamespace(parse_args=lambda argv: args)
    monkeypatch.setattr(PyTrainApi, "command_line_parser", staticmethod(lambda: parser))
    generated = Mock()
    restarted = Mock(side_effect=SystemExit(0))
    monkeypatch.setattr(PyTrainApi, "write_env", generated)
    monkeypatch.setattr(PyTrainApi, "relaunch", restarted)
    with pytest.raises(SystemExit):
        PyTrainApi(["-client"])
    generated.assert_called_once_with()
    restarted.assert_called_once_with(PyTrainExitStatus.RESTART)
