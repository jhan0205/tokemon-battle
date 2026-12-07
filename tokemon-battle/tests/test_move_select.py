"""팀 공개 때 기술 고르기: 기본은 원래 기술, 바꾸면 레벨업으로 배우는 기술 중에서."""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest
from fastapi.testclient import TestClient


def _mon(name, level=50):
    return {
        "name": name,
        "id": 25,  # 피카츄
        "level": level,
        "nature": "hardy",
        "types": ["electric"],
        "moves": [{"slug": "tackle", "name": "몸통박치기"}, {"slug": "thunderbolt", "name": "10만볼트"}],
        "uid": "uid-" + name,
    }


@pytest.fixture()
def env(app_main: ModuleType, monkeypatch):
    pkg = app_main.__name__.rsplit(".", 1)[0]
    store = importlib.import_module(pkg + ".store")
    engine = importlib.import_module(pkg + ".engine")
    monkeypatch.setattr(store, "_backend", None)
    monkeypatch.setattr(app_main, "_uid", lambda req: req.headers.get("x-user", ""))
    importlib.import_module(pkg + ".records")._invalidate()
    return TestClient(app_main.app, raise_server_exceptions=True), store, engine


def _room(c, level=50):
    code = c.post("/api/create", json={}).json()["code"]
    team = lambda p: [_mon(p + str(i), level) for i in range(3)]  # noqa: E731
    pa = c.post("/api/join", json={"code": code, "name": "에이", "team": team("A")}, headers={"x-user": "a@x"})
    pb = c.post("/api/join", json={"code": code, "name": "비", "team": team("B")}, headers={"x-user": "b@x"})
    return code, pa.json()["pid"], pb.json()["pid"]


def test_pool_is_current_moves_plus_levelup_until_level(env):
    c, _, engine = env
    pool = engine.move_pool(25, 10, [{"slug": "tackle", "name": "몸통박치기"}])
    slugs = [m["slug"] for m in pool]
    assert slugs[0] == "tackle" and pool[0]["lv"] == 0
    assert "thunder-shock" in slugs and all(m["lv"] <= 10 for m in pool)
    assert "thunder" not in slugs  # 높은 레벨에 배우는 기술은 아직 없음
    assert len(slugs) == len(set(slugs))


def test_select_view_sends_pool_only_to_owner(env):
    c, _, _ = env
    code, pa, _ = _room(c)
    s = c.get("/api/state", params={"code": code, "pid": pa}).json()
    me, op = s["select"]["players"]
    pool = me["roster"][0]["pool"]
    assert pool[0]["slug"] == "tackle" and {"type", "power", "name", "lv"} <= set(pool[0])
    assert me["roster"][0]["key"] == "uid-A0" and "key" not in op["roster"][0]  # 화면이 기술을 기억하는 키
    assert "pool" not in op["roster"][0]


def test_default_start_keeps_moves_and_custom_moves_apply(env):
    c, store, _ = env
    code, pa, pb = _room(c)
    r = c.post(
        "/api/choose",
        json={"code": code, "pid": pa, "picks": [0, 1, 2], "moves": [["thunder-shock", "thunderbolt"], None, None]},
    )
    assert r.status_code == 200, r.text
    assert c.post("/api/choose", json={"code": code, "pid": pb, "picks": [0, 1, 2]}).status_code == 200
    room = store.load(code)
    a, b = room.players
    assert [m["slug"] for m in a["team"][0]["moves"]] == ["thunder-shock", "thunderbolt"]
    assert [m["slug"] for m in a["team"][1]["moves"]] == ["tackle", "thunderbolt"]
    assert [m["slug"] for m in b["team"][0]["moves"]] == ["tackle", "thunderbolt"]
    assert a["team"][0]["moves"][0]["name"] == "전기쇼크" and a["team"][0]["moves"][0]["pp"] > 0


@pytest.mark.parametrize(
    "moves",
    [
        [["thunder"], None, None],  # Lv.5 피카츄는 아직 못 배우는 기술 (Lv.30)
        [["tackle", "tackle"], None, None],  # 중복
        [[], None, None],  # 0개
        [["tackle", "thunderbolt", "thunder-shock", "growl", "tail-whip"], None, None],  # 5개
        [["hydro-pump"], None, None],  # 배울 수 없는 기술
        [None, None],  # 수가 안 맞음
        "tackle",
    ],
)
def test_invalid_moves_rejected(env, moves):
    c, store, _ = env
    code, pa, _ = _room(c, level=5)
    r = c.post("/api/choose", json={"code": code, "pid": pa, "picks": [0, 1, 2], "moves": moves})
    assert r.status_code == 400, r.text
    assert store.load(code).players[0]["pick"] is None


def test_practice_keeps_original_level_for_pool(app_main):
    pkg = app_main.__name__.rsplit(".", 1)[0]
    engine = importlib.import_module(pkg + ".engine")
    practice = importlib.import_module(pkg + ".practice")
    (raw,) = practice.at_practice_level([_mon("피카", level=100)])
    m = engine.build_mon(raw, lambda d: None)
    assert m["level"] == 50 and "thunder" in [x["slug"] for x in m["pool"]]  # Lv.30 기술도 후보


def test_current_move_names_use_korean(app_main):
    engine = importlib.import_module(app_main.__name__.rsplit(".", 1)[0] + ".engine")
    m = engine.build_mon({"id": 25, "moves": [{"slug": "gyro-ball", "name": "gyro ball"}]}, lambda d: None)
    assert m["moves"][0]["name"] == "자이로볼"


def test_pool_endpoint(app_main):
    c = TestClient(app_main.app)
    r = c.get("/api/pool", params={"id": 25, "level": 10, "cur": "tackle,thunderbolt"}).json()["pool"]
    slugs = [m["slug"] for m in r]
    assert slugs[:2] == ["tackle", "thunderbolt"] and r[0]["lv"] == 0 and r[0]["name"] == "몸통박치기"
    assert "thunder-shock" in slugs and "thunder" not in slugs
    assert {"type", "power", "cls", "pp", "acc"} <= set(r[2])
    assert c.get("/api/pool", params={"id": 25, "cur": "<bad>"}).status_code == 200


def test_select_pool_has_pp_and_scoring_fields(env):
    c, _, engine = env
    code, pa, _ = _room(c)
    s = c.get("/api/state", params={"code": code, "pid": pa}).json()
    pool = s["select"]["players"][0]["roster"][0]["pool"]
    assert pool and all(set(engine.POOL_KEYS) <= set(mv) for mv in pool)
    tb = (
        next(mv for mv in pool if mv["slug"] == "thunderbolt")
        if any(mv["slug"] == "thunderbolt" for mv in pool)
        else pool[0]
    )
    assert tb["pp"] == engine.move_data(tb["slug"])["pp"]
