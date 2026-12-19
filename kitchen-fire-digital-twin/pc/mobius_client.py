#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mobius_client.py  -  [서버 PC] Mobius에 데이터 올리기·마지막 값 읽기

  python mobius_client.py latest status        # 라즈베리파이가 보낸 마지막 상태 보기
  python mobius_client.py cmd stove_on         # 관리자 명령 보내기 (리소스 브라우저 대신 테스트용)
  python mobius_client.py cmd gas_off
  python mobius_client.py cmd time 20 40 60

Mobius HTTP 규칙 (oneM2M)
  데이터 올리기: POST http://<Mobius>:7579/Mobius/<AE>/<컨테이너>   body {"m2m:cin": {"con": "..."}}
  마지막 값    : GET  http://<Mobius>:7579/Mobius/<AE>/<컨테이너>/la
"""

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid

# ---------------------------------------------------------------- 설정 (라즈베리파이 conf.js와 맞출 것)
MOBIUS_URL = "http://127.0.0.1:7579"   # Mobius가 이 컴퓨터에서 돌면 그대로
CSE_NAME = "Mobius"                    # conf.js cse.name
AE_NAME = "KitchenGuard"               # conf.js ae.name
ORIGIN = "SKitchenServer"              # 이 프로그램의 이름(X-M2M-Origin), S로 시작
TIMEOUT = 5


def _url(cnt, suffix=""):
    return f"{MOBIUS_URL}/{CSE_NAME}/{AE_NAME}/{cnt}{suffix}"


def _request(method, url, body=None, ty=None):
    headers = {"Accept": "application/json", "X-M2M-RI": uuid.uuid4().hex[:12], "X-M2M-Origin": ORIGIN}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = f"application/vnd.onem2m-res+json; ty={ty}"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            text = r.read().decode("utf-8")
            return r.status, (json.loads(text) if text else {})
    except urllib.error.HTTPError as e:
        return e.code, {"error": e.read().decode("utf-8", "replace"), "rsc": e.headers.get("X-M2M-RSC")}


def post(cnt, obj):
    """컨테이너에 데이터 1건 올리기. dict는 JSON 문자열로 바꿔 con에 넣는다."""
    con = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    status, res = _request("POST", _url(cnt), {"m2m:cin": {"con": con}}, ty=4)
    if status not in (200, 201):
        raise RuntimeError(f"Mobius 저장 실패 ({cnt}): HTTP {status} {res}")
    return res.get("m2m:cin", {}).get("ri")


def latest(cnt):
    """컨테이너의 마지막 데이터 -> (ri, con, ct). 없으면 (None, None, None)"""
    status, res = _request("GET", _url(cnt, "/la"))
    if status != 200:
        return None, None, None
    cin = res.get("m2m:cin", {})
    con = cin.get("con")
    if isinstance(con, str):
        try:
            con = json.loads(con)
        except ValueError:
            pass
    return cin.get("ri"), con, cin.get("ct")


def main():
    ap = argparse.ArgumentParser(description="Mobius 도구")
    sub = ap.add_subparsers(dest="cmd", required=True)
    l = sub.add_parser("latest", help="컨테이너 마지막 값 보기")
    l.add_argument("cnt")
    c = sub.add_parser("cmd", help="command 컨테이너에 관리자 명령 올리기")
    c.add_argument("text", nargs="+")
    args = ap.parse_args()
    if args.cmd == "latest":
        ri, con, ct = latest(args.cnt)
        print(json.dumps({"ri": ri, "ct": ct, "con": con}, ensure_ascii=False, indent=2))
    else:
        text = " ".join(args.text)
        try:
            ri = post("command", text)
        except Exception as e:  # noqa: BLE001
            sys.exit(f"실패: {e}")
        print(f"보냄: {text}  (ri={ri})")


if __name__ == "__main__":
    main()
