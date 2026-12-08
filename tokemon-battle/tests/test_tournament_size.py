"""대회 정원: 새 대회를 여는 사람이 8강·16강을 고른다."""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

USERS = ["s%d@x" % i for i in range(16)]
TEAM = [
    {
        "name": "M%d" % i,
        "id": 25,
        "level": 50,
        "types": ["electric"],
        "moves": [{"slug": "tackle", "name": "x"}],
        "uid": "k%d" % i,
    }
    for i in range(6)
]


@pytest.fixture()
def env(app_main: ModuleType, monkeypatch):
    pkg = app_main.__name__.rsplit(".", 1)[0]
    store = importlib.import_module(pkg + ".store")
    records = importlib.import_module(pkg + ".records")
    tour = importlib.import_module(pkg + ".tournament")
    monkeypatch.setattr(store, "_backend", None)
    monkeypatch.setattr(app_main, "_uid", lambda req: req.headers.get("x-user", ""))
    monkeypatch.setattr(records, "ratings", lambda: ({u: 2000 - 10 * i for i, u in enumerate(USERS)}, {}))
    records._invalidate()
    monkeypatch.setattr(tour, "_shuffle", lambda xs: None)  # 무작위 대진 대신 들어온 순서대로
    return TestClient(app_main.app, raise_server_exceptions=True), tour


def _join(c, i, size=None):
    body = {"name": "선수%d" % i}
    if size:
        body["size"] = size
    r = c.post("/api/tour/join", json=body, headers={"x-user": USERS[i]})
    assert r.status_code == 200, r.text
    return r.json()["tour"]


def test_first_player_picks_16_and_later_size_is_ignored(env):
    c, _ = env
    t = _join(c, 0, 16)
    assert t["size"] == 16 and t["phase"] == "open"
    t = _join(c, 1, 8)  # 이미 열린 대회의 정원은 바뀌지 않는다
    assert t["size"] == 16
    for i in range(2, 15):
        t = _join(c, i)
    assert t["phase"] == "open" and len(t["players"]) == 15
    t = _join(c, 15)
    assert t["phase"] == "running" and t["rounds"][0]["name"] == "16강" and len(t["rounds"][0]["matches"]) == 8


def test_default_and_invalid_size_is_8(env):
    c, _ = env
    assert _join(c, 0, 12)["size"] == 8


def test_16_player_tournament_places(env):
    c, tour = env
    for i in range(16):
        _join(c, i, 16)
    for rnd in ("16강", "8강", "준결승", "결승"):
        t = tour.current()
        assert t["rounds"][-1]["name"] == rnd
        for m in list(t["rounds"][-1]["matches"]):
            c.post("/api/join", json={"code": m["code"], "name": "a", "team": TEAM}, headers={"x-user": m["a"]}).json()[
                "pid"
            ]
            pb = c.post(
                "/api/join", json={"code": m["code"], "name": "b", "team": TEAM}, headers={"x-user": m["b"]}
            ).json()["pid"]
            c.post("/api/leave", json={"code": m["code"], "pid": pb})
    t = tour.current()
    assert t["phase"] == "done"
    places = sorted(t["places"].values())
    assert places == [1, 2, 3, 3, 5, 5, 5, 5] + [9] * 8
