# -*- coding: utf-8 -*-
"""
rcon.py  -  [서버 PC] Minecraft RCON 클라이언트 (외부 라이브러리 없음)

mcrcon 라이브러리는 리눅스에서 메인 스레드가 아니면 오류가 나서, 게임 코드처럼
여러 스레드에서 명령을 보내는 경우를 위해 같은 프로토콜을 직접 구현했습니다.
(server.properties: enable-rcon=true, rcon.port=25575, rcon.password=비밀번호)
"""

import socket
import struct
import threading

TYPE_AUTH = 3
TYPE_COMMAND = 2


class RconError(Exception):
    pass


class Rcon:
    def __init__(self, host, port, password, timeout=5.0):
        self.host, self.port, self.password, self.timeout = host, int(port), password, timeout
        self.sock = None
        self.lock = threading.Lock()
        self._id = 0

    def connect(self):
        self.close()
        self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        rid = self._send(TYPE_AUTH, self.password)
        got_id, _ = self._recv()
        if got_id == -1 or got_id != rid:
            self.close()
            raise RconError("RCON 비밀번호가 틀렸습니다 (server.properties의 rcon.password 확인)")

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def _send(self, ptype, body):
        self._id = (self._id + 1) % 2_000_000_000
        data = body.encode("utf-8")
        packet = struct.pack("<ii", self._id, ptype) + data + b"\x00\x00"
        self.sock.sendall(struct.pack("<i", len(packet)) + packet)
        return self._id

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise RconError("RCON 연결이 끊겼습니다")
            buf += chunk
        return buf

    def _recv(self):
        (length,) = struct.unpack("<i", self._recv_exact(4))
        payload = self._recv_exact(length)
        rid, _ptype = struct.unpack("<ii", payload[:8])
        return rid, payload[8:-2].decode("utf-8", "replace")

    def command(self, cmd):
        """명령 1개 실행 -> 서버 응답 문자열. 끊겼으면 한 번 다시 연결해서 재시도."""
        with self.lock:
            for attempt in range(2):
                try:
                    if self.sock is None:
                        self.connect()
                    rid = self._send(TYPE_COMMAND, cmd)
                    got_id, body = self._recv()
                    if got_id != rid:          # 드물게 이전 응답이 남은 경우 한 번 더 읽기
                        got_id, body = self._recv()
                    return body
                except (OSError, RconError, struct.error):
                    self.close()
                    if attempt == 1:
                        raise
        return ""
