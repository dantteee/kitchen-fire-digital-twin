# 조리 중 자리 비움 화재 예방 디지털 트윈

독거노인을 위한 저비용 객체 검출 AIoT 기반 조리 중 자리 비움 화재 예방 디지털 트윈 (한신대학교 자율지능 IoT 시스템 기말 프로젝트)

- 데모 영상: https://www.youtube.com/watch?v=0evfoNMPlMM
- 구성: 라즈베리파이 5 + USB 웹캠(MediaPipe 객체 검출) → nCube-Thyme → Mobius(oneM2M) → 판단 서버(PC) → Minecraft(Spigot, RCON) / 리소스 브라우저

![시스템 구성](docs/architecture.png)

| AIoT 디바이스 | Minecraft 디지털 트윈 |
|---|---|
| ![디바이스](docs/demo_device.png) | ![Minecraft](docs/demo_minecraft.png) |

![전체 시스템 동시 동작](docs/demo_system.png)

AI 디바이스(라즈베리파이) + IoT 서버(Mobius) + 리소스 브라우저 + Minecraft가 서로 주고받으며 움직입니다.

```
kitchen_project/
├─ raspberrypi/                ── 라즈베리파이 (AI 디바이스)
│   ├─ kitchen_watch.py           카메라 → 사람·조리 도구 검출 → Mobius 전송, 화면(모니터 창 + 브라우저)
│   ├─ camera.py                  Pi 카메라 / USB 웹캠 / 영상 파일 읽기
│   └─ nCube/conf.js              nCube-Thyme 폴더의 conf.js를 이걸로 교체 (AE: KitchenGuard)
└─ pc/                         ── 서버 컴퓨터
    ├─ kitchen_build.py           Minecraft에 집(주방+거실) 자동으로 짓기 → kitchen_config.json
    ├─ kitchen_server.py          판단(자리 비움 시간 → 단계) + Minecraft 디지털 트윈 + 관리자 명령 처리
    ├─ mobius_client.py           Mobius 읽기·쓰기 (+ 테스트용 명령 보내기)
    ├─ world.py, rcon.py          Minecraft RCON 조작
```

## 데이터 흐름

| 컨테이너 (/Mobius/KitchenGuard/…) | 누가 쓰나 | 누가 읽나 |
|---|---|---|
| `status` | 라즈베리파이: 사람 있음/없음, 조리 도구 있음/없음, 검출 개수 | 서버 컴퓨터 |
| `command` | **리소스 브라우저(관리자)**: stove_on, gas_off … | 서버 컴퓨터, 라즈베리파이(구독) |
| `alert` | 서버 컴퓨터: 단계(0 안전·1 주의·2 경고·3 화재 위험) | 라즈베리파이(구독) → 화면 표시 |
| `log` | 서버 컴퓨터: 자리 비움 시작·끝, 최고 단계, 해결 방법 | 리소스 브라우저로 확인 |

판단: **조리 중**(가스레인지 켬 명령 또는 조리 도구 검출) 인데 **사람이 3초 이상 안 보이면** 자리 비움 시간을 잽니다.
- 조리 도구(냄비→bowl, 가스레인지→oven 등)가 카메라에 1초 이상 보이면 자동으로 조리 시작 (Minecraft에 "조리 시작 감지")
- `gas_off`·`stove_off`·`reset` 뒤에는 가스 차단 상태: `stove_on`을 보내거나, 조리 도구가 화면에서 5초 이상 사라졌다가 다시 보여야 새 조리로 봅니다.
기본 기준: 20초 주의(연기) → 40초 경고(경고등·가족 알림) → 60초 화재(주방에서 불이 시작돼 거실·벽·지붕으로 번짐, 가족 대피)
→ 90초 전소(집이 다 탐). `time` 명령으로 변경. 불을 끄면 탄 흔적은 남고, `reset`으로 집을 새로 짓습니다.

## 처음 한 번 준비

**라즈베리파이**
1. `kitchen_project/raspberrypi` 폴더를 라즈베리파이로 복사 (예: `~/project/kitchen`)
2. nCube-Thyme 폴더의 conf.js 백업 후 `raspberrypi/nCube/conf.js`로 교체 → `cse.host`를 서버 컴퓨터 IP로
3. 가상환경: `source ~/signenv/bin/activate` (mediapipe, opencv가 이미 있으면 그대로)
4. 첫 실행 때 객체 검출 모델(efficientdet_lite0.tflite)을 `models/`에 자동으로 받습니다

**서버 컴퓨터**
1. `server.properties`: `enable-rcon=true`, `rcon.port=25575`, `rcon.password=비밀번호` → Minecraft 서버 재시작
2. Minecraft 접속 후 집 지을 빈 땅에 서서: `python kitchen_build.py --player 내마크이름`

## 실행 순서

1. 서버 컴퓨터: MySQL → Mosquitto → Mobius → Minecraft 서버
2. 라즈베리파이: nCube 폴더에서 `node thyme.js`
3. 라즈베리파이 (**바탕화면의 터미널**에서 실행해야 모니터 창이 떠요):
   ```
   source ~/signenv/bin/activate
   cd ~/project/kitchen
   python kitchen_watch.py
   ```
   - SSH로 접속했다면 `DISPLAY=:0 python kitchen_watch.py` 로 라즈베리파이 모니터에 띄울 수 있어요.
   - 서버 컴퓨터 브라우저에서 `http://라즈베리파이IP:8080` 을 열어도 같은 화면이 보여요.
4. 서버 컴퓨터: `python kitchen_server.py --tp` (모든 플레이어가 집이 보이는 위치로 이동)

## 관리자 명령 (리소스 브라우저)

`/Mobius/KitchenGuard/command` 컨테이너에 데이터(cin)를 만들고 con에 아래 글자를 넣습니다.
리소스 브라우저가 없을 때 테스트: `python mobius_client.py cmd stove_on`

| con | 하는 일 |
|---|---|
| `stove_on` | 가스레인지 켬 (조리 시작) |
| `gas_off` | **원격 가스 차단** - 불·연기 끄고 자리 비움 기록 종료 |
| `stove_off` | 가스레인지 끔 (조리 끝) |
| `reset` | 불탄 집을 새로 짓고 처음 상태로 (가스레인지 꺼짐) |
| `time 20 40 60 90` | 주의·경고·화재·전소 기준 시간(초) 변경 (마지막 숫자를 빼면 화재+30초) |
| `auto_on` / `auto_off` | 조리 도구 자동 감지 켜기/끄기 |

명령은 **1초 이상 간격**을 두고 보내세요 (서버가 마지막 명령을 읽는 방식).

## 시연 순서 (주방 영상을 카메라에 비추는 경우)

1. 리소스 브라우저에서 `time 10 20 30 50` (시연 시간 줄이기) → `stove_on` → Minecraft 가스레인지에 불이 켜짐
2. 영상 속 사람이 요리 중 → 라즈베리파이 화면 `PERSON: YES`, Minecraft 요리하는 사람이 가스레인지 앞
3. 영상 속 사람이 나감 → 3초 뒤 `PERSON: NO`, Minecraft 요리하는 사람이 집 밖으로, 상단 막대에 자리 비움 시간
4. 10초 주의(연기) → 20초 경고(경고등 깜빡임, 가족 머리 위 표시, 라즈베리파이 화면 테두리 깜빡임)
   → 30초 화재(주방부터 불, 벽이 검게 타고 창문이 깨지고 지붕이 무너짐, 가족 대피) → 50초 전소
5. 리소스 브라우저에서 `gas_off` → Minecraft 불·연기 꺼짐(탄 흔적은 남음), 라즈베리파이 화면에 `ADMIN COMMAND: gas_off`
   - 집이 다 타기 전에 차단하면 피해가 적고, 늦으면 집이 다 탄 상태로 남아서 '빨리 대응해야 하는 이유'가 보여요.
   - 다음 시연 전에 `reset` → 집이 새로 지어져요.
6. 리소스 브라우저에서 `log` 컨테이너를 열어 기록 확인 (지속 시간, 최고 단계, 해결 방법 remote_gas_off)
7. (다른 결말) 사람이 돌아오면 → 위험 해제, 해결 방법 returned

**영상으로 시연할 때 팁**
- 모니터 밝기를 높이고, 화면 반사가 없게, 영상이 카메라 화면을 가득 채우게 비추세요.
- 사람이 나간 뒤 화면 밖에 오래 머무는 영상을 고르세요 (사람이 다시 비치면 '돌아옴'으로 판단).
- 카메라로 비추기가 불안하면 영상 파일을 라즈베리파이에 넣고 `python kitchen_watch.py --video 주방.mp4` 로 바로 넣을 수도 있어요.

## 문제 해결
- 불이 안 날 때: `kitchen_server.py` 창의 `[상태]` 줄을 보면 어디서 막혔는지 알 수 있어요.
  `디바이스 끊김` → 라즈베리파이 쪽, `사람 보임` → 카메라에 사람이 계속 잡힘, `조리 아님` → stove_on 명령이 안 들어감.
- Minecraft 쪽만 확인: `python kitchen_server.py --fire-test` → 카메라·Mobius 없이 연기→경고등→집이 타는 장면을 보여주고 집을 다시 지어요.
  `! Minecraft 명령 오류`가 나오면 그 줄을 확인하세요.
- 라즈베리파이 화면 `MOBIUS: offline` → nCube가 꺼졌거나 conf.js의 `cse.host`가 서버 IP와 다름
- Minecraft 상단 막대가 "AI 디바이스 연결 확인 중" → 라즈베리파이의 status가 8초 이상 안 옴
- 불은 집 안(돌·콘크리트로 둘러싸인 곳)에서만 나도록 놓지만, 집 바로 옆에 나무나 나무 건물이 있으면 옮겨붙을 수 있어요. 빈 평지에 지으세요.
- 사람이 있는데 `PERSON: NO` → 화면에 사람이 너무 작거나 어두움. `kitchen_watch.py` 위쪽 `SCORE_THRESHOLD`를 0.25로 낮춰 보기
- 객체 검출 모델 다운로드 실패 → 서버 컴퓨터에서 kitchen_watch.py 안의 MODEL_URLS 주소로 받아 `raspberrypi/models/efficientdet_lite0.tflite`로 복사
