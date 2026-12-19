#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kitchen_build.py  -  [서버 PC] Minecraft에 '집 디지털 트윈'을 자동으로 짓고 좌표를 kitchen_config.json에 저장

  python kitchen_build.py --player 내마크이름    # 내 캐릭터 옆에 집을 지음 (서버에 접속해 있어야 함)
  python kitchen_build.py --at 100 64 200        # 좌표를 직접 지정 (y는 발이 닿는 높이)

지어지는 것 (가로 15 x 세로 9, 유리 지붕)
  왼쪽 주방 : 조리대, 가스레인지(모닥불), 냄비(물 가마솥), 돌 바닥(불이 번지지 않게)
  오른쪽 거실: 소파, 가족 자리
  경고등 3개 : 평소엔 꺼진 램프, 경고 때 빛나는 블록으로 바뀜
  건물 앞 위쪽에 전체가 보이는 관람 위치 (kitchen_server.py --tp 로 이동)
처음 한 번: server.properties에서 enable-rcon=true, rcon.password=비밀번호 설정 후 서버 재시작
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

from world import World

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "kitchen_config.json"
HOUSE_W, HOUSE_D = 15, 9      # 집 크기 (x 방향 15칸, z 방향 9칸)


def load_or_new(password):
    if CONFIG.exists():
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    else:
        cfg = {"server": {"rcon_host": "127.0.0.1", "rcon_port": 25575, "rcon_password": "", "use_mcpi": False},
               "players": {}, "thresholds": {"warn": 20, "alert": 40, "fire": 60}, "auto_cooking": True}
    if password:
        cfg["server"]["rcon_password"] = password
    if not cfg["server"].get("rcon_password"):
        cfg["server"]["rcon_password"] = input("RCON 비밀번호 (server.properties의 rcon.password): ").strip()
    return cfg


def player_pos(world, name):
    r = world.cmd(f"data get entity {name} Pos")
    m = re.search(r"\[\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?,\s*(-?[\d.]+)d?\s*\]", r)
    if not m:
        sys.exit(f"'{name}' 위치를 못 읽었습니다. 서버에 접속해 있는지, 이름이 맞는지 확인하세요. (응답: {r!r})")
    return tuple(math.floor(float(v)) for v in m.groups())


def build(world, o):
    x, y, z = o
    W = world
    B = lambda dx, dy, dz: (x + dx, y + dy, z + dz)          # noqa: E731
    box = lambda a, b: [B(*a), B(*b)]                          # noqa: E731
    cmds = [
        (box((-2, 0, -8), (16, 7, 10)), "minecraft:air"),                       # 자리 비우기
        (box((-2, -1, -8), (16, -1, 10)), "minecraft:grass_block"),             # 바닥 땅
        (box((0, -1, 0), (14, 4, 8)), "minecraft:white_concrete hollow"),       # 집 껍데기
        (box((1, -1, 1), (6, -1, 7)), "minecraft:polished_andesite"),           # 주방 바닥 (안 타는 돌)
        (box((8, -1, 1), (13, -1, 7)), "minecraft:oak_planks"),                 # 거실 바닥
        (box((1, 4, 1), (13, 4, 7)), "minecraft:glass"),                        # 유리 지붕
        (box((7, 0, 1), (7, 3, 7)), "minecraft:white_concrete"),                # 주방/거실 사이 벽
        (box((7, 0, 4), (7, 1, 4)), "minecraft:air"),                           # 사이 문
        (box((2, 1, 0), (5, 2, 0)), "minecraft:glass"),                         # 주방 창문
        (box((9, 1, 0), (11, 2, 0)), "minecraft:glass"),                        # 거실 창문
        (box((13, 0, 0), (13, 1, 0)), "minecraft:air"),                         # 현관
        (box((1, 0, 7), (6, 0, 7)), "minecraft:smooth_stone"),                  # 조리대
        (box((10, 0, 7), (12, 0, 7)), "minecraft:oak_stairs[facing=south]"),    # 소파
    ]
    for b, block in cmds:
        W.fill(b, block)
    W.setblock(B(3, 0, 7), "minecraft:campfire[lit=false]")                     # 가스레인지
    W.setblock(B(4, 0, 7), "minecraft:water_cauldron[level=3]")                 # 냄비
    lamps = [B(0, 2, 4), B(7, 3, 2), B(14, 2, 4)]                               # 주방 벽, 사이 벽, 거실 벽
    for p in lamps:
        W.setblock(p, "minecraft:redstone_lamp")
    fire = [B(3, 0, 6), B(2, 0, 6), B(4, 0, 6), B(3, 0, 5), B(2, 0, 5), B(4, 0, 5),
            B(1, 0, 6), B(5, 0, 6), B(3, 0, 4), B(1, 0, 5), B(5, 0, 5), B(2, 0, 4)]  # 가스레인지에서 가까운 순
    return {
        "origin": list(o),
        "stove": list(B(3, 0, 7)),
        "pot": list(B(4, 0, 7)),
        "cook_spot": list(B(3, 0, 6)), "cook_yaw": 0,          # 가스레인지 앞 (남쪽을 봄)
        "away_spot": list(B(10, 0, -4)), "away_yaw": 180,      # 집 밖 (자리 비움)
        "family_spot": list(B(11, 0, 5)), "family_yaw": 180,   # 거실
        "lamps": [list(p) for p in lamps],
        "fire": [list(p) for p in fire],
        "smoke": list(B(3, 2, 5)),
        "view": list(B(7, 9, -8)), "view_yaw": 0, "view_pitch": 40,
    }


def main():
    ap = argparse.ArgumentParser(description="Minecraft 집 디지털 트윈 짓기")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--player", help="이 플레이어 옆에 짓기")
    g.add_argument("--at", nargs=3, type=int, metavar=("X", "Y", "Z"), help="이 좌표에 짓기 (발 높이)")
    ap.add_argument("--password", help="RCON 비밀번호")
    args = ap.parse_args()

    cfg = load_or_new(args.password)
    world = World(cfg)
    if args.player:
        px, py, pz = player_pos(world, args.player)
        origin = (px + 3, py, pz + 3)
        cfg["players"] = {"viewer": args.player}
    else:
        origin = tuple(args.at)
    print(f"집을 짓습니다: 기준 좌표 {origin} (가로 x+15, 세로 z+9)")
    cfg["points"] = build(world, origin)
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    world.cmd("kill @e[tag=kw_npc]")
    v = cfg["points"]["view"]
    print(f"완료! 좌표를 {CONFIG.name}에 저장했습니다.")
    print(f"관람 위치: /tp @s {v[0]} {v[1]} {v[2]} 0 40   (또는 kitchen_server.py --tp)")
    print("다음: python kitchen_server.py")


if __name__ == "__main__":
    main()
