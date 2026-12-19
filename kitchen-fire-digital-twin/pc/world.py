# -*- coding: utf-8 -*-
"""
world.py  -  [서버 PC] Minecraft 조작 모음 (RCON 중심, mcpi는 선택)

  mcpi (RaspberryJuice, 4711) : 플레이어 위치 읽기, 채팅 감지, 블록 우클릭 감지(좌표 기록용)
  RCON (25575)                : 블록 바꾸기, 화면 글자, 크리퍼, 상자 보물, 폭죽, 레버 상태 확인

mcpi가 안 되면 플레이어 위치는 RCON(data get entity)으로 대신 읽습니다.
Minecraft 26.x 문법 기준 (게임 규칙 이름이 spawn_mobs처럼 바뀐 버전).
"""

import json
import math
import re
import threading

from rcon import Rcon

Pos = tuple  # (x, y, z) 정수


def text(s, color=None, bold=False):
    """화면 글자(텍스트 컴포넌트). 한글은 \\uXXXX로 바꿔 보내서 RCON 인코딩 문제를 피한다."""
    obj = {"text": str(s)}
    if color:
        obj["color"] = color
    if bold:
        obj["bold"] = True
    return json.dumps(obj, ensure_ascii=True)


def snbt_str(s):
    return json.dumps(str(s), ensure_ascii=True)


def box_cmd(box):
    (x1, y1, z1), (x2, y2, z2) = box
    return f"{x1} {y1} {z1} {x2} {y2} {z2}"


class World:
    def __init__(self, cfg):
        srv = cfg["server"]
        self.cfg = cfg
        self.rcon = Rcon(srv.get("rcon_host", "127.0.0.1"), srv.get("rcon_port", 25575), srv["rcon_password"])
        self.rcon.connect()
        self.mc = None
        self.eid = {}
        self.eid_to_role = {}
        self.lock = threading.Lock()
        if not srv.get("use_mcpi", True):      # 주방 트윈은 RCON만으로 충분
            return
        try:
            from mcpi.minecraft import Minecraft
            self.mc = Minecraft.create(srv.get("mcpi_host", "127.0.0.1"), int(srv.get("mcpi_port", 4711)))
        except Exception as e:  # noqa: BLE001
            print(f"! mcpi 연결 실패 ({e}) - 위치는 RCON으로 읽고, 채팅 감지는 끕니다.")
            self.mc = None

    # ------------------------------------------------------------ 기본
    ERROR_WORDS = ("unknown", "incorrect", "expected", "invalid", "not loaded", "no entity was found",
                   "<--[here]", "error", "cannot", "can't", "malformed")
    _shown_errors = set()

    def cmd(self, c):
        try:
            r = self.rcon.command(c)
        except Exception as e:  # noqa: BLE001
            print(f"! RCON 명령 실패: {c[:80]} ({e})")
            return ""
        low = (r or "").lower()
        if any(w in low for w in self.ERROR_WORDS):      # Minecraft가 거부한 명령은 화면에 표시 (같은 오류는 1번만)
            key = (c.split(" ")[0], low[:60])
            if key not in self._shown_errors:
                self._shown_errors.add(key)
                print(f"! Minecraft 명령 오류: {c[:120]}\n    -> {r.strip()[:200]}")
        return r

    def name(self, role):
        return self.cfg.get("players", {}).get(role, role)

    # ------------------------------------------------------------ 위치·채팅 (mcpi는 메인 스레드에서만)
    def _entity_id(self, role):
        if role not in self.eid:
            self.eid[role] = self.mc.getPlayerEntityId(self.name(role))
            self.eid_to_role[self.eid[role]] = role
        return self.eid[role]

    def position(self, role):
        """플레이어가 서 있는 블록 좌표 (x, y, z). 접속 안 했으면 None."""
        if self.mc is not None:
            try:
                p = self.mc.entity.getTilePos(self._entity_id(role))
                return (int(p.x), int(p.y), int(p.z))
            except Exception:  # noqa: BLE001
                self.eid.pop(role, None)
        r = self.cmd(f"data get entity {self.name(role)} Pos")
        m = re.search(r"\[\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?\s*\]", r)
        if not m:
            return None
        return tuple(math.floor(float(v)) for v in m.groups())

    def poll_chats(self):
        """새 채팅 -> [(역할 또는 None, 메시지)]"""
        if self.mc is None:
            return []
        try:
            posts = self.mc.events.pollChatPosts()
        except Exception:  # noqa: BLE001
            return []
        return [(self.eid_to_role.get(p.entityId), p.message) for p in posts]

    def poll_block_hits(self):
        """칼 우클릭한 블록 좌표 목록 (좌표 기록 도구용)"""
        if self.mc is None:
            return []
        try:
            return [(int(h.pos.x), int(h.pos.y), int(h.pos.z)) for h in self.mc.events.pollBlockHits()]
        except Exception:  # noqa: BLE001
            return []

    # ------------------------------------------------------------ 화면 글자
    def title(self, role, main=None, sub=None, color="gold"):
        who = self.name(role) if role in ("hearing", "deaf") else "@a"
        self.cmd(f"title {who} times 5 50 10")
        if sub is not None:
            self.cmd(f"title {who} subtitle {text(sub, 'white')}")
        self.cmd(f"title {who} title {text(main if main is not None else '', color, bold=True)}")

    def actionbar(self, role, msg, color="yellow"):
        who = self.name(role) if role in ("hearing", "deaf") else "@a"
        self.cmd(f"title {who} actionbar {text(msg, color)}")

    # ------------------------------------------------------------ 블록
    def setblock(self, p, block):
        self.cmd(f"setblock {p[0]} {p[1]} {p[2]} {block}")

    def fill(self, box, block, replace=None):
        extra = f" replace {replace}" if replace else ""
        self.cmd(f"fill {box_cmd(box)} {block}{extra}")

    def block_is(self, p, block_state):
        r = self.cmd(f"execute if block {p[0]} {p[1]} {p[2]} {block_state}")
        return "passed" in r.lower()

    def cage_box(self, chest):
        x, y, z = chest
        return ((x - 1, y, z - 1), (x + 1, y + 1, z + 1))

    def cage(self, chest, block):
        self.fill(self.cage_box(chest), block, replace="minecraft:air")

    def uncage(self, chest, block):
        self.fill(self.cage_box(chest), "minecraft:air", replace=block)

    def clear_chest(self, chest):
        self.cmd(f"data merge block {chest[0]} {chest[1]} {chest[2]} {{Items:[]}}")

    def put_item(self, chest, item, count, slot=13):
        self.cmd(f"item replace block {chest[0]} {chest[1]} {chest[2]} container.{slot} with {item} {count}")

    # ------------------------------------------------------------ 몬스터·효과
    def summon_monster(self, p, tag, name, powered=False):
        nbt = (f"{{NoAI:1b,PersistenceRequired:1b,Invulnerable:1b,Silent:1b,"
               f"Tags:[\"sv_monster\",\"{tag}\"],CustomName:{snbt_str(name)},CustomNameVisible:1b"
               + (",powered:1b" if powered else "") + "}")
        self.cmd(f"summon minecraft:creeper {p[0] + 0.5} {p[1]} {p[2] + 0.5} {nbt}")

    def kill_tag(self, tag):
        self.cmd(f"kill @e[tag={tag}]")

    def firework(self, p, color=16766720):
        nbt = ("{LifeTime:25,FireworksItem:{id:\"minecraft:firework_rocket\",count:1,components:"
               "{\"minecraft:fireworks\":{flight_duration:1,explosions:[{shape:\"large_ball\","
               f"colors:[I;{color}],has_twinkle:1b}}]}}}}}}}}")
        self.cmd(f"summon minecraft:firework_rocket {p[0] + 0.5} {p[1] + 1} {p[2] + 0.5} {nbt}")

    def particles(self, p, kind="minecraft:happy_villager"):
        self.cmd(f"particle {kind} {p[0] + 0.5} {p[1] + 1} {p[2] + 0.5} 1 1 1 0 40")

    def tp(self, role, p):
        self.cmd(f"tp {self.name(role)} {p[0] + 0.5} {p[1]} {p[2] + 0.5}")

    def prepare_server(self):
        """게임 시작 전 서버 설정: 몬스터가 바로 사라지지 않게 쉬움, 자연 스폰 끄기 (26.x 규칙 이름)"""
        for c in ("difficulty easy", "gamerule spawn_mobs false", "gamerule spawn_monsters false",
                  "kill @e[tag=sv_monster]"):
            self.cmd(c)
