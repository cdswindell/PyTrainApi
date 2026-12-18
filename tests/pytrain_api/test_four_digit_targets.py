"""Four-digit engine and train targets retain their address and Legacy protocol."""

from unittest.mock import MagicMock

import pytest
from pytrain import CommandReq, CommandScope, TMCC2EngineCommandEnum
from pytrain.db.component_state import ComponentState

from src.pytrain_api import endpoints
from src.pytrain_api.pytrain_component import PyTrainEngine


@pytest.mark.parametrize("component", ["engine", "train"])
@pytest.mark.parametrize("address", [100, 737, 3233, 9999])
def test_cli_accepts_four_digit_engine_and_train_addresses(client, headers, api, component, address):
    command = MagicMock(spec=CommandReq)
    api.pytrain.parse_cli.return_value = command

    response = client.post(f"/pytrain/v1/{component}/{address}/cli_req", headers=headers, params={"command": "-stop"})

    assert response.status_code == 200, response.text
    api.pytrain.parse_cli.assert_called_once_with(f"{component} {address} -stop")
    command.send.assert_called_once_with()


@pytest.mark.parametrize("component", ["accessory", "block", "route", "switch"])
@pytest.mark.parametrize("address", [100, 9999])
def test_cli_retains_two_digit_limits_for_other_components(client, headers, api, component, address):
    response = client.post(f"/pytrain/v1/{component}/{address}/cli_req", headers=headers, params={"command": "-stop"})

    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == ["path", "tmcc_id"]
    assert error["type"] == "less_than_equal"
    assert error["ctx"]["le"] == 99
    api.pytrain.parse_cli.assert_not_called()


@pytest.mark.parametrize("component", ["engine", "train"])
@pytest.mark.parametrize("address", [0, 10000])
def test_cli_rejects_invalid_engine_and_train_addresses(client, headers, api, component, address):
    response = client.post(f"/pytrain/v1/{component}/{address}/cli_req", headers=headers, params={"command": "-stop"})

    assert response.status_code == 422
    error = response.json()["detail"][0]
    assert error["loc"] == ["path", "tmcc_id"]
    assert error["type"] == ("greater_than_equal" if address == 0 else "less_than_equal")
    api.pytrain.parse_cli.assert_not_called()


@pytest.mark.parametrize("component", ["engine", "train"])
def test_four_digit_cli_requires_authentication(client, api, component):
    response = client.post(f"/pytrain/v1/{component}/3233/cli_req", params={"command": "-stop"})

    assert response.status_code == 401
    api.pytrain.parse_cli.assert_not_called()


@pytest.mark.parametrize("scope", [CommandScope.ENGINE, CommandScope.TRAIN])
@pytest.mark.parametrize("cached_tmcc", [None, True, False])
def test_two_digit_protocol_selection_preserves_cached_state_and_default(monkeypatch, scope, cached_tmcc):
    store = MagicMock()
    state = MagicMock(spec=ComponentState)
    state.is_tmcc = cached_tmcc
    store.query.return_value = None if cached_tmcc is None else state
    monkeypatch.setattr(PyTrainEngine, "state_store", property(lambda _self: store))
    component = PyTrainEngine(scope)
    expected = cached_tmcc is not False

    assert component.is_tmcc(7) is expected
    assert component.tmcc(7) == (" -tmcc" if expected else "")
    store.query.assert_called_with(scope, 7)


@pytest.mark.parametrize("component, scope", [("engine", CommandScope.ENGINE), ("train", CommandScope.TRAIN)])
@pytest.mark.parametrize("address", [100, 737, 3233, 9999])
@pytest.mark.parametrize(
    "action, body, expected",
    [
        ("forward", None, TMCC2EngineCommandEnum.FORWARD_DIRECTION),
        ("numeric", {"number": 4}, TMCC2EngineCommandEnum.NUMERIC),
        ("speed", {"speed": 150, "immediate": True}, TMCC2EngineCommandEnum.ABSOLUTE_SPEED),
    ],
)
def test_uncached_four_digit_commands_use_legacy_packets(
    client, headers, monkeypatch, component, scope, address, action, body, expected
):
    store = MagicMock()
    store.query.return_value = None
    monkeypatch.setattr(PyTrainEngine, "state_store", property(lambda _self: store))
    target = endpoints.Engine() if component == "engine" else endpoints.Train()
    monkeypatch.setattr(endpoints, f"_{component}", target)
    commands = []

    def capture_send(request, **_kwargs):
        commands.append(CommandReq.from_bytes(request.as_bytes, is_tmcc4=True))

    monkeypatch.setattr(CommandReq, "send", capture_send)

    assert target.is_tmcc(address) is False
    assert target.tmcc(address) == ""
    response = client.post(f"/pytrain/v1/{component}/{address}/{action}", headers=headers, json=body)

    assert response.status_code == 200, response.text
    assert len(commands) == 1
    command = commands[0]
    assert command.command is expected
    assert command.address == address
    assert command.scope == scope
    if body is not None:
        assert command.data == body.get("number", body.get("speed"))
