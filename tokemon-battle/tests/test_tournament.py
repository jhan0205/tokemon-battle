"""대회: 8명이 모이면 시작, 무작위 대진, 경기·순위 기록. (테스트는 섞지 않아 들어온 순서대로 붙는다)"""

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
        "types": ["electric"],
        "moves": [{"slug": "tackle", "name": "x"}],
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
    # 레이팅: u0 이 가장 높고 u7 이 가장 낮다
    monkeypatch.setattr(records, "ratings", lambda: ({u: 1400 - 50 * i for i, u in enumerate(USERS)}, {}))
    records._invalidate()
    monkeypatch.setattr(tour, "_shuffle", lambda xs: None)  # 무작위 대진 대신 들어온 순서대로
    return TestClient(app_main.app, raise_server_exceptions=True), store, records, tour


def _join_all(c, n=8):
    r = None
    for i, u in enumerate(USERS[:n]):
        r = c.post("/api/tour/join", json={"name": "선수%d" % i}, headers={"x-user": u})
        assert r.status_code == 200, r.text
    return r.json()["tour"]


def _cur(tour):
    return tour.current()


def _play(c, store, code, a, b, winner):
    """두 선수가 들어오고, 진 쪽이 팀 공개에서 나가 기권패"""
    pa = c.post("/api/join", json={"code": code, "name": "a", "team": TEAM}, headers={"x-user": a}).json()["pid"]
    pb = c.post("/api/join", json={"code": code, "name": "b", "team": TEAM}, headers={"x-user": b}).json()["pid"]
    loser_pid = pb if winner == a else pa
    c.post("/api/leave", json={"code": code, "pid": loser_pid})


def test_starts_only_with_eight(env):
    c, _, _, tour = env
    t = _join_all(c, 7)
    assert t["phase"] == "open" and len(t["players"]) == 7
    t = c.post("/api/tour/join", json={"name": "선수7"}, headers={"x-user": USERS[7]}).json()["tour"]
    assert t["phase"] == "running" and t["rounds"][0]["name"] == "8강"
    pairs = [(m["a"], m["b"]) for m in t["rounds"][0]["matches"]]
    assert pairs == [(0, 1), (2, 3), (4, 5), (6, 7)]  # 섞지 않으면 들어온 순서대로 옆 사람끼리
    assert all(m["code"] for m in t["rounds"][0]["matches"])
    assert "@" not in str(t)  # 아이디(이메일)는 화면에 보내지 않는다
    r = c.post("/api/tour/join", json={"name": "늦음"}, headers={"x-user": "late@x"})
    assert r.status_code == 400


def test_leave_while_open_and_not_after_start(env):
    c, _, _, _ = env
    _join_all(c, 3)
    t = c.post("/api/tour/leave", headers={"x-user": USERS[1]}).json()["tour"]
    assert [p["name"] for p in t["players"]] == ["선수0", "선수2"]
    for i, u in enumerate(USERS):
        c.post("/api/tour/join", json={"name": "선수%d" % i}, headers={"x-user": u})
    assert c.post("/api/tour/leave", headers={"x-user": USERS[0]}).status_code == 400


def test_only_the_two_players_can_join_a_match_room(env):
    c, _, _, tour = env
    _join_all(c)
    m = _cur(tour)["rounds"][0]["matches"][0]
    bad = c.post("/api/join", json={"code": m["code"], "name": "x", "team": TEAM}, headers={"x-user": USERS[5]})
    assert bad.status_code == 400
    ok = c.post("/api/join", json={"code": m["code"], "name": "x", "team": TEAM}, headers={"x-user": m["a"]})
    assert ok.status_code == 200
    again = c.post("/api/join", json={"code": m["code"], "name": "x", "team": TEAM}, headers={"x-user": m["a"]})
    assert again.status_code == 400
    assert m["code"] not in [r["code"] for r in c.get("/api/rooms").json()["rooms"]]  # 일반 방 목록에 안 나온다


def test_full_tournament_records_places(env):
    c, store, records, tour = env
    _join_all(c)
    for rnd in ("8강", "준결승", "결승"):
        t = _cur(tour)
        assert t["rounds"][-1]["name"] == rnd
        for m in list(t["rounds"][-1]["matches"]):
            _play(c, store, m["code"], m["a"], m["b"], winner=m["a"])  # 레이팅 높은 쪽이 이긴다
    t = _cur(tour)
    assert t["phase"] == "done"
    # 준결승은 u0-u2, u4-u6 (남은 사람끼리 다시 짝), 결승은 u0-u4
    assert t["places"][USERS[0]] == 1 and t["places"][USERS[4]] == 2
    assert {t["places"][u] for u in (USERS[2], USERS[6])} == {3}
    assert {t["places"][u] for u in (USERS[1], USERS[3], USERS[5], USERS[7])} == {5}
    s = c.get("/api/tour", headers={"x-user": USERS[0]}).json()
    assert s["me"] == {"played": 1, "won": 1, "best": 1, "wins": 3}
    assert [x["place"] for x in s["recent"][0]["top"]] == [1, 2, 3, 3]
    assert s["champions"][0] == {"name": "a", "n": 1, "me": True}  # 마지막으로 쓴 트레이너 이름
    # 끝난 뒤에 참가하면 새 대회가 열린다
    t2 = c.post("/api/tour/join", json={"name": "다시"}, headers={"x-user": USERS[0]}).json()["tour"]
    assert t2["phase"] == "open" and len(t2["players"]) == 1


def test_no_show_gives_bye_to_the_one_who_came(env, monkeypatch):
    c, store, _, tour = env
    _join_all(c)
    m = _cur(tour)["rounds"][0]["matches"][1]
    c.post("/api/join", json={"code": m["code"], "name": "b", "team": TEAM}, headers={"x-user": m["b"]})
    monkeypatch.setattr(tour, "NO_SHOW", 0)
    c.get("/api/tour", headers={"x-user": USERS[0]})
    done = _cur(tour)["rounds"][0]["matches"][1]
    assert done["winner"] == m["b"] and done["reason"] == "noshow"
    assert store.load(m["code"]) is None
    # 둘 다 안 오면 레이팅 높은 쪽
    other = _cur(tour)["rounds"][0]["matches"][2]
    assert other["winner"] == other["a"] and other["reason"] == "noshow"


def test_draw_opens_a_rematch_room(env):
    c, store, _, tour = env
    _join_all(c)
    m = _cur(tour)["rounds"][0]["matches"][0]
    room = store.load(m["code"])

    class Fake:
        code, winner, tour, players = m["code"], "draw", room.tour, []

    tour.report(Fake)
    m2 = _cur(tour)["rounds"][0]["matches"][0]
    assert m2["winner"] is None and m2["games"] == 2 and m2["code"] != m["code"]
    assert store.load(m2["code"]).allowed == [m["a"], m["b"]]


def test_leaving_a_waiting_match_room_keeps_it(env):
    c, store, _, tour = env
    _join_all(c)
    m = _cur(tour)["rounds"][0]["matches"][0]
    pid = c.post("/api/join", json={"code": m["code"], "name": "a", "team": TEAM}, headers={"x-user": m["a"]}).json()[
        "pid"
    ]
    c.post("/api/leave", json={"code": m["code"], "pid": pid})
    room = store.load(m["code"])
    assert room is not None and room.players == []
    assert _cur(tour)["rounds"][0]["matches"][0]["code"] == m["code"]


def test_my_match_is_shown_to_me(env):
    c, _, _, tour = env
    _join_all(c)
    v = c.get("/api/tour", headers={"x-user": USERS[3]}).json()["tour"]
    assert v["me"] == 3 and v["mine"]["opp"] == 2 and v["mine"]["round"] == "8강" and v["mine"]["code"]
    assert c.get("/api/tour", headers={"x-user": "watcher@x"}).json()["tour"]["mine"] is None


def test_pairings_are_random(env):
    """실제로는 라운드마다 무작위로 섞는다: 레이팅 순 대진이 고정되지 않는다."""
    _, _, _, tour = env
    tour._shuffle = tour.random.shuffle  # env 가 끈 섞기를 다시 켠다 (monkeypatch 가 끝나면 되돌린다)
    seen = {tuple(tour.pairings(list("abcdefgh"))) for _ in range(50)}
    assert len(seen) > 1
    assert all(sorted(x for p in s for x in p) == list("abcdefgh") for s in seen)
