#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kitchen_server.py  -  [서버 PC] 판단 + Minecraft 디지털 트윈

  - Mobius 'status'(라즈베리파이 검출 결과)를 읽어, 조리 중인데 사람이 없으면 자리 비움 시간을 잰다
  - 시간에 따라 단계 판단: 0 안전 -> 1 주의(연기) -> 2 경고(경고등·가족 알림)
                          -> 3 화재(주방에서 불이 시작돼 집 전체로 번짐) -> 4 전소(집이 다 탐)
  - 단계가 바뀌면 Mobius 'alert'에 기록 (라즈베리파이 화면에도 표시), 자리 비움이 끝나면 'log'에 기록
  - 관리자가 리소스 브라우저에서 'command'에 올린 명령을 실행 (stove_on, gas_off, reset ...)

실행 (Mobius, Minecraft 서버, 라즈베리파이 kitchen_watch.py가 켜져 있어야 함)
  python kitchen_server.py          # 시작
  python kitchen_server.py --tp     # 시작하면서 모든 플레이어를 집이 잘 보이는 위치로 이동

관리자 명령 (리소스 브라우저에서 /Mobius/KitchenGuard/command 에 데이터 생성, con에 아래 글자)
  stove_on        가스레인지 켬 (조리 시작)        stove_off   가스레인지 끔 (조리 끝)
  gas_off         원격 가스 차단 (불·연기 끄기)    reset       처음 상태로
  auto_on / auto_off   조리 도구 자동 감지 켜기/끄기
  time 20 40 60 90   주의·경고·화재·전소 단계로 넘어가는 자리 비움 시간(초) (마지막을 빼면 화재+30초)
  (JSON도 가능: {"cmd": "time", "warn": 20, "alert": 40, "fire": 60, "burn": 90})
  reset           불탄 집을 새로 짓고 처음 상태로
"""

import argparse
import json
import random
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import kitchen_build
import mobius_client as mob
from world import World, snbt_str, text

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "kitchen_config.json"
TICK = 0.25
DEVICE_TIMEOUT = 8.0          # 라즈베리파이 상태가 이 시간 이상 안 오면 '디바이스 연결 끊김'
BOSSBAR = "kitchen:away"
LEVEL_NAMES = {0: "안전", 1: "주의", 2: "경고", 3: "화재", 4: "전소"}
LEVEL_COLORS = {0: "green", 1: "yellow", 2: "red", 3: "red", 4: "red"}
LAMP_OFF, LAMP_ON = "minecraft:redstone_lamp", "minecraft:shroomlight"


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def P(v):
    return tuple(int(a) for a in v)


def burn_plan(origin):
    """집이 타는 순서: 가스레인지에서 가까운 곳부터
    fire(바닥에 불), char(벽이 검게 탐·창문 깨짐), roof(유리 지붕 무너짐), topfire(지붕 위 불길), family_out(가족 대피)"""
    x0, y0, z0 = origin
    W, D = kitchen_build.HOUSE_W, kitchen_build.HOUSE_D
    sx, sz = x0 + 3, z0 + D - 2                       # 가스레인지 위치

    def dist(x, z):
        return ((x - sx) ** 2 + (z - sz) ** 2) ** 0.5

    acts = []
    for x in range(x0 + 1, x0 + W - 1):               # 바닥 불 (한 칸 걸러 바둑판 모양)
        for z in range(z0 + 1, z0 + D - 1):
            if x == x0 + 7 or (x + z) % 2:
                continue
            if z == z0 + D - 2 and x <= x0 + 6:       # 주방 조리대 줄은 제외
                continue
            acts.append((dist(x, z), ("fire", (x, y0, z))))
    cols = [(x, z0) for x in range(x0, x0 + W)] + [(x, z0 + D - 1) for x in range(x0, x0 + W)]
    cols += [(x0, z) for z in range(z0 + 1, z0 + D - 1)] + [(x0 + W - 1, z) for z in range(z0 + 1, z0 + D - 1)]
    cols += [(x0 + 7, z) for z in range(z0 + 1, z0 + D - 1)]
    for x, z in cols:                                 # 벽 기둥
        acts.append((dist(x, z) + 0.5, ("char", (x, z))))
    for x in range(x0 + 1, x0 + W - 1):               # 유리 지붕
        acts.append((dist(x, z0 + 4) + 2.0, ("roof", x)))
    ring = [(x, z) for x, z in cols if (x + z) % 2 == 0 and x != x0 + 7]
    for x, z in ring:                                 # 지붕 위로 치솟는 불길
        acts.append((dist(x, z) + 1.0, ("topfire", (x, z))))
    acts.append((5.0, ("family_out",)))               # 불이 거실 문 근처에 닿을 때 가족 대피
    acts.sort(key=lambda t: t[0])
    return [a for _, a in acts]


class KitchenTwin:
    def __init__(self, cfg, use_mobius=True):
        self.cfg = cfg
        self.pt = cfg["points"]
        self.th = dict(cfg.get("thresholds", {"warn": 20, "alert": 40, "fire": 60}))
        self.th.setdefault("burn", self.th["fire"] + 30)
        self.origin = P(self.pt["origin"])
        self.plan = burn_plan(self.origin)
        self.burn_i = 0
        self.damaged = bool(cfg.get("house_damaged", False))
        self.auto = bool(cfg.get("auto_cooking", True))
        self.world = World(cfg)
        self.use_mobius = use_mobius
        # 상태
        self.person = False
        self.cooking_obj = False
        self.labels = {}               # 라즈베리파이가 마지막으로 본 물체들
        self.stove_on = False          # 관리자/스마트 밸브가 알려준 가스레인지 상태
        self.gas_cut = False           # 원격 차단 후에는 다시 켤 때까지 조리 아님
        self.device_seen = 0.0
        self.status_ri = None
        self.cmd_ri = None
        self.away_since = None
        self.level = 0
        self.episode = None            # 진행 중인 자리 비움 기록
        self.cook_home = None          # 요리하는 사람 NPC가 주방에 있는지
        self.stove_vis = None
        self.lamp_on = False
        self.fire_n = 0
        self.last_fx = 0.0
        self.last_bar = 0.0
        self.sent_cooking = None       # 디바이스에 마지막으로 알린 조리 상태
        self.last_report = None        # 콘솔 상태 줄 (바뀔 때만 출력)
        self.last_report_t = 0.0

    # ------------------------------------------------ Mobius
    def record(self, cnt, obj):
        if not self.use_mobius:
            print(f"[{cnt}] {obj}")
            return

        def work():
            try:
                mob.post(cnt, obj)
            except Exception as e:  # noqa: BLE001
                print(f"! Mobius 기록 실패 ({cnt}): {e}")
        threading.Thread(target=work, daemon=True).start()

    def poll_mobius(self):
        ri, con, _ = mob.latest("status")
        if ri and ri != self.status_ri and isinstance(con, dict):
            first = self.status_ri is None
            self.status_ri = ri
            self.person = bool(con.get("person"))
            cook = bool(con.get("cooking_obj"))
            if not first and cook and not self.cooking_obj and self.gas_cut and self.auto:
                self.gas_cut = False          # 차단 뒤 조리 도구가 사라졌다가 다시 보이면 새 조리로 판단
            self.cooking_obj = cook
            self.labels = con.get("labels") or {}
            if not first:                     # 서버를 켜기 전에 있던 옛 상태는 '연결됨'으로 치지 않음
                self.device_seen = time.time()
        ri, con, _ = mob.latest("command")
        if ri and ri != self.cmd_ri:
            first = self.cmd_ri is None
            self.cmd_ri = ri
            if not first:                     # 서버를 켜기 전에 있던 명령은 실행하지 않음
                self.handle_command(con)

    def skip_old_command(self):
        if self.use_mobius:
            self.cmd_ri = mob.latest("command")[0] or ""

    # ------------------------------------------------ 명령
    def handle_command(self, con):
        if isinstance(con, dict):
            cmd = str(con.get("cmd", "")).strip().lower()
            args = [con.get("warn"), con.get("alert"), con.get("fire"), con.get("burn")]
        else:
            parts = str(con).strip().lower().replace(",", " ").split()
            cmd, args = (parts[0] if parts else ""), parts[1:]
        print(f"관리자 명령: {con}")
        w = self.world
        if cmd == "stove_on":
            self.stove_on, self.gas_cut = True, False
            w.title("all", "가스레인지 켜짐", "조리를 시작했어요", color="gold")
        elif cmd == "stove_off":
            self.stove_on = False
            self.gas_cut = True
            self.end_episode("stove_off")
            w.title("all", "가스레인지 꺼짐", "조리를 마쳤어요", color="green")
        elif cmd == "gas_off":
            self.stove_on = False
            self.gas_cut = True
            self.end_episode("remote_gas_off")
            self.extinguish()
            w.title("all", "원격 가스 차단!", "관리자가 가스를 잠갔어요", color="aqua")
        elif cmd == "reset":
            self.end_episode("reset")
            if self.damaged:
                self.rebuild_house()
            self.reset_world()
            self.stove_on, self.gas_cut = False, True     # 다음 stove_on 전까지 조리 아님
            w.title("all", "초기화", "처음 상태로 돌아왔어요", color="white")
        elif cmd in ("auto_on", "auto_off"):
            self.auto = cmd == "auto_on"
            self.cfg["auto_cooking"] = self.auto
            self.save_cfg()
        elif cmd == "time":
            try:
                nums = [int(float(a)) for a in args if a is not None][:4]
                warn, alert, fire = nums[:3]
                burn = nums[3] if len(nums) > 3 else fire + 30
                if not 0 < warn < alert < fire < burn:
                    raise ValueError
                self.th = {"warn": warn, "alert": alert, "fire": fire, "burn": burn}
                self.cfg["thresholds"] = self.th
                self.save_cfg()
                print(f"  기준 시간 변경: 주의 {warn}초 / 경고 {alert}초 / 화재 {fire}초 / 전소 {burn}초")
                w.title("all", "기준 시간 변경", f"주의 {warn}초 / 경고 {alert}초 / 화재 {fire}초 / 전소 {burn}초")
            except (TypeError, ValueError):
                print("  ! time 명령 형식: time 20 40 60 90 (차례로 커져야 함)")
        else:
            print(f"  ! 모르는 명령: {cmd}")
            return
        self.record("log", {"event": "command", "cmd": cmd, "args": [str(a) for a in args if a is not None],
                            "time": now_iso()})

    def save_cfg(self):
        CONFIG.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # ------------------------------------------------ Minecraft
    def reset_world(self):
        w, pt = self.world, self.pt
        w.cmd("kill @e[tag=kw_npc]")
        self.summon_npc("kw_cook", pt["away_spot"], pt.get("away_yaw", 180), "요리하는 사람")
        self.summon_npc("kw_family", pt["family_spot"], pt.get("family_yaw", 180), "가족")
        self.cook_home = False
        self.extinguish()
        self.set_stove(False, False)
        self.set_lamps(False)
        self.level = 0
        self.away_since = None
        w.cmd(f"bossbar add {BOSSBAR} {text('주방 안전')}")
        w.cmd(f"bossbar set {BOSSBAR} players @a")
        w.cmd(f"bossbar set {BOSSBAR} visible true")

    def summon_npc(self, tag, p, yaw, name):
        self.world.cmd(f"summon minecraft:villager {p[0] + 0.5} {p[1]} {p[2] + 0.5} "
                       f"{{NoAI:1b,Invulnerable:1b,PersistenceRequired:1b,Silent:1b,"
                       f"Tags:[\"kw_npc\",\"{tag}\"],CustomName:{snbt_str(name)},CustomNameVisible:1b,"
                       f"Rotation:[{float(yaw)}f,0f]}}")

    def move_npc(self, tag, p, yaw):
        self.world.cmd(f"tp @e[tag={tag},limit=1] {p[0] + 0.5} {p[1]} {p[2] + 0.5} {yaw} 0")

    def set_stove(self, lit, smoky):
        vis = (lit, smoky)
        if vis == self.stove_vis:
            return
        self.stove_vis = vis
        s = self.pt["stove"]
        self.world.setblock(s, f"minecraft:campfire[lit={'true' if lit else 'false'},"
                               f"signal_fire={'true' if smoky else 'false'}]")

    def set_lamps(self, on):
        if on == self.lamp_on:
            return
        self.lamp_on = on
        for p in self.pt["lamps"]:
            self.world.setblock(p, LAMP_ON if on else LAMP_OFF)

    def house_box(self):
        x0, y0, z0 = self.origin
        return [(x0 - 1, y0 - 1, z0 - 1), (x0 + kitchen_build.HOUSE_W, y0 + 6, z0 + kitchen_build.HOUSE_D)]

    def extinguish(self):
        """불 끄기: 불 블록 제거, 불탄 바닥(네더랙)은 검게 그을린 돌로 (집 피해는 reset 전까지 남음)"""
        box = self.house_box()
        self.world.fill(box, "minecraft:air", replace="minecraft:fire")
        self.world.fill(box, "minecraft:blackstone", replace="minecraft:netherrack")
        self.burn_i = 0
        self.fire_n = 0

    def rebuild_house(self):
        print("불탄 집을 새로 짓습니다...")
        self.world.cmd("kill @e[type=minecraft:item]")
        kitchen_build.build(self.world, self.origin)
        self.damaged = False
        self.cfg["house_damaged"] = False
        self.save_cfg()
        self.stove_vis = None
        self.lamp_on = None

    def burn_step(self, act):
        w = self.world
        x0, y0, z0 = self.origin
        kind = act[0]
        if kind == "fire":
            x, y, z = act[1]
            w.setblock((x, y - 1, z), "minecraft:netherrack")   # 네더랙 위 불은 꺼지지 않음
            w.setblock((x, y, z), "minecraft:fire")
        elif kind == "char":
            x, z = act[1]
            col = [(x, y0 - 1, z), (x, y0 + 4, z)]                         # 바닥 테두리부터 지붕 테두리까지
            w.fill(col, "minecraft:blackstone", replace="minecraft:white_concrete")
            w.fill(col, "minecraft:air", replace="minecraft:glass")           # 창문 깨짐
        elif kind == "roof":
            x = act[1]
            w.fill([(x, y0 + 4, z0 + 1), (x, y0 + 4, z0 + kitchen_build.HOUSE_D - 2)], "minecraft:air",
                   replace="minecraft:glass")
        elif kind == "topfire":
            x, z = act[1]
            w.setblock((x, y0 + 4, z), "minecraft:netherrack")
            w.setblock((x, y0 + 5, z), "minecraft:fire")
        elif kind == "family_out":
            a = self.pt["away_spot"]
            self.move_npc("kw_family", (a[0] - 3, a[1], a[2]), 180)
            w.title("all", "불이 거실로 번졌어요!", "가족이 집 밖으로 대피했어요", color="red")
        if not self.damaged:
            self.damaged = True
            self.cfg["house_damaged"] = True
            self.save_cfg()

    def effects(self, now, away):
        """단계별로 반복되는 효과 (연기, 경고등 깜빡임, 불 번짐)"""
        if now - self.last_fx < 0.5:
            return
        self.last_fx = now
        w, pt = self.world, self.pt
        sm = pt["smoke"]
        if self.level >= 1:
            w.cmd(f"particle minecraft:campfire_cosy_smoke {sm[0] + 0.5} {sm[1]} {sm[2] + 0.5} 1 0.5 1 0.01 "
                  f"{6 * self.level}")
        if self.level >= 2:
            self.set_lamps(not self.lamp_on)          # 깜빡임
            f = pt["family_spot"]
            w.cmd(f"particle minecraft:angry_villager {f[0] + 0.5} {f[1] + 2.2} {f[2] + 0.5} 0.3 0.2 0.3 0 2")
        else:
            self.set_lamps(False)
        if self.level >= 3:
            span = max(1.0, self.th["burn"] - self.th["fire"])
            prog = min(1.0, max(0.0, (away - self.th["fire"]) / span))
            target = len(self.plan) if self.level >= 4 else max(4, int(prog * len(self.plan)))
            while self.burn_i < min(target, len(self.plan)):    # 진행률만큼 불이 번짐
                self.burn_step(self.plan[self.burn_i])
                self.burn_i += 1
            x0, y0, z0 = self.origin
            w.cmd(f"particle minecraft:large_smoke {x0 + 7} {y0 + 3} {z0 + 4} {2 + 4 * prog:.1f} 1.5 3 0.02 "
                  f"{int(15 + 45 * prog)}")

    def bossbar(self, now, cooking, away, device_ok):
        if now - self.last_bar < 0.5:
            return
        self.last_bar = now
        w = self.world
        if not device_ok:
            name, color, value = "AI 디바이스 연결 확인 중...", "white", 0
        elif not cooking and self.damaged:
            name, color, value = "화재 진압됨 - 집 피해 있음 (reset 명령으로 복구)", "white", 0
        elif not cooking:
            name, color, value = "조리 중 아님 - 안전", "green", 0
        elif self.person:
            name, color, value = "조리 중 - 사람이 지켜보는 중", "green", 0
        else:
            name = f"자리 비움 {int(away)}초 - {LEVEL_NAMES[self.level]}"
            color, value = LEVEL_COLORS[self.level], min(int(away), self.th["burn"])
        w.cmd(f"bossbar set {BOSSBAR} name {text(name)}")
        w.cmd(f"bossbar set {BOSSBAR} color {color}")
        w.cmd(f"bossbar set {BOSSBAR} max {self.th['burn']}")
        w.cmd(f"bossbar set {BOSSBAR} value {value}")

    # ------------------------------------------------ 판단
    def level_for(self, away):
        if away >= self.th["burn"]:
            return 4
        if away >= self.th["fire"]:
            return 3
        if away >= self.th["alert"]:
            return 2
        if away >= self.th["warn"]:
            return 1
        return 0

    def on_level(self, old, new, away):
        w = self.world
        self.record("alert", {"level": new, "name": LEVEL_NAMES[new], "away_sec": round(away, 1),
                              "stove": self.cooking(), "time": now_iso()})
        if self.episode is not None:
            self.episode["max_level"] = max(self.episode["max_level"], new)
        if new == 1:
            w.title("all", "주의", f"조리 중 자리 비움 {int(away)}초 - 냄비에서 연기가 나요", color="yellow")
        elif new == 2:
            w.title("all", "경고!", "가족에게 알림: 주방을 확인하세요", color="red")
        elif new == 3:
            w.title("all", "화재 발생!", "주방에서 불이 번지고 있어요 - 원격 가스 차단 필요", color="dark_red")
        elif new == 4:
            w.title("all", "집이 다 탔어요", "reset 명령으로 다시 지을 수 있어요", color="dark_red")
            self.record("log", {"event": "house_burned", "away_sec": round(away, 1), "time": now_iso()})
        elif new == 0 and old > 0:
            self.extinguish()
        print(f"단계 {old} -> {new} ({LEVEL_NAMES[new]}, 자리 비움 {away:.0f}초)")

    def end_episode(self, why):
        if self.episode is None:
            return
        ep = self.episode
        self.episode = None
        dur = time.time() - ep["start_t"]
        self.record("log", {"event": "away_end", "start": ep["start"], "end": now_iso(),
                            "duration_sec": round(dur, 1), "max_level": ep["max_level"],
                            "max_level_name": LEVEL_NAMES[ep["max_level"]], "resolution": why})
        print(f"자리 비움 끝: {dur:.0f}초, 최고 단계 {ep['max_level']}, 해결 방법 {why}")
        if why == "returned" and ep["max_level"] > 0:
            self.world.title("all", "돌아왔어요", "위험 해제 - 계속 지켜보며 조리하세요", color="green")
        self.away_since = None
        if self.level != 0:
            old = self.level
            self.level = 0
            self.on_level(old, 0, dur)

    def cooking(self):
        return (not self.gas_cut) and (self.stove_on or (self.auto and self.cooking_obj))

    def step(self, now):
        device_ok = (now - self.device_seen) < DEVICE_TIMEOUT
        cooking = self.cooking() if device_ok else self.stove_on and not self.gas_cut
        pt = self.pt
        # 요리하는 사람 NPC: 실제 사람이 보이면 가스레인지 앞, 안 보이면 집 밖
        home = self.person if device_ok else self.cook_home
        if home != self.cook_home:
            self.cook_home = home
            if home:
                self.move_npc("kw_cook", pt["cook_spot"], pt.get("cook_yaw", 0))
            else:
                self.move_npc("kw_cook", pt["away_spot"], pt.get("away_yaw", 180))
        away = 0.0
        if not device_ok and cooking and self.away_since is not None:
            away = now - self.away_since          # 디바이스가 잠깐 끊겨도 진행 중인 자리 비움은 계속 잼
        elif device_ok and cooking and not self.person:
            if self.away_since is None:
                self.away_since = now
                self.episode = {"start": now_iso(), "start_t": now, "max_level": 0}
                self.record("log", {"event": "away_start", "time": now_iso()})
                print("자리 비움 시작")
            away = now - self.away_since
        elif self.away_since is not None:
            if not cooking:
                self.end_episode("cooking_ended")
            elif self.person:
                self.end_episode("returned")
        new = self.level_for(away) if self.away_since is not None else 0
        if new != self.level:
            old = self.level
            self.level = new
            self.on_level(old, new, away)
        if cooking != self.sent_cooking:      # 조리 시작·끝을 디바이스 화면에도 알림
            prev, self.sent_cooking = self.sent_cooking, cooking
            if cooking and not self.stove_on and device_ok:
                objs = ", ".join(k for k in self.labels if k != "person")
                print(f"조리 시작 감지: 카메라에 조리 도구가 보임 ({objs})")
                self.world.title("all", "조리 시작 감지", "카메라가 조리 도구를 발견했어요", color="gold")
            elif not cooking and prev and not self.gas_cut and device_ok:
                print("조리 끝 감지: 카메라에서 조리 도구가 사라짐")
            self.record("alert", {"level": self.level, "name": LEVEL_NAMES[self.level],
                                  "away_sec": round(away, 1), "stove": cooking, "time": now_iso()})
        self.set_stove(cooking, self.level >= 1)
        self.effects(now, away)
        self.bossbar(now, cooking, away, device_ok)
        self.report(now, device_ok, cooking, away)

    def report(self, now, device_ok, cooking, away):
        """콘솔에 현재 판단 상태 출력: 상태가 바뀔 때, 자리 비움 중에는 5초마다"""
        key = (device_ok, self.person, cooking, self.level, self.away_since is not None)
        if key == self.last_report and not (self.away_since is not None and now - self.last_report_t >= 5):
            return
        self.last_report, self.last_report_t = key, now
        if not device_ok:
            dev = "끊김(라즈베리파이 status가 안 옴)"
        else:
            dev = "연결됨"
        if self.gas_cut and not self.stove_on:
            why = " (가스 차단 상태 - stove_on, 또는 조리 도구를 치웠다가 다시 보이기)"
        elif not cooking:
            why = " (stove_on 명령 또는 조리 도구 검출 필요)"
        else:
            why = ""
        print(f"[상태] 디바이스 {dev} | 사람 {'보임' if self.person else '안 보임'} | "
              f"조리 {'중' if cooking else '아님' + why} | 자리 비움 {int(away)}초 | "
              f"단계 {self.level} {LEVEL_NAMES[self.level]} "
              f"(화재 {self.th['fire']}초, 전소 {self.th['burn']}초)")


def fire_test(twin):
    """Minecraft 쪽만 확인: 연기 -> 경고등 -> 집이 타는 장면을 약 15초 동안 보여주고, 다시 집을 짓는다"""
    w = twin.world
    print("불 테스트: 카메라·Mobius 없이 Minecraft 명령만 실행합니다. 게임 화면을 보세요.")
    twin.set_stove(True, True)
    for lv, sec in ((1, 2), (2, 3)):
        twin.level = lv
        twin.on_level(lv - 1, lv, 0)
        end = time.time() + sec
        while time.time() < end:
            twin.effects(time.time(), 0)
            time.sleep(TICK)
    twin.level = 3
    twin.on_level(2, 3, 0)
    for i, act in enumerate(twin.plan):
        twin.burn_step(act)
        twin.burn_i = i + 1
        if i % 4 == 0:
            twin.last_fx = 0
            twin.effects(time.time(), twin.th["fire"])     # 연기
            time.sleep(0.25)
    twin.level = 4
    twin.on_level(3, 4, 0)
    print(f"불 블록 {len([a for a in twin.plan if a[0] in ('fire', 'topfire')])}곳에 불을 놓았습니다. "
          f"10초 뒤 불을 끄고 집을 다시 짓습니다.")
    time.sleep(10)
    twin.extinguish()
    twin.rebuild_house()
    twin.reset_world()
    w.title("all", "불 테스트 끝", "집을 다시 지었어요")
    print("불 테스트 끝. 집을 다시 지었습니다.")


def main():
    ap = argparse.ArgumentParser(description="주방 자리 비움 디지털 트윈 서버")
    ap.add_argument("--tp", action="store_true", help="모든 플레이어를 관람 위치로 이동")
    ap.add_argument("--fire-test", action="store_true",
                    help="카메라·Mobius 없이 Minecraft에서 집이 타는 장면만 바로 실행해 보기")
    args = ap.parse_args()
    if not CONFIG.exists():
        sys.exit("kitchen_config.json이 없습니다. 먼저 python kitchen_build.py --player 내이름")
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    twin = KitchenTwin(cfg, use_mobius=not args.fire_test)
    if twin.damaged:
        twin.rebuild_house()
    twin.reset_world()
    if args.tp or args.fire_test:
        v = cfg["points"]["view"]
        twin.world.cmd(f"tp @a {v[0] + 0.5} {v[1]} {v[2] + 0.5} {cfg['points'].get('view_yaw', 0)} "
                       f"{cfg['points'].get('view_pitch', 40)}")
    if args.fire_test:
        fire_test(twin)
        return
    twin.skip_old_command()
    th = twin.th
    print(f"시작! 단계 기준: 주의 {th['warn']}초 / 경고 {th['alert']}초 / 화재 {th['fire']}초 / 전소 {th['burn']}초, "
          f"조리 도구 자동 감지 {'켜짐' if twin.auto else '꺼짐'}  (Ctrl+C로 종료)")
    last_poll = 0.0
    try:
        while True:
            now = time.time()
            if now - last_poll >= 0.3:            # 명령은 마지막 값만 읽으므로 1초 이상 간격을 두고 보낼 것
                last_poll = now
                try:
                    twin.poll_mobius()
                except Exception as e:  # noqa: BLE001
                    print(f"! Mobius 읽기 실패: {e}")
            twin.step(now)
            time.sleep(TICK)
    except KeyboardInterrupt:
        print("\n종료합니다.")
        twin.end_episode("server_stopped")


if __name__ == "__main__":
    main()
