"""The offline help panel (AppDocent) in the main window.

The engine is optional and absent from CI, so most of these tests drive the
panel with a stand-in that has the engine's shape (``ask``, ``answer_topic``,
``quote_section``, ``section_title``; answers with ``kind``, ``render``, ``blocks``,
``options``, ``actions``, ``sources``). One test at the end uses the real engine and
bundle when this machine has them.
"""

import re
from dataclasses import dataclass

import pytest
from PyQt5.QtCore import QTranslator
from PyQt5.QtWidgets import QApplication

import MdDiagnostics
import MdDocent
import MdModel
from components.widgets.docent_panel import DocentPanel

# --------------------------------------------------------------------------- #
# A stand-in engine with the shape of appdocent's
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Option:
    label: str
    text: str | None = None
    topic: str | None = None
    section: str | None = None


@dataclass(frozen=True)
class Block:
    kind: str
    text: str
    depth: int = 0
    marker: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class Action:
    id: str
    ref: str


@dataclass(frozen=True)
class Answer:
    kind: str
    template: str
    topic: str | None = None
    section: str | None = None
    blocks: tuple = ()
    values: dict | None = None
    ref_fields: frozenset = frozenset()
    options: tuple = ()
    actions: tuple = ()
    sources: tuple = ()
    dataset_ref: str | None = None
    revision: int | None = None

    def render(self, name_of=str):
        def fill(match):
            value = (self.values or {})[match[1]]
            items = value if isinstance(value, list) else [value]
            return ", ".join(name_of(i) if match[1] in self.ref_fields else str(i) for i in items)

        return re.sub(r"\{([^{}]+)\}", fill, self.template)


class FakeDocent:
    def __init__(self, answers):
        self.answers = answers  # question or topic/section id -> function(state) -> Answer
        self.calls = []

    def ask(self, question, state):
        self.calls.append(("ask", question, state))
        return self.answers[question](state)

    def answer_topic(self, topic, state):
        self.calls.append(("topic", topic, state))
        return self.answers[topic](state)

    def quote_section(self, section, state):
        self.calls.append(("section", section, state))
        return self.answers[section](state)

    def section_title(self, section_id, lang):
        return f"{lang}: {section_id}"


def answer_about(object_ref, state):
    return Answer(
        "answer",
        "{object_ref} has {found} landmarks.",
        topic="missing_not_estimated",
        values={"object_ref": object_ref, "found": 11},
        ref_fields=frozenset({"object_ref"}),
        actions=(Action("open_object", object_ref),),
        sources=("user_guide/missing",),
        dataset_ref=state["dataset_ref"],
        revision=state["revision"],
    )


def manual(state):
    return Answer(
        "manual",
        "Here is the manual.",
        section="user_guide/prefs",
        blocks=(
            Block("text", "Open <Preferences> & pick a language."),
            Block("text", "First step", depth=1, marker="1."),
            Block("text", "Restart to apply.", note="note"),
            Block("code", "python main.py --lang ko"),
        ),
        options=(Option("Related section", section="faq/language"),),
        sources=("user_guide/prefs",),
        dataset_ref=state["dataset_ref"],
        revision=state["revision"],
    )


def clarify(state):
    return Answer(
        "clarify",
        "Which one did you mean?",
        options=(
            Option("Missing landmarks", topic="missing_not_estimated"),
            Option("The preferences section", section="user_guide/prefs"),
            Option("Something else", text="Then ask it in other words."),
        ),
        dataset_ref=state["dataset_ref"],
        revision=state["revision"],
    )


def unknown(state):
    return Answer("unknown", "No answer for that.", dataset_ref=state["dataset_ref"], revision=state["revision"])


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

from peewee import SqliteDatabase  # noqa: E402

test_db = SqliteDatabase(":memory:")


@pytest.fixture
def db(bound_database):
    yield bound_database(
        test_db, [MdModel.MdDataset, MdModel.MdObject, MdModel.MdImage, MdModel.MdThreeDModel, MdModel.MdAnalysis]
    )


@pytest.fixture(autouse=True)
def _fresh_record():
    MdDiagnostics.clear()
    yield
    MdDiagnostics.clear()


@pytest.fixture
def library(db):
    ds = MdModel.MdDataset.create(dataset_name="d", dimension=2)
    a = MdModel.MdObject.create(dataset=ds, object_name="A", landmark_str="0\t0\n1\t1")
    b = MdModel.MdObject.create(dataset=ds, object_name='<b>B&amp;</b> "x"', landmark_str="0\t0")
    return ds, a, b


class Host:
    """What the main window gives the panel."""

    def __init__(self, dataset=None, lang="en"):
        self.dataset = dataset
        self.lang = lang
        self.opened = []

    def state(self):
        return MdDiagnostics.current_state(self.dataset, self.lang, actions=MdDocent.ACTIONS)

    def name_of(self, ref):
        object_id = MdDiagnostics.object_id_from_ref(ref)
        obj = MdModel.MdObject.get_or_none(MdModel.MdObject.id == object_id) if object_id else None
        return None if obj is None else obj.object_name

    def open_object(self, object_id):
        self.opened.append(object_id)


def make_panel(qtbot, host, docent):
    panel = DocentPanel(
        None, get_state=host.state, name_of=host.name_of, open_object=host.open_object, load=lambda: docent
    )
    qtbot.addWidget(panel)
    panel.show()
    panel.start_loading()
    qtbot.waitUntil(lambda: panel.docent is not None or panel.load_error is not None, timeout=5000)
    return panel


# --------------------------------------------------------------------------- #
# Only offered when the engine and a bundle are both there
# --------------------------------------------------------------------------- #


class TestAvailability:
    def test_needs_the_package(self, monkeypatch, tmp_path):
        (tmp_path / "manifest.json").write_text("{}")
        monkeypatch.setenv(MdDocent.BUNDLE_ENV, str(tmp_path))
        monkeypatch.setattr(MdDocent.importlib.util, "find_spec", lambda name: None)
        assert MdDocent.available() is False

    def test_needs_a_bundle(self, monkeypatch, tmp_path):
        monkeypatch.setenv(MdDocent.BUNDLE_ENV, str(tmp_path / "nowhere"))
        monkeypatch.setattr(MdDocent.importlib.util, "find_spec", lambda name: object())
        assert MdDocent.available() is False

    def test_both_present(self, monkeypatch, tmp_path):
        (tmp_path / "manifest.json").write_text("{}")
        monkeypatch.setenv(MdDocent.BUNDLE_ENV, str(tmp_path))
        monkeypatch.setattr(MdDocent.importlib.util, "find_spec", lambda name: object())
        assert MdDocent.available() is True
        assert MdDocent.bundle_path() == tmp_path

    def test_default_location(self, monkeypatch):
        monkeypatch.delenv(MdDocent.BUNDLE_ENV, raising=False)
        assert MdDocent.bundle_path() == MdDocent.DEFAULT_BUNDLE_DIR


class TestMainWindow:
    def test_no_menu_entry_without_the_engine(self, monkeypatch, main_window_factory):
        monkeypatch.setattr(MdDocent, "available", lambda: False)
        window = main_window_factory()
        assert window.actionAskQuestion is None
        assert window.docent_panel is None
        assert [a.text() for a in window.help_menu.actions()] == [window.actionAbout.text()]
        # The rest of the window works as before.
        window.update_language()
        window.close()

    def test_menu_entry_with_the_engine(self, monkeypatch, main_window_factory):
        monkeypatch.setattr(MdDocent, "available", lambda: True)
        window = main_window_factory()
        actions = window.help_menu.actions()
        assert actions[0] is window.actionAskQuestion
        assert actions[1] is window.actionAbout

    def test_opening_the_panel_loads_the_bundle_once(self, monkeypatch, main_window_factory, qtbot):
        monkeypatch.setattr(MdDocent, "available", lambda: True)
        loads = []

        def load(path=None):
            loads.append(path)
            return FakeDocent({})

        monkeypatch.setattr(MdDocent, "load_docent", load)
        window = main_window_factory()
        window.on_action_ask_question_triggered()
        qtbot.waitUntil(lambda: window.docent_panel.docent is not None, timeout=5000)
        window.on_action_ask_question_triggered()
        assert len(loads) == 1
        assert window.docent_panel.isVisible()

    def test_state_follows_the_selection_and_language(self, monkeypatch, main_window_factory, library):
        ds, _, _ = library
        window = main_window_factory()
        window.selected_dataset = ds
        window.m_app.language = "ko"
        try:
            state = window.help_state()
        finally:
            window.m_app.language = "en"
        assert state["dataset_ref"] == f"local:{ds.id}"
        assert state["ui_lang"] == "ko"
        assert state["actions"] == ["open_object"]

    def test_object_names_by_reference(self, main_window_factory, library):
        _, a, _ = library
        window = main_window_factory()
        assert window.help_object_name(f"local:{a.id}") == "A"
        assert window.help_object_name("local:9999") is None
        assert window.help_object_name("nonsense") is None

    def test_open_object_uses_the_object_dialog(self, monkeypatch, main_window_factory, library):
        ds, _, b = library
        window = main_window_factory()
        opened = []

        class FakeDialog:
            def __init__(self, parent):
                self.object = None
                self.object_deleted = False

            def setModal(self, _):
                pass

            def set_dataset(self, dataset):
                self.dataset = dataset

            def set_object(self, obj):
                self.object = obj
                opened.append((self.dataset.id, obj.id))

            def set_tableview(self, _):
                pass

            def exec_(self):
                return 0

            def deleteLater(self):
                pass

        monkeypatch.setattr("Modan2.ObjectDialog", FakeDialog)
        assert window.open_object_from_help(b.id) is True
        assert opened == [(ds.id, b.id)]
        assert window.open_object_from_help(9999) is False


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #


class BundleError(ValueError):
    pass


class TestLoading:
    def test_a_broken_bundle_is_reported_in_the_panel(self, qtbot):
        def broken():
            raise BundleError("topics.json is missing or damaged")

        panel = DocentPanel(None, get_state=Host().state, name_of=Host().name_of, open_object=print, load=broken)
        qtbot.addWidget(panel)
        panel.start_loading()
        qtbot.waitUntil(lambda: panel.load_error is not None, timeout=5000)
        assert "topics.json is missing or damaged" in panel.lblStatus.text()
        assert not panel.edtQuestion.isEnabled()
        panel.ask("anything")  # does nothing, raises nothing

    def test_input_waits_for_the_bundle(self, qtbot, db):
        panel = make_panel(qtbot, Host(), FakeDocent({}))
        assert panel.edtQuestion.isEnabled()
        assert panel.lblStatus.text() == ""

    def test_a_failing_question_is_reported_not_logged(self, qtbot, db, caplog):
        def boom(state):
            raise RuntimeError("engine fault")

        panel = make_panel(qtbot, Host(), FakeDocent({"my secret question": boom}))
        panel.ask("my secret question")
        assert "engine fault" in panel.lblStatus.text()
        assert "my secret question" not in caplog.text


# --------------------------------------------------------------------------- #
# The four kinds of answer
# --------------------------------------------------------------------------- #


class TestAnswers:
    def test_answer_fills_in_names_and_offers_the_object(self, qtbot, library):
        ds, _, b = library
        host = Host(ds)
        panel = make_panel(qtbot, host, FakeDocent({"why": lambda s: answer_about(f"local:{b.id}", s)}))
        panel.ask("why")
        assert panel.txtAnswer.toPlainText() == '<b>B&amp;</b> "x" has 11 landmarks.'
        assert panel.btnOpenObject.isVisible()
        assert not panel.btnOpenManual.isVisible()
        assert "en: user_guide/missing" in panel.lblSources.text()

    def test_manual_is_quoted_block_by_block(self, qtbot, library):
        ds, _, _ = library
        panel = make_panel(qtbot, Host(ds), FakeDocent({"lang": manual}))
        panel.ask("lang")
        text = panel.txtAnswer.toPlainText()
        assert "en: user_guide/prefs" in text
        assert "Open <Preferences> & pick a language." in text
        assert "    1. First step" in text
        assert "Note: Restart to apply." in text
        assert "    python main.py --lang ko" in text
        assert panel.lstOptions.isVisible()
        assert panel.lstOptions.item(0).text() == "Related section"
        assert not panel.btnOpenObject.isVisible()

    def test_clarify_offers_choices(self, qtbot, library):
        ds, _, b = library
        docent = FakeDocent(
            {
                "huh": clarify,
                "missing_not_estimated": lambda s: answer_about(f"local:{b.id}", s),
                "user_guide/prefs": manual,
            }
        )
        panel = make_panel(qtbot, Host(ds), docent)
        panel.ask("huh")
        assert panel.txtAnswer.toPlainText() == "Which one did you mean?"
        assert [panel.lstOptions.item(i).text() for i in range(panel.lstOptions.count())] == [
            "Missing landmarks",
            "The preferences section",
            "Something else",
        ]
        panel.on_option_clicked(panel.lstOptions.item(2))
        assert panel.txtAnswer.toPlainText() == "Then ask it in other words."
        assert panel.lstOptions.count() == 3  # still there to pick another
        panel.on_option_clicked(panel.lstOptions.item(1))
        assert docent.calls[-1][:2] == ("section", "user_guide/prefs")
        assert "pick a language" in panel.txtAnswer.toPlainText()
        panel.ask("huh")
        panel.on_option_clicked(panel.lstOptions.item(0))
        assert docent.calls[-1][:2] == ("topic", "missing_not_estimated")
        assert panel.btnOpenObject.isVisible()

    def test_unknown_offers_the_manual(self, qtbot, library, monkeypatch):
        ds, _, _ = library
        panel = make_panel(qtbot, Host(ds, "ko"), FakeDocent({"weather": unknown}))
        panel.ask("weather")
        assert panel.txtAnswer.toPlainText() == "No answer for that."
        assert panel.btnOpenManual.isVisible()
        assert not panel.btnOpenObject.isVisible()
        opened = []
        monkeypatch.setattr("components.widgets.docent_panel.QDesktopServices.openUrl", lambda url: opened.append(url))
        panel.on_open_manual()
        assert opened[0].toString() == "https://jikhanjung.github.io/Modan2/ko/index.html"

    def test_names_are_shown_as_typed(self, qtbot, library):
        """No rich text anywhere a name or the manual can reach."""
        ds, _, b = library
        docent = FakeDocent(
            {
                "why": lambda s: Answer(
                    "clarify",
                    "Pick one",
                    options=(Option('<i>Option</i> & "more"', text="<b>bold</b>"),),
                    sources=("<s>id</s>",),
                    dataset_ref=s["dataset_ref"],
                    revision=s["revision"],
                )
            }
        )
        panel = make_panel(qtbot, Host(ds), docent)
        panel.ask("why")
        assert panel.lstOptions.item(0).text() == '<i>Option</i> & "more"'
        assert "<s>id</s>" in panel.lblSources.text()
        panel.on_option_clicked(panel.lstOptions.item(0))
        assert panel.txtAnswer.toPlainText() == "<b>bold</b>"


# --------------------------------------------------------------------------- #
# Opening the object an answer is about
# --------------------------------------------------------------------------- #


class TestOpenObject:
    def _asked(self, qtbot, library, target=None):
        ds, _, b = library
        host = Host(ds)
        target = target or b
        panel = make_panel(qtbot, host, FakeDocent({"why": lambda s: answer_about(f"local:{target.id}", s)}))
        panel.ask("why")
        return host, panel

    def test_opens_while_nothing_changed(self, qtbot, library):
        host, panel = self._asked(qtbot, library)
        assert panel.on_open_object() is True
        assert host.opened == [library[2].id]

    def test_does_not_open_after_an_edit(self, qtbot, library):
        host, panel = self._asked(qtbot, library)
        library[2].object_desc = "edited"
        library[2].save()
        assert panel.on_open_object() is False
        assert host.opened == []
        assert "changed" in panel.lblStatus.text()

    def test_does_not_open_after_the_dataset_changes(self, qtbot, library):
        host, panel = self._asked(qtbot, library)
        host.dataset = MdModel.MdDataset.create(dataset_name="other", dimension=2)
        assert panel.on_open_object() is False
        assert host.opened == []

    def test_does_not_open_a_deleted_object(self, qtbot, library):
        """Deleting moves the revision too, so this is reported as a change."""
        host, panel = self._asked(qtbot, library)
        library[2].delete_instance()
        assert panel.on_open_object() is False
        assert host.opened == []

    def test_a_missing_object_is_not_opened_even_at_the_same_revision(self, qtbot, library):
        ds, _, _ = library
        host = Host(ds)
        panel = make_panel(qtbot, host, FakeDocent({"why": lambda s: answer_about("local:9999", s)}))
        panel.ask("why")
        assert "(object no longer exists)" in panel.txtAnswer.toPlainText()
        assert panel.on_open_object() is False
        assert host.opened == []
        assert "no longer exists" in panel.lblStatus.text()


# --------------------------------------------------------------------------- #
# Korean and English
# --------------------------------------------------------------------------- #


class TestLanguage:
    def test_english(self, qtbot, db):
        panel = make_panel(qtbot, Host(), FakeDocent({}))
        assert panel.windowTitle() == "Ask a Question"
        assert panel.btnAsk.text() == "Ask"
        assert panel.btnOpenObject.text() == "Open Object"

    def test_korean(self, qtbot, db):
        import os

        translator = QTranslator()
        qm = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "translations", "Modan2_ko.qm")
        assert translator.load(qm)
        app = QApplication.instance()
        app.installTranslator(translator)
        try:
            panel = make_panel(qtbot, Host(lang="ko"), FakeDocent({}))
            assert panel.windowTitle() == "질문하기"
            assert panel.btnAsk.text() == "질문"
            assert panel.btnOpenObject.text() == "개체 열기"
            assert panel.btnOpenManual.text() == "매뉴얼 열기"
        finally:
            app.removeTranslator(translator)
        panel.update_language()
        assert panel.btnOpenObject.text() == "Open Object"

    def test_the_state_carries_the_language(self, qtbot, db):
        docent = FakeDocent({"q": unknown})
        panel = make_panel(qtbot, Host(lang="ko"), docent)
        panel.ask("q")
        assert docent.calls[-1][2]["ui_lang"] == "ko"


# --------------------------------------------------------------------------- #
# The real engine, where this machine has it
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not MdDocent.available(), reason="AppDocent or its bundle is not installed here")
def test_real_engine_answers_a_recorded_diagnostic(qtbot, library, monkeypatch):
    import MdHelpers
    import ModanController

    monkeypatch.setattr(MdHelpers, "show_warning", lambda *a: None)
    ds, a, b = library
    for i in range(3):
        MdModel.MdObject.create(dataset=ds, object_name=f"C{i}", landmark_str="0\t0\n1\t1")
    assert ModanController.ModanController().validate_dataset_for_analysis(ds) is False
    host = Host(ds, "ko")
    panel = DocentPanel(None, get_state=host.state, name_of=host.name_of, open_object=host.open_object)
    qtbot.addWidget(panel)
    panel.start_loading()
    qtbot.waitUntil(lambda: panel.docent is not None or panel.load_error is not None, timeout=10000)
    assert panel.load_error is None
    panel.ask("빠진 랜드마크가 왜 자동으로 안 채워져?")
    assert panel.answer.kind == "answer"
    assert b.object_name in panel.txtAnswer.toPlainText()
    assert panel.on_open_object() is True
    assert host.opened == [b.id]
