"""특수 기술: 씨뿌리기·묶기·모으는 기술·반격·미래예지·도발·대타·교체 기술·압정·멸망의노래 등"""

from __future__ import annotations

import importlib
import json
import random
from pathlib import Path
from types import ModuleType

import pytest
from fastapi.testclient import TestClient

APP = Path(__file__).resolve().parent.parent / "app"


def _mon(name, types=("normal",), gender="male"):
    return {
        "name": name,
        "id": 25,
        "level": 50,
        "nature": "hardy",
        "types": list(types),
        "gender": gender,
        "baseStats": {"hp": 100, "atk": 80, "def": 80, "spa": 80, "spd": 80, "spe": 80},
        "moves": [{"slug": "tackle", "name": "몸통박치기"}],
        "uid": "uid-" + name,
    }


@pytest.fixture()
def env(app_main: ModuleType, monkeypatch):
    pkg = app_main.__name__.rsplit(".", 1)[0]
    store = importlib.import_module(pkg + ".store")
    engine = importlib.import_module(pkg + ".engine")
    monkeypatch.setattr(store, "_backend", None)
    monkeypatch.setattr(app_main, "_uid", lambda req: req.headers.get("x-user", ""))
    c = TestClient(app_main.app, raise_server_exceptions=True)

    def make(teams=None):
        code = c.post("/api/create", json={}).json()["code"]
        pids = []
        for i, p in enumerate(("A", "B")):
            team = (teams or {}).get(i) or [_mon(p + str(k)) for k in range(3)]
            r = c.post("/api/join", json={"code": code, "name": p, "team": team}, headers={"x-user": p + "@x"})
            pids.append(r.json()["pid"])
        for pid in pids:
            assert c.post("/api/choose", json={"code": code, "pid": pid, "picks": [0, 1, 2]}).status_code == 200
        return store.load(code), pids

    return engine, make


def _set(room, seat, *slugs):
    m = room.act(seat)
    m["moves"] = [{"slug": s, "name": s, "pp": 10, "maxpp": 10} for s in slugs]


def _turn(room, pids, a=0, b=0):
    for seat, idx in ((0, a), (1, b)):
        if room.need(seat) == "move":
            room.action(pids[seat], "move", idx)


def _log(room):
    return " / ".join(e["t"] for e in room.log)


@pytest.fixture()
def sure(env, monkeypatch):
    engine, _ = env
    monkeypatch.setattr(engine.random, "random", lambda: 0.5)
    monkeypatch.setattr(engine.random, "randint", lambda a, b: b)
    return env


def test_leech_seed_drains_and_heals(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "leech-seed")
    _set(room, 1, "splash")
    room.act(0)["hp"] -= 50
    hp0, hp1 = room.act(0)["hp"], room.act(1)["hp"]
    _turn(room, pids)
    mx = room.act(1)["stats"]["hp"]
    assert room.act(1)["hp"] == hp1 - mx // 8
    assert room.act(0)["hp"] == hp0 + mx // 8
    assert "아무 일도 일어나지 않았다" in _log(room)


def test_trap_blocks_switch_and_hurts(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "fire-spin")
    _set(room, 1, "splash")
    _turn(room, pids)
    assert room.act(1)["vol"]["trap"]
    with pytest.raises(ValueError, match="묶여"):
        room.action(pids[1], "switch", 1)


def test_two_turn_move_charges_then_hits_without_choosing(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "dig")
    _set(room, 1, "tackle")
    hp1 = room.act(1)["hp"]
    _turn(room, pids)
    assert room.act(1)["hp"] == hp1  # 모으는 턴
    assert "땅으로 파고들었다" in _log(room) and "맞지 않았다" in _log(room)  # 숨은 동안 몸통박치기는 빗나감
    assert room.need(0) == "wait"  # 다음 턴은 고르지 않아도 이어서 공격
    room.action(pids[1], "move", 0)
    assert room.act(1)["hp"] < hp1
    assert room.need(0) == "move"


def test_counter_returns_double_physical(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "counter")
    _set(room, 1, "tackle")
    _turn(room, pids)
    a, b = room.act(0), room.act(1)
    taken = a["stats"]["hp"] - a["hp"]
    assert taken > 0 and b["stats"]["hp"] - b["hp"] == 2 * taken


def test_future_sight_hits_two_turns_later(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "future-sight", "splash")
    _set(room, 1, "splash")
    hp1 = room.act(1)["hp"]
    _turn(room, pids, 0, 0)
    _turn(room, pids, 1, 0)
    assert room.act(1)["hp"] == hp1
    _turn(room, pids, 1, 0)
    assert room.act(1)["hp"] < hp1


def test_taunt_blocks_status_moves(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "taunt")
    _set(room, 1, "swords-dance")
    room.act(0)["stats"]["spe"] = 999
    _turn(room, pids)
    assert room.act(1)["stages"]["atk"] == 0 and "도발당해서" in _log(room)


def test_substitute_takes_the_hit(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "substitute")
    _set(room, 1, "tackle")
    room.act(0)["stats"]["spe"] = 999
    _turn(room, pids)
    a = room.act(0)
    assert a["hp"] == a["stats"]["hp"] - a["stats"]["hp"] // 4  # 대타 값만 줄고 본체는 그대로
    assert "대타가" in _log(room)


def test_baton_pass_asks_for_switch_and_passes_boosts(sure):
    _, make = sure
    room, pids = make()
    room.act(0)["stages"]["atk"] = 2
    _set(room, 0, "baton-pass")
    _set(room, 1, "splash")
    _turn(room, pids)
    assert room.need(0) == "switch"
    room.action(pids[0], "switch", 2)
    assert room.players[0]["active"] == 2 and room.act(0)["stages"]["atk"] == 2


def test_roar_forces_switch_and_spikes_hurt(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "spikes", "roar")
    _set(room, 1, "splash")
    _turn(room, pids, 0, 0)
    before = room.players[1]["active"]
    _turn(room, pids, 1, 0)
    t = room.act(1)
    assert room.players[1]["active"] != before and t["hp"] == t["stats"]["hp"] - t["stats"]["hp"] * 2 // 16


def test_perish_song_faints_after_three_turns(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "perish-song", "splash")
    _set(room, 1, "splash")
    _turn(room, pids, 0, 0)
    for _ in range(3):
        _turn(room, pids, 1, 0)
    assert room.act(0)["hp"] == 0 or room.players[0]["active"] != 0 or room.phase == "ended"
    assert "멸망 카운트가 0" in _log(room)


def test_weather_and_doubles_moves_say_why(sure):
    _, make = sure
    room, pids = make()
    _set(room, 0, "rain-dance")
    _set(room, 1, "helping-hand")
    _turn(room, pids)
    assert "날씨가 없어서" in _log(room) and "더블 배틀" in _log(room)


def test_reflect_halves_physical(sure, monkeypatch):
    engine, make = sure
    monkeypatch.setattr(engine.random, "uniform", lambda a, b: 1.0)
    room, pids = make()
    u, t = room.act(1), room.act(0)
    d = engine.move_data("tackle")
    plain, _ = room._damage(u, t, d, 40, "normal", 1.0)
    room.side(0)["reflect"] = 5
    halved, _ = room._damage(u, t, d, 40, "normal", 1.0)
    assert halved == int(plain * 0.5) or abs(halved - plain / 2) <= 1


def test_weight_moves(sure):
    engine, make = sure
    room, _ = make()
    u, t = room.act(0), room.act(1)
    t["id"] = 143  # 잠만보 460kg
    mv = {"slug": "low-kick", "name": "x"}
    assert room.power_of(0, mv, engine.move_data("low-kick"), 1.0) == 120
    u["id"], t["id"] = 143, 25  # 460kg vs 6kg
    assert room.power_of(0, {"slug": "heavy-slam", "name": "x"}, engine.move_data("heavy-slam"), 1.0) == 120


def _learnable():
    ls = json.loads((APP / "learnsets.json").read_text(encoding="utf-8"))
    out = set()
    for v in ls["mons"].values():
        out |= {it.split(":")[0] for it in v.split()}
    return sorted(out)


@pytest.mark.parametrize("seed", range(40))
def test_random_battles_do_not_crash(env, seed):
    """배울 수 있는 모든 기술을 섞어서 무작위로 대전해도 에러 없이 끝까지 간다"""
    engine, make = env
    rng = random.Random(seed)
    pool = _learnable()
    types = ["normal", "fire", "water", "grass", "ghost", "flying", "electric", "poison", "steel", "dark"]
    teams = {
        i: [_mon("P%d%d" % (i, k), (rng.choice(types),), rng.choice(["male", "female"])) for k in range(3)]
        for i in (0, 1)
    }
    room, pids = make(teams)
    for p in room.players:
        for m in p["team"]:
            m["moves"] = [{"slug": s, "name": s, "pp": 5, "maxpp": 5} for s in rng.sample(pool, 4)]
    for _ in range(80):
        if room.phase != "battle":
            break
        for seat in (0, 1):
            need = room.need(seat)
            if need == "switch":
                opts = room.bench(seat)
                room.action(pids[seat], "switch", rng.choice(opts))
            elif need == "move":
                moves = engine.F(room.act(seat), "moves")
                usable = [i for i, mv in enumerate(moves) if mv["pp"] > 0]
                try:
                    room.action(pids[seat], "move", rng.choice(usable) if usable else -1)
                except ValueError:
                    pass
    assert room.turn > 1


def test_every_learnable_move_does_something(env):
    """배울 수 있는 기술 중에 '아직 구현되지 않았어요' 로 끝나는 기술이 없다"""
    _, make = env
    bad = []
    for slug in _learnable():
        room, pids = make()
        _set(room, 0, slug)
        _set(room, 1, "splash")
        if slug in ("nightmare", "sleep-talk", "snore", "psycho-shift"):
            for s in (0, 1):
                room.act(s)["status"], room.act(s)["stTurns"] = "slp", 5
        _turn(room, pids)
        if "아직 구현되지" in _log(room):
            bad.append(slug)
    assert bad == []
