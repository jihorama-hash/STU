# TASK-011 개선 후 블라인드 GT 도구 준비 점검

## 확인 결과

- 재사용 가능: `scripts/blind_gt_review_viewer.py`의 `EvaluationGrid`와 `FrameReader`는 입력 영상·FPS·frame_step을 받으며 1초 간격 프레임 생성 기반으로 쓸 수 있다.
- 현재 상태로는 불가: `apps/demo/gt_box_annotation.py`의 작업 경로, GT manifest, 관측 CSV 경로와 dataset ID가 DJI_0482 R01에 고정되어 있다. `apps/demo/blind_gt_review.py --video`는 영상 경로를 바꿀 수 있지만 객체 인벤토리/작업 파일은 기존 R01로 남는다.
- 채점기도 개선 후 영상에 바로 재사용할 수 없다. `src/roundabout/evaluate_object_track.py`는 평가 config에 연결된 frozen manifest, 실행 lineage, 커밋 ID, 원본 해시와 경로를 검증한다. 새 period-specific GT 및 detection/tracking lineage를 만든 뒤 별도 설정으로 호출해야 한다.

## 필요한 변경(구현은 별도 사용자 승인 후)

1. 입력 인자 또는 별도 설정으로 period, video path, frame geometry/FPS, `[start,end]`, 1초 anchor 간격, GT output root, dataset ID를 분리한다.
2. 개선 후 영상 60초 구간에 대해 1초 anchor를 source frame index로 고정하고, 기준 FPS/프레임 단계에서 반올림 규칙을 기록한다.
3. 새 GT manifest와 빈 객체·관측·skip CSV, 실행 lineage, source SHA를 별도 after 디렉터리에 만든다. before GT/manifest는 수정하지 않는다.
4. 화면·프로젝트명·파일명에서 모델 예측과 추적 결과를 가려 블라인드 상태를 유지한다.
5. 60초 표본의 검출/추적 결과를 같은 annotation schema로 내보내고, 평가기에서 새 frozen manifest 및 lineage를 읽는지 회귀 점검한다.

**결정 필요:** 60초 표본을 개선 후 영상 첫 60초로 할지, 사용 가능한 구간에서 층화 표본으로 할지, person/vehicle 클래스 범위와 GT 분모를 무엇으로 할지 정해야 한다. 이 지시는 도구 수정 구현을 승인하지 않았으므로 이번에는 목록만 작성했다.
