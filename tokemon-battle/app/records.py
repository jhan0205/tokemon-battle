"""전적 저장 - 사내 로그인 이메일을 고정 아이디로 쓰고, 끝난 대전을 한 줄씩 남긴다.

저장소
- playdb(PLAYDB_DATABASE_ID·PLAYDB_TOKEN 설정 시): 재배포해도 남는 MySQL. 정식 저장소.
- 그 외: store 의 Redis(로컬은 메모리). playdb 를 붙이기 전까지 쓰는 임시 저장소.

playdb 테이블 (테이블 생성 API 로 한 번 만든다. README 참고)
- players(id, uid UNIQUE, name, updated_at)            uid = 로그인 이메일, name = 트레이너 이름
- matches(id, created_at, p1, p2, winner, size, turns, reason)   winner 가 NULL 이면 무승부
- events(id, created_at, uid, kind, ref)   사용량 집계용 (created_at 은 UTC)
  kind: visit(하루 한 번) / pvp·gym·training(대전 시작, ref = 방 코드)
- tour_matches(id, created_at, tid, round, p1, p2, winner, reason, room)   대회 경기 (reason: battle / noshow, created_at 은 KST)
- tour_results(id, created_at, tid, uid, place, rating, wins)              대회 최종 순위 (place 1·2·3·5·9)
- champions(id, created_at, tid, uid, mons, mon, slug, picked_at)          대회 우승: 결승에서 고른 3마리(mons, JSON)와
  우승자가 고른 우승 기술 (mon = 포켓몬 고유 id, slug = 기술). 고르기 전에는 mon·slug 가 NULL
- flags(name, value, updated_at)                                          기능 스위치 (cine = "1"/"0")와
  관리자 목록 (admins = 쉼표로 구분한 아이디). 관리자는 DB 에서 직접 넣는다
- bonds(id, uid, mon, battles, updated_at)   포켓몬별 함께 나간 대전 수 (mon = PokeTokenBar 도감 id)

승패·상대전적·레이팅·순위는 matches 만 보고 계산한다. 따로 세는 숫자가 없어서 어긋날 일이 없다.
레이팅은 Elo: 모두 1000점에서 시작, K=32, 대전 순서대로 다시 계산한다.
"""

from __future__ import annotations

import json
import threading
import time

from loguru import logger
from modules.config import get_settings

from . import store

KV_TTL = 10 * 365 * 24 * 3600
EV_STATS = ("hp", "atk", "def", "spa", "spd", "spe")
EV_MAX_STAT = 252  # 노력값: 한 능력치 최대
EV_MAX_TOTAL = 510  # 노력값: 합계 최대
CACHE_SEC = 5.0


def _kst_now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 9 * 3600))


def _use_playdb() -> bool:
    s = get_settings()
    return bool(s.playdb_database_id and s.playdb_token)


# ----------------------------------------------------------------------------
# 저장소 두 가지
# ----------------------------------------------------------------------------
class PlaydbRecords:
    def _client(self):
        from modules.clients.playdb import create_playdb_client

        return create_playdb_client()

    def add_match(self, m: dict) -> None:
        with self._client() as pdb:
            pdb.insert_row("matches", m)

    def matches(self) -> list[dict]:
        out, last = [], 0
        with self._client() as pdb:
            while True:  # 한 번에 1,000행까지라 id 순서로 나눠 받는다
                res = pdb.query(
                    "SELECT id, p1, p2, winner, reason, created_at FROM matches WHERE id > %s ORDER BY id LIMIT 1000",
                    [last],
                )
                rows = res.records
                out.extend(rows)
                if not res.truncated or not rows:
                    return out
                last = rows[-1]["id"]

    def names(self) -> dict[str, str]:
        with self._client() as pdb:
            return {r["uid"]: r["name"] for r in pdb.query("SELECT uid, name FROM players LIMIT 1000").records}

    def set_name(self, uid: str, name: str) -> None:
        with self._client() as pdb:
            n = pdb.query("UPDATE players SET name = %s, updated_at = NOW() WHERE uid = %s", [name, uid])
            if not n.affected_rows:  # 바뀐 행이 없으면 (처음이거나 같은 이름) 있는지 보고 없으면 넣는다
                exists = pdb.query("SELECT id FROM players WHERE uid = %s", [uid]).records
                if not exists:
                    pdb.insert_row("players", {"uid": uid, "name": name})

    def evs(self, uid: str) -> dict[str, dict[str, int]]:
        with self._client() as pdb:
            rows = pdb.query(
                "SELECT mon, hp, atk, def, spa, spd, spe FROM evs WHERE uid = %s LIMIT 1000", [uid]
            ).records
        return {r["mon"]: {k: int(r[k] or 0) for k in EV_STATS} for r in rows}

    def set_evs(self, uid: str, mon: str, ev: dict[str, int]) -> None:
        vals = [int(ev.get(k, 0)) for k in EV_STATS]
        with self._client() as pdb:
            n = pdb.query(
                "UPDATE evs SET hp = %s, atk = %s, def = %s, spa = %s, spd = %s, spe = %s, updated_at = NOW() "
                "WHERE uid = %s AND mon = %s",
                [*vals, uid, mon],
            )
            if (
                not n.affected_rows
                and not pdb.query("SELECT id FROM evs WHERE uid = %s AND mon = %s", [uid, mon]).records
            ):
                pdb.insert_row("evs", {"uid": uid, "mon": mon, **dict(zip(EV_STATS, vals, strict=True))})

    def badges(self, uid: str) -> dict[int, str]:
        with self._client() as pdb:
            rows = pdb.query("SELECT gym, created_at FROM badges WHERE uid = %s", [uid]).records
        return {int(r["gym"]): str(r["created_at"]) for r in rows}

    def add_badge(self, uid: str, gym: int) -> None:
        with self._client() as pdb:
            if not pdb.query("SELECT id FROM badges WHERE uid = %s AND gym = %s", [uid, gym]).records:
                pdb.insert_row("badges", {"uid": uid, "gym": gym})

    def add_event(self, row: dict) -> None:
        with self._client() as pdb:
            pdb.insert_row("events", row)

    def bonds(self, uid: str) -> dict[str, int]:
        with self._client() as pdb:
            rows = pdb.query("SELECT mon, battles FROM bonds WHERE uid = %s LIMIT 1000", [uid]).records
        return {r["mon"]: int(r["battles"] or 0) for r in rows}

    def add_bonds(self, uid: str, mons: list[str]) -> None:
        with self._client() as pdb:
            for mon in mons:
                n = pdb.query(
                    "UPDATE bonds SET battles = battles + 1, updated_at = NOW() WHERE uid = %s AND mon = %s",
                    [uid, mon],
                )
                if not n.affected_rows:
                    pdb.insert_row("bonds", {"uid": uid, "mon": mon, "battles": 1})

    def add_tour_match(self, row: dict) -> None:
        with self._client() as pdb:
            pdb.insert_row("tour_matches", dict(row, created_at=_kst_now()))

    def add_tour_results(self, rows: list[dict]) -> None:
        now = _kst_now()
        with self._client() as pdb:
            for r in rows:
                pdb.insert_row("tour_results", dict(r, created_at=now))

    def add_champion(self, row: dict) -> None:
        with self._client() as pdb:
            pdb.insert_row(
                "champions", dict(row, mons=json.dumps(row["mons"], ensure_ascii=False), created_at=_kst_now())
            )

    def champions(self, uid: str) -> list[dict]:
        with self._client() as pdb:
            rows = pdb.query(
                "SELECT id, tid, created_at, mons, mon, slug FROM champions WHERE uid = %s ORDER BY id LIMIT 200", [uid]
            ).records
        return [dict(r, created_at=str(r["created_at"]), mons=json.loads(r["mons"] or "[]")) for r in rows]

    def pick_champion(self, uid: str, cid: int, mon: str, slug: str) -> bool:
        with self._client() as pdb:
            n = pdb.query(
                "UPDATE champions SET mon = %s, slug = %s, picked_at = %s WHERE id = %s AND uid = %s AND mon IS NULL",
                [mon, slug, _kst_now(), cid, uid],
            )
        return bool(n.affected_rows)

    def flags(self) -> dict[str, str]:
        with self._client() as pdb:
            rows = pdb.query("SELECT name, value FROM flags LIMIT 100").records
        return {r["name"]: str(r["value"] or "") for r in rows}

    def set_flag(self, name: str, value: str) -> None:
        with self._client() as pdb:
            n = pdb.query("UPDATE flags SET value = %s, updated_at = %s WHERE name = %s", [value, _kst_now(), name])
            if not n.affected_rows:
                pdb.insert_row("flags", {"name": name, "value": value, "updated_at": _kst_now()})

    def tour_results(self) -> list[dict]:
        with self._client() as pdb:
            rows = pdb.query(
                "SELECT tid, uid, place, rating, wins, created_at FROM tour_results ORDER BY id DESC LIMIT 1000"
            ).records
        return [dict(r, created_at=str(r["created_at"])) for r in rows]


class KVRecords:
    """playdb 를 붙이기 전 임시 저장소. 대전 기록 전체를 JSON 하나로 둔다."""

    M_KEY = store.PREFIX + "rec:matches"
    N_KEY = store.PREFIX + "rec:names"
    B_KEY = store.PREFIX + "rec:badges"
    E_KEY = store.PREFIX + "rec:evs"
    O_KEY = store.PREFIX + "rec:bonds"

    def _get(self, key, default):
        raw = store.backend().get(key)
        return json.loads(raw) if raw else default

    def add_match(self, m: dict) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            rows = self._get(self.M_KEY, [])
            rows.append(dict(m, id=len(rows) + 1, created_at=time.strftime("%Y-%m-%d %H:%M:%S")))
            store.backend().set(self.M_KEY, json.dumps(rows, ensure_ascii=False).encode(), KV_TTL)

    def matches(self) -> list[dict]:
        return self._get(self.M_KEY, [])

    def names(self) -> dict[str, str]:
        return self._get(self.N_KEY, {})

    def set_name(self, uid: str, name: str) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            names = self._get(self.N_KEY, {})
            names[uid] = name
            store.backend().set(self.N_KEY, json.dumps(names, ensure_ascii=False).encode(), KV_TTL)

    def badges(self, uid: str) -> dict[int, str]:
        return {int(k): v for k, v in self._get(self.B_KEY, {}).get(uid, {}).items()}

    def evs(self, uid: str) -> dict[str, dict[str, int]]:
        return self._get(self.E_KEY, {}).get(uid, {})

    def set_evs(self, uid: str, mon: str, ev: dict[str, int]) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            alle = self._get(self.E_KEY, {})
            alle.setdefault(uid, {})[mon] = {k: int(ev.get(k, 0)) for k in EV_STATS}
            store.backend().set(self.E_KEY, json.dumps(alle, ensure_ascii=False).encode(), KV_TTL)

    def add_badge(self, uid: str, gym: int) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            allb = self._get(self.B_KEY, {})
            allb.setdefault(uid, {}).setdefault(str(gym), time.strftime("%Y-%m-%d %H:%M:%S"))
            store.backend().set(self.B_KEY, json.dumps(allb, ensure_ascii=False).encode(), KV_TTL)

    def add_event(self, row: dict) -> None:
        pass  # 임시 저장소에는 사용량을 남기지 않는다

    def bonds(self, uid: str) -> dict[str, int]:
        return self._get(self.O_KEY, {}).get(uid, {})

    def add_bonds(self, uid: str, mons: list[str]) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            allo = self._get(self.O_KEY, {})
            mine = allo.setdefault(uid, {})
            for mon in mons:
                mine[mon] = int(mine.get(mon, 0)) + 1
            store.backend().set(self.O_KEY, json.dumps(allo, ensure_ascii=False).encode(), KV_TTL)

    T_KEY = store.PREFIX + "rec:tour"

    def add_tour_match(self, row: dict) -> None:
        pass  # 임시 저장소에는 경기 기록을 따로 남기지 않는다 (순위만)

    def add_tour_results(self, rows: list[dict]) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            allr = self._get(self.T_KEY, [])
            now = _kst_now()
            allr = [dict(r, created_at=now) for r in rows] + allr
            store.backend().set(self.T_KEY, json.dumps(allr[:1000], ensure_ascii=False).encode(), KV_TTL)

    def tour_results(self) -> list[dict]:
        return self._get(self.T_KEY, [])

    C_KEY = store.PREFIX + "rec:champions"
    F_KEY = store.PREFIX + "rec:flags"

    def flags(self) -> dict[str, str]:
        return self._get(self.F_KEY, {})

    def set_flag(self, name: str, value: str) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            allf = self._get(self.F_KEY, {})
            allf[name] = value
            store.backend().set(self.F_KEY, json.dumps(allf, ensure_ascii=False).encode(), KV_TTL)

    def add_champion(self, row: dict) -> None:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            allc = self._get(self.C_KEY, [])
            allc.append(dict(row, id=len(allc) + 1, created_at=_kst_now(), mon=None, slug=None))
            store.backend().set(self.C_KEY, json.dumps(allc, ensure_ascii=False).encode(), KV_TTL)

    def champions(self, uid: str) -> list[dict]:
        return [r for r in self._get(self.C_KEY, []) if r["uid"] == uid]

    def pick_champion(self, uid: str, cid: int, mon: str, slug: str) -> bool:
        with store.backend().lock(store.PREFIX + "lock:rec"):
            allc = self._get(self.C_KEY, [])
            r = next((r for r in allc if r["id"] == cid and r["uid"] == uid and not r.get("mon")), None)
            if not r:
                return False
            r["mon"], r["slug"] = mon, slug
            store.backend().set(self.C_KEY, json.dumps(allc, ensure_ascii=False).encode(), KV_TTL)
            return True


def backend():
    return PlaydbRecords() if _use_playdb() else KVRecords()


def storage_name() -> str:
    return "playdb" if _use_playdb() else "임시(Redis)"


# ----------------------------------------------------------------------------
# 읽기 (짧게 캐시)
# ----------------------------------------------------------------------------
_cache: dict[str, tuple[float, object]] = {}
_cache_lock = threading.Lock()


def _cached(key, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_SEC:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[key] = (now, val)
    return val


def _invalidate():
    with _cache_lock:
        _cache.clear()


def all_matches() -> list[dict]:
    return _cached("matches", lambda: backend().matches())


def all_names() -> dict[str, str]:
    return _cached("names", lambda: backend().names())


def name_of(uid: str, fallback: str = "") -> str:
    return all_names().get(uid) or fallback or uid.split("@")[0]


# ----------------------------------------------------------------------------
# 쓰기
# ----------------------------------------------------------------------------
def set_name(uid: str, name: str) -> None:
    name = (name or "").strip()[:12]
    if not uid or not name or all_names().get(uid) == name:
        return
    backend().set_name(uid, name)
    _invalidate()


def record_match(p1: str, p2: str, winner: str | None, size: int, turns: int, reason: str) -> bool:
    """끝난 대전 한 판을 남긴다. 같은 계정끼리 한 대전은 남기지 않는다."""
    if not p1 or not p2 or p1 == p2:
        return False
    backend().add_match(
        {"p1": p1, "p2": p2, "winner": winner, "size": int(size), "turns": int(turns), "reason": reason[:12]}
    )
    _invalidate()
    logger.info("tokemon-battle: 전적 기록 {} vs {} -> {}", p1, p2, winner or "draw")
    return True


# ----------------------------------------------------------------------------
# 계산
# ----------------------------------------------------------------------------
def _wld(rows, uid):
    w = l = d = 0  # noqa: E741
    for m in rows:
        if m.get("winner") is None:
            d += 1
        elif m["winner"] == uid:
            w += 1
        else:
            l += 1  # noqa: E741
    return {"w": w, "l": l, "d": d}


# ----------------------------------------------------------------------------
# 레이팅 (Elo). 모두 1000점에서 시작해 기록된 대전을 순서대로 다시 계산한다.
# ----------------------------------------------------------------------------
START_RATING = 1000
K = 32  # 한 판에 움직일 수 있는 최대 점수


def expected(ra: float, rb: float) -> float:
    """a 가 b 를 이길 기대값 (0~1). 400점 차이면 약 10:1."""
    return 1 / (1 + 10 ** ((rb - ra) / 400))


def elo_delta(ra: int, rb: int, score: float) -> int:
    """a 의 점수 변화. score 는 승 1, 무 0.5, 패 0. b 는 정확히 반대 부호로 움직인다."""
    return round(K * (score - expected(ra, rb)))


def ratings() -> tuple[dict[str, int], dict]:
    """(지금 레이팅, 대전 id -> {uid: (변화, 경기 후 점수)})"""
    return _cached("ratings", _compute_ratings)


def _compute_ratings():
    cur: dict[str, int] = {}
    changes: dict = {}
    for m in sorted(all_matches(), key=lambda m: m["id"]):
        a, b = m["p1"], m["p2"]
        ra, rb = cur.get(a, START_RATING), cur.get(b, START_RATING)
        score = 0.5 if m.get("winner") is None else (1.0 if m["winner"] == a else 0.0)
        d = elo_delta(ra, rb, score)
        cur[a], cur[b] = ra + d, rb - d
        changes[m["id"]] = {a: (d, cur[a]), b: (-d, cur[b])}
    return cur, changes


def rating_of(uid: str) -> int:
    return ratings()[0].get(uid, START_RATING)


def recent_results(limit: int = 15) -> list[dict]:
    """전광판: 최근 일반 대전 결과 (최신 먼저). 이긴 사람·진 사람 이름과 레이팅 변화."""
    matches = sorted(all_matches(), key=lambda m: m["id"], reverse=True)[:limit]
    _, changes = ratings()
    out = []
    for m in matches:
        draw = m.get("winner") is None
        win = m["p1"] if draw or m["winner"] == m["p1"] else m["p2"]
        lose = m["p2"] if win == m["p1"] else m["p1"]
        ch = changes.get(m["id"], {})
        out.append(
            {
                "id": m["id"],
                "winner": name_of(win),
                "loser": name_of(lose),
                "draw": draw,
                "forfeit": m.get("reason") == "forfeit",
                "delta": ch.get(win, (0, 0))[0],
                "rating": ch.get(win, (0, 0))[1],
            }
        )
    return out


def head_to_head(uid: str, other: str) -> dict:
    rows = [m for m in all_matches() if {m["p1"], m["p2"]} == {uid, other}]
    cur, changes = ratings()
    me, opp = cur.get(uid, START_RATING), cur.get(other, START_RATING)
    out = dict(_wld(rows, uid), rating=me, opp_rating=opp)
    # 이기면 / 비기면 / 지면 바뀔 점수 (대전 전에 보여 준다)
    out["if"] = {"w": elo_delta(me, opp, 1.0), "d": elo_delta(me, opp, 0.5), "l": elo_delta(me, opp, 0.0)}
    if rows:  # 가장 최근 대전의 점수 변화 (대전이 끝난 뒤 보여 준다)
        last = max(rows, key=lambda m: m["id"])
        delta, after = changes[last["id"]][uid]
        out["last"] = {"id": last["id"], "delta": delta, "rating": after}
    return out


def badges(uid: str) -> dict[int, str]:
    """연습 모드 뱃지: 체육관 번호 -> 얻은 시각"""
    if not uid:
        return {}
    return backend().badges(uid)


def evs(uid: str) -> dict[str, dict[str, int]]:
    """내 포켓몬별 노력값: PokeTokenBar 도감 id -> {hp, atk, ...}"""
    if not uid:
        return {}
    return backend().evs(uid)


def cap_evs(cur: dict, gains: dict) -> tuple[dict, dict]:
    """노력값을 더한다. 한 능력치 252, 합계 510 을 넘지 않게 자른다. (새 값, 실제로 오른 양)"""
    new = {k: int(cur.get(k, 0)) for k in EV_STATS}
    applied = {}
    for k in EV_STATS:
        g = int(gains.get(k, 0))
        room = min(EV_MAX_STAT - new[k], EV_MAX_TOTAL - sum(new.values()))
        g = max(0, min(g, room))
        if g:
            new[k] += g
            applied[k] = g
    return new, applied


def add_evs(uid: str, mon: str, gains: dict) -> tuple[dict, dict]:
    if not uid or not mon:
        return {}, {}
    new, applied = cap_evs(backend().evs(uid).get(mon, {}), gains)
    if applied:
        backend().set_evs(uid, mon, new)
    return new, applied


def add_badge(uid: str, gym: int) -> bool:
    if not uid:
        return False
    backend().add_badge(uid, int(gym))
    logger.info("tokemon-battle: 뱃지 {} -> {}", gym, uid)
    return True


def profile(uid: str) -> dict:
    matches = all_matches()
    cur, _ = ratings()
    mine = [m for m in matches if uid in (m["p1"], m["p2"])]
    rivals: dict[str, list] = {}
    for m in mine:
        rivals.setdefault(m["p2"] if m["p1"] == uid else m["p1"], []).append(m)
    rival_list = [
        dict(
            name=name_of(o),
            games=len(rs),
            rating=cur.get(o, START_RATING),
            last=max(r["id"] for r in rs),
            **_wld(rs, uid),
        )
        for o, rs in rivals.items()
    ]
    rival_list.sort(key=lambda r: -r["last"])

    players: dict[str, list] = {}
    for m in matches:
        players.setdefault(m["p1"], []).append(m)
        players.setdefault(m["p2"], []).append(m)
    ranking = []
    for p, rs in players.items():
        s = _wld(rs, p)
        games = s["w"] + s["l"] + s["d"]
        ranking.append(
            dict(
                name=name_of(p),
                me=p == uid,
                games=games,
                rating=cur.get(p, START_RATING),
                rate=round(s["w"] * 100 / games),
                **s,
            )
        )
    ranking.sort(key=lambda r: (-r["rating"], -r["games"], r["name"]))
    for i, r in enumerate(ranking):
        r["rank"] = i + 1
    my_rank = next((r for r in ranking if r["me"]), None)
    top = ranking[:10]
    if my_rank and my_rank not in top:
        top.append(my_rank)
    for r in rival_list:
        r.pop("last", None)
    return {
        "record": _wld(mine, uid),
        "rating": cur.get(uid, START_RATING),
        "rank": my_rank["rank"] if my_rank else None,
        "players": len(ranking),
        "rivals": rival_list[:20],
        "ranking": top,
        "storage": storage_name(),
    }


# ----------------------------------------------------------------------------
# 사용량 (나만 보는 대시보드용, tools/usage_dashboard.py 가 읽는다)
# ----------------------------------------------------------------------------
EVENT_KINDS = ("visit", "pvp", "gym", "training")


def log_event(uid: str, kind: str, ref: str = "") -> None:
    """실패해도 게임에는 영향이 없게 조용히 넘어간다."""
    if not uid or kind not in EVENT_KINDS:
        return
    row = {
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
        "uid": uid[:120],
        "kind": kind,
        "ref": ref[:8],
    }
    try:
        backend().add_event(row)
    except Exception as e:  # noqa: BLE001
        logger.warning("tokemon-battle: 사용량 기록 실패 {}: {}", kind, e)


def log_visit(uid: str) -> None:
    """하루(한국 시간) 한 번만 남긴다. 중복은 Redis 키로 거른다."""
    if not uid:
        return
    day = time.strftime("%Y%m%d", time.gmtime(time.time() + 9 * 3600))
    if store.rate_ok("visit", day, uid, 26 * 3600):
        log_event(uid, "visit")


def bonds(uid: str) -> dict[str, int]:
    """내 포켓몬별 함께 나간 대전 수: PokeTokenBar 도감 id -> 횟수"""
    if not uid:
        return {}
    return backend().bonds(uid)


def add_bonds(uid: str, mons: list[str]) -> None:
    mons = sorted({m for m in mons if m})
    if uid and mons:
        backend().add_bonds(uid, mons)


# ----------------------------------------------------------------------------
# 대회
# ----------------------------------------------------------------------------
def add_tour_match(row: dict) -> None:
    backend().add_tour_match(row)


def add_tour_results(rows: list[dict]) -> None:
    backend().add_tour_results(rows)
    _invalidate()


def tour_summary(uid: str, limit: int = 5) -> dict:
    """최근 대회 결과(상위 4명)와 내 대회 기록 (참가·우승·최고 순위·경기 승)"""
    rows = _cached("tour", lambda: backend().tour_results())
    by_tid: dict[str, list] = {}
    for r in rows:
        by_tid.setdefault(r["tid"], []).append(r)
    recent = []
    for tid, rs in list(by_tid.items())[:limit]:
        rs.sort(key=lambda r: (r["place"], -r["rating"]))
        recent.append(
            {
                "when": str(rs[0].get("created_at", ""))[:16],
                "top": [
                    {"place": r["place"], "name": name_of(r["uid"]), "me": r["uid"] == uid}
                    for r in rs
                    if r["place"] <= 3
                ],
            }
        )
    mine = [r for r in rows if r["uid"] == uid]
    me = {
        "played": len(mine),
        "won": sum(1 for r in mine if r["place"] == 1),
        "best": min((r["place"] for r in mine), default=None),
        "wins": sum(int(r.get("wins") or 0) for r in mine),
    }
    hall: dict[str, int] = {}
    for r in rows:
        if r["place"] == 1:
            hall[r["uid"]] = hall.get(r["uid"], 0) + 1
    champs = sorted(hall.items(), key=lambda kv: -kv[1])[:10]
    return {"recent": recent, "me": me, "champions": [{"name": name_of(u), "n": n, "me": u == uid} for u, n in champs]}


# ----------------------------------------------------------------------------
# 대회 우승 기술 (시네마틱)
# ----------------------------------------------------------------------------
def add_champion(tid: str, uid: str, mons: list[dict]) -> None:
    if uid and mons:
        backend().add_champion({"tid": tid, "uid": uid, "mons": mons})


def tour_ban(uid: str, exclude_tid: str = "") -> list[dict]:
    """직전에 나간 대회(exclude_tid 제외)에서 우승했으면 그 결승 3마리 [{key, name}]. 다음 대회 한 번 못 쓴다."""
    if not uid:
        return []
    rows = _cached("tour", lambda: backend().tour_results())  # 최근 것 먼저
    last = next((r for r in rows if r["uid"] == uid and r["tid"] != exclude_tid), None)
    if not last or int(last["place"]) != 1:
        return []
    row = next((c for c in champions(uid) if c["tid"] == last["tid"]), None)
    return [{"key": m["key"], "name": m.get("name", "")} for m in (row or {}).get("mons", []) if m.get("key")]


def champions(uid: str) -> list[dict]:
    """내 대회 우승 기록. 고르기 전(mon 없음)과 고른 것 모두"""
    return backend().champions(uid) if uid else []


def pick_champion(uid: str, cid: int, mon: str, slug: str) -> None:
    """우승 기술 고르기: 그 대회 결승의 3마리 중 하나와, 그 포켓몬이 결승 때 든 기술 중 하나. 한 번만."""
    row = next((r for r in champions(uid) if int(r["id"]) == int(cid)), None)
    if row is None:
        raise ValueError("우승 기록을 찾지 못했어요.")
    if row.get("mon"):
        raise ValueError("이 대회의 우승 기술은 이미 골랐어요.")
    m = next((m for m in row["mons"] if m.get("key") == mon), None)
    if m is None or slug not in [x.get("slug") for x in m.get("moves", [])]:
        raise ValueError("결승에서 고른 포켓몬과 그때 든 기술 중에서 골라 주세요.")
    if not backend().pick_champion(uid, int(cid), mon, slug):
        raise ValueError("이 대회의 우승 기술은 이미 골랐어요.")


def cine_label(row: dict) -> str:
    return "대회 우승 · " + str(row.get("created_at", ""))[:10].replace("-", ".")


def cinematics(uid: str) -> dict[str, dict[str, str]]:
    """포켓몬 고유 id -> {기술 slug: 연출 문구}. 대전에 들어갈 때 포켓몬에 붙인다."""
    out: dict[str, dict[str, str]] = {}
    for r in champions(uid):
        if r.get("mon") and r.get("slug"):
            out.setdefault(r["mon"], {})[r["slug"]] = cine_label(r)
    return out


# ----------------------------------------------------------------------------
# 기능 스위치 (관리자만 켜고 끈다)
# ----------------------------------------------------------------------------
FEATURES = {"cine": True, "pogo": True}  # 이름 -> 기본값 (DB 에 값이 없을 때). pogo = 컷인에 GO 텍스처·효과음


def _flags() -> dict[str, str]:
    try:
        return _cached("flags", lambda: backend().flags())
    except Exception as e:  # noqa: BLE001
        logger.warning("tokemon-battle: 기능 스위치 조회 실패, 기본값 사용: {}", e)
        return {}


def features() -> dict[str, bool]:
    f = _flags()
    return {k: (f[k] == "1") if k in f else v for k, v in FEATURES.items()}


def feature(name: str) -> bool:
    return features().get(name, False)


def is_admin(uid: str) -> bool:
    admins = {a.strip().lower() for a in _flags().get("admins", "").split(",") if a.strip()}
    return bool(uid) and uid.lower() in admins


def set_feature(uid: str, name: str, on: bool) -> dict[str, bool]:
    if not is_admin(uid):
        raise PermissionError("관리자만 바꿀 수 있어요.")
    if name not in FEATURES:
        raise ValueError("없는 기능이에요.")
    backend().set_flag(name, "1" if on else "0")
    _invalidate()
    return features()
