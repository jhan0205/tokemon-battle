"""6마리를 데려가 서로 공개한 뒤 3마리를 골라 싸운다."""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

NAMES = ["피카", "파이리", "꼬부기", "이상해", "푸린", "냐옹"]


def _mon(name):
    return {
        "name": name,
        "id": 25,
        "level": 50,
        "nature": "hardy",
        "ivs": {},
        "baseStats": {},
        "types": ["electric"],
        "moves": [{"slug": "tackle", "name": "몸통박치기"}, {"slug": "thunderbolt", "name": "10만볼트"}],
    }


@pytest.fixture()
def env(app_main: ModuleType, monkeypatch):
    pkg = app_main.__name__.rsplit(".", 1)[0]
    store = importlib.import_module(pkg + ".store")
    monkeypatch.setattr(store, "_backend", None)
    rec = importlib.import_module(pkg + ".records")
    monkeypatch.setattr(app_main, "_uid", lambda req: req.headers.get("x-user", ""))
    rec._invalidate()
    return TestClient(app_main.app, raise_server_exceptions=True), store


def _join(c, n_a=6, n_b=6):
    code = c.post("/api/create", json={}).json()["code"]
    team_a = [_mon("A" + n) for n in NAMES[:n_a]]
    team_b = [_mon("B" + n) for n in NAMES[:n_b]]
    pa = c.post("/api/join", json={"code": code, "name": "에이", "team": team_a}, headers={"x-user": "a@x"}).json()[
        "pid"
    ]
    pb = c.post("/api/join", json={"code": code, "name": "비", "team": team_b}, headers={"x-user": "b@x"}).json()["pid"]
    return code, pa, pb


def test_preview_shows_own_full_and_opponent_public(env):
    c, _ = env
    code, pa, pb = _join(c)
    s = c.get("/api/state", params={"code": code, "pid": pa}).json()
    assert s["phase"] == "select" and s["need"] == "pick" and s["limit"] == 60 and s["left"] > 50
    me, op = s["select"]["players"][0], s["select"]["players"][1]
    assert len(me["roster"]) == 6 and me["roster"][0]["moves"][1]["name"] == "10만볼트"
    assert len(op["roster"]) == 6 and op["roster"][0]["name"] == "B피카"
    assert "moves" not in op["roster"][0] and "stats" not in op["roster"][0]  # 상대 기술·능력치 비공개
    # 관전자는 양쪽 모두 공개 정보만
    w = c.get("/api/watch", params={"code": code}).json()
    assert w["phase"] == "select" and all("moves" not in m for p in w["select"]["players"] for m in p["roster"])


def test_pick_three_in_order_then_battle(env):
    c, _ = env
    code, pa, pb = _join(c)
    bad = c.post("/api/choose", json={"code": code, "pid": pa, "picks": [0, 1]})
    assert bad.status_code == 400 and "3마리" in bad.json()["error"]
    assert c.post("/api/choose", json={"code": code, "pid": pa, "picks": [0, 0, 1]}).status_code == 400
    assert c.post("/api/choose", json={"code": code, "pid": pa, "picks": [5, 2, 3]}).status_code == 200
    assert c.post("/api/choose", json={"code": code, "pid": pa, "picks": [0, 1, 2]}).status_code == 400  # 한 번만
    s = c.get("/api/state", params={"code": code, "pid": pb}).json()
    assert s["phase"] == "select" and s["select"]["players"][0]["chosen"] is True  # 상대가 골랐다는 것만 보인다
    assert "myPick" in s["select"] and s["select"]["myPick"] is None
    assert c.post("/api/choose", json={"code": code, "pid": pb, "picks": [1, 0, 4]}).status_code == 200
    s = c.get("/api/state", params={"code": code, "pid": pa}).json()
    assert s["phase"] == "battle"
    assert [m["name"] for m in s["you"]["team"]] == ["A냐옹", "A꼬부기", "A이상해"]  # 고른 순서, 첫 번째가 선발
    assert s["snap"][1]["name"] == "B파이리" and len(s["opp"]["bench"]) == 3


def test_select_timeout_picks_first_three(env):
    c, store = env
    code, pa, pb = _join(c)
    c.post("/api/choose", json={"code": code, "pid": pa, "picks": [3, 4, 5]})
    with store.lock(code):
        room = store.load(code)
        room.deadline = 1.0
        store.save(room)
    s = c.get("/api/state", params={"code": code, "pid": pb}).json()
    assert s["phase"] == "battle"
    assert [m["name"] for m in s["you"]["team"]] == ["B피카", "B파이리", "B꼬부기"]


def test_fewer_than_six_allowed(env):
    c, _ = env
    code, pa, pb = _join(c, n_a=3, n_b=4)
    s = c.get("/api/state", params={"code": code, "pid": pa}).json()
    assert [len(p["roster"]) for p in s["select"]["players"]] == [3, 4]


def test_leaving_during_preview_is_forfeit(env):
    c, _ = env
    code, pa, pb = _join(c)
    c.post("/api/leave", json={"code": code, "pid": pa}, headers={"x-user": "a@x"})
    assert c.get("/api/profile", headers={"x-user": "a@x"}).json()["record"] == {"w": 0, "l": 1, "d": 0}
    assert c.get("/api/profile", headers={"x-user": "b@x"}).json()["record"] == {"w": 1, "l": 0, "d": 0}


def test_select_timeout_keeps_saved_moves(env):
    """팀 공개 시간이 지나 자동으로 골라져도 저장해 둔 기술로 나간다. 못 배우는 기술이면 지금 기술 그대로."""
    c, store = env
    code = c.post("/api/create", json={}).json()["code"]
    team_a = [dict(_mon("A" + n), pref=["thunder-shock", "tackle"]) for n in NAMES[:3]]
    team_b = [dict(_mon("B" + n), pref=["hydro-pump"]) for n in NAMES[:3]]
    pa = c.post("/api/join", json={"code": code, "name": "에이", "team": team_a}, headers={"x-user": "a@x"}).json()[
        "pid"
    ]
    pb = c.post("/api/join", json={"code": code, "name": "비", "team": team_b}, headers={"x-user": "b@x"}).json()["pid"]
    with store.lock(code):
        room = store.load(code)
        room.deadline = 1.0
        store.save(room)
    a = c.get("/api/state", params={"code": code, "pid": pa}).json()
    b = c.get("/api/state", params={"code": code, "pid": pb}).json()
    assert a["phase"] == "battle"
    assert [m["slug"] for m in a["you"]["team"][0]["moves"]] == ["thunder-shock", "tackle"]
    assert [m["slug"] for m in b["you"]["team"][0]["moves"]] == ["tackle", "thunderbolt"]
