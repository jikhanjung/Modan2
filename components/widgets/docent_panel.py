"""The question panel: ask the offline help (AppDocent) about Modan2.

A dock widget opened from Help > Ask a Question. It shows the four kinds of
answer the engine gives (AppDocent's ``docs/state-format.md``):

- ``answer``: a reviewed answer, rendered with object names filled in, with a
  button for each action the app can take (here, opening the object).
- ``manual``: a section of the manual, quoted block by block as it is.
- ``clarify``: a question back, with options to pick from.
- ``unknown``: nothing to go on; offers the manual instead.

Everything from the bundle or the database -- object names included -- is put
on screen as plain text, so a name such as ``<b>A&B</b>`` shows as typed.

The panel knows nothing about the main window: it is given a function for the
current state, one that turns an object reference into its name, and one that
opens an object. That keeps it testable without the engine or the window.

Questions are not logged or saved anywhere.
"""

import logging

from PyQt5.QtCore import QT_TRANSLATE_NOOP, Qt, QThread, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import MdDiagnostics
import MdDocent

logger = logging.getLogger(__name__)

MANUAL_URL = "https://jikhanjung.github.io/Modan2/{lang}/index.html"

# Admonition kinds (docutils tag names) the manual uses, and how to label them.
_NOTE = QT_TRANSLATE_NOOP("DocentPanel", "Note")
_TIP = QT_TRANSLATE_NOOP("DocentPanel", "Tip")
_IMPORTANT = QT_TRANSLATE_NOOP("DocentPanel", "Important")
_WARNING = QT_TRANSLATE_NOOP("DocentPanel", "Warning")
_NOTE_LABELS = {
    "note": _NOTE,
    "hint": _TIP,
    "tip": _TIP,
    "important": _IMPORTANT,
    "attention": _WARNING,
    "caution": _WARNING,
    "danger": _WARNING,
    "error": _WARNING,
    "warning": _WARNING,
}


class BundleLoader(QThread):
    """Load the bundle off the UI thread; report the result by signal."""

    loaded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, load, parent=None):
        super().__init__(parent)
        self._load = load

    def run(self):
        try:
            docent = self._load()
        except Exception as error:  # BundleError, ImportError, OSError, a broken bundle...
            self.failed.emit(str(error) or type(error).__name__)
        else:
            self.loaded.emit(docent)


class DocentPanel(QDockWidget):
    """Dock widget for asking the offline help."""

    def __init__(self, parent=None, *, get_state, name_of, open_object, load=None):
        super().__init__(parent)
        self.setObjectName("DocentPanel")
        self.setFeatures(
            QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable | QDockWidget.DockWidgetClosable
        )
        self._get_state = get_state
        self._name_of = name_of
        self._open_object = open_object
        # Looked up now rather than bound as a default, so it can be replaced.
        self._load = load if load is not None else MdDocent.load_docent
        self._loader = None
        self.docent = None
        self.answer = None
        self.load_error = None

        body = QWidget(self)
        layout = QVBoxLayout(body)

        ask_row = QHBoxLayout()
        self.edtQuestion = QLineEdit()
        self.edtQuestion.returnPressed.connect(self.on_ask)
        self.btnAsk = QPushButton()
        self.btnAsk.clicked.connect(self.on_ask)
        ask_row.addWidget(self.edtQuestion, 1)
        ask_row.addWidget(self.btnAsk)
        layout.addLayout(ask_row)

        self.lblStatus = QLabel()
        self.lblStatus.setTextFormat(Qt.PlainText)
        self.lblStatus.setWordWrap(True)
        layout.addWidget(self.lblStatus)

        self.txtAnswer = QPlainTextEdit()
        self.txtAnswer.setReadOnly(True)
        layout.addWidget(self.txtAnswer, 1)

        self.lblOptions = QLabel()
        self.lblOptions.setTextFormat(Qt.PlainText)
        self.lstOptions = QListWidget()
        self.lstOptions.setWordWrap(True)
        self.lstOptions.setMaximumHeight(140)
        self.lstOptions.itemClicked.connect(self.on_option_clicked)
        layout.addWidget(self.lblOptions)
        layout.addWidget(self.lstOptions)

        self.lblSources = QLabel()
        self.lblSources.setTextFormat(Qt.PlainText)
        self.lblSources.setWordWrap(True)
        self.lblSources.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.lblSources)

        button_row = QHBoxLayout()
        self.btnOpenObject = QPushButton()
        self.btnOpenObject.clicked.connect(self.on_open_object)
        self.btnOpenManual = QPushButton()
        self.btnOpenManual.clicked.connect(self.on_open_manual)
        button_row.addWidget(self.btnOpenObject)
        button_row.addWidget(self.btnOpenManual)
        button_row.addStretch(1)
        layout.addLayout(button_row)

        self.setWidget(body)
        self.update_language()
        self._show_answer(None)
        self._set_ready(False)

    # ------------------------------------------------------------------ loading

    def start_loading(self):
        """Load the bundle in the background, once. Safe to call every time the panel opens."""
        if self.docent is not None or self._loader is not None:
            return
        self.load_error = None
        self.lblStatus.setText(self.tr("Loading help..."))
        self._loader = BundleLoader(self._load, self)
        self._loader.loaded.connect(self._on_loaded)
        self._loader.failed.connect(self._on_load_failed)
        self._loader.start()

    def _on_loaded(self, docent):
        self.docent = docent
        self._loader = None
        self.lblStatus.setText("")
        self._set_ready(True)
        self.edtQuestion.setFocus()

    def _on_load_failed(self, message):
        self._loader = None
        self.load_error = message
        logger.warning("Help bundle could not be loaded: %s", message)
        self.lblStatus.setText(self.tr("Help could not be loaded: {}").format(message))
        self._set_ready(False)

    def stop(self):
        """Wait for a load in progress, so the thread does not outlive the window."""
        if self._loader is not None:
            self._loader.wait(5000)

    def _set_ready(self, ready):
        self.edtQuestion.setEnabled(ready)
        self.btnAsk.setEnabled(ready)

    # ------------------------------------------------------------------ asking

    def ask(self, question):
        """Ask ``question`` about the current state and show the answer."""
        question = (question or "").strip()
        if not question or self.docent is None:
            return
        self._show(lambda state: self.docent.ask(question, state))

    def on_ask(self):
        self.ask(self.edtQuestion.text())

    def on_option_clicked(self, item):
        option = item.data(Qt.UserRole)
        if option is None or self.docent is None:
            return
        if getattr(option, "topic", None):
            self._show(lambda state: self.docent.answer_topic(option.topic, state))
        elif getattr(option, "section", None):
            self._show(lambda state: self.docent.quote_section(option.section, state))
        else:
            # A choice that carries its own explanation: show it, keep the choices.
            self.txtAnswer.setPlainText(option.text or option.label)

    def _show(self, get_answer):
        try:
            answer = get_answer(self._get_state())
        except Exception as error:
            # Not the question: it is never logged.
            logger.warning("Help could not answer: %s", type(error).__name__)
            self.lblStatus.setText(self.tr("Help could not answer: {}").format(error))
            return
        self.lblStatus.setText("")
        self._show_answer(answer)

    # ------------------------------------------------------------------ display

    def _show_answer(self, answer):
        self.answer = answer
        self.lstOptions.clear()
        kind = getattr(answer, "kind", None)
        self.txtAnswer.setPlainText(self.answer_text(answer) if answer is not None else "")

        options = getattr(answer, "options", ()) if answer is not None else ()
        for option in options:
            item = QListWidgetItem(option.label)
            item.setData(Qt.UserRole, option)
            self.lstOptions.addItem(item)
        self.lblOptions.setText(self.tr("See also:") if kind == "manual" else self.tr("Choose one:"))
        self.lblOptions.setVisible(bool(options))
        self.lstOptions.setVisible(bool(options))

        sources = self.source_titles(answer) if answer is not None else []
        self.lblSources.setText(self.tr("From the manual:") + "\n" + "\n".join(sources) if sources else "")
        self.lblSources.setVisible(bool(sources))

        self.btnOpenObject.setVisible(self._object_action(answer) is not None)
        self.btnOpenManual.setVisible(kind == "unknown")

    def answer_text(self, answer):
        """What the answer area shows, as plain text."""
        if answer.kind == "manual":
            lines = [answer.render(self.name_of)]
            if answer.section and self.docent is not None:
                lines.append(self.docent.section_title(answer.section, self.ui_lang()))
            previous = None
            for block in answer.blocks:
                # A blank line between paragraphs; list items and table rows stay together.
                if previous is None or not (
                    (block.depth and previous.depth) or (block.kind == "row" and previous.kind == "row")
                ):
                    lines.append("")
                lines.append(self.block_text(block))
                previous = block
            return "\n".join(lines)
        return answer.render(self.name_of)

    def block_text(self, block):
        """One quoted block, unedited, indented and marked as in the manual."""
        indent = "    " * (block.depth or 0)
        if block.kind == "code":
            return "\n".join(indent + "    " + line for line in block.text.splitlines())
        prefix = f"{block.marker} " if block.marker else ""
        if block.note:
            prefix += self.tr(_NOTE_LABELS.get(block.note, _NOTE)) + ": "
        return indent + prefix + block.text

    def source_titles(self, answer):
        if self.docent is None:
            return []
        titles = []
        for section_id in getattr(answer, "sources", ()) or ():
            try:
                titles.append(self.docent.section_title(section_id, self.ui_lang()))
            except Exception:  # a source the bundle does not have: show the id
                titles.append(section_id)
        return titles

    def name_of(self, ref):
        try:
            name = self._name_of(ref)
        except Exception:
            name = None
        return name if name is not None else self.tr("(object no longer exists)")

    def ui_lang(self):
        try:
            return self._get_state().get("ui_lang") or "en"
        except Exception:
            return "en"

    # ------------------------------------------------------------------ actions

    @staticmethod
    def _object_action(answer):
        for action in getattr(answer, "actions", ()) or ():
            if action.id == MdDocent.ACTION_OPEN_OBJECT:
                return action
        return None

    def on_open_object(self):
        """Open the object the answer is about, if the data is still what it was."""
        action = self._object_action(self.answer)
        if action is None:
            return False
        state = self._get_state()
        if self.answer.dataset_ref != state.get("dataset_ref") or self.answer.revision != state.get("revision"):
            self.lblStatus.setText(self.tr("The data has changed since this answer. Ask again."))
            return False
        object_id = MdDiagnostics.object_id_from_ref(action.ref)
        if object_id is None or self._name_of(action.ref) is None:
            self.lblStatus.setText(self.tr("That object no longer exists. Ask again."))
            return False
        self.lblStatus.setText("")
        self._open_object(object_id)
        return True

    def on_open_manual(self):
        QDesktopServices.openUrl(QUrl(MANUAL_URL.format(lang="ko" if self.ui_lang() == "ko" else "en")))

    # ------------------------------------------------------------------ language

    def update_language(self):
        self.setWindowTitle(self.tr("Ask a Question"))
        self.edtQuestion.setPlaceholderText(self.tr("How do I ...? Why doesn't ...?"))
        self.btnAsk.setText(self.tr("Ask"))
        self.btnOpenObject.setText(self.tr("Open Object"))
        self.btnOpenManual.setText(self.tr("Open Manual"))
        if self.answer is not None:
            self._show_answer(self.answer)
