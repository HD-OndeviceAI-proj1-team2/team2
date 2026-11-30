# 🔥 폐배터리 이상 상태 AI 모니터링 - 이상 배터리 초동 조치

폐배터리 재활용 업체의 **선별 대기 구역**(배터리를 한 층으로 펼쳐 둔 곳)을 **일반 카메라 + 열화상 카메라 + 가스 센서**로 위에서 감시해서, 이상 배터리를 일찍 찾아 **정상·경고·대피 3단계**로 판단하고, 사람 대신 **시스템이 그 배터리에만 소화액을 뿌리고 필요하면 격리**하는 온디바이스(라즈베리파이 4) 안전 조치 시스템입니다.

## 핵심 기술
1. **열화상 동적 ROI** — 이상 고온 배터리마다 ROI를 실시간으로 만들어 추적하고, 조치할 배터리를 특정합니다.
2. **AI 판단 기반 자동 조치** — 구역 작업자가 모두 나간 것을 확인한 뒤 그 배터리에만 분사, 10초 뒤 온도가 안 내려가면 격리. 사람이 있으면 동작하지 않습니다.
3. **경량화한 사람 인식, ROI 설정 모델** — 양자화·프루닝·파인튜닝·지식 증류(KD)로 라즈베리파이에서 원활히 돌아가게 만들고, 단계별 전후를 비교 기록합니다.
4. **기록과 관제** — SQLite DB·스냅샷으로 기록하고, 단계·조치 상태를 MQTT로 관제 센터에 보냅니다.

## 팀 규칙 / 폴더 구조 확인 시
**[CONTRIBUTING.md](CONTRIBUTING.md)부터 읽어 주세요.** 팀 규칙, 폴더 구조, 브랜치·이슈·커밋 방법, AI 도구 사용 규칙이 있어요.

## 📚 정식 문서 (`docs/`)
| 문서 | 내용 | 상태 |
|---|---|---|
| [00-project-guide](docs/00-project-guide.md) | **OT 가이드 요약 — 목표·일정·제출물·평가 기준 (최우선 기준)** | v1.0 |
| [01-requirements](docs/01-requirements.md) | 요구사항 (REQ 번호) — **작업 전 확인** | v1.0 |
| [02-state-machine](docs/02-state-machine.md) | 3단계·조치 흐름·기준값 (그림) | v1.0 |
| [03-interface](docs/03-interface.md) | 클래스 간 데이터·DB·MQTT 형식·핀 할당 | v1.0 |
| [04-test-cases](docs/04-test-cases.md) | 테스트 (시나리오 v1.0) | 테스트 시작 후 결과 기록 |
| [05-fmea](docs/05-fmea.md) | 위험성 검토 (v1.0) | 테스트 시작 후 보완 |
| [06-system-design](docs/06-system-design.md) | 시스템 구조·파이프라인·선정 근거 | 초안 |
| [07-performance](docs/07-performance.md) | 정확도·지연시간 측정 결과 | 측정 전 |
| [08-progress-log](docs/08-progress-log.md) | 수행 경과·문제 해결·피드백 | 진행 중 |
| [09-submission](docs/09-submission.md) | 제출물 5종·FINAL CHECKLIST | 진행 중 |
| [hardware/](docs/hardware/) | BOM·회로도·구성도·사진 | 초안 |

## 🚀 코드 확인해 보기
```bash
pip install -r requirements.txt   # 처음 한 번 (picamera2는 Raspberry Pi OS에 apt로 설치)
python main.py                    # 전체 실행 (저장소 루트에서)
python -m pytest tests/           # 자동 테스트
python -m pyflakes .              # 커밋 전 검사 (안 쓰는 import·오타)
```
> 지금은 코드 뼈대 단계라 `python main.py`가 바로 동작하지 않습니다. 남은 작업은 [03-interface 8번](docs/03-interface.md)에 있어요.

## 👥 팀
HD 온디바이스 AI 1차 프로젝트 2조 **열일** · 팀장 이주헌 · HW 허태규, 정원양 · SW/AI 조명진, 김형균 · 통합·문서 나두혁 · 기간 2026-11-25 ~ 12-10
