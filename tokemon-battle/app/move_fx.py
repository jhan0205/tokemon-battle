"""특수 기술 효과. engine.Room 이 이 클래스를 함께 상속해 쓴다.

상태는 세 군데에 둔다.
- 포켓몬 m["vol"]: 교체하면 사라지는 효과 (도발, 씨뿌리기, 묶기, 대타출동, 모으는 중인 기술 ...)
- 자리 p["side"]: 교체해도 남는 그 편 효과 (리플렉터, 압정, 희망사항, 미래예지 ...)
- 방 self.field: 양쪽 모두에 걸리는 효과 (중력, 트릭룸, 필드 ...)
날씨는 다루지 않는다 (날씨 기술은 "아무 일도 일어나지 않았다").
"""

from __future__ import annotations

import json
import math
import os
import random

from . import engine as E

_DIR = os.path.dirname(__file__)
with open(os.path.join(_DIR, "weights.json"), encoding="utf-8") as _f:
    WEIGHTS = {int(k): v for k, v in json.load(_f).items()}  # 도감 번호 -> 몸무게 (0.1kg 단위, PokeAPI)
with open(os.path.join(_DIR, "species.json"), encoding="utf-8") as _f:
    BASE_ATK = {s["id"]: s["baseStats"]["atk"] for s in json.load(_f)}

PROTECT = {
    "protect",
    "detect",
    "spiky-shield",
    "kings-shield",
    "baneful-bunker",
    "obstruct",
    "burning-bulwark",
    "silk-trap",
    "mat-block",
}
# 모으는 턴이 있는 기술: 첫 턴 문구, 숨는 곳 (숨으면 대부분의 기술이 맞지 않는다)
CHARGE = {
    "solar-beam": ("빛을 흡수했다", None),
    "solar-blade": ("빛을 흡수했다", None),
    "sky-attack": ("세찬 빛에 휩싸였다", None),
    "skull-bash": ("목을 움츠렸다", None),
    "razor-wind": ("바람의 소용돌이를 만들었다", None),
    "meteor-beam": ("우주의 힘이 넘쳐흐른다", None),
    "electro-shot": ("전기를 모으고 있다", None),
    "freeze-shock": ("차가운 빛에 휩싸였다", None),
    "ice-burn": ("얼어붙는 공기에 휩싸였다", None),
    "fly": ("하늘 높이 날아올랐다", "fly"),
    "bounce": ("높이 뛰어올랐다", "fly"),
    "sky-drop": ("상대를 하늘로 데려가려 한다", "fly"),
    "dig": ("땅으로 파고들었다", "dig"),
    "dive": ("물속으로 숨었다", "dive"),
    "phantom-force": ("모습을 감췄다", "gone"),
    "shadow-force": ("모습을 감췄다", "gone"),
}
CHARGE_BOOST = {"skull-bash": ("def", 1), "meteor-beam": ("spa", 1), "electro-shot": ("spa", 1)}
# 숨은 상대에게도 맞는 기술 (값 = 위력 배율)
HITS_HIDDEN = {
    "fly": {"gust": 2, "twister": 2, "thunder": 1, "hurricane": 1, "sky-uppercut": 1, "smack-down": 1},
    "dig": {"earthquake": 2, "magnitude": 2, "fissure": 1},
    "dive": {"surf": 2, "whirlpool": 2},
    "gone": {},
}
PROTECT_BYPASS = {"phantom-force", "shadow-force", "hyper-drill", "mighty-cleave", "feint"}
SOUND = {
    "growl", "roar", "sing", "supersonic", "screech", "snore", "uproar", "metal-sound", "grass-whistle",
    "hyper-voice", "bug-buzz", "chatter", "round", "echoed-voice", "relic-song", "snarl", "disarming-voice",
    "boomburst", "noble-roar", "parting-shot", "sparkling-aria", "clanging-scales", "perish-song", "heal-bell",
    "confide", "clangorous-soul", "overdrive", "eerie-spell", "torch-song", "alluring-voice", "psychic-noise",
}  # fmt: skip
RAMPAGE = {"outrage", "thrash", "petal-dance", "raging-fury"}
SELF_SWITCH_DMG = {"u-turn", "volt-switch", "flip-turn"}
FORCE_OUT_DMG = {"dragon-tail", "circle-throw"}
SCREEN_BREAK = {"brick-break", "psychic-fangs", "raging-bull"}
COUNTERS = {
    "counter": ("physical", 2),
    "mirror-coat": ("special", 2),
    "metal-burst": (None, 1.5),
    "comeuppance": (None, 1.5),
}
WEIGHT_TARGET = {"low-kick", "grass-knot"}
WEIGHT_RATIO = {"heavy-slam", "heat-crash"}
# 싱글 배틀에서는 쓸 일이 없는 더블 배틀 기술
DOUBLES = {
    "helping-hand", "after-you", "follow-me", "rage-powder", "spotlight", "ally-switch", "quash", "instruct",
    "wide-guard", "aromatic-mist", "coaching", "decorate",
}  # fmt: skip
NO_ITEM = {
    "natural-gift",
    "fling",
    "trick",
    "switcheroo",
    "bestow",
    "recycle",
    "embargo",
    "magic-room",
    "teatime",
    "corrosive-gas",
}
NOTHING = {"splash", "celebrate", "hold-hands"}  # 원작에서도 아무 일도 없는 기술
WEATHER = {"rain-dance", "sunny-day", "sandstorm", "hail", "snowscape"}
TERRAIN = {
    "electric-terrain": "electric",
    "grassy-terrain": "grassy",
    "misty-terrain": "misty",
    "psychic-terrain": "psychic",
}
TERRAIN_KO = {"electric": "일렉트릭필드", "grassy": "그래스필드", "misty": "미스트필드", "psychic": "사이코필드"}
TERRAIN_TYPE = {"electric": "electric", "grassy": "grass", "psychic": "psychic"}
NATURE_POWER = {"electric": "thunderbolt", "grassy": "energy-ball", "misty": "moonblast", "psychic": "psychic"}
SIDE_KO = {
    "reflect": "리플렉터",
    "screen": "빛의장막",
    "safeguard": "신비의부적",
    "mist": "흰안개",
    "tailwind": "순풍",
    "chant": "주술",
}
SIDE_MOVE = {
    "reflect": "reflect",
    "light-screen": "screen",
    "safeguard": "safeguard",
    "mist": "mist",
    "lucky-chant": "chant",
}
FIELD_KO = {
    "gravity": "중력",
    "trickRoom": "트릭룸",
    "wonderRoom": "원더룸",
    "waterSport": "물놀이",
    "mudSport": "흙놀이",
}
HEAL_MOVES = {"rest", "wish", "lunar-blessing", "swallow", "aqua-ring", "ingrain", "healing-wish", "lunar-dance"}
GRAVITY_BAN = {
    "fly",
    "bounce",
    "sky-drop",
    "magnet-rise",
    "telekinesis",
    "splash",
    "high-jump-kick",
    "jump-kick",
    "flying-press",
}
TWICE_BAN = {"gigaton-hammer", "blood-moon"}  # 두 번 연속으로 쓸 수 없는 기술
NO_CALL = {
    "metronome", "copycat", "mirror-move", "sleep-talk", "assist", "me-first", "nature-power", "struggle", "bide",
    "counter", "mirror-coat", "metal-burst", "comeuppance", "transform", "mimic", "sketch", "focus-punch", "chatter",
    "destiny-bond", "endure", "snatch", "magic-coat", "belch", "celebrate", "hold-hands", "baton-pass",
} | PROTECT | DOUBLES  # fmt: skip
TYPE_LIST = list(E.TYPES)

ABIL_KO = {"insomnia": "불면", "simple": "단순", "": "특성 없음"}


def _metronome_pool():
    out = []
    for s, d in E.MOVES.items():
        if (
            "--" in s
            or s in NO_CALL
            or s in WEATHER
            or s in CHARGE
            or (d.get("pp") == 1 and (d.get("power") or 0) >= 160)
        ):
            continue
        out.append(s)
    return sorted(out)


class MoveFx:
    # -- 상태 꺼내기 --
    @staticmethod
    def vol(m):
        return m.setdefault("vol", {})

    def side(self, seat):
        return self.players[seat].setdefault("side", {})

    def fld(self):
        f = self.__dict__.get("field")
        if f is None:
            f = self.field = {}
        return f

    def bench(self, seat):
        p = self.players[seat]
        return [i for i, m in enumerate(p["team"]) if m["hp"] > 0 and i != p["active"]]

    def grounded(self, m):
        v = self.vol(m)
        if self.fld().get("gravity") or v.get("ingrain") or v.get("grounded"):
            return True
        if "flying" in E.F(m, "types") or E.F(m, "ability") == "levitate":
            return False
        return not (v.get("magnetRise") or v.get("tele"))

    def side_of_mon(self, m):
        """필드에 나와 있는 포켓몬 m 쪽의 편 효과. 못 찾으면 빈 dict"""
        for s, p in enumerate(self.players):
            if p.get("team") and p["team"][p["active"]] is m:
                return self.side(s)
        return {}

    def trapped(self, seat):
        m = self.act(seat)
        v = self.vol(m)
        if v.get("ingrain"):
            return True
        if "ghost" in E.F(m, "types"):
            return False
        return bool(
            v.get("trap") or v.get("block") is not None or v.get("octo") is not None or self.fld().get("fairyLock")
        )

    def cont(self, seat):
        """고른 것과 상관없이 이어서 쓰는 기술 (모으기, 난동, 참기)"""
        v = self.vol(self.act(seat))
        return v.get("charge") or v.get("rampage") or v.get("bide")

    def locked(self, seat):
        m = self.act(seat)
        if m["hp"] <= 0:
            return False
        return bool(self.cont(seat) or m["recharge"])

    def interrupt(self, m):
        """기술을 못 쓰고 끝난 턴: 모으던 기술·난동·참기가 풀린다"""
        v = self.vol(m)
        for k in ("charge", "invuln", "rampage", "bide"):
            v.pop(k, None)

    def _types_eff(self, mtype, t):
        types = list(E.F(t, "types"))
        v = self.vol(t)
        if v.get("ident") == "ghost" and mtype in ("normal", "fighting") and "ghost" in types:
            types.remove("ghost")
        if v.get("ident") == "dark" and mtype == "psychic" and "dark" in types:
            types.remove("dark")
        if mtype == "ground" and self.grounded(t) and "flying" in types:
            types.remove("flying")
        return E.type_eff(mtype, types) if types else 1.0

    def eff_of(self, u, t, mtype):
        if not mtype:
            return 1.0
        eff = self._types_eff(mtype, t)
        if mtype == "ground" and not self.grounded(t) and E.F(u, "ability") != "mold-breaker":
            return 0
        return eff

    # -- 기술 사용 전 --
    def may_use(self, seat, mv, d):
        """도발·사슬묶기·트집·봉인·회복봉인·중력 등으로 못 쓰면 이유를 말하고 False"""
        u, t = self.act(seat), self.act(1 - seat)
        v, slug = self.vol(u), mv["slug"]
        whoT = E.josa(self.nm(seat), "은", "는")
        why = None
        if v.get("taunt") and d["cls"] == "status":
            why = "도발당해서"
        elif (v.get("disable") or {}).get("slug") == slug:
            why = "사슬묶기 때문에"
        elif v.get("torment") and v.get("last") == slug and slug != "struggle":
            why = "트집 때문에"
        elif self.vol(t).get("imprison") and slug in [m["slug"] for m in E.F(t, "moves")]:
            why = "봉인 때문에"
        elif v.get("healBlock") and (slug in HEAL_MOVES or (d["cls"] == "status" and d["heal"] > 0)):
            why = "회복봉인 때문에"
        elif self.fld().get("gravity") and slug in GRAVITY_BAN:
            why = "중력 때문에"
        elif v.get("silence") and slug in SOUND:
            why = "지옥찌르기 때문에"
        elif slug in TWICE_BAN and v.get("last") == slug:
            why = "연속으로"
        if why:
            self.say("%s %s %s 쓸 수 없다" % (whoT, why, E.josa(mv["name"], "을", "를")))
            return False
        return True

    def start_charge(self, seat, mv, slug):
        u = self.act(seat)
        v = self.vol(u)
        msg, hide = CHARGE[slug]
        v["charge"] = {"slug": slug, "name": mv["name"]}
        if hide:
            v["invuln"] = hide
        self.say(
            "%s %s" % (E.josa(self.nm(seat), "은", "는"), msg),
            fx={"k": "move", "slug": slug, "charge": True, "s": seat, "t": E.move_data(slug)["type"], "c": "status", "self": True},
        )
        if slug in CHARGE_BOOST:
            self._stage(seat, *CHARGE_BOOST[slug])

    def blocked_by_guard(self, seat, slug, d):
        """상대의 방어 계열, 패스트가드, 트릭가드에 막혔으면 True"""
        t = self.act(1 - seat)
        tv = self.vol(t)
        foe = self.nm(1 - seat)
        tside = self.side(1 - seat)
        if t["protect"] and slug not in PROTECT_BYPASS:
            self.say("%s 공격으로부터 몸을 지켰다" % E.josa(foe, "은", "는"), fx={"k": "protect", "s": 1 - seat})
            kind = tv.get("protKind")
            if d["cls"] == "physical":  # 직접 공격은 물리 기술로 본다
                self._guard_contact(seat, kind)
            return True
        if t["protect"] and slug == "feint":
            t["protect"] = False
            self.say("%s 방어가 풀렸다" % E.josa(foe, "의", "의"))
        if tside.get("qguard") and d["prio"] > 0:
            self.say("패스트가드가 %s 지켰다" % E.josa(foe, "을", "를"))
            return True
        if tside.get("cshield") and d["cls"] == "status" and d["target"] not in E.SELF_TARGETS:
            self.say("트릭가드가 %s 지켰다" % E.josa(foe, "을", "를"))
            return True
        return False

    def _guard_contact(self, seat, kind):
        u = self.act(seat)
        mx = u["stats"]["hp"]
        if kind == "spiky-shield":
            u["hp"] = max(0, u["hp"] - max(1, mx // 8))
            self.say("%s 가시에 찔렸다" % E.josa(self.nm(seat), "은", "는"), fx={"k": "dot", "s": seat})
        elif kind == "kings-shield":
            self._stage(seat, "atk", -1, by_foe=True)
        elif kind == "obstruct":
            self._stage(seat, "def", -2, by_foe=True)
        elif kind == "silk-trap":
            self._stage(seat, "spe", -1, by_foe=True)
        elif kind == "baneful-bunker":
            self._ailment(seat, "poison")
        elif kind == "burning-bulwark":
            self._ailment(seat, "burn")

    def foe_will_attack(self, seat):
        """상대가 이번 턴 아직 움직이지 않았고 공격 기술을 골랐는지 (기습, 질풍신뢰, 선취)"""
        ch = (getattr(self, "_ch", None) or {}).get(1 - seat)
        if not ch or ch[0] != "move" or (1 - seat) in (getattr(self, "_moved", None) or set()):
            return None
        moves = E.F(self.act(1 - seat), "moves")
        if not (0 <= ch[1] < len(moves)):
            return None
        slug = moves[ch[1]]["slug"]
        return slug if E.move_data(slug)["cls"] != "status" else None

    # -- 데미지 --
    def fixed_damage(self, seat, slug):
        """반격·참기처럼 받은 데미지로 정해지는 기술. None 이면 해당 없음, False 면 실패"""
        if slug not in COUNTERS:
            return None
        cls, mult = COUNTERS[slug]
        hit = self.vol(self.act(seat)).get("hit")
        if not hit or hit["turn"] != self.turn or hit["from"] != 1 - seat or not hit["dmg"]:
            return False
        if cls and hit["cls"] != cls:
            return False
        return max(1, int(hit["dmg"] * mult))

    def power_of(self, seat, mv, d, eff):
        u, t = self.act(seat), self.act(1 - seat)
        slug = mv["slug"]
        us = E.F(u, "stats")["spe"] * E.stage_mult(u["stages"]["spe"])
        ts = E.F(t, "stats")["spe"] * E.stage_mult(t["stages"]["spe"])
        p = E.variable_power(slug, u, t, us, ts)
        if p is None:
            if slug in WEIGHT_TARGET:
                kg = WEIGHTS.get(t["id"], 500) / 10
                p = (
                    120
                    if kg >= 200
                    else 100
                    if kg >= 100
                    else 80
                    if kg >= 50
                    else 60
                    if kg >= 25
                    else 40
                    if kg >= 10
                    else 20
                )
            elif slug in WEIGHT_RATIO:
                r = WEIGHTS.get(u["id"], 500) / max(1, WEIGHTS.get(t["id"], 500))
                p = 120 if r >= 5 else 100 if r >= 4 else 80 if r >= 3 else 60 if r >= 2 else 40
            elif slug == "spit-up":
                p = 100 * self.vol(u).get("stock", 0)
            elif slug == "trump-card":
                left = mv.get("pp", 5)
                p = {0: 200, 1: 80, 2: 60, 3: 50}.get(left, 40)
            elif slug == "present":
                p = random.choices([40, 80, 120], [4, 3, 1])[0]
            elif slug == "frustration":
                p = 102
            elif slug == "beat-up":
                p = 5 + BASE_ATK.get(u["id"], 80) // 10
            elif slug == "last-respects":
                p = 50 + 50 * sum(1 for m in self.players[seat]["team"] if m["hp"] <= 0)
            elif slug == "rage-fist":
                p = min(350, 50 + 50 * u.get("rageHits", 0))
            else:
                p = d["power"] or 60
        mult = 1.0
        mtype = d["type"]
        f = self.fld()
        terrain = (f.get("terrain") or {}).get("kind")
        if terrain and self.grounded(u) and TERRAIN_TYPE.get(terrain) == mtype:
            mult *= 1.3
        if terrain == "misty" and mtype == "dragon" and self.grounded(t):
            mult *= 0.5
        if terrain == "grassy" and slug in ("earthquake", "bulldoze", "magnitude") and self.grounded(t):
            mult *= 0.5
        if terrain == "electric" and slug == "psyblade":
            mult *= 1.5
        if f.get("waterSport") and mtype == "fire":
            mult /= 3
        if f.get("mudSport") and mtype == "electric":
            mult /= 3
        if slug in ("collision-course", "electro-drift") and eff > 1:
            mult *= 4 / 3
        if slug == "fickle-beam" and random.random() < 0.3:
            self.say("%s 온 힘을 다해 쐈다" % E.josa(self.nm(seat), "은", "는"))
            mult *= 2
        hide = self.vol(t).get("invuln")
        if hide:
            mult *= HITS_HIDDEN.get(hide, {}).get(slug, 1)
        return max(1, int(p * mult))

    def hit(self, seat, dmg, d, slug=""):
        """기술 데미지를 상대(1 - seat)에게 준다. 대타출동·버티기·받은 데미지 기록까지. 버텼으면 True"""
        t = self.act(1 - seat)
        tv = self.vol(t)
        foe = self.nm(1 - seat)
        if tv.get("sub") and slug not in SOUND and d.get("target") not in E.SELF_TARGETS:
            tv["sub"] -= dmg
            self.say("대타가 %s 대신 공격을 받았다" % E.josa(foe, "을", "를"))
            if tv["sub"] <= 0:
                tv.pop("sub")
                self.say("%s의 대타는 사라졌다" % foe)
            return False
        if tv.get("endure") and dmg >= t["hp"] > 0:
            dmg = t["hp"] - 1
            tv["endureHit"] = True
        before = t["hp"]
        endured = self._hurt(t, dmg)
        dealt = before - t["hp"]
        tv["hit"] = {"dmg": dealt, "cls": d["cls"], "turn": self.turn, "from": seat}
        if tv.get("bide"):
            tv["bide"]["dmg"] += dealt
        if dealt:
            t["rageHits"] = t.get("rageHits", 0) + 1
        return endured

    def damage_mods(self, u, t, d, crit_stage):
        """급소 단계, 급소 여부를 막는지, 받는 쪽 배율 (리플렉터·빛의장막·대검돌격)"""
        uv, tv = self.vol(u), self.vol(t)
        stage = crit_stage + (2 if uv.get("focus") else 0)
        force = False
        if uv.get("laser") and uv["laser"] >= self.turn:
            uv.pop("laser")
            force = True
        ts = self.side_of_mon(t) if t is not u else {}
        block = bool(ts.get("chant"))
        mult = 1.0
        if t is not u and tv.get("glaive", -1) >= self.turn:
            mult *= 2
        return stage, force, block, mult, ts

    def after_damage(self, seat, mv, d, idx, dealt):
        """공격이 맞은 뒤 따로 처리하는 효과"""
        u, t = self.act(seat), self.act(1 - seat)
        uv, tv = self.vol(u), self.vol(t)
        slug = mv["slug"]
        who, foe = self.nm(seat), self.nm(1 - seat)
        if d["ail"] == "trap" and t["hp"] > 0 and not tv.get("trap") and "ghost" not in E.F(t, "types"):
            tv["trap"] = {"n": random.randint(4, 5), "src": seat, "name": mv["name"]}
            self.say("%s %s에 묶였다" % (E.josa(foe, "은", "는"), mv["name"]))
        if t["hp"] > 0:
            if slug == "salt-cure" and not tv.get("salt"):
                tv["salt"] = True
                self.say("%s 소금절이 상태가 되었다" % E.josa(foe, "은", "는"))
            elif slug == "dire-claw" and random.random() < 0.5:
                self._ailment(1 - seat, random.choice(["poison", "paralysis", "sleep"]))
            elif slug == "throat-chop":
                tv["silence"] = 2
            elif slug == "psychic-noise" and not tv.get("healBlock"):
                tv["healBlock"] = 2
                self.say("%s 회복할 수 없게 되었다" % E.josa(foe, "은", "는"))
            elif slug in ("smack-down", "thousand-arrows") and not self.grounded(t):
                tv["grounded"] = True
                tv.pop("magnetRise", None)
                tv.pop("tele", None)
                self.say("%s 땅으로 떨어졌다" % E.josa(foe, "은", "는"))
            elif slug == "syrup-bomb" and not tv.get("syrup"):
                tv["syrup"] = 3
                self.say("%s 끈적한 시럽을 뒤집어썼다" % E.josa(foe, "은", "는"))
        if slug == "stone-axe":
            self._hazard(1 - seat, "rock")
        elif slug == "ceaseless-edge":
            self._hazard(1 - seat, "spikes")
        elif slug == "chloroblast" and u["hp"] > 0:
            u["hp"] = max(0, u["hp"] - math.ceil(u["stats"]["hp"] / 2))
            self.say("%s 반동 데미지를 입었다" % E.josa(who, "은", "는"), fx={"k": "recoil", "s": seat})
        elif slug == "double-shock":
            types = [x for x in E.F(u, "types") if x != "electric"] or ["normal"]
            uv.setdefault("ov", {})["types"] = types
            self.say("%s 전기를 다 써 버렸다" % E.josa(who, "은", "는"))
        elif slug == "glaive-rush":
            uv["glaive"] = self.turn + 1
        elif slug == "ice-spinner" and self.fld().pop("terrain", None):
            self.say("필드가 사라졌다")
        elif slug in ("rapid-spin", "mortal-spin"):
            self._clear_self(seat)
        if t["hp"] <= 0:
            if tv.get("dbond") and u["hp"] > 0:
                u["hp"] = 0
                self.say("%s 상대를 길동무로 삼았다" % E.josa(foe, "은", "는"), fx={"k": "faint", "s": seat})
            if tv.get("grudge") and 0 <= idx and not u["tf"]:
                mv["pp"] = 0
                self.say("%s의 %s PP 가 원념으로 0 이 되었다" % (who, mv["name"]))
        if slug in SELF_SWITCH_DMG and u["hp"] > 0 and self.bench(seat):
            self.side(seat)["leave"] = True
        if slug in FORCE_OUT_DMG and t["hp"] > 0 and dealt:
            self.force_out(1 - seat)

    def _clear_self(self, seat):
        v = self.vol(self.act(seat))
        side = self.side(seat)
        cleared = [k for k in ("rock", "spikes", "tspikes", "web") if side.pop(k, None)]
        if v.pop("trap", None) or v.pop("seed", None) is not None or cleared:
            self.say("%s 주변이 깨끗해졌다" % E.josa(self.nm(seat), "의", "의"))

    # -- 교체 --
    def force_out(self, seat):
        """날려버리기·울부짖기·드래곤테일: 상대를 무작위로 교체시킨다"""
        if self.vol(self.act(seat)).get("ingrain"):
            self.say("%s 뿌리를 박고 있어 버텼다" % E.josa(self.nm(seat), "은", "는"))
            return False
        cand = self.bench(seat)
        if not cand:
            return False
        self.say("%s 끌려 나갔다" % E.josa(self.nm(seat), "은", "는"), fx={"k": "out", "s": seat})
        self._switch_in(seat, random.choice(cand), forced=True)
        return True

    def leaving(self, seat):
        """교체로 나가는 포켓몬: 배턴터치로 넘길 것을 챙기고, 이 포켓몬이 건 묶기를 푼다"""
        m = self.act(seat)
        v = self.vol(m)
        side = self.side(seat)
        foe = self.vol(self.act(1 - seat))
        for k in ("block", "octo", "attract"):
            if foe.get(k) == seat:
                foe.pop(k)
        if (foe.get("trap") or {}).get("src") == seat:
            foe.pop("trap")
        if side.pop("baton", None):
            keep = {
                k: v[k]
                for k in ("focus", "sub", "seed", "aquaRing", "ingrain", "perish", "curse", "magnetRise")
                if k in v
            }
            return {"stages": dict(m["stages"]), "conf": m["conf"], "vol": keep}
        if side.pop("shed", None):
            return {"vol": {"sub": m["stats"]["hp"] // 4}}
        return None

    def arrive(self, seat, passed):
        m = self.act(seat)
        side = self.side(seat)
        name = self.nm(seat)
        if passed:
            if "stages" in passed:
                m["stages"] = dict(passed["stages"])
                m["conf"] = passed["conf"]
            self.vol(m).update(passed["vol"])
        if side.pop("healWish", None):
            m["hp"] = m["stats"]["hp"]
            m["status"] = None
            self.say("%s 소원으로 체력이 모두 회복되었다" % E.josa(name, "은", "는"), fx={"k": "heal", "s": seat})
        grounded = self.grounded(m)
        mx = m["stats"]["hp"]
        if side.get("rock"):
            d = max(1, int(mx * E.type_eff("rock", E.F(m, "types")) / 8))
            m["hp"] = max(0, m["hp"] - d)
            self.say("뾰족한 바위가 %s 찔렀다" % E.josa(name, "을", "를"), fx={"k": "dot", "s": seat})
        if side.get("spikes") and grounded:
            m["hp"] = max(0, m["hp"] - max(1, mx * {1: 2, 2: 3, 3: 4}[side["spikes"]] // 16))
            self.say("%s 압정에 찔렸다" % E.josa(name, "은", "는"), fx={"k": "dot", "s": seat})
        if side.get("tspikes") and grounded:
            if "poison" in E.F(m, "types"):
                side.pop("tspikes")
                self.say("%s 독압정을 치웠다" % E.josa(name, "이", "가"))
            else:
                self._ailment(seat, "tox" if side["tspikes"] >= 2 else "poison")
        if side.get("web") and grounded:
            self.say("%s 끈적끈적네트에 걸렸다" % E.josa(name, "은", "는"))
            self._stage(seat, "spe", -1)

    def _hazard(self, seat, kind):
        side = self.side(seat)
        cap = {"rock": 1, "spikes": 3, "tspikes": 2, "web": 1}[kind]
        if side.get(kind, 0) >= cap:
            return False
        side[kind] = side.get(kind, 0) + 1
        msg = {
            "rock": "뾰족한 바위가 떠 있다",
            "spikes": "압정이 뿌려졌다",
            "tspikes": "독압정이 뿌려졌다",
            "web": "끈적끈적네트가 펼쳐졌다",
        }[kind]
        self.say("%s 발밑에 %s" % (E.josa(self.players[seat]["name"], "의", "의"), msg))
        return True

    # -- 다른 기술 불러 쓰기 --
    def call_move(self, seat, slug, mult=1.0):
        mv = {"slug": slug, "name": E.MOVE_NAMES.get(slug, slug)}
        self._exec(seat, mv, E.move_data(slug), -1, mult)

    # -- 변화 기술 --
    def status_special(self, seat, mv, d, idx):
        """따로 처리하는 변화 기술. 처리를 끝냈으면 True, 일반 처리(능력치·상태이상·회복)도 이어서 하려면 False"""
        slug = mv["slug"]
        u, t = self.act(seat), self.act(1 - seat)
        uv, tv = self.vol(u), self.vol(t)
        who, foe = self.nm(seat), self.nm(1 - seat)
        whoT, foeT = E.josa(who, "은", "는"), E.josa(foe, "은", "는")
        side, f = self.side(seat), self.fld()
        mx = u["stats"]["hp"]

        def fail():
            self.say("그러나 실패했다")
            return True

        def foe_ok():
            return t["hp"] > 0

        if slug in DOUBLES:
            self.say("그러나 실패했다 (더블 배틀에서만 쓰는 기술)")
            return True
        if slug in NO_ITEM:
            self.say("이 게임에는 도구가 없어서 아무 일도 일어나지 않았다")
            return True
        if slug in NOTHING:
            self.say("하지만 아무 일도 일어나지 않았다")
            return True
        if slug in WEATHER:
            self.say("이 게임에는 날씨가 없어서 아무 일도 일어나지 않았다")
            return True
        if slug == "aurora-veil":
            self.say("싸라기눈이 내리지 않아서 실패했다")
            return True

        # 자기 자신
        if slug == "focus-energy":
            if uv.get("focus"):
                return fail()
            uv["focus"] = True
            self.say("%s 기합을 모았다 (급소에 맞히기 쉬워짐)" % whoT, fx={"k": "stage", "s": seat, "d": 1})
            return True
        if slug == "endure":
            if random.random() >= 0.5 ** u["protectCount"]:
                u["protectCount"] = 0
                return fail()
            u["protectCount"] += 1
            uv["endure"] = True
            self.say("%s 버티기 태세에 들어갔다" % whoT, fx={"k": "protect", "s": seat})
            return True
        if slug == "quick-guard" or slug == "crafty-shield":
            if slug == "quick-guard" and random.random() >= 0.5 ** u["protectCount"]:
                u["protectCount"] = 0
                return fail()
            if slug == "quick-guard":
                u["protectCount"] += 1
            side["qguard" if slug == "quick-guard" else "cshield"] = True
            self.say("%s %s로 몸을 지켰다" % (whoT, mv["name"]), fx={"k": "protect", "s": seat})
            return True
        if slug == "substitute":
            cost = mx // 4
            if uv.get("sub") or u["hp"] <= cost:
                return fail()
            u["hp"] -= cost
            uv["sub"] = cost
            self.say("%s 대타가 나타났다" % E.josa(who, "의", "의"))
            return True
        if slug == "belly-drum":
            if u["hp"] <= mx // 2 or u["stages"]["atk"] >= 6:
                return fail()
            u["hp"] -= mx // 2
            u["stages"]["atk"] = 6
            self.say("%s 체력을 깎아서 공격을 최대로 올렸다" % whoT, fx={"k": "stage", "s": seat, "d": 1})
            return True
        if slug == "curse":
            if "ghost" in E.F(u, "types"):
                if not foe_ok() or tv.get("curse"):
                    return fail()
                u["hp"] = max(0, u["hp"] - mx // 2)
                tv["curse"] = True
                self.say(
                    "%s 자신의 체력을 깎아서 %s 저주를 걸었다" % (whoT, E.josa(foe, "에게", "에게")),
                    fx={"k": "dot", "s": seat},
                )
                return True
            for st, chg in (("spe", -1), ("atk", 1), ("def", 1)):
                self._stage(seat, st, chg)
            return True
        if slug in ("aqua-ring", "ingrain"):
            key = "aquaRing" if slug == "aqua-ring" else "ingrain"
            if uv.get(key):
                return fail()
            uv[key] = True
            self.say(
                "%s %s" % (whoT, "물의 베일로 몸을 감쌌다" if key == "aquaRing" else "뿌리를 박았다 (교체할 수 없음)")
            )
            return True
        if slug in ("lock-on", "mind-reader"):
            if not foe_ok():
                return fail()
            uv["lockOn"] = True
            self.say("%s %s 겨냥했다 (다음 기술은 반드시 맞음)" % (whoT, E.josa(foe, "을", "를")))
            return True
        if slug == "laser-focus":
            uv["laser"] = self.turn + 1
            self.say("%s 정신을 집중했다 (다음 공격은 반드시 급소)" % whoT)
            return True
        if slug == "magnet-rise":
            if uv.get("magnetRise") or uv.get("ingrain"):
                return fail()
            uv["magnetRise"] = 5
            self.say("%s 전자력으로 떠올랐다" % whoT)
            return True
        if slug == "destiny-bond":
            uv["dbond"] = True
            self.say("%s 상대를 길동무로 삼으려 하고 있다" % whoT)
            return True
        if slug == "grudge":
            uv["grudge"] = True
            self.say("%s 원념을 품었다" % whoT)
            return True
        if slug == "imprison":
            if uv.get("imprison"):
                return fail()
            uv["imprison"] = True
            self.say("%s 상대가 같은 기술을 못 쓰게 봉인했다" % whoT)
            return True
        if slug in ("magic-coat", "snatch"):
            uv["magicCoat" if slug == "magic-coat" else "snatch"] = True
            self.say("%s %s 준비를 했다" % (whoT, mv["name"]))
            return True
        if slug == "stockpile":
            if uv.get("stock", 0) >= 3:
                return fail()
            uv["stock"] = uv.get("stock", 0) + 1
            self.say("%s %d개 비축했다" % (whoT, uv["stock"]))
            return False
        if slug == "swallow":
            n = uv.pop("stock", 0)
            if not n or u["hp"] >= mx:
                return fail()
            u["hp"] = min(mx, u["hp"] + mx * {1: 25, 2: 50, 3: 100}[n] // 100)
            self.say("%s 체력을 회복했다" % whoT, fx={"k": "heal", "s": seat})
            return True
        if slug in ("refresh", "take-heart", "lunar-blessing"):
            if u["status"]:
                u["status"] = None
                self.say("%s 상태이상이 나았다" % E.josa(who, "의", "의"))
            elif slug == "refresh":
                return fail()
            return False
        if slug in ("aromatherapy", "heal-bell"):
            for m in self.players[seat]["team"]:
                if m["hp"] > 0:
                    m["status"] = None
            self.say("편 모두의 상태이상이 나았다")
            return True
        if slug == "acupressure":
            opts = [s for s in ("atk", "def", "spa", "spd", "spe", "acc", "eva") if u["stages"][s] < 6]
            if not opts:
                return fail()
            self._stage(seat, random.choice(opts), 2)
            return True
        if slug == "power-trick":
            st = E.F(u, "stats")
            uv.setdefault("ov", {}).setdefault("stats", {}).update({"atk": st["def"], "def": st["atk"]})
            self.say("%s 공격과 방어를 바꿨다" % whoT)
            return True
        if slug == "conversion":
            first = E.F(u, "moves")[0]["slug"]
            ty = E.move_data(first)["type"] or "normal"
            uv.setdefault("ov", {})["types"] = [ty]
            self.say("%s 첫 번째 기술과 같은 타입이 되었다" % whoT)
            return True
        if slug == "camouflage":
            terrain = (f.get("terrain") or {}).get("kind")
            ty = {"electric": "electric", "grassy": "grass", "misty": "fairy", "psychic": "psychic"}.get(
                terrain, "normal"
            )
            uv.setdefault("ov", {})["types"] = [ty]
            self.say("%s 주변에 맞춰 타입이 바뀌었다" % whoT)
            return True
        if slug in ("healing-wish", "lunar-dance"):
            if not self.bench(seat):
                return fail()
            u["hp"] = 0
            side["healWish"] = True
            self.say("%s 다음 포켓몬을 위해 소원을 빌었다" % whoT)
            return True
        if slug in ("baton-pass", "teleport", "shed-tail", "chilly-reception"):
            if not self.bench(seat):
                return fail()
            if slug == "shed-tail":
                if u["hp"] <= mx // 2:
                    return fail()
                u["hp"] -= math.ceil(mx / 2)
                side["shed"] = True
            if slug == "baton-pass":
                side["baton"] = True
            if slug == "chilly-reception":
                self.say("이 게임에는 날씨가 없어서 눈은 내리지 않았다")
            side["leave"] = True
            self.say("%s 턴이 끝나면 교체한다" % whoT)
            return True
        if slug == "wish":
            if side.get("wish"):
                return fail()
            side["wish"] = {"n": 2, "hp": mx // 2}
            self.say("%s 희망사항을 빌었다 (다음 턴 끝에 회복)" % whoT)
            return True
        if slug == "revival-blessing":
            dead = [m for i, m in enumerate(self.players[seat]["team"]) if m["hp"] <= 0]
            if not dead:
                return fail()
            m = dead[0]
            m["hp"], m["status"], m["faintLogged"] = m["stats"]["hp"] // 2, None, False
            self.say("%s 되살아났다" % E.josa(m["name"], "이", "가"), fx={"k": "heal", "s": seat})
            return True
        if slug == "tidy-up":
            for s in (0, 1):
                sd = self.side(s)
                for k in ("rock", "spikes", "tspikes", "web"):
                    sd.pop(k, None)
                self.vol(self.act(s)).pop("sub", None)
            self.say("주변을 깨끗이 정리했다")
            return False
        if slug in SIDE_MOVE:
            k = SIDE_MOVE[slug]
            if side.get(k):
                return fail()
            side[k] = 5
            self.say("%s 편이 %s에 둘러싸였다" % (E.josa(self.players[seat]["name"], "의", "의"), SIDE_KO[k]))
            return True
        if slug == "tailwind":
            if side.get("tailwind"):
                return fail()
            side["tailwind"] = 4
            self.say("%s 편 뒤에서 순풍이 불기 시작했다 (스피드 2배)" % E.josa(self.players[seat]["name"], "의", "의"))
            return True

        # 필드 전체
        if slug == "haze":
            for s in (0, 1):
                m = self.act(s)
                m["stages"] = {k: 0 for k in m["stages"]}
            self.say("모든 능력치 변화가 원래대로 돌아왔다")
            return True
        if slug in TERRAIN:
            kind = TERRAIN[slug]
            if (f.get("terrain") or {}).get("kind") == kind:
                return fail()
            f["terrain"] = {"kind": kind, "n": 5}
            self.say("발밑에 %s 펼쳐졌다" % E.josa(TERRAIN_KO[kind], "이", "가"))
            return True
        if slug in ("gravity", "trick-room", "wonder-room", "water-sport", "mud-sport"):
            k = {
                "gravity": "gravity",
                "trick-room": "trickRoom",
                "wonder-room": "wonderRoom",
                "water-sport": "waterSport",
                "mud-sport": "mudSport",
            }[slug]
            if f.get(k):
                if k in ("trickRoom", "wonderRoom"):
                    f.pop(k)
                    self.say("%s 풀렸다" % E.josa(FIELD_KO[k], "이", "가"))
                    return True
                return fail()
            f[k] = 5
            self.say(
                {
                    "gravity": "중력이 강해졌다",
                    "trickRoom": "시공이 뒤틀렸다 (느린 쪽이 먼저 움직임)",
                    "wonderRoom": "방어와 특수방어가 뒤바뀌는 공간이 되었다",
                    "waterSport": "불꽃의 위력이 약해졌다",
                    "mudSport": "전기의 위력이 약해졌다",
                }[k]
            )
            if k == "gravity":
                for s in (0, 1):
                    v = self.vol(self.act(s))
                    v.pop("magnetRise", None)
                    v.pop("tele", None)
            return True
        if slug == "fairy-lock":
            f["fairyLock"] = 2
            self.say("다음 턴에는 아무도 도망칠 수 없다")
            return True
        if slug == "ion-deluge":
            f["ion"] = True
            self.say("이번 턴은 노말 기술이 전기 타입이 된다")
            return True
        if slug == "perish-song":
            for s in (0, 1):
                v = self.vol(self.act(s))
                if self.act(s)["hp"] > 0 and "perish" not in v:
                    v["perish"] = 4
            self.say("멸망의노래를 들은 포켓몬은 3턴 뒤에 쓰러진다")
            return True
        if slug == "court-change":
            a, b = self.side(0), self.side(1)
            keys = ("reflect", "screen", "safeguard", "mist", "tailwind", "chant", "rock", "spikes", "tspikes", "web")
            sa, sb = {k: a.pop(k) for k in keys if k in a}, {k: b.pop(k) for k in keys if k in b}
            a.update(sb)
            b.update(sa)
            self.say("양쪽 편의 효과를 서로 바꿨다")
            return True
        if slug in ("stealth-rock", "spikes", "toxic-spikes", "sticky-web"):
            kind = {"stealth-rock": "rock", "spikes": "spikes", "toxic-spikes": "tspikes", "sticky-web": "web"}[slug]
            return True if self._hazard(1 - seat, kind) else fail()

        # 다른 기술을 불러 쓰기
        if slug == "copycat":
            last = getattr(self, "lastAny", None)
            if not last or last in NO_CALL:
                return fail()
            self.call_move(seat, last)
            return True
        if slug == "mirror-move":
            last = tv.get("last")
            if not last or last in NO_CALL:
                return fail()
            self.call_move(seat, last)
            return True
        if slug == "metronome":
            pool = _metronome_pool()
            if not pool:
                return fail()
            self.call_move(seat, random.choice(pool))
            return True
        if slug == "sleep-talk":
            cand = [m["slug"] for m in E.F(u, "moves") if m["slug"] not in NO_CALL and m["slug"] not in CHARGE]
            if u["status"] != "slp" or not cand:
                return fail()
            self.call_move(seat, random.choice(cand))
            return True
        if slug == "assist":
            cand = [mm["slug"] for i, m in enumerate(self.players[seat]["team"]) if i != self.players[seat]["active"]
                    for mm in m["moves"] if mm["slug"] not in NO_CALL and mm["slug"] not in CHARGE]  # fmt: skip
            if not cand:
                return fail()
            self.call_move(seat, random.choice(cand))
            return True
        if slug == "me-first":
            want = self.foe_will_attack(seat)
            if not want or want in NO_CALL:
                return fail()
            self.call_move(seat, want, 1.5)
            return True
        if slug == "nature-power":
            terrain = (f.get("terrain") or {}).get("kind")
            self.call_move(seat, NATURE_POWER.get(terrain, "tri-attack"))
            return True

        # 여기부터는 상대에게 거는 기술
        if not foe_ok():
            return fail()
        if slug == "parting-shot":
            for st, chg in d["sc"]:
                self._stage(1 - seat, st, chg, by_foe=True)
            if self.bench(seat):
                side["leave"] = True
            return True
        if slug in ("roar", "whirlwind"):
            return True if self.force_out(1 - seat) else fail()
        if slug == "leech-seed":
            if "grass" in E.F(t, "types"):
                self.say("%s에게는 효과가 없는 것 같다" % foe)
                return True
            if tv.get("seed") is not None:
                return fail()
            tv["seed"] = seat
            self.say("%s에게 씨앗을 심었다" % foe)
            return True
        if slug == "taunt":
            if tv.get("taunt"):
                return fail()
            tv["taunt"] = 3
            self.say("%s 도발에 넘어갔다 (3턴 동안 변화 기술 못 씀)" % foeT)
            return True
        if slug == "torment":
            if tv.get("torment"):
                return fail()
            tv["torment"] = True
            self.say("%s 트집을 잡혔다 (같은 기술을 연속으로 못 씀)" % foeT)
            return True
        if slug == "heal-block":
            if tv.get("healBlock"):
                return fail()
            tv["healBlock"] = 5
            self.say("%s 회복할 수 없게 되었다" % foeT)
            return True
        if slug in ("disable", "encore", "spite", "mimic", "sketch"):
            last = tv.get("last")
            have = {m["slug"]: m for m in E.F(t, "moves")}
            if not last or last == "struggle":
                return fail()
            if slug == "disable":
                if tv.get("disable") or last not in have:
                    return fail()
                tv["disable"] = {"slug": last, "n": 4}
                self.say("%s의 %s 봉해졌다" % (foe, E.josa(have[last]["name"], "이", "가")))
            elif slug == "encore":
                if tv.get("encore") or last not in have or last in NO_CALL or have[last]["pp"] <= 0:
                    return fail()
                tv["encore"] = {"slug": last, "n": 3}
                self.say("%s 앙코르를 받았다 (3턴 동안 %s만 씀)" % (foeT, have[last]["name"]))
            elif slug == "spite":
                if last not in have or have[last]["pp"] <= 0:
                    return fail()
                have[last]["pp"] = max(0, have[last]["pp"] - 4)
                self.say("%s의 %s PP 가 4 줄었다" % (foe, have[last]["name"]))
            else:
                mine = E.F(u, "moves")
                if u["tf"] or idx < 0 or last in NO_CALL or any(m["slug"] == last for m in mine):
                    return fail()
                pp = 5 if slug == "mimic" else E.move_data(last)["pp"]
                new = {"slug": last, "name": E.MOVE_NAMES.get(last, last), "pp": pp, "maxpp": pp}
                if slug == "mimic":
                    uv["mimic"] = (idx, dict(u["moves"][idx]))
                u["moves"][idx] = new
                self.say("%s %s 배웠다" % (whoT, E.josa(new["name"], "을", "를")))
            return True
        if slug in ("mean-look", "block", "spider-web", "octolock"):
            if tv.get("block") is not None or tv.get("octo") is not None:
                return fail()
            tv["octo" if slug == "octolock" else "block"] = seat
            self.say("%s 이제 도망칠 수 없다 (교체 불가)" % foeT)
            return True
        if slug == "attract":
            g1, g2 = u.get("gender"), t.get("gender")
            if tv.get("attract") is not None or not g1 or not g2 or "genderless" in (g1, g2) or g1 == g2:
                return fail()
            tv["attract"] = seat
            self.say("%s 헤롱헤롱해졌다" % foeT)
            return True
        if slug == "nightmare":
            if t["status"] != "slp" or tv.get("nightmare"):
                return fail()
            tv["nightmare"] = True
            self.say("%s 악몽을 꾸기 시작했다" % foeT)
            return True
        if slug == "yawn":
            if t["status"] or tv.get("yawn") or self.side(1 - seat).get("safeguard"):
                return fail()
            tv["yawn"] = 2
            self.say("%s 졸음이 쏟아진다 (다음 턴 끝에 잠듦)" % foeT)
            return True
        if slug in ("odor-sleuth", "foresight", "miracle-eye"):
            tv["ident"] = "dark" if slug == "miracle-eye" else "ghost"
            t["stages"]["eva"] = min(0, t["stages"]["eva"])
            self.say("%s 정체를 꿰뚫어 보았다" % E.josa(foe, "의", "의"))
            return True
        if slug == "telekinesis":
            if tv.get("tele"):
                return fail()
            tv["tele"] = 3
            self.say("%s 공중에 띄웠다 (3턴 동안 기술이 반드시 맞음)" % E.josa(foe, "을", "를"))
            return True
        if slug == "electrify":
            tv["electrify"] = True
            self.say("%s 기술이 전기 타입이 된다" % E.josa(foe, "의", "의"))
            return True
        if slug == "psycho-shift":
            if not u["status"] or t["status"]:
                return fail()
            code = {"par": "paralysis", "brn": "burn", "psn": "poison", "tox": "tox", "slp": "sleep", "frz": "freeze"}[
                u["status"]
            ]
            if not self._ailment(1 - seat, code):
                return True
            u["status"] = None
            self.say("%s 상태이상이 옮겨 갔다" % E.josa(who, "의", "의"))
            return True
        if slug == "powder":
            tv["powder"] = True
            self.say("%s 분진을 뒤집어썼다 (이번 턴 불꽃 기술을 쓰면 폭발)" % foeT)
            return True
        if slug == "pain-split":
            avg = (u["hp"] + t["hp"]) // 2
            u["hp"], t["hp"] = min(mx, avg), min(t["stats"]["hp"], avg)
            self.say("서로의 체력을 나눠 가졌다")
            return True
        if slug == "psych-up":
            u["stages"] = dict(t["stages"])
            self.say("%s 능력치 변화를 따라 했다" % E.josa(foe, "의", "의"))
            return True
        if slug == "topsy-turvy":
            if not any(t["stages"].values()):
                return fail()
            t["stages"] = {k: -v for k, v in t["stages"].items()}
            self.say("%s 능력치 변화가 뒤집혔다" % E.josa(foe, "의", "의"))
            return True
        if slug in ("guard-swap", "power-swap", "heart-swap"):
            keys = {"guard-swap": ("def", "spd"), "power-swap": ("atk", "spa")}.get(slug, tuple(u["stages"]))
            for k in keys:
                u["stages"][k], t["stages"][k] = t["stages"][k], u["stages"][k]
            self.say("서로의 능력치 변화를 바꿨다")
            return True
        if slug in ("guard-split", "power-split", "speed-swap"):
            su, st = E.F(u, "stats"), E.F(t, "stats")
            if slug == "speed-swap":
                upd_u, upd_t = {"spe": st["spe"]}, {"spe": su["spe"]}
            else:
                keys = ("def", "spd") if slug == "guard-split" else ("atk", "spa")
                upd_u = upd_t = {k: (su[k] + st[k]) // 2 for k in keys}
            uv.setdefault("ov", {}).setdefault("stats", {}).update(upd_u)
            tv.setdefault("ov", {}).setdefault("stats", {}).update(upd_t)
            self.say("서로의 능력치를 나눠 가졌다" if slug != "speed-swap" else "서로의 스피드를 바꿨다")
            return True
        if slug in ("soak", "magic-powder", "trick-or-treat", "forests-curse", "reflect-type", "conversion-2"):
            cur = list(E.F(t, "types"))
            if slug == "soak":
                new, ov = ["water"], tv
            elif slug == "magic-powder":
                new, ov = ["psychic"], tv
            elif slug in ("trick-or-treat", "forests-curse"):
                add = "ghost" if slug == "trick-or-treat" else "grass"
                new, ov = (cur if add in cur else cur[:2] + [add]), tv
            elif slug == "reflect-type":
                new, ov = cur, uv
            else:
                last = tv.get("last")
                lt = E.move_data(last)["type"] if last else None
                opts = [x for x in TYPE_LIST if lt and E.type_eff(lt, [x]) < 1]
                if not opts:
                    return fail()
                new, ov = [random.choice(opts)], uv
            ov.setdefault("ov", {})["types"] = new
            self.say("%s 타입이 바뀌었다" % E.josa(who if ov is uv else foe, "의", "의"))
            return True
        if slug in ("worry-seed", "simple-beam", "entrainment", "gastro-acid", "role-play", "skill-swap", "doodle"):
            ua, ta = (E.F(u, "ability"), E.F(u, "abilityName")), (E.F(t, "ability"), E.F(t, "abilityName"))
            sets = {
                "worry-seed": [(tv, ("insomnia", ABIL_KO["insomnia"]))],
                "simple-beam": [(tv, ("simple", ABIL_KO["simple"]))],
                "entrainment": [(tv, ua)],
                "gastro-acid": [(tv, ("", ABIL_KO[""]))],
                "role-play": [(uv, ta)],
                "doodle": [(uv, ta)],
                "skill-swap": [(uv, ta), (tv, ua)],
            }[slug]
            for v, (a, n) in sets:
                ov = v.setdefault("ov", {})
                ov["ability"], ov["abilityName"] = a, n
            self.say("특성이 바뀌었다")
            return True
        return False

    def mirror_status(self, seat, d):
        """매직코트·가로채기: 변화 기술을 상대가 대신 받거나 가져가면 그 자리(seat) 를 돌려준다"""
        t = self.act(1 - seat)
        tv = self.vol(t)
        if d["cls"] != "status":
            return seat
        if d["target"] not in E.SELF_TARGETS and tv.get("magicCoat"):
            self.say("%s 매직코트로 튕겨냈다" % E.josa(self.nm(1 - seat), "은", "는"))
            return 1 - seat
        if d["target"] in E.SELF_TARGETS and tv.get("snatch"):
            tv.pop("snatch")
            self.say("%s 효과를 가로챘다" % E.josa(self.nm(1 - seat), "이", "가"))
            return 1 - seat
        return seat

    # -- 턴 끝 --
    def end_turn(self):
        f = self.fld()
        for s in (0, 1):
            side = self.side(s)
            m = self.act(s)
            fut = side.get("future")
            if fut:
                fut["n"] -= 1
                if fut["n"] <= 0:
                    side.pop("future")
                    src = self.players[fut["seat"]]["team"][fut["mon"]]
                    if m["hp"] > 0:
                        d = E.move_data(fut["slug"])
                        eff = self.eff_of(src, m, d["type"])
                        if eff == 0:
                            self.say("%s에게는 효과가 없는 것 같다" % self.nm(s))
                        else:
                            dmg, _ = self._damage(src, m, d, d["power"] or 120, d["type"], eff)
                            self._hurt(m, dmg)
                            self.say(
                                "%s %s 공격을 받았다" % (E.josa(self.nm(s), "은", "는"), fut["name"]),
                                fx={"k": "hit", "s": s, "t": d["type"], "eff": eff},
                            )
            wish = side.get("wish")
            if wish:
                wish["n"] -= 1
                if wish["n"] <= 0:
                    side.pop("wish")
                    if 0 < m["hp"] < m["stats"]["hp"]:
                        m["hp"] = min(m["stats"]["hp"], m["hp"] + wish["hp"])
                        self.say("희망사항이 이루어졌다", fx={"k": "heal", "s": s})
        for s in (0, 1):
            m = self.act(s)
            if m["hp"] <= 0:
                continue
            v = self.vol(m)
            mx = m["stats"]["hp"]
            name = self.nm(s)
            nameT = E.josa(name, "은", "는")

            def lose(n, why, s=s, m=m, nameT=nameT):
                m["hp"] = max(0, m["hp"] - max(1, n))
                self.say("%s %s 데미지를 입었다" % (nameT, why), fx={"k": "dot", "s": s})

            def gain(n, why, s=s, m=m, v=v, nameT=nameT):
                if v.get("healBlock") or m["hp"] >= m["stats"]["hp"]:
                    return
                m["hp"] = min(m["stats"]["hp"], m["hp"] + max(1, n))
                self.say("%s %s 체력을 회복했다" % (nameT, why), fx={"k": "heal", "s": s})

            if v.get("aquaRing"):
                gain(mx // 16, "아쿠아링으로")
            if v.get("ingrain"):
                gain(mx // 16, "뿌리로")
            if (f.get("terrain") or {}).get("kind") == "grassy" and self.grounded(m):
                gain(mx // 16, "그래스필드에서")
            if v.get("seed") is not None:
                n = min(m["hp"], max(1, mx // 8))
                lose(n, "씨뿌리기로")
                o = self.act(1 - s)
                if o["hp"] > 0 and not self.vol(o).get("healBlock"):
                    o["hp"] = min(o["stats"]["hp"], o["hp"] + n)
            if v.get("curse") and m["hp"] > 0:
                lose(mx // 4, "저주로")
            if v.get("nightmare") and m["hp"] > 0:
                if m["status"] == "slp":
                    lose(mx // 4, "악몽으로")
                else:
                    v.pop("nightmare")
            if v.get("trap") and m["hp"] > 0:
                v["trap"]["n"] -= 1
                if v["trap"]["n"] <= 0:
                    self.say("%s %s에서 풀려났다" % (nameT, v.pop("trap")["name"]))
                else:
                    lose(mx // 8, v["trap"]["name"] + "의")
            if v.get("salt") and m["hp"] > 0:
                water = {"water", "steel"} & set(E.F(m, "types"))
                lose(mx // (4 if water else 8), "소금절이로")
            if v.get("octo") is not None and m["hp"] > 0:
                self._stage(s, "def", -1, by_foe=True)
                self._stage(s, "spd", -1, by_foe=True)
            if v.get("syrup") and m["hp"] > 0:
                v["syrup"] -= 1
                self._stage(s, "spe", -1, by_foe=True)
                if v["syrup"] <= 0:
                    v.pop("syrup")
            if v.get("yawn"):
                v["yawn"] -= 1
                if v["yawn"] <= 0:
                    v.pop("yawn")
                    if not m["status"] and m["hp"] > 0:
                        self._ailment(s, "sleep", by_foe=False)
            if v.get("perish") and m["hp"] > 0:
                v["perish"] -= 1
                self.say("%s 멸망 카운트가 %d 이 되었다" % (E.josa(name, "의", "의"), v["perish"]))
                if v["perish"] <= 0:
                    m["hp"] = 0
            for k, msg in (("taunt", "도발이 풀렸다"), ("healBlock", "회복봉인이 풀렸다"), ("magnetRise", "전자부유가 끝났다"),
                           ("tele", "땅으로 내려왔다"), ("silence", None)):  # fmt: skip
                if v.get(k):
                    v[k] -= 1
                    if v[k] <= 0:
                        v.pop(k)
                        if msg:
                            self.say("%s %s" % (nameT, msg))
            for k, msg in (("disable", "사슬묶기가 풀렸다"), ("encore", "앙코르가 끝났다")):
                if v.get(k):
                    v[k]["n"] -= 1
                    if v[k]["n"] <= 0:
                        v.pop(k)
                        self.say("%s %s" % (E.josa(name, "의", "의"), msg))
            for k in ("endure", "endureHit", "magicCoat", "snatch", "electrify", "powder"):
                v.pop(k, None)
        for s in (0, 1):
            side = self.side(s)
            for k in ("qguard", "cshield"):
                side.pop(k, None)
            for k, ko in SIDE_KO.items():
                if side.get(k):
                    side[k] -= 1
                    if side[k] <= 0:
                        side.pop(k)
                        self.say("%s 편의 %s 효과가 사라졌다" % (E.josa(self.players[s]["name"], "의", "의"), ko))
        for k, ko in FIELD_KO.items():
            if f.get(k):
                f[k] -= 1
                if f[k] <= 0:
                    f.pop(k)
                    self.say("%s 효과가 사라졌다" % E.josa(ko, "의", "의"))
        if f.get("terrain"):
            f["terrain"]["n"] -= 1
            if f["terrain"]["n"] <= 0:
                self.say("%s 사라졌다" % E.josa(TERRAIN_KO[f.pop("terrain")["kind"]], "이", "가"))
        if f.get("fairyLock"):
            f["fairyLock"] -= 1
            if f["fairyLock"] <= 0:
                f.pop("fairyLock")
        f.pop("ion", None)
