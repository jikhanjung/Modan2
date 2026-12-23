"""Starting in Korean, from the command line or from the saved preference.

Two faults kept the UI in English at startup however the language was set:

- ``MdAppSetup._load_translations`` installed a QTranslator held only in a
  local variable. Qt does not own an installed translator, so it was collected
  when the method returned and every ``tr()`` fell back to the source text.
- ``--lang`` defaulted to "en", and the setup let it override the saved
  preference, so a start without the flag was always English (and the window
  then wrote "en" back to the preferences on close).

Each test drives the real startup code with a throwaway preferences file;
nothing here touches the user's own preferences or database.
"""

import gc
import json
import sys
from pathlib import Path

import pytest
from PyQt5.QtCore import QCoreApplication

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import main  # noqa: E402
from MdAppSetup import ApplicationSetup  # noqa: E402


def _file_menu_text():
    return QCoreApplication.translate("ModanMainWindow", "File")


def _start(tmp_path, *, lang=None, saved=None):
    """Run the startup steps that decide the language, as main.py does."""
    config_path = tmp_path / "preferences.json"
    if saved is not None:
        config_path.write_text(json.dumps({"language": saved}), encoding="utf-8")
    setup = ApplicationSetup(config_path=str(config_path), language=lang)
    setup._load_settings()
    setup._load_translations()
    return setup


def _parse(argv, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", *argv])
    return main.parse_arguments()


@pytest.fixture(autouse=True)
def _english_before(qapp):
    """Start every test from an English UI, whatever ran before."""
    current = getattr(qapp, "translator", None)
    if current is not None:
        qapp.removeTranslator(current)
        qapp.translator = None
    assert _file_menu_text() == "File"


class TestKoreanAtStartup:
    def test_the_translation_outlives_the_setup_call(self, tmp_path, qapp):
        _start(tmp_path, lang="ko")
        gc.collect()
        assert _file_menu_text() == "파일"

    def test_the_translator_is_kept_where_preferences_look_for_it(self, tmp_path, qapp):
        _start(tmp_path, lang="ko")
        assert qapp.translator is not None
        assert not qapp.translator.isEmpty()

    def test_from_the_command_line(self, tmp_path, qapp, monkeypatch):
        args = _parse(["--lang", "ko"], monkeypatch)
        setup = _start(tmp_path, lang=args.lang)
        gc.collect()
        assert setup.config["language"] == "ko"
        assert _file_menu_text() == "파일"

    def test_from_the_saved_preference(self, tmp_path, qapp, monkeypatch):
        args = _parse([], monkeypatch)
        setup = _start(tmp_path, lang=args.lang, saved="ko")
        gc.collect()
        assert setup.config["language"] == "ko"
        assert _file_menu_text() == "파일"

    def test_the_command_line_still_wins_over_the_saved_preference(self, tmp_path, qapp, monkeypatch):
        args = _parse(["--lang", "en"], monkeypatch)
        setup = _start(tmp_path, lang=args.lang, saved="ko")
        assert setup.config["language"] == "en"
        assert _file_menu_text() == "File"

    def test_starting_twice_leaves_one_translator(self, tmp_path, qapp):
        first = _start(tmp_path, lang="ko")
        _start(tmp_path, lang="ko")
        assert first is not None
        # Removing the one the app holds must bring English back: no second
        # translator was left installed underneath it.
        qapp.removeTranslator(qapp.translator)
        qapp.translator = None
        assert _file_menu_text() == "File"


class TestEnglishAtStartup:
    def test_no_flag_and_no_preference_is_english(self, tmp_path, qapp, monkeypatch):
        args = _parse([], monkeypatch)
        setup = _start(tmp_path, lang=args.lang)
        assert setup.config["language"] == "en"
        assert getattr(qapp, "translator", None) is None
        assert _file_menu_text() == "File"

    def test_a_new_preferences_file_records_english(self, tmp_path, qapp):
        _start(tmp_path)
        saved = json.loads((tmp_path / "preferences.json").read_text(encoding="utf-8"))
        assert saved["language"] == "en"

    def test_from_the_command_line(self, tmp_path, qapp, monkeypatch):
        args = _parse(["--lang", "en"], monkeypatch)
        _start(tmp_path, lang=args.lang)
        assert _file_menu_text() == "File"

    def test_from_the_saved_preference(self, tmp_path, qapp, monkeypatch):
        args = _parse([], monkeypatch)
        setup = _start(tmp_path, lang=args.lang, saved="en")
        assert setup.config["language"] == "en"
        assert _file_menu_text() == "File"


class TestTheMainWindow:
    """The window built after a Korean start, and switching it back."""

    @pytest.mark.parametrize("how", ["command line", "saved preference"])
    def test_menus_are_korean(self, tmp_path, qapp, monkeypatch, main_window_factory, how):
        if how == "command line":
            setup = _start(tmp_path, lang=_parse(["--lang", "ko"], monkeypatch).lang)
        else:
            setup = _start(tmp_path, lang=_parse([], monkeypatch).lang, saved="ko")
        gc.collect()
        window = main_window_factory({"language": setup.config["language"]})
        assert qapp.language == "ko"
        assert window.file_menu.title() == "파일"

    def test_switching_to_english_in_preferences(self, tmp_path, qapp, monkeypatch, main_window_factory, qtbot):
        from dialogs.preferences_dialog import PreferencesDialog

        setup = _start(tmp_path, lang=_parse([], monkeypatch).lang, saved="ko")
        window = main_window_factory({"language": setup.config["language"]})
        assert window.file_menu.title() == "파일"

        dialog = PreferencesDialog(window)
        qtbot.addWidget(dialog)
        dialog.comboLangIndexChanged(0)
        window.update_language()

        assert qapp.language == "en"
        assert _file_menu_text() == "File"
        assert window.file_menu.title() == "File"

    def test_english_start_builds_english_menus(self, tmp_path, qapp, monkeypatch, main_window_factory):
        setup = _start(tmp_path, lang=_parse([], monkeypatch).lang)
        window = main_window_factory({"language": setup.config["language"]})
        assert qapp.language == "en"
        assert window.file_menu.title() == "File"
