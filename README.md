# STU: 캠퍼스 회전교차로 보행안전 분석

서울과학대학교 캠퍼스 회전교차로와 주변 무신호 횡단보도 3곳을 촬영한 드론 영상으로
보행자와 차량을 검출·추적하고, 보행자-차량 상호작용과 보행안전 수준을 분석하는 연구
저장소다. 기존 `ST_Round`(Codex 분석)와 `Roundabout`(Claude Code 분석)을 하나로 통합했다.

## 프로젝트 성격

- 분석 대상지는 개선공사로 형상이 바뀌었다. 개선 전 영상 8편은 **개선 전 형상의 유일한 기록**이며
  재취득할 수 없다.
- 개선공사 완료 후 한 달 이내 정문 교차로에서 개선 후 드론 촬영을 할 예정이다. 시공안은 개선안 도면의
  정문 교차로 3지교차로다.
- 개선 후 촬영이 완료되면 개선 전후 효과를 분석한다. 촬영·비교 조건은
  `docs/methodology/AFTER_FILMING_PLAN.md`와 `docs/methodology/BEFORE_AFTER_ANALYSIS_PLAN.md`를 따른다.

## 연구 목표

1. **정문 교차로 개선 전후 효과 분석**: 개선 전 현황을 검증된 궤적으로 기록하고, 개선공사 완료 후 촬영 자료와 비교한다.
   결과는 대조 지점이 없는 점을 고려해 개선 패키지 전체 효과로 해석한다.
2. **영상 기반 분석 방법론 검증**: 드론 영상에서 검출, 추적, 사람 보정, 사건 생성,
   안전지표 산출까지의 절차와 각 단계의 오차를 정량화한다. 기존 개선 전 자료는 주변 무신호 횡단보도 3곳의 현황 진단에도 쓴다.

## 자료

| 항목 | 내용 |
|---|---|
| 촬영일 | 2026-06-11 |
| 영상 | DJI_0481~DJI_0488, 8편, 3840×2160, 29.97fps(30000/1001), HEVC |
| 촬영 방식 | 회전교차로 중앙섬 상공 단일 호버링, 고도 약 46.8m(DJI_0483 SRT 기준) |
| 분석 가능 길이 | 약 29.3분. 정본은 `manifests/clips.yaml` |
| 대상 | 회전교차로 접근로 4개, 무신호 횡단보도 3곳(남서·동·북서) |
| 현장 실측 | 접근로별 노면 고저차(섬 기준 최대 2.0m) |
| 도면 | 개선 전 현황도 및 개선안 도면 3종. PDF 원본은 로컬 `references/drawings/`에 보관하며 `manifests/drawings.csv`에 체크섬 기록 |
| 개선 후 촬영 | 개선공사 완료 후 한 달 이내, 정문 교차로 촬영 예정 |

원본 영상, 모델 가중치, 생성 산출물은 Git에 넣지 않는다. 원본의 무결성은
`manifests/raw_videos.csv`의 sha256으로 확인한다.

분석·검출 환경은 OpenCV 배포판을 `opencv-python` 하나로 통일한다. 같은 환경에
`opencv-python-headless`를 함께 설치하지 않는다.

## 이 자료로 할 수 있는 것과 없는 것

| 분석 | 가능 여부 | 근거 |
|---|---|---|
| 객체·궤적 품질 검증 | 가능 | 블라인드 GT 프로토콜 |
| 보행량·차량량, 상호작용 목록, A/B 선후관계 분류 | 가능 | 검증된 궤적 확보가 전제 |
| 양보·정지·대기 행태 기술통계 | 가능 | 신뢰구간 병기 |
| PET·TTC, 최소거리 | 보조 지표로 가능 | 사람 검토를 거친 사건만 확정 |
| 사건별 `provisional_dpd` | 조건부 | 접근로별 미터 환산 검증이 전제 |
| CEI(PSD<1 통과율) | 불가 | 접근로 상류 30m(D30)가 화면에 들어오지 않음 |
| 지점 PDI, 안전등급 | 불가 | 약 29분 단일 세션. 논문 권고는 최소 4일 |
| 3곳의 통계적 위험 순위 | 불가 | 지점별 조우 표본 부족 |
| 개선 전후 비교 | 가능(개선 후 촬영 예정, 정문 교차로) | `docs/methodology/AFTER_FILMING_PLAN.md`, `docs/methodology/BEFORE_AFTER_ANALYSIS_PLAN.md`; 같은 파이프라인 버전·설정 적용 |

자세한 근거는 `docs/methodology/pdi_method_review.md`와
`docs/validation/PHASE1_REGISTRATION_DIAGNOSIS_20260814.md`를 따른다.

## 궤적 확보 전략

기존 분석에서 소형 보행자 미검출, 궤적 분절, person·car·motorcycle 사이의 클래스 전환이
반복 확인됐다. 개선 전후 모두 같은 파이프라인 버전과 설정을 적용하고 각 시기 블라인드 GT로
검출·추적 정확도를 확인한다. 현재 개선 전 자료에서는 **이 29분을 정확히 측정하는 것**을
목표로 다음 두 방법을 함께 쓴다.

1. **현장 영상 미세조정**: 기존 추적 결과를 초벌 라벨로 쓰고 사람이 수정한 프레임으로
   검출 모델을 미세조정한다. 성능 평가는 학습에 쓰지 않은 클립 또는 구간에서만 한다.
2. **반자동 추적과 사람 보정**: 횡단보도 영향권의 보행자와 관련 차량 궤적은 사람이
   분절 병합, 클래스, 누락 구간을 확인해 `reviewed trajectories`로 확정한다.

진행 순서는 다음과 같다.

1. 블라인드 GT 완성과 현행 기준선(COCO YOLO11m, 클래스별 ByteTrack)의 재현율 측정
2. 미세조정 모델 학습과 동일 GT 비교
3. 사람 보정 도구로 횡단보도 영향권 궤적 확정
4. 확정 궤적으로 횡단사건, 상호작용, 지표 산출

YOLO11m과 YOLO11l의 선택은 2단계의 GT 비교 결과로 결정하며, 그전까지 YOLO11m은
**임시 기준선**이다.

## 분석 파이프라인

```text
raw detections
→ raw tracker trajectories
→ filtered trajectories
→ merged trajectories
→ reviewed trajectories          (횡단보도 영향권, 사람 보정)
→ crossing events
→ interaction candidates
→ reviewed interaction events
→ 행태·노출 지표, PET/TTC/최소거리, provisional_dpd
```

각 단계의 산출물은 별도로 보존한다. 앞 단계의 누락을 뒤 단계에서 숨기지 않는다.

## 좌표와 단위

- `source px`(원본 화소), `reference px`(기준 프레임 화소), `world m`(실세계 미터)를 항상
  구분해 표기한다.
- 정합 기준 프레임은 `DJI_0481` frame 2848이다.
- 접근로별 고저차 때문에 화면 전체에 단일 스케일을 쓰면 스케일 오차가 최대 4.3%로
  허용치 3%를 넘는다. 미터 환산은 **접근로별 스케일**로 하고, 검증 전 값은 `null`로 둔다.
- 개선 전 실측 거리는 다음 자료로 확보한다: 개선공사 설계도서의 현황측량도, 공사 범위 밖에
  남은 고정물(가로등, 맨홀, 건물 모서리 등) 간 실측, 정사영상 교차검증.

## 현재 상태

2026-11-28 최종 보고서 제시 기준: 개선 전과 시간대가 맞는 개선 후 오후 단독을 주 결과로, 오전 단독·오전+오후 합계를 보조로 둔다. 정밀 오전1458.585667초·합계3281.540133초 적용, 통계표시104개 변화 없음. `docs/validation/TASK011_BEFORE_AFTER_REPORT_20261127.md` 및 해시·변경이력 갱신, 관련13테스트 통과. a46e561 이후 커밋 전 전체분류·diff·raw제외 확인: `outputs/task011/commit_checkpoint_20261128_01/README.md`. 스테이징·커밋·push 없음.

2026-11-28 통합 보고서 오전 반영: 오전 PETV2000015를 사용자 true_event로 기록하고 개선 후 오전+오후 확인PET2/85명·무단12/85명으로 갱신했다. 상충률2.353/100명, 후/전RR0.6674, 무단14.12%·전후차이+3.86%p. 정확/Wilson/Newcombe 구간과 오전·오후·시설 내역·촬영시간대/고도/제외구간 한계는 `docs/validation/TASK011_BEFORE_AFTER_REPORT_20261127.md` 참조. 이전판 사본·계산·diff는 `outputs/task011/integrated_am_20261128_01/`. 관련12테스트 통과, 커밋·push 없음.

2026-11-28 오전 CPU 분석 완료: 빈 차량 기준선 오류를 수정하고 R1–R5·R4 마스크는 유지했다. 별도 회귀 재계산 결과 개선 전 유지1860·PET38/11, 오후 유지1087·26/9 일치. 오전은 기존6클립 추적 재사용으로 유지575·64px 자동 후보10·PET<1.5초1이며, 사건당5장·공란 검토표를 생성했다. 결과 `outputs/task011/am_cpu_resume_20261128_01/README.md`, 검토표 `am/video_review/review_table.csv`. 테스트28개 통과, 보호388파일 유지. GPU 재추적·커밋·push 없음. 사람 검토 전 후보이며 미검출·축척·고도 차이 한계가 남는다.

오전 정본 `manifests/clips_after_am.yaml`도 DJI_0599 0–205초·총 1458.586초로 갱신했다. 오전 중앙 고도가 기준보다 약 0.5–1m 낮은 비교 한계를 기록했다. `task011_am`은 동일 구간의 동결 v2 입력으로 실행 중이며 재시작하지 않는다.

2026-11-27 오전 추적 시작: 사용자 승인 DJI_0599 0–205초와 나머지 5편 전체, 총 24분18.586초를 오전 v2 설정으로 `task011_am`에서 실행했다. 입력·모델 해시 검증 후 첫 클립 추적 시작만 확인했으며 진행 감시는 하지 않는다. 전 클립 완료·해시 게이트 후 PET와 검토 자료 자동 실행 예정. 로그: `outputs/task011/am_20261127_01/pipeline/tracking.log`.

2026-11-27 오전 입력: DJI_0596–0601 원본 6클립(25분24.757초) 복사·SHA-256 대조 및 오전 ROI 정합 초안 완료. DJI_0599 후반 카메라 전환·착륙으로 분석 종료 구간 사용자 확인 대기, GPU·tmux 미시작. 기록: `outputs/task011/am_20261127_01/readiness_gate.json`, 검토 이미지: `outputs/task011/am_20261127_01/roi_review/`.

2026-11-27 통합 보고서: [TASK011_BEFORE_AFTER_REPORT_20261127.md](docs/validation/TASK011_BEFORE_AFTER_REPORT_20261127.md). 무단횡단율의 Wilson·Newcombe 구간만 새로 계산하고 차량·PET는 기존 결과를 전사했다. 동측 35명 제외 및 개선 전 E 확인 상충 8건의 시설 구성 차이를 명시했다. 관측된 변화이며 인과효과나 유의한 개선으로 단정하지 않는다.

사람 검토 확인 PET의 문서화본: [TASK011_REVIEWED_PET_RESULT_20261127.md](docs/validation/TASK011_REVIEWED_PET_RESULT_20261127.md). 원본 보고서와 수치를 대조했으며 재계산하지 않았다. 869f3e8 이후 변경 분류·diff 검사 체크포인트이며 스테이징·커밋·push는 하지 않았다.

2026-11-27 사람 검토 반영: 개선 전 PET<1.5초 11건 모두 true_event로 기록했다. 개선 후 확인 1건과 비교한 상충률은 전 3.526(정확 95% CI 1.760–6.308), 후 1.408(0.036–7.847)건/100명이며 후/전 율비는 0.399(정확 95% CI 0.009–2.749)다. PET는 사람 검토 확인 사건으로 보고 자동 후보는 참고값으로 유지한다. PET 값 재측정·미검출 검증은 하지 않았다. 결과는 `outputs/task011/reviewed_pet_20261127_01/`에 별도 보존했다.

2026-11-27 체크포인트: 사용자 확정으로 개선 후 PET<1.5초 후보 9건의 검토표 judgment·notes에 true_event 1건(PETV2000028), false_positive 8건을 기록했다. bus 5개 중 4개는 줄무늬 오검출, #4370은 실제 버스다. 기존 자동 후보 통계·PET 결과는 갱신하지 않았다. 개선 전 R5 on·64px 후보 11건은 `outputs/task011/pet_video_review_before_20261127_01/`에 사건당 5장(55장)·사건별 모음 11장·공란 검토표로 준비했다. CPU 디코딩만 사용했고 GPU·커밋·push는 하지 않았다.

2026-11-13 기준, R01 GT v1과 TASK-006/007 기준선을 보존한 채 TASK-008 GT v2 재검토 파일을 검증하고 canonical snapshot 및 SHA-256을 생성했다. v2는 964 observations, 6 skips, 110 ignore, 평가 분모 854이며 단일 검토자이므로 `draft`다. 기존 TASK-007 detections와 TASK-006 `_02` tracker 결과를 GPU 재실행 없이 재채점했고 v1 회귀 검사를 통과했다. TASK-008은 완료했다. 30-anchor 일관성 점검은 2026-11-09 사용자 결정으로 보류했으며, GT v2의 검토자 내 일관성은 미측정이다.

TASK-009 개선 전 분석은 8클립 기준으로 산출했다. 회귀 기준은 유지 트랙 1,925개, 차량 진입 113회·진출 173회, 자동 보행량 321회, PET v2 64 px 상호작용 39건·PET<1.5초 11건이다. 차량량은 원인 미확정에 따라 진입~진출 범위로 보고한다. TASK-011 개선 후 분석 파이프라인·설정·비교 도구 준비는 완료했고, 개선 후 영상·SRT·ROI·기준선·차도 마스크 입력을 기다린다. 생성 이미지와 분석 결과는 `outputs/`에 보존하며 Git에 포함하지 않는다.

2026-11-26 TASK-011 체크포인트: 개선 후 MP4·SRT 각 7개 및 기존 best.pt의 SHA-256을 검증하고,
동결된 `configs/before_after_v1.yaml`로 7클립 검출·추적 순차 실행을 시작했다.
클립별 완료 검증 후 재사용하며, 상태는 `outputs/task011/after_pet_20261126_01/` 및
`outputs/task011/runs/after/raw_tracks/`에 기록한다. PET는 A1/A2/B의 경계·ID 대응,
미터 축척·2.0m 확장영역, 프레임별 정합이 미확정이므로 산출 보류다. 상세는
`docs/worklog/2026-11-26.md`를 따른다. GPU 실행 시작은 완료를 의미하지 않는다.

같은 날 사용자 결정으로 개선 후 ROI 시설 대응은 SW=A1+A2, EN=B로 확정했고 E ROI는 제외했다.
PET 비교는 개선 전 3시설·개선 후 2시설의 교차로 전체 합계(수동 분모 312/71명)로 한다.
`data/calibration/jaywalk_roi_after.json`과 7클립 원본 프레임 검토 이미지를 준비했으며,
축척·2.0m 확장은 미검증 가정값, 프레임별 정합은 검토 대기이므로 PET는 실행하지 않았다.

후속 ROI 검토에서 EN 오른쪽 경계를 수정하고, 개선 전과 같은 클립별 중간 프레임 고정 ROI를
자동 후보 산출에 사용하도록 승인받았다. 기존 추적이 7클립 모두 정상 완료·해시 검증된 뒤
`scripts/diagnostics/task011_run_after_pet_candidates.py`가 CPU PET 후보 분석을 이어간다.
새 결과 경로는 `outputs/task011/pet_candidates_20261126_01/`이며, 완료 전에는 후보 수를 보고하지 않는다.
14:57 KST 추적 관리 프로세스 종료(exit 143)가 확인되어 DJI_0602 1클립 완료 상태에서
PET 전에 중단했다. `STOPPED.json`에 `pet_started=false`가 기록됐으며 추적은 재시작하지 않았다.
15:10 KST 사용자 재시작 지시에 따라 WSL tmux 세션 `task011_after`에서 재개했다.
DJI_0602는 재사용하고 DJI_0603은 `attempt_002`로 실행한다. 기존 미완료 attempt는 보존했다.
로그와 후속 PET 후보 결과는 `outputs/task011/resume_tmux_20261126_01/`에 기록하며,
7클립 검증을 통과한 뒤 CPU PET 후보를 이어서 실행한다. 이는 재시작 기록이며 완료 보고가 아니다.

| 기능 | 상태 |
|---|---|
| 슬라이스 검출, 클래스별 ByteTrack, 필터, 분절 병합 | 구현(`src/roundabout/`) |
| ROI 순차점유 PET, 경로 교차점 PET v2, 국소 일정속도 TTC 후보 | 구현, PET v2는 설정·보정 규칙과 회귀값 기록 완료; 자동 산출값 |
| 개선 전후 비교 | 파이프라인·비교표·Wilson/Newcombe 및 정확 율비 CI 구현; 개선 후 입력 대기 |
| 열지도 | 클립별·통합 PET heatmap 구현; 보고 표현 v6 설정을 단일 설정 파일에 고정 |
| 중단 후 재개 가능한 배치, 오프라인 데모 | 구현 |
| 블라인드 객체·가시성 GT | R01 v1 파일 스냅샷: 객체 50행, canonical visibility 구간 143행, canonical 위치관측 960행; 970개 앵커(수동관측 960, 검토 skip 10, 미입력 0); `dataset_status`와 행별 `review_status`는 `draft`; 복사 박스 후보 C004 4826, C005 5186, P006 4706은 육안 미확인; 동결 커밋 `ed724927`을 `main`에 반영하고 annotated tag `gt-r01-v1`을 push 완료 |
| 프레임별 영상 정합 | 시제품(`scripts/registration/39_register_frames.py`) |
| 클래스 전환 자기충돌 진단 | 시제품(`scripts/diagnostics/31_verify_flicker_self_collision.py`) |
| raw detection 별도 저장 | 구현(`src/roundabout/detect_frames.py`); TASK-007 A 검출 산출물과 메타데이터 생성 완료 |
| 설치 의존성 | `pyproject.toml`의 `analysis`, `detection`, `dev`, `demo`, `evaluation` extra로 관리. PyTorch는 GPU 드라이버에 맞춰 별도 선설치 |
| R01 baseline trajectory scoring | TASK-006 완료. `_02` 실행을 `raw_tracker`·`filtered`·`merged` 3단계 × IoU 0.5/0.3으로 채점했고 결과 초안을 `docs/validation/R01_BASELINE_SCORING_RESULT.md`에 기록했다. 자동 association 잠정값이며 사람 adjudication과 C003 차량 제외 구역 점검은 후속 작업이다. |
| R01 detection-only evaluation | TASK-007 완료. A 실행을 236개 GT/grid-union 프레임으로 수행하고 1,488개 tracker 박스를 IoU≥.99로 재현성 대조했다. B와 도로 영역 층화 평가는 보류 결정에 따라 생략했다. 결과는 `docs/validation/R01_DETECTION_ONLY_RESULT.md`에 기록했다. |
| R01 GT v2 | TASK-008 완료. canonical과 v1/v2 비교 및 회귀 결과는 `docs/validation/R01_GTV2_RESCORING_RESULT.md`; GT v1, tag, manifest 및 visibility 정본은 유지했다. 30-anchor 일관성 점검은 사용자 결정(2026-11-09)으로 보류했다. |
| 현장 미세조정, 사람 보정 도구 | 미구현 |
| 횡단사건, 상호작용, A0/A1/B0/B1/B2 분류 | 미구현 |
| 접근로별 미터 환산, `provisional_dpd` | 미구현 |

## 디렉터리

```text
STU/
├── AGENTS.md / CLAUDE.md     진입 파일(실행자 Codex, Claude Code는 검토 전용)
├── configs/                  분석 설정, 파라미터 레지스트리(parameters.yaml)
├── manifests/                영상 목록·체크섬(raw_videos.csv), 클립 메타 정본(clips.yaml)
├── data/
│   ├── raw/                  원본 영상(Git 제외)
│   ├── calibration/          영상별 마스크, ROI, 정합 자료
│   ├── registration/         기준점, 프레임별 변환, 정합 진단 원자료
│   ├── telemetry/            ffprobe·SRT 추출값
│   └── ground_truth/         블라인드 GT, 기존 지상검증 조사표
├── src/roundabout/           분석 패키지
├── scripts/                  보조 도구(정합, 진단, 검토, 데모 번들)
├── apps/demo/                오프라인 데모(Streamlit)
├── tests/                    단위·회귀 테스트
├── docs/
│   ├── PROJECT_RULES.md      공통 작업 규칙
│   ├── tasks/                Codex 작업 지시문(TASK-NNN.md)
│   ├── methodology/          방법론, 지표정의서, 구현사양서
│   ├── validation/           검증 결과, 의사결정 기록(DECISION_LOG.md)
│   └── legacy/               통합 전 문서(codex/, claude/)
├── archive/legacy/           통합 전 코드(읽기 전용)
└── outputs/                  생성 산출물(Git 제외)
```

## 설치

Python 3.11 이상을 사용한다. PyTorch는 GPU 드라이버에 맞는 빌드를 **먼저** 설치해야
한다. 순서를 바꾸면 범용 빌드가 설치될 수 있다.

```bash
python3 -m venv .venv
.venv/bin/pip install torch torchvision --index-url https://download.pytorch.org/whl/cu132
.venv/bin/pip install -e '.[analysis,detection,dev,demo]'
.venv/bin/pip install -e '.[evaluation]'  # NumPy/SciPy and pycocotools for evaluation
.venv/bin/pytest
```

배치 계획은 쓰기 없이 먼저 확인한다.

```bash
PYTHONPATH=src .venv/bin/python -m roundabout.run_batch --dry-run
```

품질 게이트와 설정 변경이 승인되기 전에는 전체 영상 GPU 배치를 실행하지 않는다.

## 데모

`outputs/demo/current/`의 사전 계산 번들(DJI_0482 220~280초 추적 결과, 수동 확인된
차량-차량 PET 사건 2건)을 GPU와 네트워크 없이 재생한다. 보행자 횡단사건이나 PDI가
구현되었다는 뜻은 아니다.

```bash
PYTHONPATH=src python3 scripts/build_demo_bundle.py
PYTHONPATH=src .venv/bin/streamlit run apps/demo/app.py
```

## 작업 원칙

- 트랙 수나 위험 후보 수의 증가를 품질 향상으로 보지 않는다. 동일한 GT 표본에서 객체
  재현율, 완전 궤적 재현율, 시간 커버리지, 분절, ID 전환, 최대 누락시간, 단계별 생존율,
  상호작용쌍 관측률로 비교한다.
- 결과가 좋아지는 방향으로 임계값을 조정하지 않는다. 변경 시 민감도 분석을 함께 낸다.
- 표본이 부족한 지표는 0이나 빈칸이 아니라 사유 코드로 출력한다.
- 기존 산출물을 덮어쓰지 않는다. 승인된 방법론 결정은 `docs/validation/DECISION_LOG.md`에
  기록한다.
- DPD 계수는 폴란드 자료로 보정된 값이다. 한국 현장 보정값으로 주장하지 않고, 회전 차량에는
  적용하지 않는다. B2는 프로젝트 수정식 `project_corrected_b2_v1`을 쓴다.

전체 규칙은 `docs/PROJECT_RULES.md`를 따른다.

## 통합 이력

| 원 저장소 | 분석 도구 | 통합 시점 HEAD |
|---|---|---|
| `jihorama-hash/ST_Round` (WSL `GPT_Round`) | Codex | `ab2f0ed` (2026-09-07) |
| `jihorama-hash/Roundabout` (WSL `ST_Roundabout`) | Claude Code | `169a267` (2026-09-10) |

두 저장소는 2026-07-28 커밋까지 이력이 같고 이후 갈라졌다. 원 저장소는 읽기 전용 기록으로
보존한다. 파일별 이전 내역은 `docs/validation/MIGRATION_RECORD.md`에 있다.
