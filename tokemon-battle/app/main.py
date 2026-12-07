"""tokemon-battle - PokeTokenBar 포켓몬으로 사내 동료와 턴제 대전.

화면 하나(page.html)가 내 PokeTokenBar 폴더를 브라우저에서 읽어 팀을 만들고,
이 서버의 방에 들어가 대전한다. 배틀 규칙은 engine.py, 방 저장은 store.py.

Routes:
    GET  /               대전 화면
    GET  /api/me         로그인한 사람 (아이디 = 사내 로그인 이메일, 트레이너 이름)
    GET  /api/profile    내 전적, 상대전적, 순위
    GET  /api/h2h        지금 방 상대와의 상대전적 ?code=&pid=
    GET  /api/ticker     전광판: 최근 일반 대전 결과
    GET  /api/moves      기술 정보 ?s=slug1,slug2
    GET  /api/rooms      상대를 기다리는 방 + 관전할 수 있는 대전 목록
    POST /api/create     새 방 만들기 {mode?: ""(기본 6마리 중 3마리) | "today"(오늘 잡은 포켓몬만)} -> {code}
    GET  /api/room       방 정보 ?code=
    POST /api/join       방에 들어가기 {code, name, team} -> {pid}
    GET  /api/state      대전 상태 ?code=&pid=&v=&l=&c=  (c 이후 관전 채팅 포함)
    GET  /api/watch      관전 ?code=&v=&l=&w=&c=  (공개 정보만, c 이후 관전 채팅 포함)
    POST /api/chat       관전 채팅 {code, text} (관전자만, 120자, 1초에 한 번)
    POST /api/emote      선수 감정표현 {code, pid, e: 0~9} (2초에 한 번, 상태 조회 em 이후로 전달)
    POST /api/choose     팀 공개 후 싸울 3마리 고르기 {code, pid, picks, moves?} (moves: picks 마다 기술 slug 1~4개 또는 null=원래 기술)
    POST /api/action     기술/교체 고르기 {code, pid, kind, index}
    GET  /api/pool       기술 후보 ?id=&level=&cur= (내 포켓몬 상세에서 기술 미리 고르기)
    GET  /api/gyms       연습 모드 체육관 목록과 내 뱃지
    POST /api/practice   연습 대전 시작 {gym, name, team} -> {code, pid}
    POST /api/training   트레이닝 시작 {name, team} -> {code, pid} (무작위 타입 야생 포켓몬)
    GET  /api/evs        내 포켓몬별 노력값
    POST /api/leave      방 비우고 나가기 {code, pid} (대전 중이면 기권패)
    GET  /api/tour       대회: 지금 대회(모집·진행·결과), 지난 대회 상위, 내 대회 기록
    POST /api/tour/join  대회 참가 {name, size} (size 는 새 대회를 열 때만: 8 또는 16. 정원이 차면 시작)
    POST /api/tour/leave 모집 중인 대회에서 빠지기
    POST /api/tour/cine  우승 기술 고르기 {id, mon, slug} (결승 3마리 중 하나의 기술, 대회마다 한 번)
    POST /api/admin/feature 기능 켜고 끄기 {name, on} (관리자만. 관리자는 playdb flags.admins)
    GET  /rs/{key}       참가자가 보낸 스프라이트
"""

from __future__ import annotations

import json
import re
import secrets
import time
from pathlib import Path

from fastapi import Request
from loguru import logger
from fastapi.responses import HTMLResponse, JSONResponse, Response
from modules.app_factory import create_app
from starlette.concurrency import run_in_threadpool

from . import engine, practice, records, store, tournament

app = create_app(title="tokemon-battle")
logger.info("tokemon-battle: 전적 저장소 = {}", records.storage_name())

# 상성표·성격표는 엔진 값을 그대로 화면에 넣는다 (화면 설명과 실제 대전 계산이 같도록)
# 선수 감정표현 10개. 서버는 번호만 받는다 (임의 글자를 보낼 수 없게)
EMOTES = ["👍", "👎", "😂", "😭", "😮", "😡", "🤔", "😎", "🔥", "👏"]
EMOTE_FRESH = 10  # 이보다 오래된 감정표현은 새로 들어온 화면에 보내지 않는다 (초)
_GAME_DATA = json.dumps(
    {
        "chart": engine.CHART,
        "types": engine.TYPES,
        "natures": engine.NATURES,
        "emotes": EMOTES,
        "pokemonTypes": json.loads((Path(__file__).parent / "pokemon-types.json").read_text(encoding="utf-8")),
    },
    ensure_ascii=False,
    separators=(",", ":"),
)
PAGE_PATH = Path(__file__).parent / "page.html"
_page_cache: tuple[float, str] = (-1.0, "")


def _page() -> str:
    """화면 파일이 바뀌면 다시 읽는다. 배포 때 page.html 만 바뀌면 플랫폼이 프로세스를 다시 띄우지 않아서
    (hot-reload: "watched paths unchanged; skipping reload") 시작할 때 한 번만 읽으면 옛 화면이 계속 나간다."""
    global _page_cache
    mtime = PAGE_PATH.stat().st_mtime
    if mtime != _page_cache[0]:
        _page_cache = (mtime, PAGE_PATH.read_text(encoding="utf-8").replace("/*__GAME_DATA__*/null", _GAME_DATA))
    return _page_cache[1]


CODE_RE = re.compile(r"^[A-Z0-9]{4}$")
PID_RE = re.compile(r"^[0-9a-f]{16}$")
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # 헷갈리는 0/O, 1/I 제외
MAX_BODY = 20_000_000


class Fail(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.status = code


@app.exception_handler(Fail)
async def _fail(_request: Request, exc: Fail) -> JSONResponse:
    return JSONResponse({"error": str(exc)}, status_code=exc.status)


def _code(v) -> str:
    code = str(v or "").strip().upper()
    if not CODE_RE.match(code):
        raise Fail("방 코드는 영문·숫자 4자리예요.")
    return code


async def _body(request: Request) -> dict:
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise Fail("보내는 데이터가 너무 커요.")
    try:
        body = json.loads(raw.decode("utf-8") or "{}")
    except Exception as e:
        raise Fail("잘못된 요청이에요.") from e
    if not isinstance(body, dict):
        raise Fail("잘못된 요청이에요.")
    return body


def _mutate(code: str, fn):
    """방을 잠그고 꺼내서 fn(room) 을 실행한 뒤 다시 넣는다."""
    with store.lock(code):
        room = store.load(code)
        if room is None:
            raise Fail("방을 찾지 못했어요. 코드를 확인하거나 새로 만들어 주세요.", 404)
        try:
            result = fn(room)
            if getattr(room, "practice", None):
                practice.bot_step(room)  # 연습: 관장 차례면 바로 대신 고른다
        except ValueError as e:
            raise Fail(str(e)) from e
        if room.phase == "ended":
            _record(room, "finish")
        store.save(room)
        return result


def _record(room, reason: str) -> None:
    """끝난 대전을 전적에 한 번만 남긴다. 저장이 실패해도 대전 화면은 계속 돈다.
    연습 대전은 전적·레이팅에 남기지 않고, 이기면 뱃지만 준다."""
    if getattr(room, "recorded", False) or len(room.players) != 2:
        return
    room.recorded = True
    _count_bonds(room)
    if getattr(room, "practice", None) == practice.TRAINING:
        if room.winner == 0 and reason == "finish":
            _award_evs(room)
        return
    if getattr(room, "practice", None):
        if room.winner == 0 and reason == "finish":
            try:
                records.add_badge(room.players[0].get("uid", ""), room.practice)
                room.badge_won = True
            except Exception as e:  # noqa: BLE001
                logger.error("tokemon-battle: 뱃지 저장 실패 {}: {}", room.code, e)
        return
    p1, p2 = (p.get("uid", "") for p in room.players)
    winner = None if room.winner in (None, "draw") else room.players[room.winner].get("uid", "")
    try:
        records.record_match(p1, p2, winner, room.size, room.turn, reason)
    except Exception as e:  # noqa: BLE001
        logger.error("tokemon-battle: 전적 저장 실패 {}: {}", room.code, e)
    try:
        tournament.report(room)  # 대회 경기면 결과를 대회에 반영 (무승부면 재경기 방)
    except Exception as e:  # noqa: BLE001
        logger.error("tokemon-battle: 대회 결과 반영 실패 {}: {}", room.code, e)


def _count_bonds(room) -> None:
    """끝난 대전(일반·체육관·트레이닝, 기권 포함)에 나간 내 포켓몬마다 함께한 대전 수를 1 올린다."""
    for p in room.players:
        try:
            records.add_bonds(p.get("uid", ""), [m.get("key", "") for m in p["team"] if m.get("went")])
        except Exception as e:  # noqa: BLE001
            logger.error("tokemon-battle: 대전 수 저장 실패 {}: {}", room.code, e)


def _award_evs(room) -> None:
    """트레이닝 승리: 쓰러뜨린 야생 포켓몬의 노력값을 대전에 나간 내 포켓몬 모두에게 준다."""
    me = room.players[0]
    gains = practice.ev_gains(room.players[1]["team"])
    result = []
    for m in me["team"]:
        if not m.get("went") or not m.get("key"):
            continue
        try:
            new, applied = records.add_evs(me.get("uid", ""), m["key"], gains)
        except Exception as e:  # noqa: BLE001
            logger.error("tokemon-battle: 노력값 저장 실패 {}: {}", room.code, e)
            continue
        result.append({"name": m["name"], "gained": applied, "evs": new})
    room.ev_result = result


def _uid(request: Request) -> str:
    user = getattr(request.state, "user", None)
    return (getattr(user, "email", "") or "").strip().lower() if user is not None else ""


def _login_name(request: Request) -> str:
    user = getattr(request.state, "user", None)
    if user is None:
        return ""
    return (getattr(user, "username", "") or getattr(user, "email", "").split("@")[0] or "").strip()[:12]


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(_page(), headers={"Cache-Control": "no-store"})


@app.get("/api/me")
def me(request: Request) -> dict:
    uid = _uid(request)
    records.log_visit(uid)
    try:
        name = records.name_of(uid, _login_name(request)) if uid else _login_name(request)
    except Exception:  # noqa: BLE001 - 전적 저장소가 잠깐 안 돼도 화면은 뜬다
        name = _login_name(request)
    return {"trainer": name[:12], "id": uid, "teamMax": engine.TEAM_MAX, "limit": engine.TURN_SECONDS}


@app.get("/api/profile")
def profile(request: Request) -> dict:
    uid = _uid(request)
    try:
        return dict(records.profile(uid), badges=sorted(records.badges(uid)), gymCount=len(practice.GYMS))
    except Exception as e:  # noqa: BLE001
        logger.error("tokemon-battle: 전적 조회 실패: {}", e)
        raise Fail("전적을 불러오지 못했어요. 잠시 후 다시 시도해 주세요.", 503) from e


@app.get("/api/ticker")
def ticker() -> dict:
    """전광판: 최근 일반 대전 결과 (연습·트레이닝은 전적에 없으므로 나오지 않는다)"""
    try:
        return {"results": records.recent_results(15)}
    except Exception as e:  # noqa: BLE001
        logger.error("tokemon-battle: 전광판 조회 실패: {}", e)
        return {"results": []}


@app.get("/api/h2h")
def h2h(request: Request, code: str = "", pid: str = "") -> dict:
    """지금 방 상대와의 상대전적. 상대 아이디는 화면에 보내지 않고 서버에서만 쓴다."""
    room = store.load(_code(code))
    seat = room.seat_of(pid) if room else None
    if room is None or seat is None or len(room.players) != 2:
        return {"ok": False}
    me_uid, opp = room.players[seat].get("uid", ""), room.players[1 - seat]
    if not me_uid or me_uid != _uid(request) or me_uid == opp.get("uid"):
        return {"ok": False, "same": me_uid == opp.get("uid")}
    try:
        return {"ok": True, "name": opp["name"], **records.head_to_head(me_uid, opp.get("uid", ""))}
    except Exception:  # noqa: BLE001
        return {"ok": False}


@app.get("/api/moves")
def moves(s: str = "") -> dict:
    """기술 정보 ?s=slug1,slug2 (최대 200개). 준비 화면의 포켓몬 상세에 쓴다."""
    out = {}
    for slug in s.split(",")[:200]:
        slug = slug.strip()
        if engine.SLUG_RE.match(slug):
            d = engine.MOVES.get(slug)
            out[slug] = dict(d) if d else None  # None = 데이터 없음 (대전에서는 위력 60 노말로 처리)
    return {"moves": out}


@app.get("/api/pool")
def move_pool(id: int = 0, level: int = 50, cur: str = "") -> dict:  # noqa: A002
    """기술 후보 ?id=포켓몬번호&level=&cur=지금기술slug,... -> 지금 기술 + 이 레벨까지 레벨업으로 배우는 기술.
    내 포켓몬 상세에서 다음 대전에 가져갈 기술을 미리 고를 때 쓴다 (대전에서는 팀 공개 때 서버가 다시 확인)."""
    current = [
        {"slug": s, "name": engine.MOVE_NAMES.get(s, s)} for s in cur.split(",")[:4] if engine.SLUG_RE.match(s.strip())
    ]
    pool = engine.move_pool(engine.clamp_int(id, 0, 99999, 0), engine.clamp_int(level, 1, 100, 50), current)
    return {"pool": [dict(engine.move_data(m["slug"]), **m) for m in pool]}


@app.get("/api/rooms")
def rooms() -> dict:
    metas = store.list_rooms()
    now = time.time()
    out = [
        {"code": m["code"], "size": m["size"], "mode": m.get("mode", ""), "host": (m.get("names") or [""])[0]}
        for m in metas
        if not m.get("practice")
        and not m.get("tour")
        and m.get("phase") == "waiting"
        and len(m.get("names") or []) == 1
        and now - m.get("ts", 0) < 3600
    ]
    # 관전할 수 있는 대전: 진행 중이고 최근 5분 안에 움직임이 있던 방
    battles = [
        {
            "code": m["code"],
            "size": m["size"],
            "names": m.get("names") or [],
            "turn": m.get("turn", 0),
            "tour": m.get("tour", ""),
        }
        for m in metas
        if not m.get("practice")
        and m.get("phase") in ("select", "loading", "battle")
        and len(m.get("names") or []) == 2
        and now - m.get("ts", 0) < 300
    ]
    return {"rooms": out[:30], "battles": battles[:30]}


@app.post("/api/create")
async def create(request: Request) -> dict:
    body = await _body(request)
    size = engine.clamp_int(body.get("size"), 1, engine.TEAM_MAX, 3)
    mode = body.get("mode") if body.get("mode") in engine.MODES else ""
    return await run_in_threadpool(_create_room, size, mode)


def _create_room(size: int, mode: str = "") -> dict:
    for _ in range(20):
        code = "".join(secrets.choice(CODE_CHARS) for _ in range(4))
        if store.reserve(code):
            break
    else:
        raise Fail("방 코드를 만들지 못했어요. 다시 시도해 주세요.", 503)
    with store.lock(code):
        room = engine.Room(code, size)
        room.mode = mode
        store.save(room)
    return {"code": code}


@app.get("/api/room")
def room_info(code: str = "") -> dict:
    room = store.load(_code(code))
    if room is None:
        raise Fail("방을 찾지 못했어요. 코드를 확인해 주세요.", 404)
    return {
        "code": room.code,
        "phase": room.phase,
        "size": room.size,
        "mode": getattr(room, "mode", ""),
        "names": [p["name"] for p in room.players],
    }


@app.post("/api/join")
async def join(request: Request) -> dict:
    body = await _body(request)
    code = _code(body.get("code"))
    uid, name = _uid(request), (str(body.get("name") or "").strip() or _login_name(request))[:12]
    boost = practice.boost_types(await run_in_threadpool(_badges_safe, uid))
    team = await run_in_threadpool(_with_evs, body.get("team"), uid)
    pid = await run_in_threadpool(_mutate, code, lambda room: room.join(name, team, uid, boost))
    await run_in_threadpool(_log_pvp_start, code)
    try:
        await run_in_threadpool(records.set_name, uid, name)
    except Exception as e:  # noqa: BLE001
        logger.warning("tokemon-battle: 이름 저장 실패: {}", e)
    return {"pid": pid, "code": code}


def _log_pvp_start(code: str) -> None:
    """두 번째 사람이 들어와 대전이 시작되면 두 사람 몫으로 남긴다."""
    room = store.load(code)
    if room is None or len(room.players) != 2 or getattr(room, "practice", None):
        return
    if store.rate_ok("pvplog", code, "", store.ROOM_TTL):  # 두 join 이 겹쳐도 한 번만
        for p in room.players:
            records.log_event(p.get("uid", ""), "pvp", code)


def _feeds(out: dict, code: str, c: int, em: int = -1) -> dict:
    """새 관전 채팅(번호 c 이후)과 감정표현(번호 em 이후)을 응답에 붙인다. 방이 바뀌지 않은 응답(same)에도 붙는다."""
    if out.get("gone"):
        return out
    if c >= 0:
        chat = store.feed_since(code, "chat", c)
        if chat:
            out["chat"] = chat
    if em >= 0:
        now = time.time()
        emotes = [x for x in store.feed_since(code, "emote", em) if now - x.get("ts", 0) < EMOTE_FRESH]
        if emotes:
            out["emotes"] = emotes
    return out


@app.get("/api/state")
def state_route(code: str = "", pid: str = "", v: int = 0, l: int = -1, c: int = -1, em: int = -1) -> dict:  # noqa: E741
    cl = engine.clamp_int
    return _feeds(state(code, pid, v, l), _code(code), cl(c, -1, 10**9, -1), cl(em, -1, 10**9, -1))


def state(code: str = "", pid: str = "", v: int = 0, l: int = -1) -> dict:  # noqa: E741
    code = _code(code)
    if not PID_RE.match(pid or ""):
        return {"gone": True}
    v = engine.clamp_int(v, 0, 10**9, 0)
    since = engine.clamp_int(l, -1, 10**9, -1)
    ver = store.version(code)
    if ver is None:
        return {"gone": True}
    deadline = ver.get("deadline")
    expired = bool(deadline) and time.time() >= deadline
    if ver.get("v") == v and not expired:
        # 바뀐 게 없으면 방을 꺼내지 않는다. 남은 시간만 알려 준다 (참가자 확인은 다음 변경 때 view 에서)
        left = max(0.0, deadline - time.time()) if deadline else None
        return {"same": True, "v": v, "left": left, "watchers": store.watchers(code)}
    room = _load_ticked(code)
    if room is None:
        return {"gone": True}
    out = dict(room.view(pid, v, since), watchers=store.watchers(code))
    if getattr(room, "tour", None) and not out.get("gone"):
        out["tour"] = room.tour["name"]
    if getattr(room, "practice", None) and not out.get("gone"):
        out["practice"] = {
            "kind": "training" if room.practice == practice.TRAINING else "gym",
            "type": getattr(room, "training_type", ""),
            "evResult": getattr(room, "ev_result", None),
            "gym": room.practice,
            "badge": getattr(room, "practice_badge", ""),
            "leader": room.players[1]["name"] if len(room.players) > 1 else "",
            "lose": getattr(room, "practice_lose", ""),
            "won": bool(getattr(room, "badge_won", False)),
        }
    return out


def _load_ticked(code: str):
    """방을 꺼낸다. 제한 시간이 지났으면 대신 골라 준다 (원본의 백그라운드 ticker 역할)."""
    room = store.load(code)
    if room is not None and room.phase in ("battle", "select") and room.deadline and time.time() >= room.deadline:

        def tick(r):
            r.tick()
            return r

        try:
            room = _mutate(code, tick)
        except Fail:
            pass
    return room


@app.get("/api/watch")
def watch_route(code: str = "", v: int = 0, l: int = -1, w: str = "", c: int = -1, em: int = -1) -> dict:  # noqa: E741
    cl = engine.clamp_int
    return _feeds(watch(code, v, l, w), _code(code), cl(c, -1, 10**9, -1), cl(em, -1, 10**9, -1))


def watch(code: str = "", v: int = 0, l: int = -1, w: str = "") -> dict:  # noqa: E741
    """관전. pid 없이 누구나 볼 수 있고, 공개 정보만 받는다. w 는 관전자 화면이 만든 임의 id (관전 인원 세기용)."""
    code = _code(code)
    v = engine.clamp_int(v, 0, 10**9, 0)
    since = engine.clamp_int(l, -1, 10**9, -1)
    if re.match(r"^[0-9a-f]{16}$", w or ""):
        store.watch_ping(code, w)
    ver = store.version(code)
    if ver is None:
        return {"gone": True}
    deadline = ver.get("deadline")
    if ver.get("v") == v:
        left = max(0.0, deadline - time.time()) if deadline else None
        return {"same": True, "v": v, "left": left, "watchers": store.watchers(code)}
    # 관전자는 제한 시간 자동 선택(tick)을 일으키지 않는다. 선수들이 자리를 비웠을 때
    # 관전자의 조회만으로 대전이 자동으로 끝까지 진행돼 전적·레이팅에 남는 일을 막는다.
    room = store.load(code)
    if room is None:
        return {"gone": True}
    return dict(room.spectate(v, since), watchers=store.watchers(code))


CHAT_MAX = 120


@app.post("/api/chat")
async def chat(request: Request) -> dict:
    """관전 채팅 {code, text}. 관전자만 쓴다 (그 방 선수는 감정표현을 쓴다). 이름은 로그인 정보로."""
    body = await _body(request)
    code = _code(body.get("code"))
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(body.get("text") or "")).strip()[:CHAT_MAX]
    if not text:
        raise Fail("메시지를 입력해 주세요.")
    uid = _uid(request)
    room = await run_in_threadpool(store.load, code)
    if room is None:
        raise Fail("방을 찾지 못했어요.", 404)
    if uid and any(p.get("uid") == uid for p in room.players):
        raise Fail("선수는 관전 채팅을 쓸 수 없어요. 감정표현을 써 주세요.")
    if not await run_in_threadpool(store.rate_ok, "chat", code, uid or "anon", 1):
        raise Fail("너무 빨라요. 잠시 후 보내 주세요.", 429)
    try:
        name = await run_in_threadpool(records.name_of, uid, _login_name(request)) if uid else _login_name(request)
    except Exception:  # noqa: BLE001
        name = _login_name(request)
    i = await run_in_threadpool(store.feed_append, code, "chat", {"name": (name or "관전자")[:12], "text": text})
    return {"ok": True, "i": i}


@app.post("/api/emote")
async def emote(request: Request) -> dict:
    """선수 감정표현 {code, pid, e: 0~9}. 2초에 한 번. 상대와 관전자에게 말풍선으로 보인다."""
    body = await _body(request)
    code = _code(body.get("code"))
    e = body.get("e")
    if not isinstance(e, int) or isinstance(e, bool) or not (0 <= e < len(EMOTES)):  # 범위 밖은 잘라 쓰지 않고 거절
        raise Fail("없는 감정표현이에요.")
    room = await run_in_threadpool(store.load, code)
    seat = room.seat_of(body.get("pid")) if room is not None else None
    if seat is None:
        raise Fail("이 방의 선수만 쓸 수 있어요.")
    if not await run_in_threadpool(store.rate_ok, "emote", code, str(body.get("pid")), 2):
        raise Fail("감정표현은 2초에 한 번 쓸 수 있어요.", 429)
    i = await run_in_threadpool(store.feed_append, code, "emote", {"seat": seat, "e": e, "ts": time.time()}, 30)
    return {"ok": True, "i": i}


@app.post("/api/action")
async def action(request: Request) -> dict:
    body = await _body(request)
    code = _code(body.get("code"))
    await run_in_threadpool(
        _mutate, code, lambda room: room.action(body.get("pid"), body.get("kind"), body.get("index"))
    )
    return {"ok": True}


@app.post("/api/choose")
async def choose(request: Request) -> dict:
    """팀 공개 후 싸울 3마리 고르기 {code, pid, picks: [데려온 포켓몬 번호 3개, 첫 번째가 선발]}"""
    body = await _body(request)
    code = _code(body.get("code"))
    await run_in_threadpool(
        _mutate, code, lambda room: room.choose(body.get("pid"), body.get("picks"), body.get("moves"))
    )
    return {"ok": True}


@app.get("/api/gyms")
def gyms(request: Request) -> dict:
    """연습 모드 체육관 목록과 내 뱃지. 관장 포켓몬은 이름·타입·번호만 미리 보여 준다."""
    try:
        earned = records.badges(_uid(request))
    except Exception:  # noqa: BLE001
        earned = {}
    out = []
    for g in practice.GYMS:
        out.append(
            {
                "no": g["no"],
                "leader": g["leader"],
                "gym": g["gym"],
                "typeText": g["typeText"],
                "badge": g["badge"],
                "types": g.get("types", []),
                "earned": earned.get(g["no"]),
                "unlocked": practice.unlocked(g["no"], set(earned)),
                "roster": [{"id": m["id"], "name": m["name"], "types": m["types"]} for m in g["roster"]],
            }
        )
    return {
        "gyms": out,
        "level": practice.PRACTICE_LEVEL,
        "boost": practice.boost_types(set(earned)),
        "boostRate": engine.BADGE_BOOST,
    }


@app.post("/api/practice")
async def start_practice(request: Request) -> dict:
    """연습 대전 시작 {gym, name, team} -> {code, pid}. 관장이 상대로 바로 들어오고 팀 공개로 넘어간다."""
    body = await _body(request)
    no = engine.clamp_int(body.get("gym"), 1, 99, 0)
    g = practice.gym(no)
    if not g:
        raise Fail("없는 체육관이에요.")
    uid = _uid(request)
    earned = set(await run_in_threadpool(_badges_safe, uid))
    if not practice.unlocked(no, earned):
        raise Fail("앞 체육관의 뱃지를 먼저 얻어야 도전할 수 있어요.")
    name = (str(body.get("name") or "").strip() or _login_name(request))[:12]
    team = practice.at_practice_level(body.get("team") if isinstance(body.get("team"), list) else [])
    team = await run_in_threadpool(_with_evs, team, uid)
    return await run_in_threadpool(_create_practice, g, name, team, uid, practice.boost_types(earned))


def _with_evs(team, uid: str):
    """데려온 포켓몬에 저장된 노력값·함께한 대전 수를 채운다. 화면에서 보낸 값과 노력값 보상은 버린다."""
    if not isinstance(team, list):
        return team
    try:
        saved = records.evs(uid) if uid else {}
    except Exception:  # noqa: BLE001
        saved = {}
    try:
        bonds = records.bonds(uid) if uid else {}
    except Exception:  # noqa: BLE001
        bonds = {}
    try:
        cines = records.cinematics(uid) if uid and records.feature("cine") else {}
    except Exception:  # noqa: BLE001
        cines = {}
    out = []
    for r in team:
        if not isinstance(r, dict):
            continue
        key = str(r.get("uid") or "")[:64]
        r = {k: v for k, v in r.items() if k not in ("evs", "ey", "key", "bond", "cine")}
        out.append(dict(r, key=key, evs=saved.get(key, {}), bond=bonds.get(key, 0), cine=cines.get(key, {})))
    return out


@app.post("/api/training")
async def start_training(request: Request) -> dict:
    """트레이닝 시작 {name, team} -> {code, pid}. 무작위 타입 야생 포켓몬 4마리 중 3마리와 싸운다."""
    body = await _body(request)
    uid = _uid(request)
    name = (str(body.get("name") or "").strip() or _login_name(request))[:12]
    team = practice.at_practice_level(body.get("team") if isinstance(body.get("team"), list) else [])
    team = await run_in_threadpool(_with_evs, team, uid)
    boost = practice.boost_types(await run_in_threadpool(_badges_safe, uid))
    return await run_in_threadpool(_create_training, name, team, uid, boost)


def _create_training(name: str, team: list, uid: str, boost: list) -> dict:
    t, wild = practice.training_team()
    code = _new_code()
    with store.lock(code):
        room = engine.Room(code)
        room.practice, room.practice_smart = practice.TRAINING, practice.TRAINING_SMART
        room.training_type = t
        room.practice_hello = "야생 %s 타입 포켓몬들이 나타났다!" % practice.TYPE_KO.get(t, t)
        try:
            pid = room.join(name, team, uid, boost)
            room.join("야생 포켓몬", wild, "")
            records.log_event(uid, "training", code)
            practice.bot_step(room)
        except ValueError as e:
            store.delete(code)
            raise Fail(str(e)) from e
        store.save(room)
    return {"code": code, "pid": pid}


def _new_code() -> str:
    for _ in range(20):
        code = "".join(secrets.choice(CODE_CHARS) for _ in range(4))
        if store.reserve(code):
            return code
    raise Fail("방을 만들지 못했어요. 다시 시도해 주세요.", 503)


@app.get("/api/evs")
def get_evs(request: Request) -> dict:
    """내 포켓몬별 노력값 (PokeTokenBar 도감 id -> {hp, atk, ...})"""
    try:
        return {"evs": records.evs(_uid(request)), "maxStat": records.EV_MAX_STAT, "maxTotal": records.EV_MAX_TOTAL}
    except Exception as e:  # noqa: BLE001
        raise Fail("노력값을 불러오지 못했어요.", 503) from e


def _badges_safe(uid: str) -> dict:
    try:
        return records.badges(uid)
    except Exception:  # noqa: BLE001
        return {}


def _create_practice(g: dict, name: str, team: list, uid: str, boost: list) -> dict:
    code = _new_code()
    with store.lock(code):
        room = engine.Room(code)
        room.practice, room.practice_smart, room.practice_hello = g["no"], g["smart"], g["hello"]
        room.practice_badge, room.practice_lose = g["badge"], g["lose"]
        try:
            pid = room.join(name, team, uid, boost)
            room.join(g["leader"], practice.bot_team(g), "")
            records.log_event(uid, "gym", code)
            practice.bot_step(room)  # 관장은 팀 공개에서 바로 고른다
        except ValueError as e:
            store.delete(code)
            raise Fail(str(e)) from e
        store.save(room)
    return {"code": code, "pid": pid}


@app.post("/api/leave")
async def leave(request: Request) -> dict:
    body = await _body(request)
    code = _code(body.get("code"))
    await run_in_threadpool(_leave_room, code, body.get("pid"))
    return {"ok": True}


def _leave_room(code: str, pid) -> None:
    with store.lock(code):
        room = store.load(code)
        seat = room.seat_of(pid) if room is not None else None
        if seat is None:
            return
        if room.phase in ("select", "battle") and len(room.players) == 2 and not getattr(room, "practice", None):
            room.winner = 1 - seat  # 팀 공개 뒤나 대전 중에 나가면 기권패 (상대 팀 보고 도망가기 방지)
            _record(room, "forfeit")
        elif room.phase == "waiting" and getattr(room, "tour", None):
            # 대회 경기 방은 지우지 않는다 (부전승 시간은 방을 연 때부터 계속 센다)
            room.players = [p for p in room.players if p["pid"] != pid]
            room.v += 1
            store.save(room)
            return
        store.delete(code)


# ----------------------------------------------------------------------------
# 대회
# ----------------------------------------------------------------------------
@app.get("/api/tour")
def tour_state(request: Request) -> dict:
    """지금 대회 (모집 중·진행 중·막 끝난 것)와 지난 대회 결과, 내 대회 기록"""
    uid = _uid(request)
    t = tournament.current()
    if t and t["phase"] == "running":
        # 자리를 비운 경기도 제한 시간이 지나면 대신 골라 진행한다 (대회 락 밖에서: 끝나면 report 가 대회 락을 잡는다)
        for m in t["rounds"][-1]["matches"]:
            if m["winner"] is None and m["code"]:
                _load_ticked(m["code"])
        t = tournament.tick()
    try:
        summary = records.tour_summary(uid)
    except Exception as e:  # noqa: BLE001
        logger.warning("tokemon-battle: 대회 기록 조회 실패: {}", e)
        summary = {"recent": [], "me": {}, "champions": []}
    feats = records.features()
    try:  # 내가 이번 대회에 못 데려오는 포켓몬 (진행 중이면 시작 때 정한 것, 아니면 다음 대회 기준)
        ban = (
            (t.get("bans") or {}).get(uid, [])
            if t and t["phase"] == "running" and any(p["uid"] == uid for p in t["players"])
            else records.tour_ban(uid)
        )
    except Exception:  # noqa: BLE001
        ban = []
    return {
        "banned": [b["name"] for b in ban],
        "tour": tournament.view(t, uid),
        **summary,
        "cups": _cups(uid) if feats["cine"] else [],
        "features": feats,
        "admin": records.is_admin(uid),
    }


def _cups(uid: str) -> list[dict]:
    """내 대회 우승 보상: 결승 3마리와 고른 우승 기술 (최근 것 먼저)"""
    try:
        rows = records.champions(uid)
    except Exception as e:  # noqa: BLE001
        logger.warning("tokemon-battle: 우승 기록 조회 실패: {}", e)
        return []
    return [
        {
            "id": r["id"],
            "when": str(r["created_at"])[:10],
            "mons": [
                dict(m, moves=[dict(mv, type=engine.move_data(mv["slug"])["type"] or "normal") for mv in m["moves"]])
                for m in r["mons"]
            ],
            "mon": r.get("mon"),
            "slug": r.get("slug"),
            "label": records.cine_label(r),
        }
        for r in reversed(rows)
    ]


@app.post("/api/tour/cine")
async def tour_cine(request: Request) -> dict:
    """우승 기술 고르기 {id, mon, slug}. 대회마다 한 번."""
    body = await _body(request)
    uid = _uid(request)
    if not await run_in_threadpool(records.feature, "cine"):
        raise Fail("지금은 우승 기술 연출이 꺼져 있어요.")
    try:
        await run_in_threadpool(
            records.pick_champion,
            uid,
            int(body.get("id") or 0),
            str(body.get("mon") or ""),
            str(body.get("slug") or ""),
        )
    except ValueError as e:
        raise Fail(str(e)) from e
    return {"cups": await run_in_threadpool(_cups, uid)}


@app.post("/api/admin/feature")
async def admin_feature(request: Request) -> dict:
    """기능 켜고 끄기 {name, on} (관리자만)"""
    body = await _body(request)
    try:
        feats = await run_in_threadpool(
            records.set_feature, _uid(request), str(body.get("name") or ""), bool(body.get("on"))
        )
    except PermissionError as e:
        raise Fail(str(e), 403) from e
    except ValueError as e:
        raise Fail(str(e)) from e
    return {"features": feats}


@app.post("/api/tour/join")
async def tour_join(request: Request) -> dict:
    """대회 참가 {name, size}. 새 대회를 여는 사람이 정원(8/16)을 고르고, 정원이 차면 바로 시작한다."""
    body = await _body(request)
    uid, name = _uid(request), (str(body.get("name") or "").strip() or _login_name(request))[:12]
    try:
        size = body.get("size")
        t = await run_in_threadpool(tournament.join, uid, name, size if isinstance(size, int) else None)
    except ValueError as e:
        raise Fail(str(e)) from e
    try:
        await run_in_threadpool(records.set_name, uid, name)
    except Exception as e:  # noqa: BLE001
        logger.warning("tokemon-battle: 이름 저장 실패: {}", e)
    return {"tour": tournament.view(t, uid)}


@app.post("/api/tour/leave")
async def tour_leave(request: Request) -> dict:
    """모집 중인 대회에서 빠지기"""
    uid = _uid(request)
    try:
        t = await run_in_threadpool(tournament.leave, uid)
    except ValueError as e:
        raise Fail(str(e)) from e
    return {"tour": tournament.view(t, uid)}


@app.get("/rs/{key}")
def sprite(key: str) -> Response:
    if not re.match(r"^[0-9a-f]{16}$", key):
        return Response(status_code=404)
    item = store.sprite(key)
    if not item:
        return Response(status_code=404)
    mime, raw = item
    return Response(raw, media_type=mime, headers={"Cache-Control": "private, max-age=3600"})
