"""특수 기술: 자기 능력치 기술은 나에게, 고정 데미지·가변 위력 기술은 원작 계산대로."""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest
from fastapi.testclient import TestClient


def _mon(name):
    return {
        "name": name,
        "id": 25,
        "level": 50,
        "nature": "hardy",
        "types": ["normal"],
        "moves": [{"slug": "tackle", "name": "몸통박치기"}],
        "uid": "uid-" + name,
    }


@pytest.fixture()
def battle(app_main: ModuleType, monkeypatch):
    pkg = app_main.__name__.rsplit(".", 1)[0]
    store = importlib.import_module(pkg + ".store")
    engine = importlib.import_module(pkg + ".engine")
    monkeypatch.setattr(store, "_backend", None)
    monkeypatch.setattr(app_main, "_uid", lambda req: req.headers.get("x-user", ""))
    c = TestClient(app_main.app, raise_server_exceptions=True)
    code = c.post("/api/create", json={}).json()["code"]
    pids = []
    for p in ("A", "B"):
        r = c.post(
            "/api/join",
            json={"code": code, "name": p, "team": [_mon(p + str(i)) for i in range(3)]},
            headers={"x-user": p + "@x"},
        )
        pids.append(r.json()["pid"])
    for pid in pids:
        assert c.post("/api/choose", json={"code": code, "pid": pid, "picks": [0, 1, 2]}).status_code == 200
    room = store.load(code)
    monkeypatch.setattr(engine.random, "random", lambda: 0.5)  # 명중, 급소 없음, 마비·혼란 없음

    def use(slug, seat=0):
        u = room.act(seat)
        u["moves"] = [{"slug": slug, "name": slug, "pp": 10, "maxpp": 10}]
        room._use_move(seat, 0)
        return room.act(0), room.act(1)

    return engine, room, use


def test_damage_raise_boosts_the_user_not_the_foe(battle):
    _, _, use = battle
    me, foe = use("flame-charge")
    assert me["stages"]["spe"] == 1 and foe["stages"]["spe"] == 0
    me, foe = use("close-combat")
    assert me["stages"]["def"] == -1 and foe["stages"]["def"] == 0


def test_gen9_self_boost_from_patched_data(battle):
    _, _, use = battle
    me, foe = use("aqua-step")
    assert me["stages"]["spe"] == 1 and foe["stages"]["spe"] == 0


@pytest.mark.parametrize(
    "slug,expect",
    [
        ("dragon-rage", lambda u, t: 40),
        ("sonic-boom", lambda u, t: 20),
        ("seismic-toss", lambda u, t: u["level"]),
        ("super-fang", lambda u, t: t["hp"] // 2),
        ("endeavor", lambda u, t: t["hp"] - u["hp"]),
    ],
)
def test_fixed_damage(battle, slug, expect):
    _, room, use = battle
    u, t = room.act(0), room.act(1)
    u["hp"] = 10
    want = expect(u, t)
    before = t["hp"]
    _, foe = use(slug)
    assert before - foe["hp"] == want


def test_final_gambit_faints_user(battle):
    _, room, use = battle
    room.act(0)["hp"] = 30
    before = room.act(1)["hp"]
    me, foe = use("final-gambit")
    assert me["hp"] == 0 and before - foe["hp"] == 30


def test_variable_power(battle):
    engine, room, _ = battle
    u, t = room.act(0), room.act(1)
    u["hp"] = 1
    assert engine.variable_power("flail", u, t, 100, 100) == 200
    u["hp"] = u["stats"]["hp"]
    assert engine.variable_power("reversal", u, t, 100, 100) == 20
    assert engine.variable_power("electro-ball", u, t, 400, 100) == 150
    assert engine.variable_power("crush-grip", u, t, 1, 1) == 120
    assert engine.variable_power("tackle", u, t, 1, 1) is None
