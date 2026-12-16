from __future__ import annotations

from types import SimpleNamespace

import pytest
from pytrain import CommandScope
from pytrain.db.irda_state import IrdaState
from pytrain.pdi.constants import PDI_STF, Asc2Action, Bpc2Action, IrdaAction, PdiCommand
from pytrain.pdi.irda_req import IrdaReq, IrdaSequence
from pytrain.pdi.pdi_req import PdiReq
from pytrain.protocol.constants import Direction

from src.pytrain_api import endpoints


PREFIX = "/pytrain/v1"


@pytest.fixture
def sent(monkeypatch):
    requests = []
    monkeypatch.setattr(PdiReq, "send", lambda request: requests.append(request))
    return requests


@pytest.fixture
def sensor(api, monkeypatch):
    state = IrdaState()
    api.pytrain.store.query.return_value = state
    monkeypatch.setattr(endpoints, "_sensor_track", endpoints.PyTrainLcs(CommandScope.IRDA))
    return state


@pytest.mark.parametrize("mode", range(10))
def test_sensor_mode_get_uses_cached_sequence(client, headers, api, sensor, monkeypatch, mode, sent):
    monkeypatch.setattr(IrdaState, "sequence", property(lambda _state: IrdaSequence(mode)))
    response = client.get(f"{PREFIX}/sensor_track/7/mode", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"tmcc_id": 7, "mode": mode, "sequence": IrdaSequence(mode).name.lower()}
    api.pytrain.store.query.assert_called_once_with(CommandScope.IRDA, 7)
    assert not sent


def test_sensor_unknown_mode_is_null(client, headers, sensor, sent):
    response = client.get(f"{PREFIX}/sensor_track/7/mode", headers=headers)
    assert response.status_code == 200
    assert response.json() == {"tmcc_id": 7, "mode": None, "sequence": None}
    assert not sent


@pytest.mark.parametrize("mode", range(10))
def test_sensor_set_mode_sends_sequence_without_changing_cache(client, headers, sensor, sent, mode):
    response = client.post(f"{PREFIX}/sensor_track/7/mode", headers=headers, json={"mode": mode})
    assert response.status_code == 200
    (request,) = sent
    assert isinstance(request, IrdaReq)
    assert request.pdi_command == PdiCommand.IRDA_SET
    assert request.action == IrdaAction.SEQUENCE
    assert request.sequence == IrdaSequence(mode)
    assert request.scope == CommandScope.IRDA
    assert request.tmcc_id == 7
    assert request.as_bytes[1:5] == bytes([0x31, 7, 0x11, mode])
    assert sensor.sequence is None


@pytest.mark.parametrize(
    "engine_id,train_id,direction",
    [
        (None, None, Direction.UNKNOWN),
        (42, 0, Direction.L2R),
        (42, 5, Direction.R2L),
    ],
)
def test_sensor_last_report(client, headers, sensor, monkeypatch, sent, engine_id, train_id, direction):
    monkeypatch.setattr(IrdaState, "last_engine_id", property(lambda _state: engine_id))
    monkeypatch.setattr(IrdaState, "last_train_id", property(lambda _state: train_id))
    monkeypatch.setattr(IrdaState, "last_direction", property(lambda _state: direction))
    response = client.get(f"{PREFIX}/sensor_track/7/last_report", headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "tmcc_id": 7,
        "engine_id": engine_id,
        "train_id": train_id or None,
        "direction": direction.name.lower(),
    }
    assert not sent


ASC2_CASES = [
    ({"mode": 0, "state": "on"}, CommandScope.ACC, Asc2Action.CONTROL1, [1, 0]),
    ({"mode": 0, "state": "off"}, CommandScope.ACC, Asc2Action.CONTROL1, [0, 0]),
    ({"mode": 0, "state": "on", "duration": 2.55}, CommandScope.ACC, Asc2Action.CONTROL1, [1, 255]),
    ({"mode": 1, "values": 5, "valids": 7}, CommandScope.ACC, Asc2Action.CONTROL2, [5, 7]),
    ({"mode": 1, "values": 0, "valids": 255}, CommandScope.ACC, Asc2Action.CONTROL2, [0, 255]),
    ({"mode": 1, "sub_id": 4, "duration": 1.5}, CommandScope.ACC, Asc2Action.CONTROL3, [4, 150]),
    ({"mode": 1, "sub_id": 8}, CommandScope.ACC, Asc2Action.CONTROL3, [8, 0]),
    ({"mode": 2, "position": "thru"}, CommandScope.SWITCH, Asc2Action.CONTROL4, [0, 0]),
    ({"mode": 2, "position": "out", "duration": 2.0}, CommandScope.SWITCH, Asc2Action.CONTROL4, [1, 200]),
    ({"mode": 3, "position": "thru"}, CommandScope.SWITCH, Asc2Action.CONTROL5, [0]),
    ({"mode": 3, "position": "out"}, CommandScope.SWITCH, Asc2Action.CONTROL5, [1]),
]
BPC2_CASES = [
    ({"mode": 0, "state": "on"}, CommandScope.TRAIN, Bpc2Action.CONTROL1, [1]),
    ({"mode": 0, "state": "off"}, CommandScope.TRAIN, Bpc2Action.CONTROL1, [0]),
    ({"mode": 1, "values": 5, "valids": 7}, CommandScope.TRAIN, Bpc2Action.CONTROL2, [5, 7]),
    ({"mode": 2, "state": "on"}, CommandScope.ACC, Bpc2Action.CONTROL3, [1]),
    ({"mode": 2, "state": "off"}, CommandScope.ACC, Bpc2Action.CONTROL3, [0]),
    ({"mode": 3, "values": 0, "valids": 255}, CommandScope.ACC, Bpc2Action.CONTROL4, [0, 255]),
]
CONTROL_CASES = [("asc2", *case) for case in ASC2_CASES] + [("bpc2", *case) for case in BPC2_CASES]


@pytest.mark.parametrize("module,body,scope,action,payload", CONTROL_CASES)
def test_control_dispatches_correct_scope_action_and_bytes(
    client, headers, api, sent, module, body, scope, action, payload
):
    api.pytrain.store.query.return_value = SimpleNamespace(**{f"is_{module}": True, "mode": body["mode"]})
    response = client.post(f"{PREFIX}/{module}/7/control", headers=headers, json=body)
    assert response.status_code == 200, response.json()
    (request,) = sent
    assert request.scope == scope
    assert request.action == action
    assert request.tmcc_id == 7
    command = PdiCommand.ASC2_SET if module == "asc2" else PdiCommand.BPC2_SET
    assert request.pdi_command == command
    # Decode stuffing before dropping the checksum; even the checksum may be escaped.
    decoded = bytearray()
    wire = iter(request.as_bytes[1:-1])
    for value in wire:
        decoded.append(next(wire) if value == PDI_STF else value)
    assert decoded[:-1] == bytes([command.value, 7, action.bits, *payload])
    api.pytrain.store.query.assert_called_once_with(scope, 7)


VALID_POSTS = [
    ("sensor_track/7/mode", {"mode": 0}),
    *[(f"{module}/7/control", body) for module, body, *_rest in CONTROL_CASES],
]


@pytest.mark.parametrize("path,body", VALID_POSTS)
@pytest.mark.parametrize("state,expected", [(None, 404), (SimpleNamespace(), 422)])
def test_strict_rejects_missing_or_wrong_device(client, headers, api, sent, monkeypatch, path, body, state, expected):
    monkeypatch.setattr(endpoints, "_sensor_track", endpoints.PyTrainLcs(CommandScope.IRDA))
    api.pytrain.store.query.return_value = state
    response = client.post(f"{PREFIX}/{path}", headers=headers, json=body)
    assert response.status_code == expected
    assert not sent


@pytest.mark.parametrize("module,body,scope,action,payload", CONTROL_CASES)
def test_strict_rejects_wrong_mode(client, headers, api, sent, module, body, scope, action, payload):
    api.pytrain.store.query.return_value = SimpleNamespace(**{f"is_{module}": True, "mode": (body["mode"] + 1) % 4})
    response = client.post(f"{PREFIX}/{module}/7/control", headers=headers, json=body)
    assert response.status_code == 422
    assert not sent


@pytest.mark.parametrize("path,body", VALID_POSTS)
def test_strict_false_bypasses_discovery(client, headers, api, sent, path, body):
    api.pytrain.store.query.return_value = None
    response = client.post(f"{PREFIX}/{path}", headers=headers, json={**body, "strict": False})
    assert response.status_code == 200
    assert len(sent) == 1
    api.pytrain.store.query.assert_not_called()


INVALID_BODIES = (
    [
        ("sensor_track/7/mode", body)
        for body in ({}, {"mode": -1}, {"mode": 10}, {"mode": True}, {"mode": "1"}, {"mode": 1, "extra": 2})
    ]
    + [
        ("asc2/7/control", body)
        for body in (
            {},
            {"mode": 4},
            {"mode": 0},
            {"mode": 0, "state": "on", "sub_id": 1},
            {"mode": 0, "state": "on", "duration": 2.56},
            {"mode": 0, "state": "on", "duration": 0.001},
            {"mode": 0, "state": "off", "duration": 1},
            {"mode": 1, "values": 256, "valids": 1},
            {"mode": 1, "values": 0},
            {"mode": 1, "values": 0, "valids": 0},
            {"mode": 1, "sub_id": 0},
            {"mode": 1, "sub_id": 9},
            {"mode": 1, "sub_id": 1, "values": 0, "valids": 1},
            {"mode": 1, "values": 0, "valids": 1, "duration": 1},
            {"mode": 2, "position": "other"},
            {"mode": 2, "state": "on"},
            {"mode": 3, "position": "out", "duration": 1},
            {"mode": True, "position": "out"},
        )
    ]
    + [
        ("bpc2/7/control", body)
        for body in (
            {},
            {"mode": 4},
            {"mode": 0},
            {"mode": 0, "values": 1, "valids": 1},
            {"mode": 1, "state": "on"},
            {"mode": 1, "values": 1},
            {"mode": 2, "state": "other"},
            {"mode": 2, "state": "on", "valids": 1},
            {"mode": 3, "values": -1, "valids": 1},
            {"mode": 3, "values": 0, "valids": 256},
            {"mode": 3, "values": True, "valids": 1},
            {"mode": 3, "values": 0, "valids": 0},
        )
    ]
)


@pytest.mark.parametrize("path,body", INVALID_BODIES)
def test_invalid_requests_never_send(client, headers, sent, path, body):
    response = client.post(f"{PREFIX}/{path}", headers=headers, json=body)
    assert response.status_code == 422
    assert not sent


@pytest.mark.parametrize("path", ["sensor_track/7/mode", "sensor_track/7/last_report"])
@pytest.mark.parametrize("state,expected", [(None, 404), (SimpleNamespace(), 422)])
def test_sensor_reads_reject_missing_or_wrong_device(client, headers, api, monkeypatch, sent, path, state, expected):
    monkeypatch.setattr(endpoints, "_sensor_track", endpoints.PyTrainLcs(CommandScope.IRDA))
    api.pytrain.store.query.return_value = state
    assert client.get(f"{PREFIX}/{path}", headers=headers).status_code == expected
    assert not sent


@pytest.mark.parametrize("path,body", [VALID_POSTS[0], VALID_POSTS[1], VALID_POSTS[-1]])
def test_send_failure_returns_api_error(client, headers, monkeypatch, path, body):
    def fail_send(_request):
        raise RuntimeError("PDI transport unavailable")

    monkeypatch.setattr(PdiReq, "send", fail_send)
    response = client.post(f"{PREFIX}/{path}", headers=headers, json={**body, "strict": False})
    assert response.status_code == 400
    assert response.json() == {"detail": "PDI transport unavailable"}


@pytest.mark.parametrize("path,body", [VALID_POSTS[0], VALID_POSTS[1], VALID_POSTS[-1]])
@pytest.mark.parametrize("tmcc_id", [0, 100])
def test_id_boundaries_reject_before_sending(client, headers, sent, path, body, tmcc_id):
    assert client.post(f"{PREFIX}/{path.replace('/7/', f'/{tmcc_id}/')}", headers=headers, json=body).status_code == 422
    assert not sent


def test_new_routes_are_mobile_and_documented(client):
    paths = client.get("/openapi.json").json()["paths"]
    for path, method in [
        ("sensor_track/{tmcc_id}/mode", "get"),
        ("sensor_track/{tmcc_id}/mode", "post"),
        ("sensor_track/{tmcc_id}/last_report", "get"),
        ("asc2/{tmcc_id}/control", "post"),
        ("bpc2/{tmcc_id}/control", "post"),
    ]:
        operation = paths[f"{PREFIX}/{path}"][method]
        assert not operation.get("deprecated", False)
        assert all(tag.startswith("Mobile.") for tag in operation["tags"])
        assert "404" in operation["responses"]
        if method == "post":
            assert "application/json" in operation["requestBody"]["content"]


@pytest.mark.parametrize(
    "path,method,body",
    [
        ("sensor_track/7/mode", "get", None),
        ("sensor_track/7/mode", "post", {"mode": 0}),
        ("sensor_track/7/last_report", "get", None),
        ("asc2/7/control", "post", {"mode": 0, "state": "on"}),
        ("bpc2/7/control", "post", {"mode": 2, "state": "on"}),
    ],
)
def test_lcs_requests_require_authentication(client, sent, path, method, body):
    response = client.request(method, f"{PREFIX}/{path}", json=body)
    assert response.status_code == 401
    assert not sent


@pytest.mark.parametrize("path", ["sensor_track/7/mode", "asc2/7/control", "bpc2/7/control"])
@pytest.mark.parametrize("body", [None, [], "invalid"])
def test_lcs_posts_reject_missing_or_nonobject_json(client, headers, sent, path, body):
    assert client.post(f"{PREFIX}/{path}", headers=headers, json=body).status_code == 422
    assert not sent
