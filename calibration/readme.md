# calibration — 카메라·서보·펌프 보정

두 가지를 웹에서 보정한다. 결과는 JSON으로 저장되고, 본 프로그램이 읽어서 쓴다.

| 보정 | 변환 | 쓰는 곳 |
|---|---|---|
| ① 열화상 → 파이카메라 | 열화상 칸 (32×24) → 카메라 픽셀 (640×480) + 배터리 영역(카메라 픽셀) | 불 박스 ↔ 200℃ ROI 겹침 판단 (REQ-026), 배터리별 최고 온도 (REQ-014) |
| ② 파이카메라 → 서보·펌프 | 카메라 픽셀 → 바닥 cm → 서보 각도 + 펌프 세기 | 불 박스 바닥 가운데로 조준·분사 (REQ-031, 038) |

## 실행 명령

- **저장소 루트**에서 실행한다 (`cd team2`).
- 카메라·서보는 한 프로그램만 쓸 수 있다. `main.py`와 다른 보정 도구는 꺼 둔다.
- 끝낼 때는 `Ctrl+C`.
- 브라우저 주소: `http://<라즈베리파이 IP>:8080` (`config.yaml`의 `web.port`)

### ① 열화상 ↔ 파이카메라

```bash
python -m calibration.thermal_rgb_web              # 라즈베리파이 (MLX90640 + 파이카메라)
python -m calibration.thermal_rgb_web --fake       # 노트북: 가짜 화면으로 확인
python -m calibration.thermal_rgb_web --port 8081  # 포트 바꾸기
```

### ② 파이카메라 ↔ 서보·펌프

```bash
python -m calibration.servo_aim_web                # 라즈베리파이 (파이카메라 + 서보 + 펌프)
python -m calibration.servo_aim_web --fake         # 노트북: 가짜 화면 + 가짜 GPIO 핀
python -m calibration.servo_aim_web --file 경로.json  # 저장 파일 바꾸기
```

### 보정 결과 확인 (실제 하드웨어)

```bash
python3 tests/servo_test.py        # servo_aim.json으로 화면의 몇 점을 조준 (펌프 안 켬)
python3 tests/water_pump_test.py   # 실측 분사표가 있으면 그걸로 세기 계산
```

## 보정 순서

**① 열화상 ↔ 카메라**
0. 열화상 탭과 카메라 탭이 같은 방향인지 본다. 좌우가 반대면 `config.yaml`의 `thermal.flip_horizontal`을 바꾸고 다시 실행한다 (지금 장착 상태에서는 `true`).
1. 캡톤 히터를 배터리 높이에 둔다. 열화상에서 가장 뜨거운 점이 자동으로 잡힌다.
2. 카메라 화면에서 히터를 클릭한다.
3. 히터를 옮겨 가며 5~6곳에서 반복한다. 넓게 흩어 놓고, 세 곳이 한 줄이 되지 않게 한다.
4. 겹쳐 보기 탭에서 이동·확대·회전 슬라이더로 미세조정한다.
5. 배터리 영역 탭에서 배터리마다 **모서리 4개**를 클릭한다 (순서 상관없음, `config.yaml`의 `calibration.battery_count`개). 히터를 배터리 자리에 올려 그 배터리 온도만 오르는지 확인하고 **저장**한다. 행렬과 배터리 영역이 `thermal_to_rgb.json`에 함께 저장된다.

**② 카메라 ↔ 서보·펌프**
1. 바닥 보정: A4 용지의 네 모서리를 클릭한다. 왼쪽 위가 (0, 0) cm, 오른쪽이 +x, 아래쪽이 +y다.
2. 펌프 위치: 서보 회전축의 바닥 좌표(cm)를 줄자로 재서 입력한다.
3. 시험 분사:
   - 서보 각도와 세기를 정하고 [시험 분사]를 누른다 (최대 2초).
   - 물이 떨어진 곳을 클릭한다. 한 번 클릭하면 방향 점 짝과 분사표(거리 → 세기)가 함께 채워진다.
   - 세기 3~4가지 × 좌·중·우로 찍는다.
   - 물 없이 노즐 방향만 보고 찍는 [점 짝 추가] 모드도 있다.
4. 조준 테스트:
   - 바닥을 클릭한 뒤 [조준 목표에 분사]를 누르고, 물이 떨어진 곳을 클릭한다. 목표와 몇 cm 차이인지 나온다.
   - 한쪽으로 빗나가면 트림을 조정하고 **저장**한다.

## 파일

| 파일 | 내용 |
|---|---|
| `thermal_to_rgb.py` | ① 행렬 계산·저장. 본 프로그램용 `ThermalToRgb.load()` |
| `thermal_rgb_web.py` | ① 웹 도구 |
| `servo_aim.py` | ② 자동 계산·저장. 본 프로그램용 `loadAimCalculator()`, `loadSprayTable()` |
| `servo_aim_web.py` | ② 웹 도구 (서보 이동, 시험 분사) |
| `sources.py` | MLX90640·picamera2 읽기, `--fake` 가짜 입력 |
| `thermal_to_rgb.json` | ① 결과 (`config.yaml`의 `calibration.file`) |
| `servo_aim.json` | ② 결과: 바닥 행렬, 조준값, 분사표 (`output/actuators_config.py`의 `AIM_CALIBRATION_FILE`) |

```python
from calibration.thermal_to_rgb import ThermalToRgb
conv = ThermalToRgb.load("calibration/thermal_to_rgb.json", rgb_size=(640, 480))  # 없으면 None
rx, ry = conv.toRgb(10, 5)

from calibration.servo_aim import loadAimCalculator, loadSprayTable
aim = loadAimCalculator("calibration/servo_aim.json")     # 없으면 None → 조준·분사 안 함
table = loadSprayTable("calibration/servo_aim.json")      # 없으면 None → 예시 분사표 사용
```

## 핀·연결

| 장치 | 연결 | 설정 위치 |
|---|---|---|
| 서보 신호 | **GPIO25**, 펄스 0.5~2.5 ms (-90~+90°, 중앙 0°) | `output/actuators_config.py` |
| 펌프 | **GPIO18** → ULN2003 드라이버 보드 IN1, PWM 500Hz (세기 조절). 펌프는 OUT1과 +5V 사이, **COM은 +5V** | `output/actuators_config.py`, `output_controller.py`의 `PUMP_PWM_HZ` |
| 서보·펌프 전원 | 외부 어댑터 5V. GND는 파이와 공통 (파이 5V 핀 사용 금지) | |
| MLX90640 | I2C 버스 1 (주소 0x33): 3.3V 1번 핀, SDA 3번 핀(GPIO2), SCL 5번 핀(GPIO3), GND 6번 핀 | `config.yaml`의 `thermal` |
| 파이카메라 (IMX500) | CSI 커넥터. 640×480 | `config.yaml`의 `rgb` |

> ⚠ `config.yaml`의 `response.aim_servo.pin`은 **12**(예시값)라서 `actuators_config.py`의 **25**와 다르다. 코드는 25를 쓴다. 실제 배선을 확인할 것.
## 이 폴더를 만들면서 바뀐 기존 파일

- `config.yaml`
  - `calibration`: `scale_x/y`, `offset_x/y`를 빼고 `file`, `hot_min_delta`(5℃)를 넣었다.
  - `aim_servo`: `x_to_angle`을 빼고 보정 도구 안내 주석을 넣었다.
- `output/actuators_config.py`: `AIM_CALIBRATION_FILE`을 추가했다.
- `output/output_controller.py`
  - 조준 상수(`PUMP_X`·`CENTER_HEADING`·`REVERSE`·`TRIM`·`GAIN`)와 `homography.npy` 대신 `servo_aim.json`을 읽는다.
  - 분사표도 실측값을 먼저 쓰고, 없으면 예시값을 쓴다.
- `tests/servo_test.py`, `tests/water_pump_test.py`: 위와 같은 파일을 읽는다.
- `output/servo.py`: 사용 예 주석만 고쳤다.
- `requirements.txt`: `flask`, `adafruit-blinka`를 추가했다.

## 주의

- 카메라 위치·각도나 해상도가 바뀌면 다시 보정해야 한다. 해상도가 다르면 저장된 파일을 무시한다.
- 바닥 높이의 평면 기준으로 보정한다. 촛불 불꽃처럼 위로 솟은 것은 오차가 생기며, `calibration.overlap_margin_px`(20px)로 흡수한다.
- 분사표의 가장 먼 거리보다 먼 목표는 최대 세기로만 쏘게 되어 짧게 떨어진다. 가장 먼 배터리 자리까지 찍어 둔다.
- 펌프 안전
  - 펌프는 물에 잠근 상태로 쓴다.
  - ULN2003은 채널 하나에 최대 500mA다. 펌프 정격 전류가 이보다 크면 채널을 병렬로 묶거나 MOSFET을 쓴다.
  - 물이 라즈베리파이·드라이버·어댑터에 튀지 않는 방향에서만 분사한다.
  - 펌프는 시작·종료 때와, 서보를 움직일 때 자동으로 꺼진다.
- 히터는 50℃ 안팎이면 충분하다. 화상에 주의하고, 보정에는 촛불을 쓰지 않는다.
- 웹에 비밀번호가 없다. 같은 네트워크의 누구나 서보와 펌프를 움직일 수 있다.
