"""토큰바 배틀 엔진 - poke_battle.py 의 배틀 로직을 data-playground 앱용으로 옮긴 것.

원본과 다른 점
- 방(Room)은 요청마다 저장소에서 꺼내 쓰고 다시 넣는다 (여러 프로세스·Pod 가 같은 방을 본다).
  그래서 Room 은 pickle 가능해야 하고, 락은 저장소(Redis) 쪽에서 건다.
- 기술 데이터는 앱에 묶어 둔 moves.json 을 먼저 쓰고, 없을 때만 PokeAPI 에서 받아 방에 함께 저장한다.
- 제한 시간 처리는 백그라운드 스레드 대신, 상태를 조회할 때마다 tick() 을 부른다.
"""

import base64
import hashlib
import json
import math
import os
import random
import re
import secrets
import threading
import time
import urllib.request

TEAM_MAX = 6  # 데려갈 수 있는 최대 마릿수
BRING_MIN = 3  # 데려가야 하는 최소 마릿수 (6마리가 안 되는 사람은 가진 만큼)
BATTLE_SIZE = 3  # 팀 공개 후 실제로 싸우는 마릿수
TODAY_MAX = 12  # 오늘 잡은 포켓몬 모드에서 데려갈 수 있는 최대 마릿수 (그림 전송량)
MODES = ("", "today")  # "" = 기본(6마리 데려가 3마리), today = 오늘 잡은 포켓몬만
TURN_SECONDS = 20.0  # 한 번 고르는 데 주는 시간
SELECT_SECONDS = 60.0  # 팀 공개 후 3마리를 고르는 시간
BADGE_BOOST = 1.1  # 체육관 뱃지 타입 기술의 위력 배율 (뱃지 하나당 그 타입)
# 자주 쓰는 포켓몬: 함께 나간 대전이 BOND_MIN 번 이상이면, 쓰러질 공격을 BOND_CHANCE 확률로 HP 1 로 버틴다
# (원작 6~7세대 "사랑"·레츠고 이후 "친밀도" 효과. 횟수는 서버가 저장한 값만 쓴다)
BOND_MIN = 10
BOND_CHANCE = 0.001
MOVE_API = "https://pokeapi.co/api/v2/move/"

STATS = ["hp", "atk", "def", "spa", "spd", "spe"]
API_STAT = {
    "attack": "atk",
    "defense": "def",
    "special-attack": "spa",
    "special-defense": "spd",
    "speed": "spe",
    "accuracy": "acc",
    "evasion": "eva",
}
STAT_KO = {
    "atk": "공격",
    "def": "방어",
    "spa": "특수공격",
    "spd": "특수방어",
    "spe": "스피드",
    "acc": "명중률",
    "eva": "회피율",
}
STATUS_KO = {"par": "마비", "brn": "화상", "psn": "독", "tox": "맹독", "slp": "잠듦", "frz": "얼음"}

NATURES = {  # 성격: (올라가는 능력치, 내려가는 능력치)
    "lonely": ("atk", "def"),
    "brave": ("atk", "spe"),
    "adamant": ("atk", "spa"),
    "naughty": ("atk", "spd"),
    "bold": ("def", "atk"),
    "relaxed": ("def", "spe"),
    "impish": ("def", "spa"),
    "lax": ("def", "spd"),
    "timid": ("spe", "atk"),
    "hasty": ("spe", "def"),
    "jolly": ("spe", "spa"),
    "naive": ("spe", "spd"),
    "modest": ("spa", "atk"),
    "mild": ("spa", "def"),
    "quiet": ("spa", "spe"),
    "rash": ("spa", "spd"),
    "calm": ("spd", "atk"),
    "gentle": ("spd", "def"),
    "sassy": ("spd", "spe"),
    "careful": ("spd", "spa"),
}

TYPES = [
    "normal",
    "fire",
    "water",
    "electric",
    "grass",
    "ice",
    "fighting",
    "poison",
    "ground",
    "flying",
    "psychic",
    "bug",
    "rock",
    "ghost",
    "dragon",
    "dark",
    "steel",
    "fairy",
]
CHART = {  # 공격 타입 -> {방어 타입: 배율}
    "normal": {"rock": 0.5, "ghost": 0, "steel": 0.5},
    "fire": {"fire": 0.5, "water": 0.5, "grass": 2, "ice": 2, "bug": 2, "rock": 0.5, "dragon": 0.5, "steel": 2},
    "water": {"fire": 2, "water": 0.5, "grass": 0.5, "ground": 2, "rock": 2, "dragon": 0.5},
    "electric": {"water": 2, "electric": 0.5, "grass": 0.5, "ground": 0, "flying": 2, "dragon": 0.5},
    "grass": {
        "fire": 0.5,
        "water": 2,
        "grass": 0.5,
        "poison": 0.5,
        "ground": 2,
        "flying": 0.5,
        "bug": 0.5,
        "rock": 2,
        "dragon": 0.5,
        "steel": 0.5,
    },
    "ice": {"fire": 0.5, "water": 0.5, "grass": 2, "ice": 0.5, "ground": 2, "flying": 2, "dragon": 2, "steel": 0.5},
    "fighting": {
        "normal": 2,
        "ice": 2,
        "poison": 0.5,
        "flying": 0.5,
        "psychic": 0.5,
        "bug": 0.5,
        "rock": 2,
        "ghost": 0,
        "dark": 2,
        "steel": 2,
        "fairy": 0.5,
    },
    "poison": {"grass": 2, "poison": 0.5, "ground": 0.5, "rock": 0.5, "ghost": 0.5, "steel": 0, "fairy": 2},
    "ground": {"fire": 2, "electric": 2, "grass": 0.5, "poison": 2, "flying": 0, "bug": 0.5, "rock": 2, "steel": 2},
    "flying": {"electric": 0.5, "grass": 2, "fighting": 2, "bug": 2, "rock": 0.5, "steel": 0.5},
    "psychic": {"fighting": 2, "poison": 2, "psychic": 0.5, "dark": 0, "steel": 0.5},
    "bug": {
        "fire": 0.5,
        "grass": 2,
        "fighting": 0.5,
        "poison": 0.5,
        "flying": 0.5,
        "psychic": 2,
        "ghost": 0.5,
        "dark": 2,
        "steel": 0.5,
        "fairy": 0.5,
    },
    "rock": {"fire": 2, "ice": 2, "fighting": 0.5, "ground": 0.5, "flying": 2, "bug": 2, "steel": 0.5},
    "ghost": {"normal": 0, "psychic": 2, "ghost": 2, "dark": 0.5},
    "dragon": {"dragon": 2, "steel": 0.5, "fairy": 0},
    "dark": {"fighting": 0.5, "psychic": 2, "ghost": 2, "dark": 0.5, "fairy": 0.5},
    "steel": {"fire": 0.5, "water": 0.5, "electric": 0.5, "ice": 2, "rock": 2, "steel": 0.5, "fairy": 2},
    "fairy": {"fire": 0.5, "fighting": 2, "poison": 0.5, "dragon": 2, "dark": 2, "steel": 0.5},
}
SELF_TARGETS = {"user", "users-field", "user-and-allies", "user-or-ally", "ally"}
RECHARGE_MOVES = {"hyper-beam", "giga-impact"}
# 위력 대신 정해진 양만큼 깎는 기술 (타입 상성은 무효 여부만 본다)
FIXED_DAMAGE = {
    "dragon-rage": lambda u, t: 40,
    "sonic-boom": lambda u, t: 20,
    "seismic-toss": lambda u, t: u["level"],
    "night-shade": lambda u, t: u["level"],
    "super-fang": lambda u, t: max(1, t["hp"] // 2),
    "natures-madness": lambda u, t: max(1, t["hp"] // 2),
    "ruination": lambda u, t: max(1, t["hp"] // 2),
    "endeavor": lambda u, t: max(0, t["hp"] - u["hp"]),
    "final-gambit": lambda u, t: u["hp"],
}
MAGNITUDE = ((10, 5), (30, 10), (50, 20), (70, 30), (90, 20), (110, 10), (150, 5))


def variable_power(slug, u, t, u_spe, t_spe):
    """상황에 따라 위력이 바뀌는 기술의 위력. 해당 없으면 None."""
    if slug in ("flail", "reversal"):
        r = 48 * u["hp"] // max(1, u["stats"]["hp"])
        return 200 if r < 2 else 150 if r < 5 else 100 if r < 10 else 80 if r < 17 else 40 if r < 33 else 20
    if slug == "electro-ball":
        r = u_spe / max(1, t_spe)
        return 150 if r >= 4 else 120 if r >= 3 else 80 if r >= 2 else 60 if r >= 1 else 40
    if slug == "gyro-ball":
        return min(150, int(25 * t_spe / max(1, u_spe)) + 1)
    if slug in ("crush-grip", "wring-out"):
        return max(1, 120 * t["hp"] // max(1, t["stats"]["hp"]))
    if slug == "hard-press":
        return max(1, 100 * t["hp"] // max(1, t["stats"]["hp"]))
    if slug == "punishment":
        return min(200, 60 + 20 * sum(max(0, v) for v in t["stages"].values()))
    if slug == "magnitude":
        return random.choices([p for p, _ in MAGNITUDE], [w for _, w in MAGNITUDE])[0]
    if slug in ("return", "pika-papow", "veevee-volley"):
        return 102  # 친밀도 최대 기준
    return None


SLUG_RE = re.compile(r"^[a-z0-9-]{1,40}$")
FX_AILMENTS = {
    "paralysis",
    "burn",
    "poison",
    "tox",
    "sleep",
    "freeze",
    "confusion",
}  # 공격 기술 추가 효과로 거는 상태이상


# ----------------------------------------------------------------------------
# 기술 데이터 (앱에 묶은 moves.json, 없으면 PokeAPI)
# ----------------------------------------------------------------------------
with open(os.path.join(os.path.dirname(__file__), "moves.json"), encoding="utf-8") as _f:
    MOVES = json.load(_f)
BUNDLED = frozenset(MOVES)

# 팀 공개 때 바꿔 들 수 있는 기술 후보: 포켓몬 번호마다 레벨업으로 배우는 기술과 레벨 (tools/gen_learnsets.py)
with open(os.path.join(os.path.dirname(__file__), "learnsets.json"), encoding="utf-8") as _f:
    _LS = json.load(_f)
MOVE_NAMES = _LS["names"]
LEARNSETS = _LS["mons"]
POOL_MAX = 60  # 한 포켓몬의 후보 수 상한 (화면·저장 크기)


def move_pool(pid, level, current):
    """지금 기술 + 이 레벨까지 레벨업으로 배우는 기술. [{slug, name, lv}] (lv 0 = 지금 든 기술)"""
    out = [{"slug": mv["slug"], "name": mv["name"], "lv": 0} for mv in current]
    seen = {mv["slug"] for mv in current}
    for item in (LEARNSETS.get(str(pid)) or "").split():
        slug, _, lv = item.partition(":")
        if slug in seen or int(lv) > level or len(out) >= POOL_MAX:
            continue
        seen.add(slug)
        out.append({"slug": slug, "name": MOVE_NAMES.get(slug, slug), "lv": int(lv)})
    return out


POOL_KEYS = (
    "type", "cls", "power", "acc", "pp", "prio", "minHits", "maxHits", "drain",
    "cat", "target", "ail", "ailChance", "sc", "scChance", "heal", "flinch", "crit",
)  # fmt: skip
MOVES_LOCK = threading.Lock()
FALLBACK = {
    "type": "normal",
    "cls": "physical",
    "power": 60,
    "acc": 100,
    "pp": 15,
    "prio": 0,
    "target": "selected-pokemon",
    "sc": [],
    "scChance": 0,
    "ail": "none",
    "ailChance": 0,
    "cat": "damage",
    "drain": 0,
    "heal": 0,
    "flinch": 0,
    "crit": 0,
    "minHits": None,
    "maxHits": None,
    "fallback": True,
}


def fetch_json(url):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "tokenbar-battle/1.0"})
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None


def normalize_move(j):
    meta = j.get("meta") or {}
    sc = []
    for c in j.get("stat_changes") or []:
        st = API_STAT.get((c.get("stat") or {}).get("name"))
        if st and c.get("change"):
            sc.append([st, int(c["change"])])
    return {
        "type": (j.get("type") or {}).get("name", "normal"),
        "cls": (j.get("damage_class") or {}).get("name", "physical"),
        "power": j.get("power"),
        "acc": j.get("accuracy"),
        "pp": j.get("pp") or 5,
        "prio": j.get("priority") or 0,
        "target": (j.get("target") or {}).get("name", "selected-pokemon"),
        "sc": sc,
        "scChance": meta.get("stat_chance") or 0,
        "ail": (meta.get("ailment") or {}).get("name", "none"),
        "ailChance": meta.get("ailment_chance") or 0,
        "cat": (meta.get("category") or {}).get("name", ""),
        "drain": meta.get("drain") or 0,
        "heal": meta.get("healing") or 0,
        "flinch": meta.get("flinch_chance") or 0,
        "crit": meta.get("crit_rate") or 0,
        "minHits": meta.get("min_hits"),
        "maxHits": meta.get("max_hits"),
    }


def ensure_move(slug):
    """기술 데이터를 확보한다. 묶음에 없으면 PokeAPI 에서 받아 온다. 받은 데이터(또는 None)를 돌려준다."""
    with MOVES_LOCK:
        if slug in MOVES and not MOVES[slug].get("fallback"):
            return MOVES[slug]
    j = fetch_json(MOVE_API + slug) if SLUG_RE.match(slug) else None
    try:
        data = normalize_move(j) if j and j.get("type") else None
    except Exception:
        data = None
    if data:
        with MOVES_LOCK:
            MOVES[slug] = data
    return data


def move_data(slug):
    return MOVES.get(slug) or FALLBACK


# ----------------------------------------------------------------------------
# 배틀 엔진
# ----------------------------------------------------------------------------
def josa(word, with_final, without_final):
    """한글 받침에 맞춰 조사 붙이기: josa('램펄드','은','는') -> '램펄드는'"""
    c = word[-1] if word else ""
    if "가" <= c <= "힣":
        return word + (with_final if (ord(c) - 0xAC00) % 28 else without_final)
    return "%s%s(%s)" % (word, with_final, without_final)


def clamp_int(v, lo, hi, default):
    try:
        return max(lo, min(hi, int(v)))
    except Exception:
        return default


def calc_stats(base, ivs, level, nature, evs=None):
    """능력치 = (2×종족값 + 개체값 + 노력값/4) × 레벨/100 + 보정 (성격 1.1/0.9)"""
    up, down = NATURES.get(nature, (None, None))
    evs = evs or {}
    out = {}
    for k in STATS:
        core = (2 * base[k] + ivs[k] + evs.get(k, 0) // 4) * level // 100
        if k == "hp":
            out[k] = core + level + 10
        else:
            v = core + 5
            if k == up:
                v = v * 11 // 10
            elif k == down:
                v = v * 9 // 10
            out[k] = max(1, v)
    return out


def stage_mult(n):
    return (2 + n) / 2 if n >= 0 else 2 / (2 - n)


def acc_mult(n):
    n = max(-6, min(6, n))
    return (3 + n) / 3 if n >= 0 else 3 / (3 - n)


def type_eff(mtype, def_types):
    m = 1.0
    for t in def_types:
        m *= CHART.get(mtype, {}).get(t, 1)
    return m


def fresh_volatile(m):
    m["stages"] = {k: 0 for k in ["atk", "def", "spa", "spd", "spe", "acc", "eva"]}
    m["conf"] = 0
    m["flinch"] = False
    m["protect"] = False
    m["protectCount"] = 0
    m["recharge"] = False
    m["tf"] = None
    if m.get("status") == "tox":
        m["toxN"] = 1
    mim = (m.get("vol") or {}).get("mimic")
    if mim and mim[0] < len(m["moves"]):  # 흉내내기로 배운 기술은 교체하면 원래대로
        m["moves"][mim[0]] = mim[1]
    m["vol"] = {}  # 교체하면 사라지는 특수 효과 (move_fx 참고)


def F(m, key):
    """변신 중이면 변신한 값, 아니면 원래 값"""
    tf = m.get("tf")
    v = tf[key] if tf and key in tf else m[key]
    ov = (m.get("vol") or {}).get("ov")  # 물붓기·특성 바꾸기·파워셰어 같은 기술이 바꾼 값
    if ov and key in ov:
        v = dict(v, **ov[key]) if key == "stats" else ov[key]
    return v


def build_mon(raw, store):
    def sprite(data):
        return store(data) if isinstance(data, str) and data else None

    level = clamp_int(raw.get("level"), 1, 100, 50)
    base = {k: clamp_int((raw.get("baseStats") or {}).get(k), 1, 255, 50) for k in STATS}
    ivs = {k: clamp_int((raw.get("ivs") or {}).get(k), 0, 31, 0) for k in STATS}
    types = [t for t in (raw.get("types") or []) if t in TYPES][:2] or ["normal"]
    moves = []
    for mv in (raw.get("moves") or [])[:4]:
        slug = str(mv.get("slug", ""))
        if SLUG_RE.match(slug):
            name = MOVE_NAMES.get(slug) or str(mv.get("name") or slug)[:24]  # 한국어 이름이 있으면 그것으로
            moves.append({"slug": slug, "name": name, "pp": 0, "maxpp": 0})
    # 노력값은 서버가 저장된 값으로 채워 넣는다 (화면에서 보낸 값은 main 에서 덮어씀)
    evs = {k: clamp_int((raw.get("evs") or {}).get(k), 0, 252, 0) for k in STATS}
    stats = calc_stats(base, ivs, level, str(raw.get("nature", "")), evs)
    m = {
        "name": str(raw.get("name") or "???")[:24],
        "id": clamp_int(raw.get("id"), 0, 99999, 0),
        "level": level,
        "types": types,
        "stats": stats,
        "hp": stats["hp"],
        "status": None,
        "stTurns": 0,
        "toxN": 1,
        "moves": moves,
        "ability": str(raw.get("ability") or "")[:40],
        "abilityName": str(raw.get("abilityName") or "")[:24],
        "gender": raw.get("gender") if raw.get("gender") in ("male", "female", "genderless") else None,
        "shiny": bool(raw.get("shiny")),
        "front": sprite(raw.get("frontData")),
        "back": sprite(raw.get("backData")),
        "faintLogged": False,
        "evs": evs,
        "key": str(raw.get("key") or "")[:64],  # 노력값을 저장할 때 쓰는 포켓몬 고유 id (PokeTokenBar 도감 id)
        "ey": {
            k: clamp_int(v, 0, 3, 0) for k, v in (raw.get("ey") or {}).items() if k in STATS
        },  # 쓰러뜨리면 주는 노력값
        "went": False,  # 대전에 한 번이라도 나갔는지 (트레이닝 노력값은 나간 포켓몬만)
        "bond": clamp_int(raw.get("bond"), 0, 10**6, 0),  # 함께 나간 대전 수 (main 이 저장된 값으로 채움)
        # 대회 우승 기술: 기술 slug -> 연출에 쓰는 문구. main 이 저장된 값으로 채운다 (화면에서 보낸 값은 버림)
        "cine": {
            str(k): str(v)[:40]
            for k, v in (raw.get("cine") or {}).items()
            if isinstance(raw.get("cine"), dict) and SLUG_RE.match(str(k))
        },
    }
    # 연습에서는 레벨을 50 으로 맞추지만, 배운 기술은 원래 레벨 기준
    m["pool"] = move_pool(m["id"], clamp_int(raw.get("learnLevel"), 1, 100, level), moves)
    # 저장해 둔 기술: 팀 공개 시간이 지나 자동으로 고를 때도 이 기술로 나간다
    pref = raw.get("pref") if isinstance(raw.get("pref"), list) else []
    pool_slugs = {mv["slug"] for mv in m["pool"]}
    pref = [str(x) for x in pref[:4]]
    m["pref"] = pref if pref and len(set(pref)) == len(pref) and all(x in pool_slugs for x in pref) else []
    fresh_volatile(m)
    return m


from . import move_fx as FX  # noqa: E402  (move_fx 가 위의 함수들을 쓴다)


class Room(FX.MoveFx):
    def __init__(self, code="", size=3):
        self.code = code
        self.lock = threading.RLock()
        self.extra_moves = {}  # moves.json 에 없어 PokeAPI 에서 받은 기술. 다른 프로세스도 쓰도록 방에 함께 저장
        self.size = BATTLE_SIZE  # 예전 방식(마릿수 선택)은 없어졌다. size 인자는 호환용
        self.mode = ""  # MODES 중 하나
        self.practice = None  # 연습 모드면 체육관 번호 (관장이 1번 자리)
        self.practice_smart = 0.0
        self.practice_hello = ""
        self.reset()

    # 저장소에 넣을 때 락과 스프라이트 원본은 뺀다 (스프라이트는 따로 저장)
    def __getstate__(self):
        d = dict(self.__dict__)
        d.pop("lock", None)
        d["sprites"] = {}
        return d

    def __setstate__(self, d):
        self.__dict__.update(d)
        self.lock = threading.RLock()
        self.sprites = {}
        if self.extra_moves:
            with MOVES_LOCK:
                for k, v in self.extra_moves.items():
                    MOVES.setdefault(k, v)

    def reset(self, size=None):
        self.size = clamp_int(size, 1, TEAM_MAX, getattr(self, "size", 3))  # 몇 마리 대전인지
        self.players = []
        self.deadline = None  # 이 시각까지 안 고르면 자동 선택
        self.dl_key = None
        self.arm_seq = 0
        self.sprites = {}  # 이번 요청에서 새로 받은 스프라이트: 키 -> (mime, bytes). 저장소가 따로 보관한다
        self.seq = 0
        self.phase = "waiting"  # waiting -> loading -> battle -> ended
        self.log = []
        self.v = 1
        self.turn = 0
        self.choices = {}
        self.pending = set()
        self.winner = None  # 0, 1, 또는 'draw'
        self.gen = getattr(self, "gen", 0) + 1

    # -- 기록 --
    def snap(self):
        """지금 필드에 나와 있는 두 포켓몬의 모습. 기록 한 줄마다 붙여서 화면 연출과 맞춘다."""
        if len(self.players) < 2 or self.phase not in ("battle", "ended"):
            return None
        out = []
        for p in self.players:
            m = p["team"][p["active"]]
            out.append(
                {
                    "name": m["name"],
                    "id": m["id"],
                    "level": m["level"],
                    "hp": m["hp"],
                    "max": m["stats"]["hp"],
                    "pct": math.ceil(m["hp"] * 100 / m["stats"]["hp"]),
                    "status": m["status"],
                    "conf": m["conf"] > 0,
                    "types": list(F(m, "types")),
                    "front": F(m, "front"),
                    "back": F(m, "back"),
                    "gender": m["gender"],
                    "stages": dict(m["stages"]),
                    "ability": F(m, "abilityName"),
                    "ft": m["hp"] <= 0,
                    "trainer": p["name"],
                    "bench": [x["hp"] <= 0 for x in p["team"]],
                }
            )
        return out

    def say(self, text, kind="", fx=None):
        self.seq += 1
        self.log.append({"i": self.seq, "t": text, "k": kind, "fx": fx, "snap": self.snap()})
        if len(self.log) > 220:  # 방을 통째로 저장하므로 기록은 짧게 유지
            self.log = self.log[-160:]

    def store_sprite(self, data):
        try:
            raw = base64.b64decode(data, validate=True)
        except Exception:
            return None
        if len(raw) > 1_500_000:
            return None
        mime = "image/gif" if raw[:4] == b"GIF8" else "image/png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else None
        if not mime:
            return None
        # Content-addressed: the same image always maps to the same key, so it is stored once.
        # A random key per join stored ~17K copies of the same images (Valkey 93%, 2026-12-02).
        key = hashlib.sha256(raw).hexdigest()[:16]
        self.sprites[key] = (mime, raw)
        return "/rs/" + key

    def nm(self, seat):
        p = self.players[seat]
        return "%s의 %s" % (p["name"], p["team"][p["active"]]["name"])

    def act(self, seat):
        p = self.players[seat]
        return p["team"][p["active"]]

    # -- 입장 --
    def join(self, name, team, uid="", boost=()):
        """boost: 뱃지로 강해진 타입. 서버가 저장된 뱃지로 계산해 넘긴다 (화면에서 보낸 값은 쓰지 않음)."""
        with self.lock:
            if self.phase != "waiting" or len(self.players) >= 2:
                raise ValueError("이미 대전 중인 방이에요. 끝난 뒤 '방 비우기'를 눌러 주세요.")
            allowed = getattr(self, "allowed", None)  # 대회 경기 방: 그 두 사람만
            if allowed and (str(uid or "") not in allowed or any(p.get("uid") == uid for p in self.players)):
                raise ValueError("이 대회 경기의 선수만 들어올 수 있어요.")
            if getattr(self, "mode", "") == "today":
                if not isinstance(team, list) or not (1 <= len(team) <= TODAY_MAX):
                    raise ValueError("오늘 잡은 포켓몬이 1~%d마리 있어야 이 방에 들어갈 수 있어요." % TODAY_MAX)
            elif not isinstance(team, list) or not (BRING_MIN <= len(team) <= TEAM_MAX):
                raise ValueError("포켓몬을 %d~%d마리 데려와 주세요." % (BRING_MIN, TEAM_MAX))
            mons = [build_mon(r, self.store_sprite) for r in team if isinstance(r, dict)]
            for m in mons:
                m["boost"] = sorted(set(boost))
            if not mons or any(not m["moves"] for m in mons):
                raise ValueError("기술이 없는 포켓몬은 출전할 수 없어요.")
            banned = {b["key"] for b in (getattr(self, "bans", None) or {}).get(str(uid or ""), [])}
            hit = [m["name"] for m in mons if m["key"] and m["key"] in banned]
            if hit:  # 대회: 지난 대회 우승에 쓴 포켓몬은 다음 대회 한 번 못 쓴다
                raise ValueError(
                    "지난 대회 우승에 쓴 포켓몬(%s)은 이번 대회에 데려올 수 없어요. 데려갈 포켓몬을 바꿔 주세요."
                    % ", ".join(hit)
                )
            name = (str(name or "").strip() or "트레이너")[:12]
            if self.players and self.players[0]["name"] == name:
                name = name[:10] + " 2"
            pid = secrets.token_hex(8)
            # uid 는 로그인 이메일(전적용 고정 아이디). 화면으로는 보내지 않는다
            for q in self.players:  # 이 방식 이전에 만든 방에서 기다리던 사람
                if "roster" not in q:
                    q["roster"], q["team"], q["pick"] = q["team"], [], None
            # roster = 데려온 포켓몬(최대 6), team = 팀 공개 후 고른 3마리 (고르기 전엔 비어 있다)
            self.players.append(
                {"pid": pid, "uid": str(uid or ""), "name": name, "roster": mons, "team": [], "pick": None, "active": 0}
            )
            self.v += 1
            if len(self.players) == 2:
                self.phase = "select"
                self.deadline = None if getattr(self, "practice", None) else time.time() + SELECT_SECONDS
            return pid

    # -- 팀 공개 후 3마리 고르기 --
    def choose(self, pid, picks, moves=None):
        """picks: 데려온 포켓몬 번호 (첫 번째가 선발). moves: picks 마다 기술 slug 1~4개, 없거나 null 이면 원래 기술."""
        with self.lock:
            seat = self.seat_of(pid)
            if seat is None:
                raise ValueError("이 방의 참가자가 아니에요.")
            if self.phase != "select":
                raise ValueError("지금은 고를 수 없어요.")
            p = self.players[seat]
            if p["pick"] is not None:
                raise ValueError("이미 골랐어요.")
            n = self.pick_count(seat)
            if not isinstance(picks, list) or len(picks) != n:
                raise ValueError("%d마리를 골라 주세요." % n)
            idx = [clamp_int(i, -1, 99, -1) for i in picks]
            if len(set(idx)) != n or any(not (0 <= i < len(p["roster"])) for i in idx):
                raise ValueError("고른 포켓몬이 올바르지 않아요.")
            sets = self._check_moves(p, idx, moves)
            for i, ms in zip(idx, sets):
                if ms is not None:
                    p["roster"][i] = dict(p["roster"][i], moves=ms)
            p["pick"] = idx
            self.v += 1
            if all(q["pick"] is not None for q in self.players):
                self._start_battle()

    def pick_count(self, seat):
        """팀 공개 후 싸울 마릿수. 기본은 3(가진 게 적으면 가진 만큼),
        오늘 잡은 포켓몬 모드는 양쪽이 같은 수로: 3 과 두 사람 중 적게 데려온 수 중 작은 값."""
        if getattr(self, "mode", "") == "today":
            return min([BATTLE_SIZE] + [len(q["roster"]) for q in self.players])
        return min(BATTLE_SIZE, len(self.players[seat]["roster"]))

    @staticmethod
    def _check_moves(p, idx, moves):
        if moves is None:
            return [None] * len(idx)
        if not isinstance(moves, list) or len(moves) != len(idx):
            raise ValueError("기술 선택이 올바르지 않아요.")
        out = []
        for i, ms in zip(idx, moves):
            if ms is None:
                out.append(None)
                continue
            mon = p["roster"][i]
            pool = {mv["slug"]: mv for mv in mon.get("pool") or []}
            if not isinstance(ms, list) or not (1 <= len(ms) <= 4) or len({str(x) for x in ms}) != len(ms):
                raise ValueError("%s의 기술은 1~4개를 겹치지 않게 골라 주세요." % mon["name"])
            ms = [str(x) for x in ms]
            if any(s not in pool for s in ms):
                raise ValueError("%s이(가) 배울 수 없는 기술이 있어요." % mon["name"])
            out.append([{"slug": pool[s]["slug"], "name": pool[s]["name"], "pp": 0, "maxpp": 0} for s in ms])
        return out

    def _start_battle(self):
        for p in self.players:
            p["team"] = [p["roster"][i] for i in p["pick"]]
            p["active"] = 0
            p["side"] = {}
        self.field = {}
        self.phase = "loading"
        self.deadline = None
        self._load_and_start(self.gen)

    def _load_and_start(self, gen):
        slugs = sorted({mv["slug"] for p in self.players for m in p["team"] for mv in m["moves"]})
        results = []
        for slug in slugs:
            data = ensure_move(slug)
            results.append(bool(data))
            if data and slug not in BUNDLED:
                self.extra_moves[slug] = data
        with self.lock:
            if gen != self.gen:
                return
            for p in self.players:
                for m in p["team"]:
                    for mv in m["moves"]:
                        mv["pp"] = mv["maxpp"] = move_data(mv["slug"])["pp"]
            self.phase = "battle"
            self.turn = 1
            self.say("%s vs %s" % (self.players[0]["name"], self.players[1]["name"]), "head")
            if getattr(self, "practice_hello", ""):
                self.say("%s: “%s”" % (self.players[1]["name"], self.practice_hello))
            missing = len(results) - sum(results)
            if missing:
                self.say("기술 %d개의 데이터를 찾지 못해 위력 60 노말 기술로 처리합니다." % missing, "warn")
            for s in (0, 1):
                self.act(s)["went"] = True
                self.say("%s 나왔다!" % josa(self.nm(s), "이", "가"), fx={"k": "in", "s": s})
            self._arm()
            self.v += 1

    # -- 제한 시간 --
    def _arm(self):
        """고를 차례가 새로 오면 제한 시간을 다시 건다. 방금 생긴 기록만큼 연출 시간을 더 준다."""
        if self.phase != "battle" or getattr(self, "practice", None):  # 연습은 제한 시간 없음
            self.deadline = None
            return
        key = (self.turn, bool(self.pending))
        if key != self.dl_key:
            self.dl_key = key
            grace = min(10.0, 0.7 * (self.seq - self.arm_seq))
            self.arm_seq = self.seq
            self.deadline = time.time() + TURN_SECONDS + grace

    def tick(self):
        """제한 시간이 지났으면 아직 안 고른 사람 대신 골라 준다."""
        with self.lock:
            if self.phase == "select" and self.deadline and time.time() >= self.deadline:
                for seat, p in enumerate(self.players):
                    if p["pick"] is None:  # 시간 안에 못 고르면 데려온 순서대로 앞의 마릿수만큼, 저장한 기술로
                        idx = list(range(self.pick_count(seat)))
                        sets = self._check_moves(p, idx, [p["roster"][i].get("pref") or None for i in idx])
                        for i, ms in zip(idx, sets):
                            if ms is not None:
                                p["roster"][i] = dict(p["roster"][i], moves=ms)
                        p["pick"] = idx
                self.v += 1
                self._start_battle()
                return
            if self.phase != "battle" or not self.deadline or time.time() < self.deadline:
                return
            for seat in (0, 1):
                if self.phase != "battle":
                    break
                need = self.need(seat)
                if need not in ("move", "switch"):
                    continue
                p = self.players[seat]
                self.say("%s 시간 초과! 자동으로 골랐어요" % p["name"], "warn")
                if need == "switch":
                    kind = "switch"
                    idx = next(i for i, m in enumerate(p["team"]) if m["hp"] > 0 and i != p["active"])
                else:
                    kind = "move"
                    usable = [i for i, mv in enumerate(F(self.act(seat), "moves")) if mv["pp"] > 0]
                    idx = random.choice(usable) if usable else -1
                self.action(p["pid"], kind, idx)

    def left(self):
        if self.phase not in ("battle", "select") or not self.deadline:
            return None
        return max(0.0, self.deadline - time.time())

    # -- 행동 접수 --
    def seat_of(self, pid):
        for i, p in enumerate(self.players):
            if p["pid"] == pid:
                return i
        return None

    def need(self, seat):
        if self.phase == "select":
            return "wait" if self.players[seat]["pick"] is not None else "pick"
        if self.phase != "battle":
            return None
        if self.pending:
            return "switch" if seat in self.pending else "wait"
        return "wait" if seat in self.choices or self.locked(seat) else "move"

    def action(self, pid, kind, idx):
        with self.lock:
            seat = self.seat_of(pid)
            if seat is None:
                raise ValueError("이 방의 참가자가 아니에요.")
            need = self.need(seat)
            if need not in ("move", "switch"):
                raise ValueError("지금은 고를 수 없어요.")
            p = self.players[seat]
            idx = clamp_int(idx, -1, 9, -2)
            if kind == "switch":
                if not (0 <= idx < len(p["team"])) or idx == p["active"] or p["team"][idx]["hp"] <= 0:
                    raise ValueError("그 포켓몬은 내보낼 수 없어요.")
                if need == "move" and self.trapped(seat):
                    raise ValueError("묶여 있어서 교체할 수 없어요.")
            elif kind == "move" and need == "move":
                moves = F(self.act(seat), "moves")
                if idx == -1:
                    if any(mv["pp"] > 0 for mv in moves):
                        raise ValueError("아직 쓸 수 있는 기술이 있어요.")
                elif not (0 <= idx < len(moves)) or moves[idx]["pp"] <= 0:
                    raise ValueError("그 기술은 쓸 수 없어요.")
            else:
                raise ValueError("교체할 포켓몬을 골라 주세요.")

            if need == "switch":
                self._switch_in(seat, idx)
                self.pending.discard(seat)
                if not self.pending:
                    self.turn += 1
            else:
                self.choices[seat] = (kind, idx)
            self._run()
            self._arm()
            self.v += 1

    # -- 턴 진행 --
    def _run(self):
        """양쪽이 다 골랐으면 턴을 진행한다. 모으는 기술처럼 이어서 쓰는 쪽은 대신 채운다."""
        for _ in range(8):
            if self.phase != "battle" or self.pending:
                return
            for s in (0, 1):
                if s not in self.choices and self.locked(s):
                    self.choices[s] = ("move", 0)
            if len(self.choices) < 2:
                return
            self._resolve()

    def _switch_in(self, seat, idx, forced=False):
        p = self.players[seat]
        old = p["team"][p["active"]]
        if old["hp"] > 0 and not forced:
            self.say("%s, 돌아와!" % self.nm(seat), fx={"k": "out", "s": seat})
        passed = self.leaving(seat)
        fresh_volatile(old)
        p["active"] = idx
        fresh_volatile(p["team"][idx])
        p["team"][idx]["went"] = True
        self.say("%s 나왔다!" % josa(self.nm(seat), "이", "가"), fx={"k": "in", "s": seat})
        self.arrive(seat, passed)

    def _speed(self, seat):
        m = self.act(seat)
        v = F(m, "stats")["spe"] * stage_mult(m["stages"]["spe"])
        if self.side(seat).get("tailwind"):
            v *= 2
        return v * (0.5 if m["status"] == "par" else 1)

    def _resolve(self):
        self.say("%d턴" % self.turn, "turn")
        ch = self.choices
        self.choices = {}
        tie = {0: random.random(), 1: random.random()}
        for s in sorted((s for s in ch if ch[s][0] == "switch"), key=lambda s: (-self._speed(s), tie[s])):
            self._switch_in(s, ch[s][1])

        def prio(s):
            idx = ch[s][1]
            moves = F(self.act(s), "moves")
            c = self.cont(s)
            if c:
                p = move_data(c["slug"])["prio"]
            else:
                p = move_data(moves[idx]["slug"])["prio"] if 0 <= idx < len(moves) else 0
            spe = self._speed(s) * (-1 if self.fld().get("trickRoom") else 1)
            return (-p, -spe, tie[s])

        self._ch, self._moved = ch, set()
        actives = [p["active"] for p in self.players]
        for s in sorted((s for s in ch if ch[s][0] == "move"), key=prio):
            if self.players[s]["active"] != actives[s]:  # 날려버리기 등으로 이미 교체당했다
                continue
            self._use_move(s, ch[s][1])
            self._moved.add(s)
            self._log_faints()

        # 턴 끝: 상태이상 피해
        for s in (0, 1):
            m = self.act(s)
            if m["hp"] > 0 and m["status"] in ("brn", "psn", "tox"):
                mx = m["stats"]["hp"]
                if m["status"] == "brn":
                    d, why = mx // 16, "화상"
                elif m["status"] == "psn":
                    d, why = mx // 8, "독"
                else:
                    d, why = mx * m["toxN"] // 16, "맹독"
                    m["toxN"] = min(15, m["toxN"] + 1)
                code = m["status"]
                m["hp"] = max(0, m["hp"] - max(1, d))
                self.say(
                    "%s %s 데미지를 입었다" % (josa(self.nm(s), "은", "는"), why), fx={"k": "dot", "s": s, "c": code}
                )
            m["flinch"] = False
            m["protect"] = False
        self._log_faints()
        self.end_turn()
        self._log_faints()

        alive = [any(m["hp"] > 0 for m in p["team"]) for p in self.players]
        if not all(alive):
            self.phase = "ended"
            self.winner = "draw" if not any(alive) else (0 if alive[0] else 1)
            self.say("무승부!" if self.winner == "draw" else "%s의 승리!" % self.players[self.winner]["name"], "head")
            return
        self.pending = {s for s in (0, 1) if self.act(s)["hp"] <= 0}
        for s in (0, 1):  # 유턴·배턴터치처럼 스스로 교체하는 기술
            if self.side(s).pop("leave", None) and self.act(s)["hp"] > 0 and self.bench(s):
                self.pending.add(s)
        if not self.pending:
            self.turn += 1

    def _log_faints(self):
        for s in (0, 1):
            m = self.act(s)
            if m["hp"] <= 0 and not m["faintLogged"]:
                m["faintLogged"] = True
                m["status"] = None
                self.say("%s 쓰러졌다!" % josa(self.nm(s), "은", "는"), "faint", fx={"k": "faint", "s": s})

    def _stage(self, seat, stat, change, by_foe=False):
        m = self.act(seat)
        if by_foe and change < 0 and self.side(seat).get("mist"):
            self.say("%s 흰안개에 보호받고 있다" % josa(self.nm(seat), "은", "는"))
            return False
        if F(m, "ability") == "simple":
            change *= 2
        cur = m["stages"][stat]
        new = max(-6, min(6, cur + change))
        who = self.nm(seat)
        if new == cur:
            self.say(
                "%s의 %s 더 %s 않는다" % (who, josa(STAT_KO[stat], "은", "는"), "오르지" if change > 0 else "내려가지")
            )
            return False
        m["stages"][stat] = new
        word = ("크게 " if abs(change) >= 2 else "") + ("올라갔다" if change > 0 else "떨어졌다")
        self.say(
            "%s의 %s %s" % (who, josa(STAT_KO[stat], "이", "가"), word),
            fx={"k": "stage", "s": seat, "d": 1 if change > 0 else -1},
        )
        return True

    def _ailment(self, seat, ail, by_foe=True):
        m = self.act(seat)
        who = self.nm(seat)
        types = F(m, "types")
        terrain = (self.fld().get("terrain") or {}).get("kind")
        if by_foe and self.side(seat).get("safeguard"):
            self.say("%s 신비의부적에 보호받고 있다" % josa(who, "은", "는"))
            return False
        if self.grounded(m) and (terrain == "misty" or (terrain == "electric" and ail == "sleep")):
            self.say("%s 필드에 보호받고 있다" % josa(who, "은", "는"))
            return False
        if ail == "sleep" and F(m, "ability") in ("insomnia", "vital-spirit"):
            self.say("%s 잠들지 않는다" % josa(who, "은", "는"))
            return False
        if ail == "confusion":
            if m["conf"] > 0:
                return False
            m["conf"] = random.randint(2, 5)
            self.say("%s 혼란에 빠졌다" % josa(who, "은", "는"), fx={"k": "status", "s": seat, "c": "conf"})
            return True
        code = {"paralysis": "par", "burn": "brn", "poison": "psn", "tox": "tox", "sleep": "slp", "freeze": "frz"}.get(
            ail
        )
        if not code or m["status"]:
            return False
        immune = {
            "par": ["electric"],
            "brn": ["fire"],
            "psn": ["poison", "steel"],
            "tox": ["poison", "steel"],
            "frz": ["ice"],
        }.get(code, [])
        if any(t in types for t in immune) or (code == "par" and F(m, "ability") == "limber"):
            self.say("%s에게는 효과가 없는 것 같다" % who)
            return False
        m["status"] = code
        m["stTurns"] = random.randint(2, 4) if code == "slp" else 0
        m["toxN"] = 1
        self.say(
            "%s %s 상태가 되었다" % (josa(who, "은", "는"), STATUS_KO[code]), fx={"k": "status", "s": seat, "c": code}
        )
        return True

    def _damage(self, u, t, d, power, mtype, eff):
        cls = d["cls"]
        a_key, d_key = ("atk", "def") if cls == "physical" else ("spa", "spd")
        atk = F(u, "stats")[a_key] * stage_mult(u["stages"][a_key])
        s_key = {"def": "spd", "spd": "def"}[d_key] if self.fld().get("wonderRoom") else d_key
        dfn = F(t, "stats")[s_key] * stage_mult(t["stages"][d_key])
        stage, force, block, mult, tside = self.damage_mods(u, t, d, d.get("crit") or 0)
        crit = not block and (force or random.random() < [1 / 24, 1 / 8, 1 / 2, 1][min(3, stage)])
        if mtype and not crit and tside.get("reflect" if cls == "physical" else "screen"):
            mult *= 0.5
        dmg = ((2 * u["level"] / 5 + 2) * power * atk / max(1, dfn)) / 50 + 2
        if mtype and mtype in F(u, "types"):
            dmg *= 1.5
        if mtype and mtype in u.get("boost", ()):
            dmg *= BADGE_BOOST
        dmg *= eff * mult * (1.5 if crit else 1) * random.uniform(0.85, 1.0)
        if u["status"] == "brn" and cls == "physical":
            dmg *= 0.5
        return max(1, int(dmg)), crit

    @staticmethod
    def _hurt(m, dmg):
        """기술 피해를 준다. 자주 쓰는 포켓몬은 아주 드물게 HP 1 로 버틴다. 버텼으면 True."""
        if dmg >= m["hp"] > 0 and m.get("bond", 0) >= BOND_MIN and random.random() < BOND_CHANCE:
            m["hp"] = 1
            return True
        m["hp"] = max(0, m["hp"] - dmg)
        return False

    def _say_endure(self, seat):
        self.say(
            "%s 트레이너를 실망시키지 않기 위해 버텼다!" % josa(self.nm(seat), "은", "는"),
            "eff",
            fx={"k": "endure", "s": seat},
        )

    def _can_act(self, seat, slug):
        """행동 전 확인 (반동, 풀죽음, 잠듦, 얼음, 마비, 헤롱헤롱, 혼란). 못 움직이면 False"""
        u = self.act(seat)
        who = self.nm(seat)
        whoT = josa(who, "은", "는")
        v = self.vol(u)
        if u["recharge"]:
            u["recharge"] = False
            self.say("%s 반동으로 움직일 수 없다" % whoT)
            return False
        if u["flinch"]:
            self.say("%s 풀이 죽어 기술을 쓸 수 없다" % whoT)
            return False
        if u["status"] == "slp":
            u["stTurns"] -= 1
            if u["stTurns"] > 0:
                if slug in ("sleep-talk", "snore"):
                    self.say("%s 잠든 채로 움직였다" % whoT)
                else:
                    self.say("%s 쿨쿨 잠들어 있다" % whoT, fx={"k": "status", "s": seat, "c": "slp"})
                    return False
            else:
                u["status"] = None
                self.say("%s 눈을 떴다" % whoT)
        if u["status"] == "frz":
            if random.random() < 0.2:
                u["status"] = None
                self.say("%s의 얼음이 녹았다" % who)
            else:
                self.say("%s 얼어서 움직일 수 없다" % whoT, fx={"k": "status", "s": seat, "c": "frz"})
                return False
        if u["status"] == "par" and random.random() < 0.25:
            self.say("%s 몸이 저려서 움직일 수 없다" % whoT, fx={"k": "status", "s": seat, "c": "par"})
            return False
        if v.get("attract") is not None:
            if random.random() < 0.5:
                self.say("%s 헤롱헤롱해서 기술을 쓸 수 없었다" % whoT)
                return False
        if u["conf"] > 0:
            u["conf"] -= 1
            if u["conf"] == 0:
                self.say("%s의 혼란이 풀렸다" % who)
            else:
                self.say("%s 혼란해 있다" % whoT, fx={"k": "status", "s": seat, "c": "conf"})
                if random.random() < 1 / 3:
                    dmg, _ = self._damage(u, u, {"cls": "physical", "crit": 0}, 40, None, 1)
                    endured = self._hurt(u, dmg)
                    self.say("영문도 모른 채 자신을 공격했다", fx={"k": "hit", "s": seat, "t": "normal", "eff": 1})
                    if endured:
                        self._say_endure(seat)
                    return False
        return True

    def _use_move(self, seat, idx):
        u = self.act(seat)
        if u["hp"] <= 0:
            return
        v = self.vol(u)
        moves = F(u, "moves")
        c = self.cont(seat)  # 모으던 기술·난동·참기는 고른 것과 상관없이 이어서 쓴다
        if c:
            want = c["slug"]
        else:
            enc = v.get("encore")
            if enc and idx >= 0:
                j = next((i for i, m in enumerate(moves) if m["slug"] == enc["slug"] and m["pp"] > 0), None)
                if j is None:
                    v.pop("encore")
                else:
                    idx = j
            want = moves[idx]["slug"] if 0 <= idx < len(moves) else "struggle"
        v.pop("dbond", None)
        v.pop("grudge", None)
        if not self._can_act(seat, want):
            self.interrupt(u)
            return

        # 기술 고르기
        if c:
            mv = {"slug": c["slug"], "name": c["name"]}
            d = move_data(c["slug"])
        elif idx == -1 or not (0 <= idx < len(moves)):
            mv = {"slug": "struggle", "name": "발버둥"}
            d = dict(FALLBACK, power=50, acc=None, type=None, fallback=False)
        else:
            mv = moves[idx]
            if not self.may_use(seat, mv, move_data(mv["slug"])):
                return
            mv["pp"] = max(0, mv["pp"] - 1)
            d = move_data(mv["slug"])
        self._landed = False
        self._exec(seat, mv, d, idx)
        slug = mv["slug"]
        if slug in FX.RAMPAGE:  # 역린 등: 2~3턴 계속 쓰고 끝나면 혼란
            r = v.get("rampage")
            if not self._landed:
                v.pop("rampage", None)
            elif r is None:
                v["rampage"] = {"slug": slug, "name": mv["name"], "n": random.randint(1, 2)}
            else:
                r["n"] -= 1
                if r["n"] <= 0:
                    v.pop("rampage")
                    if u["hp"] > 0:
                        self.say("%s 난동을 부리다 지쳤다" % josa(self.nm(seat), "은", "는"))
                        self._ailment(seat, "confusion", by_foe=False)
        v["last"] = slug
        if slug not in FX.NO_CALL:
            self.lastAny = slug

    def _exec(self, seat, mv, d, idx=-1, mult=1.0):
        """기술 하나를 실제로 쓴다. 손가락흔들기처럼 다른 기술을 불러 쓸 때도 여기로 온다."""
        u, t = self.act(seat), self.act(1 - seat)
        uv, tv = self.vol(u), self.vol(t)
        who, foe = self.nm(seat), self.nm(1 - seat)
        whoT = josa(who, "은", "는")
        slug = mv["slug"]
        if uv.get("electrify") or (self.fld().get("ion") and d["type"] == "normal"):
            d = dict(d, type="electric")
        if uv.get("powder") and d["type"] == "fire":
            uv.pop("powder")
            self.say("%s의 %s!" % (who, mv["name"]), "move")
            u["hp"] = max(0, u["hp"] - max(1, u["stats"]["hp"] // 4))
            self.say("분진이 불꽃에 터졌다", fx={"k": "recoil", "s": seat})
            return
        if slug == "snore" and u["status"] != "slp":
            self.say("%s의 %s!" % (who, mv["name"]), "move")
            self.say("그러나 실패했다")
            return
        if slug in FX.CHARGE:
            if uv.get("charge"):
                uv.pop("charge")
                uv.pop("invuln", None)
            else:
                self.start_charge(seat, mv, slug)
                return
        fx = {
            "k": "move",
            "slug": slug,
            "s": seat,
            "t": d["type"] or "normal",
            "c": d["cls"],
            "self": d["target"] in SELF_TARGETS or slug in FX.PROTECT or slug == "rest",
        }
        cine = u.get("cine") or {}
        if slug in cine and not u["tf"] and slug not in u.setdefault("cineUsed", []):
            # 대회 우승 기술: 이 대전에서 처음 쓸 때 한 번 시네마틱 (기술 효과는 그대로)
            u["cineUsed"].append(slug)
            fx["cine"] = {
                "id": u["id"],
                "shiny": u["shiny"],
                "front": u["front"],
                "name": u["name"],
                "label": cine[slug],
                "move": mv["name"],
            }
        self.say("%s의 %s!" % (who, mv["name"]), "move", fx=fx)
        if slug not in FX.PROTECT and slug not in ("endure", "quick-guard"):
            u["protectCount"] = 0

        # 따로 처리하는 기술
        if slug in FX.PROTECT:
            if random.random() < 0.5 ** u["protectCount"]:
                u["protect"] = True
                uv["protKind"] = slug
                u["protectCount"] += 1
                self.say("%s 방어 태세에 들어갔다" % whoT, fx={"k": "protect", "s": seat})
            else:
                u["protectCount"] = 0
                self.say("그러나 실패했다")
            return
        if slug == "rest":
            if u["hp"] >= u["stats"]["hp"] or F(u, "ability") in ("insomnia", "vital-spirit"):
                self.say("그러나 실패했다")
                return
            u["hp"] = u["stats"]["hp"]
            u["status"], u["stTurns"] = "slp", 3
            self.say("%s 잠들어서 체력을 회복했다" % whoT, fx={"k": "heal", "s": seat})
            return
        if slug == "transform":
            if t["hp"] <= 0 or u["tf"] or t["tf"] or t["protect"]:
                self.say("그러나 실패했다")
                return
            u["tf"] = {
                "types": list(F(t, "types")),
                "stats": dict(F(t, "stats"), hp=u["stats"]["hp"]),
                "moves": [{"slug": m["slug"], "name": m["name"], "pp": 5, "maxpp": 5} for m in F(t, "moves")],
                "front": t["front"],
                "back": t["back"],
                "ability": F(t, "ability"),
                "abilityName": F(t, "abilityName"),
                "look": t["name"],
            }
            u["stages"] = dict(t["stages"])
            self.say("%s %s 변신했다" % (whoT, josa(t["name"], "으로", "로")), fx={"k": "transform", "s": seat})
            return
        if slug == "bide":  # 참기: 2턴 동안 받은 데미지를 두 배로 돌려준다
            b = uv.get("bide")
            if not b:
                uv["bide"] = {"slug": slug, "name": mv["name"], "n": 2, "dmg": 0}
                self.say("%s 참기 시작했다" % whoT)
                return
            b["n"] -= 1
            if b["n"] > 0:
                self.say("%s 참고 있다" % whoT)
                return
            uv.pop("bide")
            if not b["dmg"] or t["hp"] <= 0:
                self.say("그러나 실패했다")
                return
            self.hit(seat, 2 * b["dmg"], d, slug)
            self.say("%s 참았던 힘을 풀어냈다" % whoT, "dmg", fx={"k": "hit", "s": 1 - seat, "t": "normal", "eff": 1})
            self._landed = True
            return

        status_move = d["cls"] == "status"
        if status_move:
            seat2 = self.mirror_status(seat, d)  # 매직코트로 튕겨 내거나 가로채기에 뺏기면 상대 자리에서 쓴다
            if seat2 != seat:
                return self._status(seat2, mv, d, -1)
        self_target = d["target"] in SELF_TARGETS
        field_move = d["target"] in ("entire-field", "opponents-field", "all-pokemon", "users-field")
        mtype = d["type"]

        if not self_target and not field_move:
            if t["hp"] <= 0:
                self.say("그러나 상대가 없다")
                return
            if self.blocked_by_guard(seat, slug, d):
                self.interrupt(u)
                return
            if slug in ("sucker-punch", "thunderclap") and not self.foe_will_attack(seat):
                self.say("그러나 실패했다")
                return
            if status_move and tv.get("sub") and slug not in FX.SOUND:
                self.say("그러나 실패했다")
                return
            ohko = d["cat"] == "ohko"
            hide = tv.get("invuln")
            sure = uv.pop("lockOn", None) or (tv.get("tele") and not ohko)
            if hide and not sure and slug not in FX.HITS_HIDDEN.get(hide, {}):
                hit = False
            elif ohko:
                hit = u["level"] >= t["level"] and random.random() * 100 < 30 + u["level"] - t["level"]
            elif d["acc"] is None or sure:
                hit = True
            else:
                eva = t["stages"]["eva"] if not tv.get("ident") else min(0, t["stages"]["eva"])
                acc = d["acc"] * acc_mult(u["stages"]["acc"] - eva) * (5 / 3 if self.fld().get("gravity") else 1)
                hit = random.random() * 100 < acc
            if not hit:
                self.say("그러나 %s에게는 맞지 않았다" % foe, fx={"k": "miss", "s": 1 - seat})
                self.interrupt(u)
                return

        if status_move:
            return self._status(seat, mv, d, idx)

        if slug in FX.NO_ITEM:
            self.say("이 게임에는 도구가 없어서 실패했다")
            return
        eff = self.eff_of(u, t, mtype) if mtype else 1.0
        if eff == 0:
            self.say("%s에게는 효과가 없는 것 같다" % foe)
            return
        if slug in ("future-sight", "doom-desire"):
            fs = self.side(1 - seat)
            if fs.get("future"):
                self.say("그러나 실패했다")
                return
            fs["future"] = {"n": 3, "seat": seat, "mon": self.players[seat]["active"], "slug": slug, "name": mv["name"]}
            self.say("%s 미래를 내다봤다 (2턴 뒤에 공격)" % whoT)
            return
        if slug == "present" and random.random() < 0.2:
            t["hp"] = min(t["stats"]["hp"], t["hp"] + t["stats"]["hp"] // 4)
            self.say("%s 체력을 회복했다" % josa(foe, "은", "는"), fx={"k": "heal", "s": 1 - seat})
            return
        if slug in FX.SCREEN_BREAK:
            fs = self.side(1 - seat)
            if fs.pop("reflect", None) or fs.pop("screen", None):
                self.say("벽이 깨졌다")
        before = t["hp"]
        hits, any_crit, endured = 1, False, False
        fixed = self.fixed_damage(seat, slug)
        if fixed is False or (slug == "spit-up" and not uv.get("stock")):
            self.say("그러나 실패했다")
            return
        if d["cat"] == "ohko":
            endured = self.hit(seat, t["hp"], d, slug)
        elif fixed is not None:
            endured = self.hit(seat, fixed, d, slug)
        elif slug == "psywave":
            endured = self.hit(seat, max(1, u["level"] * random.randint(50, 150) // 100), d, slug)
        elif slug in FIXED_DAMAGE:
            endured = self.hit(seat, FIXED_DAMAGE[slug](u, t), d, slug)
            if slug == "final-gambit":
                u["hp"] = 0
        else:
            power = max(1, int(self.power_of(seat, mv, d, eff) * mult))
            n = random.randint(d["minHits"], d["maxHits"]) if d.get("minHits") and d.get("maxHits") else 1
            if slug == "beat-up":
                n = sum(1 for m in self.players[seat]["team"] if m["hp"] > 0 and not m["status"])
            hits = 0
            for _ in range(max(1, n)):
                dmg, crit = self._damage(u, t, d, power, mtype, eff)
                any_crit = any_crit or crit
                endured = self.hit(seat, dmg, d, slug) or endured
                hits += 1
                if t["hp"] <= 0:
                    break
        if slug == "spit-up":
            uv.pop("stock", None)
        dealt = before - t["hp"]
        self._landed = True
        if dealt:
            self.say(
                "%s의 체력 -%d%%" % (foe, math.ceil(dealt * 100 / t["stats"]["hp"])),
                "dmg",
                fx={
                    "k": "hit",
                    "s": 1 - seat,
                    "t": mtype or "normal",
                    "eff": eff,
                    "crit": any_crit,
                    "ohko": d["cat"] == "ohko",
                },
            )
        if d["cat"] == "ohko":
            self.say("일격필살!", "eff")
        if any_crit:
            self.say("급소에 맞았다!", "eff")
        if eff > 1:
            self.say("효과가 굉장했다!", "eff")
        elif eff < 1:
            self.say("효과가 별로인 듯하다", "eff")
        if hits > 1:
            self.say("%d번 맞았다" % hits)
        if endured and t["hp"] > 0:
            self._say_endure(1 - seat)
        if tv.pop("endureHit", None):
            self.say("%s 공격을 버텼다" % josa(foe, "은", "는"))

        heal_ok = not uv.get("healBlock")
        if slug == "struggle":
            u["hp"] = max(0, u["hp"] - max(1, u["stats"]["hp"] // 4))
            self.say("%s 반동 데미지를 입었다" % whoT, fx={"k": "recoil", "s": seat})
        elif d["drain"] > 0 and dealt and heal_ok:
            u["hp"] = min(u["stats"]["hp"], u["hp"] + max(1, dealt * d["drain"] // 100))
            self.say("%s 체력을 흡수했다" % whoT, fx={"k": "heal", "s": seat})
        elif d["drain"] < 0 and dealt:
            u["hp"] = max(0, u["hp"] - max(1, dealt * -d["drain"] // 100))
            self.say("%s 반동 데미지를 입었다" % whoT, fx={"k": "recoil", "s": seat})

        # 추가 효과
        if d["sc"] and random.random() * 100 < (d["scChance"] or 100):
            to = seat if d["cat"] == "damage-raise" else 1 - seat
            if self.act(to)["hp"] > 0:
                for st, chg in d["sc"]:
                    self._stage(to, st, chg, by_foe=to != seat)
        if t["hp"] > 0 and dealt:
            if d["ail"] in FX_AILMENTS and random.random() * 100 < (d["ailChance"] or 100):
                self._ailment(1 - seat, d["ail"])
            if d["flinch"] and random.random() * 100 < d["flinch"]:
                t["flinch"] = True
        self.after_damage(seat, mv, d, idx, dealt)
        if slug in RECHARGE_MOVES and u["hp"] > 0:
            u["recharge"] = True

    def _status(self, seat, mv, d, idx):
        """변화 기술. 따로 처리하는 기술(move_fx)이 먼저, 나머지는 능력치·상태이상·회복"""
        t = self.act(1 - seat)
        slug = mv["slug"]
        foe = self.nm(1 - seat)
        self._landed = True
        if self.status_special(seat, mv, d, idx):
            return
        done = slug in ("stockpile", "tidy-up", "take-heart", "lunar-blessing", "refresh")
        self_target = d["target"] in SELF_TARGETS
        to = seat if self_target else 1 - seat
        if not self_target and slug == "thunder-wave" and type_eff("electric", F(t, "types")) == 0:
            self.say("%s에게는 효과가 없는 것 같다" % foe)
            return
        for st, chg in d["sc"]:
            self._stage(to, st, chg, by_foe=to != seat)
            done = True
        if d["ail"] not in ("none", "unknown") and not self_target:
            ail = "tox" if slug == "toxic" else d["ail"]
            if ail in ("paralysis", "burn", "poison", "tox", "sleep", "freeze", "confusion"):
                if not self._ailment(1 - seat, ail):
                    self.say("그러나 실패했다")
                done = True
        if d["heal"] > 0:
            m = self.act(to)
            if self.vol(m).get("healBlock"):
                self.say("그러나 회복할 수 없다")
            elif m["hp"] >= m["stats"]["hp"]:
                self.say("그러나 체력이 가득 차 있다")
            else:
                m["hp"] = min(m["stats"]["hp"], m["hp"] + max(1, m["stats"]["hp"] * d["heal"] // 100))
                self.say("%s 체력을 회복했다" % josa(self.nm(to), "은", "는"), fx={"k": "heal", "s": to})
            done = True
        if slug == "defog":
            for s in (0, 1):
                sd = self.side(s)
                for k in ("rock", "spikes", "tspikes", "web") + (
                    ("reflect", "screen", "safeguard", "mist") if s != seat else ()
                ):
                    sd.pop(k, None)
            self.say("주변의 장애물을 날려 버렸다")
            done = True
        if not done:
            self.say("그러나 아무 일도 일어나지 않았다 (이 기술의 효과는 아직 구현되지 않았어요)")

    # -- 팀 공개 화면 --
    def _select_view(self, seat):
        """seat 가 None 이면 관전자. 상대(관전자는 양쪽) 포켓몬은 공개 정보만: 이름·레벨·타입·그림."""

        def public(m):
            return {
                "name": m["name"],
                "id": m["id"],
                "level": m["level"],
                "types": m["types"],
                "front": m["front"],
                "gender": m["gender"],
            }

        def mine(m):
            return dict(
                public(m),
                key=m.get("key", ""),  # 화면이 고른 기술을 포켓몬별로 기억할 때 쓴다
                abilityName=m["abilityName"],
                stats=m["stats"],
                moves=[
                    {
                        "slug": mv["slug"],
                        "name": mv["name"],
                        **{k: move_data(mv["slug"])[k] for k in ("type", "cls", "power", "acc")},
                    }
                    for mv in m["moves"]
                ],
                pool=[  # 기술 고르기 화면: PP·상성 표시와 추천 기술 자동 선택에 쓰는 값까지
                    dict(mv, **{k: move_data(mv["slug"]).get(k) for k in POOL_KEYS}) for mv in m.get("pool") or []
                ],
            )

        out = {
            "limit": SELECT_SECONDS,
            "battleSize": self.pick_count(seat if seat is not None else 0),
            "mode": getattr(self, "mode", ""),
            "players": [
                {
                    "name": p["name"],
                    "chosen": p["pick"] is not None,
                    "roster": [(mine if i == seat else public)(m) for m in p["roster"]],
                }
                for i, p in enumerate(self.players)
            ],
        }
        if seat is not None:
            out["myPick"] = self.players[seat]["pick"]
        return out

    # -- 관전 화면에 보낼 상태 --
    def spectate(self, known_v, since=-1):
        """관전자용. 누구 편도 아니므로 양쪽 모두 공개 정보만 (체력은 %, 기술·PP·교체 대기 포켓몬 정보 없음).
        관전자가 한쪽 선수에게 상대 정보를 알려 줄 수 없게 선수 화면보다 더 적게 보낸다."""
        with self.lock:
            if known_v == self.v:
                return {"same": True, "v": self.v, "left": self.left()}
            if self.phase == "select":
                return {
                    "v": self.v,
                    "phase": "select",
                    "seat": 0,
                    "names": [p["name"] for p in self.players],
                    "need": "watch",
                    "left": self.left(),
                    "limit": SELECT_SECONDS,
                    "log": [],
                    "select": self._select_view(None),
                }

            def public(snap):
                if not snap:
                    return snap
                s2 = [dict(x) for x in snap]
                for x in s2:
                    x.pop("hp", None)
                    x.pop("max", None)
                return s2

            new = [e for e in self.log if e["i"] > since]
            new = new[-60:] if since < 0 else new[-200:]
            out = {
                "v": self.v,
                "phase": self.phase,
                "turn": self.turn,
                "seat": 0,
                "size": self.size,
                "names": [p["name"] for p in self.players],
                "need": "watch",
                "winner": None,
                "left": self.left(),
                "limit": TURN_SECONDS,
                "log": [dict(e, snap=public(e["snap"])) for e in new],
                "snap": public(self.snap()),
            }
            if self.winner is not None:
                out["winner"] = "draw" if self.winner == "draw" else self.players[self.winner]["name"]
            return out

    # -- 화면에 보낼 상태 --
    def view(self, pid, known_v, since=-1):
        with self.lock:
            seat = self.seat_of(pid)
            if seat is None:
                return {"gone": True}
            if known_v == self.v:
                return {"same": True, "v": self.v, "left": self.left()}
            if self.phase == "select":
                return {
                    "v": self.v,
                    "phase": "select",
                    "seat": seat,
                    "names": [p["name"] for p in self.players],
                    "need": self.need(seat),
                    "left": self.left(),
                    "limit": SELECT_SECONDS,
                    "log": [],
                    "select": self._select_view(seat),
                }
            out = {
                "v": self.v,
                "phase": self.phase,
                "turn": self.turn,
                "seat": seat,
                "size": self.size,
                "names": [p["name"] for p in self.players],
                "need": self.need(seat),
                "winner": None,
                "left": self.left(),
                "limit": TURN_SECONDS,
            }

            def mine_only(snap):  # 상대의 정확한 체력 숫자는 보내지 않는다
                if not snap:
                    return snap
                s2 = [dict(x) for x in snap]
                s2[1 - seat].pop("hp", None)
                s2[1 - seat].pop("max", None)
                return s2

            new = [e for e in self.log if e["i"] > since]
            new = new[-60:] if since < 0 else new[-200:]
            out["log"] = [dict(e, snap=mine_only(e["snap"])) for e in new]
            out["snap"] = mine_only(self.snap())
            if self.phase == "battle":
                out["trapped"] = self.trapped(seat)  # 묶여서 교체할 수 없다
                out["locked"] = self.locked(seat)  # 모으는 기술 등으로 이번 턴은 고르지 않는다
            if self.winner is not None:
                out["winner"] = "draw" if self.winner == "draw" else ("you" if self.winner == seat else "opp")
            me = self.players[seat]

            def own(m):
                return {
                    "name": m["name"],
                    "look": (m["tf"] or {}).get("look"),
                    "level": m["level"],
                    "hp": m["hp"],
                    "maxhp": m["stats"]["hp"],
                    "status": m["status"],
                    "conf": m["conf"] > 0,
                    "types": F(m, "types"),
                    "front": F(m, "front"),
                    "back": F(m, "back"),
                    "abilityName": F(m, "abilityName"),
                    "stages": m["stages"],
                    "gender": m["gender"],
                    "moves": [
                        dict(
                            slug=mv["slug"],
                            name=mv["name"],
                            pp=mv["pp"],
                            maxpp=mv["maxpp"],
                            type=move_data(mv["slug"])["type"],
                            cls=move_data(mv["slug"])["cls"],
                            power=move_data(mv["slug"])["power"],
                            acc=move_data(mv["slug"])["acc"],
                            boost=move_data(mv["slug"])["type"] in m.get("boost", ()),
                        )
                        for mv in F(m, "moves")
                    ],
                }

            out["you"] = {"active": me["active"], "team": [own(m) for m in me["team"]]}
            if len(self.players) == 2:
                op = self.players[1 - seat]
                a = op["team"][op["active"]]
                out["opp"] = {
                    "name": op["name"],
                    "bench": [{"fainted": m["hp"] <= 0, "active": i == op["active"]} for i, m in enumerate(op["team"])],
                    "active": {
                        "name": a["name"],
                        "look": (a["tf"] or {}).get("look"),
                        "level": a["level"],
                        "hpPct": math.ceil(a["hp"] * 100 / a["stats"]["hp"]),
                        "status": a["status"],
                        "conf": a["conf"] > 0,
                        "types": F(a, "types"),
                        "front": F(a, "front"),
                        "stages": a["stages"],
                        "gender": a["gender"],
                    },
                }
            return out
