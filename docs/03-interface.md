# 03. 인터페이스 정의서

> 클래스(센서·분석·판단·조치·출력·기록)끼리 **주고받는 데이터의 모양**, **DB·관제 전송 형식**, **설정 파일·핀 할당** 내용입니다.
> 지켜주셔야 각 담당자가 원활히 진행 가능합니다!

> - 문서 버전: v1.0
> - 담당: 통합·문서
> - 근거: 2026-11-30 최종 기획안, [ADR-0006](ADR/0006-폐배터리-선별장과-자동-조치.md)
> - 코드 구현 위치
>   - 데이터 형식: [`core/models.py`](../core/models.py) — 4번에 해당
>   - 이벤트 전달: [`core/event_bus.py`](../core/event_bus.py) — 3번에 해당
>   - DB·스냅샷 기록: [`logging_/event_logger.py`](../logging_/event_logger.py) — 5번에 해당
>   - 설정값: [`config.yaml`](../config.yaml) — 6번에 해당
> - **규칙: 이 문서를 바꾸면 해당 코드 파일도 같은 커밋에서 같이 바꾼다.** (반대도 마찬가지)
> - **지금 코드와 이 문서가 다른 곳은 8번 '코드 반영 필요 목록'에 있습니다. 기준은 이 문서입니다.**

---

## 1. 공통 규칙

| 항목 | 규칙 | 이유 |
|---|---|---|
| 시간 | `timestamp` = `time.time()` 유닉스 시간(초). 화면·리포트·관제 메시지에는 한국시간(KST)으로 바꿔 표시 | 계산은 숫자로, 사람이 볼 때는 KST로 |
| 온도 | ℃ / 온도 변화는 ℃/초 | |
| 위치 | **픽셀 좌표** `Rect(x, y, w, h)`, 왼쪽 위가 (0, 0). 열화상은 32×24칸, 일반 카메라는 `config.yaml`의 `rgb.width × rgb.height` | 아래 2번 |
| 확률·신뢰도 | 0.0 ~ 1.0 | 0~100(%)과 섞이지 않게 |
| 값이 없을 때 | `None`. **0으로 채우지 않음** | 0℃·0초는 실제 값일 수 있어서 "측정 못 함"과 구분해야 함 |
| 단계·종류 | 문자열 대신 **Enum** (`AlertLevel`, `Reason`, `ActionPhase`, `DetectionClass`) | 오타를 실행 전에 잡을 수 있음 |
| 데이터 묶음 | `core/models.py`의 dataclass만 사용, dict 금지 (관제 전송용 JSON으로 바꿀 때만 dict) | 필드 이름이 바뀌면 바로 오류가 나서 찾기 쉬움 |

## 2. 좌표계

두 카메라는 **구역 중앙 위쪽**에서 같은 방향으로 내려다보지만 해상도와 시야가 조금 다릅니다. **열화상 좌표(배터리 위치)와 일반 카메라 좌표(작업자·불·연기 위치)를 비교할 때는 열화상 좌표를 일반 카메라 좌표로 바꾼 뒤** 비교합니다 (보정 방법은 [06-system-design](06-system-design.md) 3번).

```
 일반 카메라 화면 (예: 640×480), 위에서 내려다본 선별 대기 구역
 (0,0) ─────────────────────────── x ──▶
   │   ┌ 감시 구역 ─────────────────┐
   │   │  ▭ 배터리1  ▭ 배터리2  ▭ 배터리3 │
   y   │  ▭ 배터리4  ▭ 배터리5  ▭ 배터리6 │   [격리 위치]
   │   └──────────────────────────┘
   ▼
```

- **감시 구역**(작업자가 "구역 안"에 있는지 판단하는 범위)은 `config.yaml`에 일반 카메라 좌표 `[x, y, w, h]`로 적습니다 (6번 `zone.area`).
- **격리 위치**가 화면 안이면 그 영역도 적어서 판단에서 뺍니다 (`zone.isolation_area`, [02](02-state-machine.md) 3번 규칙 5).
- 작업자 위치는 YOLO 감지 박스(`Detection.bbox`) 전체를 쓰고, 감시 구역과 **겹치면 구역 안**으로 봅니다.
- 불·연기 교차 확인(REQ-026)은 YOLO 불·연기 박스와 `T_WARN` 이상인 열화상 영역(좌표 변환 후)이 **겹치는지**로 판단합니다.

## 3. 데이터 흐름

```mermaid
flowchart LR
    TC[ThermalCamera] -- Frame --> TA[ThermalAnalyzer]
    RC[RGBCamera] -- Frame --> OD[ObjectDetector]
    GS[GasSensor] -- GasReading --> AE
    TA -- HotZone 목록 --> RM[ROIManager]
    RM -- BatteryZone 목록 --> AE[AlertEvaluator]
    OD -- Detection 목록 --> PM[PersonMonitor]
    OD -- 불·연기 Detection --> AE
    AE -- AlertLevel·Reason --> CT[SystemController]
    PM -- 구역 내 작업자 수 --> CT
    CT -- 분사·격리 명령 --> RS[ResponseController<br>펌프·환풍기·격리 서보]
    CT -- Event --> BUS{{EventBus}}
    BUS --> AN[AlertNotifier<br>LED·부저·스피커]
    BUS --> EL[(EventLogger<br>SQLite·스냅샷)]
    BUS --> MQ[MqttReporter<br>관제 센터]
```

- `SystemController`가 단계와 조치 흐름([02](02-state-machine.md) 4번)을 진행하고, **분사·격리는 `ResponseController`에 직접 명령**합니다. 작업자 인터록(REQ-035)을 확인하는 곳도 `SystemController` 한 곳입니다.
- `Event`는 단계·사유·조치 단계(`ActionPhase`)·작업자 수·고장 상태가 바뀌었을 때만 발행합니다. 같은 내용을 매 루프 보내지 않습니다.
- **센서 고장은 예외 처리합니다** ([ADR-0005](ADR/0005-고장은-예외-처리와-관제-로그.md)). 센서 `read()`가 오류를 내거나 `FAULT_SEC` 동안 새 데이터가 없으면, 루프를 멈추지 않고 그 센서 값을 `None`으로 두고 `faults`에 센서 이름을 넣어 판단을 계속합니다. 고장은 `AlertLevel`이 아닙니다. 단, `rgb`가 고장이면 작업자가 없다고 볼 수 없으므로 분사·격리를 하지 않습니다 (REQ-010).
- `EventListener.onEvent()`는 **바로 끝나야 합니다.** 스피커 재생·MQTT 전송처럼 오래 걸릴 수 있는 일은 따로 실행되게 만듭니다 (루프가 멈추면 감시가 멈춤).

## 4. 데이터 형식 (`core/models.py`)

"지금 코드" 열이 비어 있거나 "같음"이면 코드와 문서가 같은 것입니다.

### 4-1. `AlertLevel` (IntEnum) — 단계

| 값 | 숫자 | 뜻 | 지금 코드 |
|---|---|---|---|
| `NORMAL` | 0 | 정상 | 같음 |
| `WARNING` | 1 | 경고 — 구역 조치, 자동 복귀 | `L1_HIGH`·`L2_RAPID_RISE`·`L3_CRITICAL` → **`WARNING`으로 합침** |
| `EVACUATE` | 2 | 대피 — 래칭, 리셋 후 복귀 | `L4_FIRE` → **`EVACUATE`로 이름 변경** (뜻도 바뀜, 4-2) |

숫자가 클수록 위험합니다. 그래서 `max()`로 여러 배터리 중 가장 높은 단계를 고를 수 있습니다. 왜 그 단계인지는 `Reason`으로 따로 남깁니다.

### 4-2. `Reason` (Enum) — 단계가 된 이유 · **새로 추가**

| 값 | 단계 | 뜻 | REQ |
|---|---|---|---|
| `HOT_WARN` | 경고 | 60℃ 이상 1초 지속 | REQ-001 |
| `GAS_WARN` | 경고 | 가스 기준의 1.15배 이상 1초 지속 | REQ-004 |
| `HOT_EVAC` | 대피 | 100℃ 이상 1초 지속 | REQ-003 |
| `GAS_EVAC` | 대피 | 가스 기준의 1.3배 이상 1초 지속 | REQ-023 |
| `HOT_SPREAD` | 대피 | 다른 배터리까지 60℃ 이상 (연쇄) | REQ-028 |
| `FIRE_SMOKE` | 대피 | 카메라 불·연기 + 같은 구역 열화상 열 | REQ-026 |
| `SENSOR_FAULT` | (단계 아님 — 고장 로그용) | 센서 데이터 없음·읽기 오류 | REQ-010 |

### 4-3. `ActionPhase` (Enum) — 조치 흐름의 현재 위치 · **새로 추가**

[02-state-machine](02-state-machine.md) 4번 흐름과 1:1로 대응합니다.

| 값 | 뜻 | 관제 상태 문구 (REQ-027) |
|---|---|---|
| `IDLE` | 조치 없음 (정상) | "배터리 전체 정상" |
| `WAIT_CLEAR` | 구역 내 작업자 대피 기다리는 중 (안내 방송) | "이상 배터리 발견" (잔류 3초 넘으면 "작업자 잔류" 추가) |
| `CLEAR_DELAY` | 작업자 모두 나감, 3초 대기 | "이상 배터리 발견" |
| `SPRAYING` | 대상 배터리에 분사 중, 환풍기 가동 | "이상 배터리 조치 중" |
| `VERIFYING` | 분사 후 10초 온도 확인 | "이상 배터리 조치 중" |
| `ISOLATING` | 격리 동작 중 | "이상 배터리 격리" |
| `RECOVERING` | 조치 후 30초 복귀 감시 | (직전 문구 유지) |
| `VENT_ONLY` | 가스만으로 경고 — 환풍기만 가동 | "이상 배터리 발견" |
| `EVAC_LATCHED` | 대피: 즉시 격리 후 리셋 대기 | "배터리 폭발 위험 및 이상 배터리 격리" |
| `EVAC_RECOVERING` | 리셋 후 30초 복귀 감시 | "배터리 폭발 위험 및 이상 배터리 격리" |

### 4-4. `DetectionClass` (Enum) — YOLO가 찾는 물체

| 값 | 뜻 | 비고 |
|---|---|---|
| `PERSON_MODEL` | 사람 피규어 (작업자) | 필수 — 대피 안내·인터록 (REQ-015, 030, 035) |
| `FIRE`, `SMOKE` | 불·연기 | 필수 — 대피 교차 확인 (REQ-026) |

### 4-5. `Rect` — 사각형 영역

| 필드 | 타입 | 단위 | 뜻 |
|---|---|---|---|
| `x`, `y` | int | 픽셀 | 왼쪽 위 꼭짓점 |
| `w`, `h` | int | 픽셀 | 가로·세로 |

| 메서드 | 하는 일 | 지금 코드 |
|---|---|---|
| `overlaps(other) -> bool` | 두 사각형이 겹치는지 | 주석 예시만 있음 → **실제 메서드로** |
| `center() -> tuple[int, int]` | 가운데 좌표 (분사 조준용) | **새로 추가** (REQ-031) |

### 4-6. `Frame` — 카메라가 읽은 한 장면

| 필드 | 타입 | 단위 | 뜻 |
|---|---|---|---|
| `data` | np.ndarray | ℃ / 픽셀 값 | 열화상: 온도 행렬(24×32) / 일반: 영상(H×W×3) |
| `timestamp` | float | 초 | 찍힌 시각 |
| `source` | str | — | `"thermal"` / `"rgb"` |

### 4-7. `GasReading` — 가스 센서 값 · **새로 추가**

| 필드 | 타입 | 단위 | 뜻 |
|---|---|---|---|
| `raw` | float | V 또는 ADC 값 | 센서에서 읽은 값 (단위는 센서·ADC 확정 후 표기) |
| `ratio` | float \| None | 배 | 깨끗한 공기 기준값 대비 비율 (1.0 = 평소). 기준값을 아직 못 잡았으면 `None` |
| `warmed_up` | bool | — | 예열 완료 여부. **`False`면 판단에 쓰지 않음** (REQ-017) |
| `ok` | bool | — | 센서 정상 여부 |
| `timestamp` | float | 초 | 읽은 시각 |

### 4-8. `HotZone` — 판단 전 고온 후보 영역

| 필드 | 타입 | 단위 | 뜻 | 지금 코드 |
|---|---|---|---|---|
| `bbox` | Rect | 열화상 픽셀 | 영역 범위 | 같음 |
| `max_temp` | float | ℃ | 영역 안 최고 온도 | 같음 |
| `slope` | float | ℃/초 | 영역 안 최대 온도 변화율 | 같음 (판단에는 쓰지 않음, 기록용) |

### 4-9. `BatteryZone` — 추적 중인 배터리 ROI (`DangerZone`에서 이름 변경)

| 필드 | 타입 | 단위 | 뜻 | 지금 코드 |
|---|---|---|---|---|
| `id` | int | — | 배터리 번호 (같은 배터리면 프레임이 바뀌어도 유지, REQ-014) | 같음 |
| `bbox` | Rect | 열화상 픽셀 | 배터리 영역 | 같음 |
| `level` | AlertLevel | — | 이 배터리의 온도 단계 | 같음 (값 이름만 변경) |
| `reasons` | list[Reason] | — | 이 배터리가 그 단계인 이유 | **새로 추가** |
| `max_temp` | float | ℃ | 영역 안 최고 온도 | 같음 |
| `warn_since` | float \| None | 초 | `T_WARN` 이상이 시작된 시각 (1초 지속 판단) | **새로 추가** |
| `evac_since` | float \| None | 초 | `T_EVAC` 이상이 시작된 시각 | **새로 추가** |
| `temp_before_spray` | float \| None | ℃ | 분사 직전 온도 (10초 확인 비교용, REQ-033) | **새로 추가** |
| `spray_count` | int | 회 | 이 배터리에 분사한 횟수 (REQ-038) | **새로 추가** |
| `isolated` | bool | — | 격리됐는지. `True`면 판단·복귀 조건에서 뺌 | **새로 추가** |
| `created_at` | float | 초 | 처음 생긴 시각 | 같음 |

> 클래스 이름을 `DangerZone` → `BatteryZone`으로 바꾸는 이유: 이 프로젝트에서 ROI 하나는 "위험 구역"이 아니라 **조치 대상 배터리 하나**이기 때문입니다. 이름을 그대로 둘지는 구현 담당이 정하고 이 표에 반영합니다.

### 4-10. `Detection` — YOLO 감지 결과 하나

| 필드 | 타입 | 단위 | 뜻 |
|---|---|---|---|
| `cls` | DetectionClass | — | 종류 |
| `conf` | float | 0~1 | 신뢰도 |
| `bbox` | Rect | 일반 카메라 픽셀 | 감지 박스 |

### 4-11. `Event` — EventBus로 보내는 알림

| 필드 | 타입 | 뜻 | 지금 코드 |
|---|---|---|---|
| `level` | AlertLevel | 전체 단계 | 같음 |
| `reasons` | list[Reason] | 전체 단계의 이유 (여러 개 가능) | **새로 추가** |
| `phase` | ActionPhase | 조치 흐름 위치 | **새로 추가** |
| `zones` | list[BatteryZone] | 추적 중인 배터리 | 같음 (타입 이름만 변경) |
| `target_id` | int \| None | 조치 대상 배터리 번호 | **새로 추가** |
| `worker_count` | int \| None | 구역 안 작업자 수. 카메라 고장이면 `None` | `person_warning: bool` → **변경** |
| `worker_remaining` | bool | 경고 후 `WORKER_REMAIN_SEC` 넘게 남아 있는지 | **새로 추가** (REQ-030) |
| `latched` | bool | 대피 리셋 대기 중인지 | **새로 추가** (REQ-008) |
| `faults` | list[str] | 고장 난 센서 이름 (`"thermal"`, `"rgb"`, `"gas"`) | **새로 추가** (REQ-010) |
| `gas_ratio` | float \| None | 그 순간 가스 비율 | **새로 추가** |
| `timestamp` | float | 발행 시각 | 같음 |
| `snapshot` | np.ndarray \| None | 그 순간 일반 카메라 영상 | 같음 |

## 5. 저장·전송 형식

| 무엇을 | 형식 | 위치 | 이유 |
|---|---|---|---|
| 단계·조치 이벤트, 평상시 온도 | **SQLite** DB 파일 하나 | `logging.db_path` (지금 `logs/fire_guard.db`) | 사고 하나를 조회 한 번으로 볼 수 있음 ([ADR-0003](ADR/0003-로그는-SQLite와-스냅샷.md)) |
| 경고·대피·조치 순간 사진 | JPG | `logging.snapshot_dir` (지금 `logs/snapshots/`), 파일명 `{timestamp}_{단계}_{조치}.jpg` | 결과보고서·시연 근거 |
| 사고 리포트 | CSV (`utf-8-sig`) | `EventLogger.exportIncidentReport()`가 만든 파일 | 엑셀로 바로 열기. `utf-8-sig`라야 윈도우 엑셀에서 한글이 안 깨짐 |
| 관제 센터 전송 | **MQTT** JSON | 5-1번 토픽 | 관제 PC가 여러 대여도 같은 메시지를 받음 |

### 5-1. 관제 센터 MQTT 메시지 (REQ-010, 027)

| 토픽 | 언제 보내나 | 담는 내용 |
|---|---|---|
| `team2/status` | 단계·조치 단계가 바뀔 때 (4-3 문구) | 시각(KST), `level`, `phase`, 상태 문구, 사유 목록, 대상 배터리 번호, **당시 데이터** |
| `team2/worker` | 작업자 잔류 3초 초과 (REQ-030) | 시각, 작업자 수, 위치 |
| `team2/emergency` | 대피 진입 (REQ-036, 시연용 119 신고) | 시각, 사유, "119 신고(시연)" |
| `team2/fault` | 센서·카메라 고장 / 복구 | 시각, 센서 이름, 오류 내용 또는 고장이 이어진 시간, 그 순간 단계 |

**당시 데이터:** 배터리별 번호·온도·격리 여부, 가스 비율(예열 여부 포함), 작업자 수, 분사 횟수·분사 전후 온도, 고장 중인 센서, 스냅샷 파일 경로.

예시 (`team2/status`):
```json
{"time": "2026-12-10 14:03:21", "level": "WARNING", "phase": "SPRAYING",
 "message": "이상 배터리 조치 중", "reasons": ["HOT_WARN"], "target_id": 3,
 "batteries": [{"id": 3, "max_temp": 64.2, "isolated": false}],
 "gas_ratio": 1.04, "worker_count": 0, "faults": [], "snapshot": "logs/snapshots/1796..._WARNING_SPRAYING.jpg"}
```

- 브로커는 **라즈베리파이 안**(예: mosquitto)에서 돌리고, 관제 화면은 같은 공유기에 붙은 PC가 구독하는 구성을 제안합니다. 인터넷이 아니라 같은 네트워크 안이므로 REQ-021과 맞습니다.
- 전송이 실패해도 판단·조치 루프는 멈추지 않아야 합니다 (DB 기록은 그대로, F-27).

### 5-2. DB 테이블 (초안 — `event_logger.py`의 `_createTables()` 작성 시 확정)

`temperatures` — 평상시 온도 (`logging.temp_interval_sec`마다 1행)

| 열 | 타입 | 뜻 |
|---|---|---|
| `id` | INTEGER PK | 자동 번호 |
| `timestamp` | REAL | 시각 (초) |
| `max_temp` | REAL | 화면 전체 최고 온도 |
| `mean_temp` | REAL | 화면 전체 평균 온도 |

`incidents` — 사고 하나 = 정상에서 벗어난 순간부터 다시 정상이 될 때까지

| 열 | 타입 | 뜻 |
|---|---|---|
| `id` | INTEGER PK | 사고 번호 |
| `started_at` | REAL | 시작 시각 |
| `ended_at` | REAL \| NULL | 끝난 시각 (진행 중이면 NULL) |
| `max_level` | INTEGER | 그 사고에서 가장 높았던 단계 |

`events` — `Event` 하나 = 1행

| 열 | 타입 | 뜻 |
|---|---|---|
| `id` | INTEGER PK | 자동 번호 |
| `incident_id` | INTEGER | 어느 사고의 이벤트인지 |
| `timestamp` | REAL | 시각 |
| `level` | INTEGER | `AlertLevel` 숫자 |
| `phase` | TEXT | `ActionPhase` 이름 |
| `reasons` | TEXT | 사유 이름을 `\|`로 이은 문자열. 예: `HOT_WARN\|GAS_WARN` |
| `target_id` | INTEGER \| NULL | 조치 대상 배터리 |
| `worker_count` | INTEGER \| NULL | 구역 안 작업자 수 |
| `faults` | TEXT | 고장 센서를 `\|`로 이은 문자열 |
| `max_temp` | REAL \| NULL | 배터리 중 최고 온도 |
| `gas_ratio` | REAL \| NULL | 가스 비율 |
| `snapshot_path` | TEXT \| NULL | 스냅샷 파일 경로 |

`actions` — 분사·확인·격리 한 번 = 1행 (REQ-012) · **새로 추가**

| 열 | 타입 | 뜻 |
|---|---|---|
| `id` | INTEGER PK | 자동 번호 |
| `incident_id` | INTEGER | 어느 사고의 조치인지 |
| `timestamp` | REAL | 시각 |
| `battery_id` | INTEGER | 대상 배터리 |
| `action` | TEXT | `SPRAY` / `VERIFY_OK` / `VERIFY_FAIL` / `ISOLATE` / `VENT_ON` / `VENT_OFF` / `INTERLOCK_STOP` |
| `temp_before` | REAL \| NULL | 조치 전 온도 |
| `temp_after` | REAL \| NULL | 조치 후 온도 (확인 시) |

- **이벤트·조치를 쓸 때마다 `commit`** 합니다. 그래야 전원이 갑자기 끊겨도 그 직전까지 남습니다 (REQ-012, FMEA F-20).
- 시각은 숫자(초)로 저장하고, 리포트로 내보낼 때 KST 문자열 열을 추가합니다.

## 6. 설정 파일 (`config.yaml`)

| 구역 | 쓰는 곳 | 내용 |
|---|---|---|
| `loop_interval_sec` | `SystemController.loop` | 반복 간격 |
| `thermal` | `ThermalCamera`, `ThermalAnalyzer`, `ThresholdPolicy`, `ROIManager` | 열화상 주기, 경고·대피·복귀 온도, 유지 시간 |
| `gas` (**새로 추가**) | `GasSensor`, 가스 판단 규칙 | ADC 채널, 예열 시간, 경고·대피·복귀 배수, 유지 시간 |
| `decision` (**새로 추가**) | `AlertEvaluator`, `SystemController` | 복귀 감시 시간, 고장 판단 시간, 리셋 버튼 핀 |
| `zone` (**새로 추가**) | `PersonMonitor`, `ROIManager` | 감시 구역 영역, 격리 위치 영역 |
| `rgb` | `RGBCamera` | 해상도, fps, `picamera2`/`opencv` |
| `yolo` | `ObjectDetector` | 모델 경로, 신뢰도, 입력 크기, 불·연기 신뢰도(`fire_min_conf`) |
| `person_warning` → `person` (**이름 변경 제안**) | `PersonMonitor` | 연속 프레임 수, 잔류 알림 시간 |
| `notifier` | `AlertNotifier` | 부저·LED 핀, 단계별 부저 주기, 스피커 설정·방송 파일 |
| `response` (**다시 사용**) | `ResponseController` | 펌프·밸브·환풍기·격리 서보 핀, 분사 시간·횟수, 대기·확인 시간. 지금의 `gate_pin`·`suppressor_pin` 구조를 펌프·격리용으로 바꿈 |
| `mqtt` (**새로 추가**) | `MqttReporter` | 브로커 주소·포트, 토픽 앞부분(`team2`) |
| `calibration` (**새로 추가, 위치 확정 필요**) | 좌표 변환 | 열화상 → 일반 카메라 변환 행렬 |
| `logging` | `EventLogger` | DB 경로, 스냅샷 폴더, 온도 기록 간격 |

기준값의 기호·값·제안 키는 [02-state-machine](02-state-machine.md) 6번에 있습니다.

## 7. 핀·하드웨어 자원 할당표

> **HW 담당이 채울 칸입니다.** 같은 핀이나 같은 자원(PWM, I2C 주소 등)을 두 기능이 쓰지 않는지 이 표에서 확인합니다. **`config.yaml`의 핀 번호와 항상 같아야 합니다.** 아래 "제안" 핀은 지금 `config.yaml`의 `response`에 있는 GPIO17·27·22·23을 다시 쓰는 안입니다.

| 기능 | 장치 | Pi 핀 (BCM) | 사용 자원 | config.yaml | 확인 |
|---|---|---|---|---|---|
| 열화상 | MLX90640 | GPIO2 (SDA), GPIO3 (SCL) | I2C (주소 데이터시트 확인) | — | ☐ |
| 가스 센서 | MQ 계열 + ADC (예: ADS1115) | ADC가 I2C면 GPIO2·3 공유 | I2C 주소가 열화상과 겹치지 않는지 | `gas` | ☐ |
| 패시브 부저 | | GPIO18 | PWM0 | `notifier.buzzer_pin` | ☐ |
| 상태 RGB LED | | 빨강 GPIO5 · 초록 GPIO6 · 파랑 GPIO13 | GPIO 출력 (파랑은 사용 안 함) | `notifier.led_pins` | ☐ |
| 스피커 | | — | 3.5mm 오디오 / USB (GPIO 아님) | (추가 필요) | ☐ |
| 리셋 버튼 | 푸시 버튼 | (제안) GPIO23 | GPIO 입력 (풀업) | `decision.reset_pin` | ☐ |
| 워터펌프 | 소형 DC 펌프 + 모터 드라이버/MOSFET | (제안) GPIO17 | GPIO 출력. **펌프 전원은 별도 5V, GND 공통** | `response.pump_pin` | ☐ |
| 분사 조준 | 자리별 밸브 **또는** 팬·틸트 서보 | (분사 방식 결정 후) | GPIO 출력 / PWM | `response.targets` | ☐ |
| 환풍기 | 소형 팬 + MOSFET | (제안) GPIO27 | GPIO 출력 | `response.fan_pin` | ☐ |
| 격리 서보 | 서보 모터 | (제안) GPIO22 | 소프트웨어 PWM (pigpio 등). GPIO12는 부저와 같은 PWM0 채널이라 피함 | `response.isolate_pin` | ☐ |

## 8. 코드 반영 필요 목록

코드 뼈대(11/25)와 이 문서가 다른 곳입니다. **고친 항목은 이 표에서 지웁니다.** 각 항목은 이슈 하나로 만들 수 있게 나눴습니다.

| # | 파일 | 할 일 | 관련 |
|---|---|---|---|
| K-02 | `actuators/response.py` (**새로 작성**), `core/controller.py` | `ResponseController` 작성: 펌프(분사 시간 제한)·분사 조준·환풍기·격리 서보. 지금 controller의 `actuators.response` import는 이 파일을 만들면 그대로 살림 | REQ-031~034, 038 |
| K-03 | `core/models.py` | `AlertLevel` 3단계(`NORMAL`·`WARNING`·`EVACUATE`), `Reason`·`ActionPhase`·`GasReading` 추가, `Rect.overlaps`·`center`, `DangerZone` → `BatteryZone` 필드, `Event` 필드 (4번) | REQ 전체 |
| K-04 | `sensors/gas_sensor.py` | `GasSensor` 작성 (ADC 읽기, 예열, 기준값, 비율, 고장 감지) | REQ-004, 017, 023 |
| K-05 | `decision/policies.py` | 3단계 기준으로 규칙 정리: 60℃·100℃ 1초 지속, 가스 1.15·1.3배 1초 지속, 연쇄(두 번째 배터리), 불·연기 + 열화상 교차 확인 | REQ-001, 003, 004, 023, 026, 028 |
| K-06 | `decision/alert_evaluator.py`, `core/controller.py` | 조치 흐름(`ActionPhase`) 진행: 대피 안내 → 퇴장 확인 → 3초 → 분사 → 10초 확인 → 격리 → 30초 복귀, 대피 래칭·리셋 후 30초, 작업자 인터록, 격리 배터리 제외 | REQ-008, 013, 030~035 |
| K-07 | `decision/person_monitor.py` | 감시 구역 안 작업자 수 세기, 잔류 시간 재기 (위험 구역 배율 확대 로직은 삭제) | REQ-015, 030, 035 |
| K-08 | `actuators/notifier.py` | `COLORS` 표 3단계, 경고·대피 LED·부저 패턴, 스피커 방송(구역 안내 / 시설 전체 대피), 오래 걸리지 않게 | REQ-020, 025, 030 |
| K-09 | `config.yaml` | 단계 이름을 `NORMAL`/`WARNING`/`EVACUATE`로, 02 6번 제안 키 추가, `gas`·`decision`·`zone`·`mqtt` 추가, `response`를 펌프·환풍기·격리용으로 | 02 6번 |
| K-10 | `logging_/event_logger.py` | 5-2번 테이블(`actions` 포함) 생성, 이벤트마다 commit, KST 표시 리포트 | REQ-012 |
| K-11 | `logging_/mqtt_reporter.py` (**새로 작성**, 위치 제안) | `EventListener`로 5-1번 MQTT 메시지 전송, 실패해도 루프 유지 | REQ-027, 036, 010 |
| K-12 | `vision/object_detector.py` | `fire_min_conf`를 받기만 하고 저장하지 않음 → 불·연기 감지에 쓰도록 | REQ-026 |
| K-13 | `sensors/*.py`, `core/controller.py` | 센서별 `read()` 예외 처리, `FAULT_SEC` 동안 새 데이터 없음 감지, `Event.faults` 채우기, 복구 감지, `rgb` 고장 시 조치 보류 | REQ-010 |
| K-14 | `vision/` (학습 스크립트·모델 폴더) | 사람 인식 모델 경량화(양자화·프루닝·파인튜닝·KD) 각 단계 결과를 [07-performance](07-performance.md)에 기록 | REQ-037 |

## 9. 변경 이력

| 날짜 (KST) | 버전 | 바뀐 내용 | 작성 |
|---|---|---|---|
| 2026-11-24 | v0.1 | 초안 작성 | 통합·문서 |
| 2026-11-24 | v0.2 | 로그 저장 JSON → CSV 변경, `seq` 필드 추가, 불·연기 영상 인식 삭제 — 위험 판단을 열화상 동적 ROI로 통일 | 통합·문서 |
| 2026-11-24 | v0.3 | 코드 파일 분리: 메시지 정의는 `messages.py`, CSV 저장·불러오기는 `csv_logger.py` (동작 변경 없음) | 통합·문서 |
| 2026-11-25 | v0.4 | 팀 코드 뼈대에 맞춰 전면 개정: 데이터 형식을 `core/models.py` 기준으로, 좌표를 카메라 픽셀 + 좌표 변환으로, 기록을 SQLite·스냅샷으로(ADR-0003), `Reason` 추가(ADR-0002), `config.yaml` 구조와 핀 할당표 갱신, 코드 반영 필요 목록 추가 | 통합·문서 |
| 2026-11-25 | v0.5 | 대피 단계 반영(ADR-0004) | 통합·문서 |
| 2026-11-25 | v0.6 | ADR-0005 반영: 고장은 예외 처리, 관제 센터 로그 형식, K-13 추가 | 통합·문서 |
| 2026-11-30 | v1.0 | 2026-11-30 최종 기획안·ADR-0006 반영: `AlertLevel` 3단계, `Reason` 재정의, `ActionPhase`(조치 흐름·관제 문구) 추가, `DangerZone` → `BatteryZone`(분사 전 온도·분사 횟수·격리 여부), `Event`에 `phase`·`target_id`·`worker_count`, 좌표계를 위에서 내려다본 구역·격리 위치로, 관제 전송을 MQTT 토픽 4개로, DB `actions` 테이블, `response`·`zone`·`mqtt` 설정, 펌프·환풍기·격리 서보 핀 제안, 코드 반영 목록 K-02·05~08·11 재작성, K-14 추가. 출구 LED·접근 배율 삭제 | 통합·문서 |
