# 분석 거부 진단 기록과 데이터 변경 번호 (AppDocent 연결 1단계)

## 날짜
2026-12-22

## 배경

AppDocent는 앱에 넣을 오프라인 도움말이다. "왜 빠진 랜드마크가 자동으로 안 채워져?" 같은
질문에 앱의 현재 상태를 보고 답한다. 그런데 Modan2는 분석 전 검사가 막히면 경고 문구만 띄우고,
어떤 검사가 어떤 개체에서 걸렸는지를 데이터로 남기지 않는다. 1단계는 그 기록을 남기는 것까지이고,
AppDocent를 의존성으로 넣거나 질문 패널을 만드는 것은 2단계다.

두 저장소 사이의 약속은 AppDocent의 `docs/state-format.md`(상태 형식 v1, 초안)이다.

## 구현

### 데이터 변경 번호 — `MdModel.data_revision()`

- 프로세스 안의 카운터. `MdDataset`과 `MdObject`의 `save()`와 `delete_instance()`가 올린다
  (믹스인 `_CountsAsDataChange`). `Model.create()`도 `save()`를 거치므로 포함된다.
- 컨트롤러가 아니라 모델에 둔 이유: 대화상자와 뷰어가 컨트롤러를 거치지 않고 바로 저장한다
  (`ObjectDialog`, `DatasetDialog`, 랜드마크 이름 대화상자, 2D/3D 뷰어의 와이어프레임 편집,
  표의 순서 변경, 메인 창의 복사·이동 등). 컨트롤러에 두면 이것들이 빠지고, 고친 뒤에도 옛 진단으로
  답하게 된다.
- 앱 코드에는 `Model.update()`/`Model.delete()` 같은 일괄 쿼리가 없어서 이것으로 다 잡힌다.
  나중에 일괄 쿼리를 쓰면 직접 올려야 한다.
- 보수적으로 센다: 바뀐 것 없는 저장, 롤백된 트랜잭션도 올린다. 덜 세면 틀린 답이 나오고,
  더 세면 되묻기만 늘어난다.
- `modified_at`은 수정 때 갱신하는 코드가 없어 쓰지 않는다.
- 이미지, 3D 모델, 분석 저장은 세지 않는다. 진단에 영향이 없다.

### 진단 기록 — 새 모듈 `MdDiagnostics.py`

- 검사 두 곳에서, 경고나 예외 직전에 기록한다:
  - `_validate_dataset_for_general_analysis` → `source: "general_analysis"` (분석 창의 OK)
  - `_prepare_landmarks` → `source: "analysis_run"` (`run_analysis` 안)
- 종류: `landmark_count_mismatch`, `unimputable_landmarks`, `unfittable_objects`. 값은 검사가
  이미 계산한 결과에서 만든다. 검사를 다시 돌리지 않는다.
- 진단마다 기록 시점의 `dataset_ref`와 `revision`을 넣는다.
- 저장 위치는 모듈 변수다. 분석 창은 `exec_()`로 열리는 모달이라 질문할 때는 이미 닫혀 있다.
- 같은 데이터셋이 세 검사를 모두 통과하면 그 데이터셋의 진단은 지운다.
- `current_state(dataset, ui_lang, actions=())`가 상태 형식 v1의 dict를 돌려준다.
  참조는 `local:<id>`만 쓰고, 이름과 좌표는 넣지 않는다. 랜드마크 번호는 화면 번호(1부터)다.

### 사용자에게 보이는 변화 없음

경고 문구, 반환값, 예외는 그대로다. 값을 만드는 일은 컨트롤러의 `_record_diagnostic` 안에서
하고, 거기서 난 예외는 로그만 남기고 삼킨다. 기록이 실패해도 검사는 같은 경고를 띄운다(테스트로 고정).

## 상태 형식과 다른 점 (AppDocent에 전달)

- **`dataset_ref`는 호출하는 쪽이 넘긴다.** `ModanController.current_dataset`은 메인 창 선택과
  같이 움직이지 않는다. 메인 창은 `set_current_dataset`을 부르지 않는다. 그래서 2단계에서 메인 창이
  선택된 데이터셋을 넘겨야 한다.
- **`actions`도 호출하는 쪽이 넘기고, 기본값은 `[]`이다.** 동작을 실행하는 층은 2단계에서 만든다.
- **진단을 지우는 규칙을 추가했다.** 형식에는 "마지막으로 기록한 진단"만 있다.
- **기록하지 않는 검사가 있다.** `_validate_dataset_for_analysis_type`은 화면에서 쓰지 않고 테스트만
  부른다. `MdDatasetOps.check_object_list`는 `print`만 한다.
- **`revision`은 앱을 켤 때마다 0에서 다시 시작하고, 진단도 저장하지 않는다.** 둘이 같이 사라지므로
  상태가 어긋나지는 않는다.
- **`reference_ref`는 데이터셋의 첫 개체가 아니다.** 랜드마크가 있는 개체 가운데 첫 번째다.
  검사가 그 개체를 기준으로 비교하기 때문이다.

## 테스트

`tests/test_docent_diagnostics.py`에 30개를 추가했다.

- 두 검사 각각에서 여섯 경우의 진단 값. AppDocent의 `modan2_states.json`과 같은 경우다:
  적음, 많음, 전체 결측, 한 축 결측(partial), 3D 개체 하나, 3D 개체 여럿.
- 정상 데이터와 2D에서 2개만 기록한 개체에는 진단이 없다.
- 경고 문구가 그대로다(문자열을 그대로 고정). `_prepare_landmarks`의 예외 문구도 그대로다.
- 기록 실패가 검사를 바꾸지 않는다.
- 다시 통과하면 진단을 지우고, 다른 데이터셋이 통과하면 남긴다.
- 개체와 데이터셋의 저장, 삭제, 생성은 컨트롤러를 거치든 직접 하든 변경 번호를 올린다.
  고치고 나면 진단의 번호가 현재 번호와 달라진다.
- 상태 dict의 모양. 이름과 좌표가 없다. 넘겨준 dict를 바꿔도 기록은 바뀌지 않는다.
  컨트롤러가 사라져도 진단은 남는다.
