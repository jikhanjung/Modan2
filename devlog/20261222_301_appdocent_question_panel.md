# 오프라인 도움말 질문 패널 (AppDocent 연결 2단계)

## 날짜
2026-12-22

## 배경

1단계(devlog 297)에서 분석 거부 진단과 데이터 변경 번호를 남기게 했다. 2단계에서는 사용자가
실제로 질문하는 화면을 만든다. Help 메뉴에서 여는 도킹 패널이고, 답이 어떤 개체에 관한 것이면 그
개체를 여는 버튼이 붙는다.

## 결정

- **AppDocent는 의존성이 아니다.** requirements, 잠금 파일, `build.py`, CI는 건드리지 않았다.
  패키지나 묶음이 없으면 Help 메뉴에 항목이 생기지 않고, 나머지는 지금과 같다.
  - 판정은 `MdDocent.available()`이 한다. `importlib.util.find_spec`으로 import할 수 있는지만
    묻고, 묶음 폴더에 `manifest.json`이 있는지 본다.
  - 실제 import는 패널을 처음 열 때 한다.
- **묶음 위치**는 환경 변수 `MODAN2_HELP_BUNDLE`이 정하고, 없으면 저장소 루트의
  `appdocent_bundle/`이다. 이 폴더는 gitignore에 넣었다.
- **묶음은 패널을 처음 열 때 `QThread`에서 읽는다.** 읽고 색인을 만드는 데 약 0.35초 걸린다.
  그동안 입력은 꺼 둔다. 실패하면(`BundleError`, `ImportError` 등) 패널에 이유를 보여 주고,
  앱은 계속 돈다.
- **질문은 UI 스레드에서 바로 답한다.** 한 번에 1ms 안쪽이다.
- **패널 배치**는 기존 개체 뷰어 도크처럼 `QDockWidget`을 오른쪽 영역에 붙인다.
  - 위에서부터 질문 입력과 [질문] 버튼, 상태 줄, 답(`QPlainTextEdit`), 선택지 목록, 매뉴얼 근거,
    [개체 열기]/[매뉴얼 열기] 버튼이다.
- **서식 없는 텍스트만 쓴다.** 답은 `QPlainTextEdit`, 라벨은 `Qt.PlainText`, 선택지는
  `QListWidgetItem` 텍스트로 넣는다. `<b>A&B</b>` 같은 개체 이름도 입력한 그대로 보인다.
- **매뉴얼 인용(`manual`)은 블록을 고치지 않고 그대로 보여 준다.** 표시 방식만 정했다:
  - 깊이마다 들여쓴다.
  - 목록 표시(`1.`, `-`)를 앞에 붙인다.
  - 주의 상자는 "참고:" 같은 머리말을 붙인다.
  - 코드는 들여쓴다.
  - 문단 사이에는 빈 줄을 넣는다.
- **답의 종류별 화면**:
  - `answer`: `render(name_of)`로 문구를 만들고, `actions`에 `open_object`가 있으면
    [개체 열기]를 보여 준다.
  - `manual`: 위의 인용을 보여 주고, `options`는 "함께 볼 내용"으로 둔다.
  - `clarify`: `options`를 "하나를 고르세요"로 둔다. topic이 있는 선택지는 `answer_topic`,
    section이 있는 선택지는 `quote_section`을 부르고, 둘 다 없으면 그 선택지의 text를 보여 준다.
    목록은 남겨서 다른 것을 다시 고를 수 있다.
  - `unknown`: [매뉴얼 열기]가 온라인 매뉴얼(언어별 `/en/`, `/ko/`)을 브라우저로 연다.
    사용자가 누를 때만 열고, 질문은 보내지 않는다.
- **개체 열기**: 누르면 상태를 다시 만들어 답의 `dataset_ref`, `revision`과 비교하고, 개체가 아직
  있는지 확인한다. 다르면 열지 않고 "데이터가 바뀌었습니다. 다시 질문하세요"를 띄운다. 같으면 메인 창이
  그 데이터셋과 행을 선택한 뒤 `on_tableView_doubleClicked`로 기존 편집 창을 연다. 더블클릭과 같은
  경로이므로 창을 닫은 뒤의 새로 고침도 그대로 따른다.
- **상태**는 `help_state()`가 만든다. 트리에서 선택된 데이터셋, `m_app.language`,
  `actions=["open_object"]`다. 컨트롤러의 `current_dataset`은 선택을 따라가지 않아서 쓰지 않는다.
- **질문은 로그나 파일에 남기지 않는다.** 엔진이 예외를 내도 예외 종류만 로그에 남긴다(테스트로 고정).
- **분석 창(modal)과 경고 창은 이번 범위가 아니다.**

## 번역

새 문구 19개를 `Modan2_ko.ts`에 넣었다(`DocentPanel` 18개, 메인 창 1개). Object는 "개체"로
옮겼다. 절차는 devlog 290과 같다:

- `tr()`가 있는 파일에 `pylupdate5`를 돌린다.
- `~/venv/Modan2-docs`의 `pyside6-lrelease`로 컴파일한다. 결과는 411 finished, 0 unfinished다.

주의 상자 머리말은 동적으로 고르므로 `QT_TRANSLATE_NOOP`으로 표시했다. `Modan2_en.ts`는 이미
257개가 밀려 있던 파일이라 이번 변경과 섞지 않으려고 손대지 않았다.

## 발견한 기존 버그 (고치지 않음)

**Korean으로 설정해도 시작할 때 영어로 나온다.** `MdAppSetup._load_translations`가 지역 변수
`QTranslator`를 설치한다. 메서드가 끝나면 Python이 그 객체를 지우고, 번역도 함께 빠진다.
`ApplicationSetup(language="ko").initialize()` 뒤에
`QCoreApplication.translate("ModanMainWindow", "File")`을 호출하면 `"File"`이 나온다.
환경설정에서 언어를 바꿀 때는 `m_app.translator`에 붙잡아 두므로 그때는 동작한다.
스크린샷 스크립트에서는 번역기를 직접 붙잡아 두고 찍었다.

## AppDocent 쪽에 전달할 것

- 영어 화면에서도 묶음의 `messages`(`manual`, `unknown`, `which_topic`)와 topic 답 문구가
  한국어다. 매뉴얼 본문과 절 제목은 영어로 나온다.
- 질문에 따라 엉뚱한 절이 나온다. 예: 한국어 상태에서 "How do I change the language?"를 물으면
  "다른 시작 옵션" 절이 나온다.

## 테스트

`tests/test_docent_panel.py`에 27개를 추가했다. 엔진은 같은 모양의 가짜로 대신했고, 실제 엔진과
묶음이 있을 때만 도는 통합 테스트가 하나 있다.

- 패키지나 묶음이 없으면 메뉴 항목이 없고 창은 정상 동작한다. 있으면 About 앞에 항목이 생기고,
  묶음은 한 번만 읽는다.
- 깨진 묶음은 패널에 오류로 보인다. 질문 중 예외는 상태 줄에 보이고, 질문 내용은 로그에 없다.
- 네 종류 답의 표시와 선택지 세 가지 동작.
- 특수문자 이름(`<b>B&amp;</b> "x"`), 선택지, 근거가 그대로 보인다.
- 개체 열기: 그대로면 열린다. 개체 수정, 데이터셋 바뀜, 개체 삭제, 없는 개체이면 열지 않는다.
- 영어와 한국어 화면 문구, 상태의 `ui_lang`.
- 메인 창의 `help_state`, `help_object_name`, `open_object_from_help`(`ObjectDialog`로 연다).
- CI처럼 `appdocent`를 import할 수 없게 막은 상태에서도 전체 스위트를 돌렸다.
