"""대회 우승 보상: 결승 3마리를 남기고, 우승자가 고른 기술을 처음 쓸 때 시네마틱 연출."""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

USERS = ["u%d@x" % i for i in range(8)]


def _mon(name):
    return {
        "name": name,
        "id": 25,
        "level": 50,
        "nature": "hardy",
        "types": ["electric"],
        "moves": [{"slug": "tackle", "name": "몸통박치기"}, {"slug": "thunderbolt", "name": "10만볼트"}],
        "uid": "k-" + name,
    }


TEAM = [_mon("M%d" % i) for i in range(6)]


@pytest.fixture()
def env(app_main: ModuleType, monkeypatch):
    pkg = app_main.__name__.rsplit(".", 1)[0]
    store = importlib.import_module(pkg + ".store")
    records = importlib.import_module(pkg + ".records")
    tour = importlib.import_module(pkg + ".tournament")
    monkeypatch.setattr(store, "_backend", None)
    monkeypatch.setattr(app_main, "_uid", lambda req: req.headers.get("x-user", ""))
    monkeypatch.setattr(records, "ratings", lambda: ({u: 1400 - 50 * i for i, u in enumerate(USERS)}, {}))
    records._invalidate()
    monkeypatch.setattr(tour, "_shuffle", lambda xs: None)  # 무작위 대진 대신 들어온 순서대로
    return TestClient(app_main.app, raise_server_exceptions=True), store, records, tour


def _win_tournament(c, tour):
    """레이팅 높은 쪽이 다 이긴다. 결승은 둘 다 3마리를 고른 뒤 진 쪽이 나간다."""
    for i, u in enumerate(USERS):
        c.post("/api/tour/join", json={"name": "선수%d" % i}, headers={"x-user": u})
    for _ in range(3):
        rnd = tour.current()["rounds"][-1]
        for m in list(rnd["matches"]):
            h = lambda u: {"x-user": u}  # noqa: E731
            pa = c.post("/api/join", json={"code": m["code"], "name": "a", "team": TEAM}, headers=h(m["a"])).json()
            pb = c.post("/api/join", json={"code": m["code"], "name": "b", "team": TEAM}, headers=h(m["b"])).json()
            if rnd["name"] == "결승":
                for pid in (pa["pid"], pb["pid"]):
                    c.post("/api/choose", json={"code": m["code"], "pid": pid, "picks": [3, 1, 5]})
            c.post("/api/leave", json={"code": m["code"], "pid": pb["pid"]})
    assert tour.current()["phase"] == "done"


def test_winner_gets_final_three_and_picks_once(env):
    c, store, records, tour = env
    _win_tournament(c, tour)
    cups = c.get("/api/tour", headers={"x-user": USERS[0]}).json()["cups"]
    assert len(cups) == 1 and cups[0]["mon"] is None
    assert [m["key"] for m in cups[0]["mons"]] == ["k-M3", "k-M1", "k-M5"]  # 결승에서 고른 3마리
    assert c.get("/api/tour", headers={"x-user": USERS[4]}).json()["cups"] == []  # 준우승은 없음

    cid = cups[0]["id"]
    bad = c.post("/api/tour/cine", json={"id": cid, "mon": "k-M0", "slug": "tackle"}, headers={"x-user": USERS[0]})
    assert bad.status_code == 400  # 결승에 안 나간 포켓몬
    bad = c.post("/api/tour/cine", json={"id": cid, "mon": "k-M3", "slug": "surf"}, headers={"x-user": USERS[0]})
    assert bad.status_code == 400  # 그때 안 든 기술
    other = c.post("/api/tour/cine", json={"id": cid, "mon": "k-M3", "slug": "tackle"}, headers={"x-user": USERS[1]})
    assert other.status_code == 400  # 남의 우승 기록
    ok = c.post("/api/tour/cine", json={"id": cid, "mon": "k-M3", "slug": "thunderbolt"}, headers={"x-user": USERS[0]})
    assert ok.status_code == 200 and ok.json()["cups"][0]["slug"] == "thunderbolt"
    again = c.post("/api/tour/cine", json={"id": cid, "mon": "k-M1", "slug": "tackle"}, headers={"x-user": USERS[0]})
    assert again.status_code == 400  # 한 번만
    assert records.cinematics(USERS[0]) == {"k-M3": {"thunderbolt": cups[0]["label"]}}


def test_cinematic_plays_once_on_first_use(env):
    c, store, records, tour = env
    _win_tournament(c, tour)
    cid = records.champions(USERS[0])[0]["id"]
    records.pick_champion(USERS[0], cid, "k-M3", "thunderbolt")

    code = c.post("/api/create", json={}).json()["code"]
    fake = dict(TEAM[3], cine={"k-M3": {"thunderbolt": "x"}})  # 화면이 보낸 cine 는 버린다
    pa = c.post(
        "/api/join", json={"code": code, "name": "a", "team": [fake, *TEAM[:5]]}, headers={"x-user": USERS[0]}
    ).json()
    pb = c.post(
        "/api/join", json={"code": code, "name": "b", "team": [fake, *TEAM[:5]]}, headers={"x-user": USERS[1]}
    ).json()
    for p in (pa, pb):
        c.post("/api/choose", json={"code": code, "pid": p["pid"], "picks": [0, 1, 2]})
    room = store.load(code)
    assert room.players[1]["team"][0]["cine"] == {}
    room.act(1)["hp"] = 999
    for _ in range(2):
        room._use_move(0, 1)
    room._use_move(0, 0)
    cine = [e["fx"]["cine"] for e in room.log if (e.get("fx") or {}).get("cine")]
    assert len(cine) == 1
    assert cine[0]["move"] == "10만볼트" and cine[0]["id"] == 25 and cine[0]["label"].startswith("대회 우승")


def test_admin_can_turn_cinematics_off(env):
    c, store, records, tour = env
    _win_tournament(c, tour)
    cid = records.champions(USERS[0])[0]["id"]
    h0 = {"x-user": USERS[0]}
    assert c.get("/api/tour", headers=h0).json()["features"]["cine"] is True
    # 관리자가 아니면 못 바꾼다
    assert c.post("/api/admin/feature", json={"name": "cine", "on": False}, headers=h0).status_code == 403
    records.backend().set_flag("admins", "boss@x")
    records._invalidate()
    boss = {"x-user": "boss@x"}
    assert c.get("/api/tour", headers=boss).json()["admin"] is True
    assert c.get("/api/tour", headers=h0).json()["admin"] is False
    r = c.post("/api/admin/feature", json={"name": "cine", "on": False}, headers=boss)
    assert r.status_code == 200 and r.json()["features"]["cine"] is False
    s = c.get("/api/tour", headers=h0).json()
    assert s["cups"] == [] and s["features"]["cine"] is False
    bad = c.post("/api/tour/cine", json={"id": cid, "mon": "k-M3", "slug": "tackle"}, headers=h0)
    assert bad.status_code == 400
    # 꺼져 있으면 대전에 연출을 붙이지 않는다 (기록은 그대로)
    records.pick_champion(USERS[0], cid, "k-M3", "thunderbolt")
    code = c.post("/api/create", json={}).json()["code"]
    c.post("/api/join", json={"code": code, "name": "a", "team": TEAM}, headers=h0)
    assert all(m["cine"] == {} for m in store.load(code).players[0]["roster"])
    # 다시 켜면 우승 보상이 보인다
    c.post("/api/admin/feature", json={"name": "cine", "on": True}, headers=boss)
    assert c.get("/api/tour", headers=h0).json()["cups"][0]["slug"] == "thunderbolt"
    assert c.post("/api/admin/feature", json={"name": "nope", "on": True}, headers=boss).status_code == 400


def test_pogo_switch_defaults_on(env):
    c, _, records, _ = env
    assert c.get("/api/tour", headers={"x-user": "a@x"}).json()["features"] == {"cine": True, "pogo": True}
    records.backend().set_flag("admins", "boss@x")
    records._invalidate()
    r = c.post("/api/admin/feature", json={"name": "pogo", "on": False}, headers={"x-user": "boss@x"})
    assert r.json()["features"] == {"cine": True, "pogo": False}


def test_last_champion_cannot_bring_final_three_next_time(env):
    c, store, records, tour = env
    _win_tournament(c, tour)  # u0 이 결승에서 M3, M1, M5 로 우승
    assert c.get("/api/tour", headers={"x-user": USERS[0]}).json()["banned"] == ["M3", "M1", "M5"]
    assert c.get("/api/tour", headers={"x-user": USERS[4]}).json()["banned"] == []
    for i, u in enumerate(USERS):
        c.post("/api/tour/join", json={"name": "선수%d" % i}, headers={"x-user": u})
    t = tour.current()
    assert t["phase"] == "running" and [b["key"] for b in t["bans"][USERS[0]]] == ["k-M3", "k-M1", "k-M5"]
    m = next(m for m in t["rounds"][0]["matches"] if USERS[0] in (m["a"], m["b"]))
    bad = c.post("/api/join", json={"code": m["code"], "name": "a", "team": TEAM}, headers={"x-user": USERS[0]})
    assert bad.status_code == 400 and "M1, M3, M5" in bad.json()["error"]
    ok_team = [
        TEAM[0],
        TEAM[2],
        TEAM[4],
        dict(TEAM[0], uid="k-X1"),
        dict(TEAM[0], uid="k-X2"),
        dict(TEAM[0], uid="k-X3"),
    ]
    ok = c.post("/api/join", json={"code": m["code"], "name": "a", "team": ok_team}, headers={"x-user": USERS[0]})
    assert ok.status_code == 200
    # 상대는 같은 포켓몬이어도 상관없다
    opp = m["b"] if m["a"] == USERS[0] else m["a"]
    assert (
        c.post("/api/join", json={"code": m["code"], "name": "b", "team": TEAM}, headers={"x-user": opp}).status_code
        == 200
    )


def test_ban_lasts_one_tournament_only(env):
    c, _, records, tour = env
    _win_tournament(c, tour)
    # 다음 대회에서 u0 이 우승하지 못하면 (준우승) 그다음 대회에는 금지가 없다
    records.add_tour_results([{"tid": "next", "uid": USERS[0], "place": 2, "rating": 1000, "wins": 2}])
    records._invalidate()
    assert records.tour_ban(USERS[0]) == []
