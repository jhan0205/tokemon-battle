"""대회(토너먼트) - 정원(8명 또는 16명)이 모이면 시작하는 단판 토너먼트 (16강 -> 8강 -> 준결승 -> 결승).

- 정원은 새 대회를 여는 첫 참가자가 고른다 (SIZES). 모집 중에는 바꿀 수 없다.

- 한 번에 대회 하나. 진행 상태는 Redis(store) 에 JSON 하나로 두고, 대회 락을 잡고 고친다.
- 매칭: 라운드마다 남은 사람을 레이팅(대회 시작 때 값) 순으로 세워 옆 사람끼리 붙인다.
- 경기마다 서버가 방을 만들고, 그 두 사람만 들어올 수 있다 (room.allowed). 관전은 누구나.
- 경기 방은 보통 대전과 같다 (6마리 중 3마리). 끝나면 일반 대전처럼 전적·레이팅에도 남는다.
- 방이 열리고 NO_SHOW 초 안에 안 들어오면: 온 사람 부전승, 둘 다 안 오면 레이팅 높은 쪽이 올라간다.
- 무승부면 같은 두 사람이 새 방에서 다시 한다.
- 순위: 우승 1, 준우승 2, 준결승 탈락 3(공동), 8강 탈락 5(공동), 16강 탈락 9(공동). 경기·순위는 records 로 남긴다.
- 직전 대회 우승자는 그 결승 3마리를 이번 대회에 데려올 수 없다 (대회 시작 때 정해 경기 방에 붙인다, room.bans).
- 우승 보상: 결승에서 고른 3마리(기술 포함)를 남기고, 우승자가 그중 한 마리의 기술 하나를 우승 기술로 고른다.
  그 포켓몬이 그 기술을 대전에서 처음 쓸 때 시네마틱 연출이 나온다 (records.cinematics).
"""

from __future__ import annotations

import json
import secrets
import time

from loguru import logger

from . import engine, records, store

SIZE = 8  # 기본 정원
SIZES = (8, 16)
NO_SHOW = 180  # 경기 방이 열리고 이 시간(초) 안에 안 들어오면 부전승
TOUR_TTL = 12 * 3600
ROUND_NAMES = {16: "16강", 8: "8강", 4: "준결승", 2: "결승"}
CUR_KEY = store.PREFIX + "tour:cur"
LOCK = store.PREFIX + "lock:tour"
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _key(tid: str) -> str:
    return store.PREFIX + "tour:" + tid


def _load(tid: str | None) -> dict | None:
    raw = store.backend().get(_key(tid)) if tid else None
    return json.loads(raw) if raw else None


def _save(t: dict) -> None:
    b = store.backend()
    b.set(_key(t["id"]), json.dumps(t, ensure_ascii=False).encode(), TOUR_TTL)
    b.set(CUR_KEY, t["id"].encode(), TOUR_TTL)


def current() -> dict | None:
    raw = store.backend().get(CUR_KEY)
    return _load(raw.decode() if isinstance(raw, bytes) else raw)


def round_name(n_players: int) -> str:
    return ROUND_NAMES.get(n_players, "%d강" % n_players)


# ----------------------------------------------------------------------------
# 참가
# ----------------------------------------------------------------------------
def size_of(t: dict) -> int:
    return int(t.get("size") or SIZE)


def join(uid: str, name: str, size: int | None = None) -> dict:
    """참가. 열린 대회가 없으면 새로 연다 (정원 size 는 이때만 쓴다)."""
    if not uid:
        raise ValueError("로그인해야 대회에 나갈 수 있어요.")
    with store.backend().lock(LOCK):
        t = current()
        if t is None or t["phase"] == "done":
            size = size if size in SIZES else SIZE
            t = {
                "id": secrets.token_hex(4),
                "phase": "open",
                "created": time.time(),
                "players": [],
                "rounds": [],
                "size": size,
            }
        if t["phase"] != "open":
            raise ValueError("대회가 이미 진행 중이에요. 끝나면 다음 대회에 참가해 주세요.")
        name = (str(name or "").strip() or "트레이너")[:12]
        p = next((p for p in t["players"] if p["uid"] == uid), None)
        if p:
            p["name"] = name
        else:
            t["players"].append({"uid": uid, "name": name, "rating": records.START_RATING})
        if len(t["players"]) >= size_of(t):
            _start(t)
        _save(t)
        return t


def leave(uid: str) -> dict | None:
    with store.backend().lock(LOCK):
        t = current()
        if t is None or t["phase"] != "open":
            raise ValueError("시작한 대회에서는 빠질 수 없어요. 경기에 나가지 않으면 부전패가 돼요.")
        t["players"] = [p for p in t["players"] if p["uid"] != uid]
        _save(t)
        return t


# ----------------------------------------------------------------------------
# 진행
# ----------------------------------------------------------------------------
def _start(t: dict) -> None:
    try:
        cur = records.ratings()[0]
    except Exception as e:  # noqa: BLE001
        logger.warning("tokemon-battle: 대회 레이팅을 못 읽어 1000점으로 시작: {}", e)
        cur = {}
    for p in t["players"]:
        p["rating"] = int(cur.get(p["uid"], records.START_RATING))
    t["bans"] = {}
    for p in t["players"]:
        try:
            ban = records.tour_ban(p["uid"], t["id"])
        except Exception as e:  # noqa: BLE001
            logger.warning("tokemon-battle: 지난 우승 포켓몬 조회 실패 {}: {}", p["uid"], e)
            ban = []
        if ban:
            t["bans"][p["uid"]] = ban
    t["phase"], t["started"] = "running", time.time()
    _next_round(t, [p["uid"] for p in t["players"]])


def pairings(uids: list[str], rating: dict[str, int]) -> list[tuple[str, str]]:
    """레이팅 높은 순으로 세워 옆 사람끼리 (1-2, 3-4, ...). 같은 점수면 먼저 들어온 순."""
    order = sorted(uids, key=lambda u: (-rating.get(u, 0), uids.index(u)))
    return [(order[i], order[i + 1]) for i in range(0, len(order) - 1, 2)]


def _next_round(t: dict, uids: list[str]) -> None:
    rating = {p["uid"]: p["rating"] for p in t["players"]}
    matches = [
        {"a": a, "b": b, "code": "", "opened": 0, "winner": None, "reason": "", "games": 0}
        for a, b in pairings(uids, rating)
    ]
    t["rounds"].append({"name": round_name(len(uids)), "matches": matches})
    for m in matches:
        _open_room(t, m)


def _name(t: dict, uid: str) -> str:
    return next((p["name"] for p in t["players"] if p["uid"] == uid), "트레이너")


def _open_room(t: dict, m: dict) -> None:
    """이 경기용 방을 새로 연다 (처음, 재경기, 방이 사라졌을 때)."""
    for _ in range(20):
        code = "".join(secrets.choice(CODE_CHARS) for _ in range(4))
        if store.reserve(code):
            break
    else:
        raise RuntimeError("대회 방 코드를 만들지 못했어요")
    with store.lock(code):
        room = engine.Room(code, 3)
        room.tour = {"id": t["id"], "round": len(t["rounds"]), "name": t["rounds"][-1]["name"]}
        room.allowed = [m["a"], m["b"]]
        room.tour_names = [_name(t, m["a"]), _name(t, m["b"])]
        room.bans = {u: t.get("bans", {})[u] for u in (m["a"], m["b"]) if u in t.get("bans", {})}
        store.save(room)
    m["code"], m["opened"], m["games"] = code, time.time(), m["games"] + 1


def champ_mons(room, seat: int) -> list[dict]:
    """결승을 이긴 쪽이 고른 3마리 (못 골랐으면 데려온 포켓몬 앞쪽). 기술은 그 경기 때 든 것."""
    p = room.players[seat]
    mons = p.get("team") or p.get("roster") or []
    return [
        {
            "key": m.get("key", ""),
            "id": m.get("id"),
            "name": m.get("name", ""),
            "shiny": bool(m.get("shiny")),
            "types": m.get("types", []),
            "moves": [{"slug": mv["slug"], "name": mv["name"]} for mv in m.get("moves", [])],
        }
        for m in mons[: engine.BATTLE_SIZE]
        if m.get("key")
    ]


def _won(t: dict, m: dict, room) -> None:
    """경기 방에서 승부가 났다. 결승이면 우승자의 포켓몬을 남긴다."""
    seat = room.winner
    if len(t["rounds"][-1]["matches"]) == 1:
        t["champ_mons"] = champ_mons(room, seat)
    _decide(t, m, room.players[seat].get("uid", ""), "battle")


def _decide(t: dict, m: dict, winner: str, reason: str) -> None:
    m["winner"], m["reason"] = winner, reason
    try:
        records.add_tour_match(
            {
                "tid": t["id"],
                "round": len(t["rounds"]),
                "p1": m["a"],
                "p2": m["b"],
                "winner": winner,
                "reason": reason,
                "room": m["code"],
            }
        )
    except Exception as e:  # noqa: BLE001
        logger.error("tokemon-battle: 대회 경기 저장 실패 {}: {}", t["id"], e)
    rnd = t["rounds"][-1]["matches"]
    if any(x["winner"] is None for x in rnd):
        return
    winners = [x["winner"] for x in rnd]
    if len(winners) > 1:
        _next_round(t, winners)
    else:
        _finish(t)


def _finish(t: dict) -> None:
    t["phase"], t["ended"] = "done", time.time()
    place = {}
    n = len(t["rounds"])
    for i, rnd in enumerate(t["rounds"]):
        for m in rnd["matches"]:
            loser = m["b"] if m["winner"] == m["a"] else m["a"]
            place[loser] = 2 ** (n - i - 1) + 1  # 결승 2, 준결승 3, 8강 5, 16강 9
    final = t["rounds"][-1]["matches"][0]
    place[final["winner"]] = 1
    wins = {}
    for rnd in t["rounds"]:
        for m in rnd["matches"]:
            if m["reason"] == "battle":
                wins[m["winner"]] = wins.get(m["winner"], 0) + 1
    t["places"] = place
    rows = [
        {
            "tid": t["id"],
            "uid": p["uid"],
            "place": place.get(p["uid"], size_of(t)),
            "rating": p["rating"],
            "wins": wins.get(p["uid"], 0),
        }
        for p in t["players"]
    ]
    try:
        records.add_tour_results(rows)
    except Exception as e:  # noqa: BLE001
        logger.error("tokemon-battle: 대회 순위 저장 실패 {}: {}", t["id"], e)
    try:
        records.add_champion(t["id"], final["winner"], t.get("champ_mons") or [])
    except Exception as e:  # noqa: BLE001
        logger.error("tokemon-battle: 대회 우승 포켓몬 저장 실패 {}: {}", t["id"], e)
    logger.info("tokemon-battle: 대회 {} 우승 {}", t["id"], final["winner"])


def _find(t: dict, code: str) -> dict | None:
    if not t.get("rounds"):
        return None
    return next((m for m in t["rounds"][-1]["matches"] if m["code"] == code and m["winner"] is None), None)


def report(room) -> None:
    """대회 경기 방이 끝났을 때 (main._record 에서). 무승부면 재경기 방을 연다."""
    info = getattr(room, "tour", None)
    if not info:
        return
    with store.backend().lock(LOCK):
        t = _load(info["id"])
        m = t and t["phase"] == "running" and _find(t, room.code)
        if not m:
            return
        if room.winner in (None, "draw"):
            _open_room(t, m)  # 재경기
        else:
            _won(t, m, room)
        _save(t)


def tick() -> dict | None:
    """조회할 때마다: 안 온 사람 부전승, 사라진 경기 방 다시 열기, 놓친 결과 반영."""
    with store.backend().lock(LOCK):
        t = current()
        if t is None or t["phase"] != "running":
            return t
        changed = False
        now = time.time()
        rating = {p["uid"]: p["rating"] for p in t["players"]}
        for m in list(t["rounds"][-1]["matches"]):
            if m["winner"] is not None or t["phase"] != "running":
                continue
            room = store.load(m["code"])
            if room is None:  # 대기 중에 나가 방이 지워졌거나 만료
                _open_room(t, m)
                changed = True
            elif room.phase == "ended" and len(room.players) == 2:
                if room.winner in (None, "draw"):
                    _open_room(t, m)
                else:
                    _won(t, m, room)
                changed = True
            elif room.phase == "waiting" and now - m["opened"] >= NO_SHOW:
                here = [p.get("uid") for p in room.players]
                if len(here) == 1:
                    win = here[0]
                    if len(t["rounds"][-1]["matches"]) == 1:
                        t["champ_mons"] = champ_mons(room, 0)  # 결승 부전승: 데려온 포켓몬 앞 3마리
                else:
                    win = max((m["a"], m["b"]), key=lambda u: (rating.get(u, 0), u == m["a"]))
                store.delete(m["code"])
                _decide(t, m, win, "noshow")
                changed = True
        if changed:
            _save(t)
        return t


# ----------------------------------------------------------------------------
# 화면용 (아이디·이메일은 보내지 않는다)
# ----------------------------------------------------------------------------
def view(t: dict | None, uid: str) -> dict | None:
    if t is None:
        return None
    idx = {p["uid"]: i for i, p in enumerate(t["players"])}
    now = time.time()

    def match(m, live):
        out = {
            "a": idx.get(m["a"]),
            "b": idx.get(m["b"]),
            "winner": idx.get(m["winner"]) if m["winner"] else None,
            "reason": m["reason"],
            "games": m["games"],
        }
        if live and m["winner"] is None:
            out["code"] = m["code"]
            out["left"] = max(0, int(m["opened"] + NO_SHOW - now))
            room = store.load(m["code"])
            out["state"] = room.phase if room else "waiting"
            out["here"] = [idx.get(p.get("uid")) for p in room.players] if room else []
        return out

    rounds = [
        {
            "name": r["name"],
            "matches": [match(m, i == len(t["rounds"]) - 1 and t["phase"] == "running") for m in r["matches"]],
        }
        for i, r in enumerate(t.get("rounds", []))
    ]
    me = idx.get(uid)
    mine = None
    if me is not None and t["phase"] == "running":
        for m in rounds[-1]["matches"] if rounds else []:
            if m["winner"] is None and me in (m["a"], m["b"]):
                mine = {
                    "code": m["code"],
                    "round": rounds[-1]["name"],
                    "opp": m["b"] if m["a"] == me else m["a"],
                    "left": m["left"],
                }
    places = t.get("places") or {}
    return {
        "id": t["id"],
        "phase": t["phase"],
        "size": size_of(t),
        "sizes": list(SIZES),
        "players": [{"name": p["name"], "rating": p["rating"], "place": places.get(p["uid"])} for p in t["players"]],
        "rounds": rounds,
        "me": me,
        "mine": mine,
        "out": me is not None and t["phase"] == "running" and mine is None and not _waiting_next(t, uid),
        "noShow": NO_SHOW,
    }


def _waiting_next(t: dict, uid: str) -> bool:
    """이번 라운드를 이겨 다음 라운드를 기다리는 중인지"""
    return any(m["winner"] == uid for m in t["rounds"][-1]["matches"]) if t.get("rounds") else False
