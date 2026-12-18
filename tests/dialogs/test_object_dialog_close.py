"""Every way out of the object dialog asks about unsaved changes.

Only the Cancel button used to. Esc went straight to ``reject()`` and the
window's X button (and Ctrl+W) to a ``closeEvent`` that accepted at once, so
both closed the dialog and dropped the changes without a word.
"""

from unittest.mock import patch

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QDialog, QMessageBox

import MdModel
from dialogs.object_dialog import ObjectDialog


def _cancel_button(qtbot, dialog):
    dialog.btnCancel.click()


def _escape(qtbot, dialog):
    qtbot.keyClick(dialog, Qt.Key_Escape)


def _window_close(qtbot, dialog):
    # The X button and the Ctrl+W shortcut both arrive as close().
    dialog.close()


WAYS_OUT = pytest.mark.parametrize(
    "leave", [_cancel_button, _escape, _window_close], ids=["cancel-button", "escape", "x-button"]
)


@pytest.fixture
def dialog(qtbot, mock_database):
    dataset = MdModel.MdDataset.create(dataset_name="DS", dataset_desc="", dimension=2, landmark_count=2)
    obj = MdModel.MdObject.create(dataset=dataset, object_name="Before", sequence=1)
    dialog = ObjectDialog(parent=None)
    qtbot.addWidget(dialog)
    dialog.set_dataset(dataset)
    dialog.set_object(obj)
    dialog.show()
    return dialog


def _leave(qtbot, dialog, leave, answer):
    with patch("dialogs.object_dialog.QMessageBox.question", return_value=answer) as question:
        leave(qtbot, dialog)
    return question


def _stored_name(dialog):
    return MdModel.MdObject.get_by_id(dialog.object.id).object_name


@WAYS_OUT
def test_closes_without_asking_when_nothing_changed(qtbot, dialog, leave):
    question = _leave(qtbot, dialog, leave, QMessageBox.Cancel)

    assert not question.called
    assert not dialog.isVisible()


@WAYS_OUT
def test_discard_closes_without_saving(qtbot, dialog, leave):
    dialog.edtObjectName.setText("After")

    question = _leave(qtbot, dialog, leave, QMessageBox.Discard)

    assert question.called
    assert not dialog.isVisible()
    assert dialog.result() == QDialog.Rejected
    assert _stored_name(dialog) == "Before"


@WAYS_OUT
@pytest.mark.parametrize("answer", [QMessageBox.Cancel, QMessageBox.Escape], ids=["cancel", "question-closed"])
def test_choosing_to_stay_keeps_the_dialog_open(qtbot, dialog, leave, answer):
    dialog.edtObjectName.setText("After")

    question = _leave(qtbot, dialog, leave, answer)

    assert question.called
    assert dialog.isVisible()
    assert dialog.edtObjectName.text() == "After"
    assert _stored_name(dialog) == "Before"


@WAYS_OUT
def test_save_saves_and_closes(qtbot, dialog, leave):
    dialog.edtObjectName.setText("After")

    _leave(qtbot, dialog, leave, QMessageBox.Save)

    assert not dialog.isVisible()
    assert dialog.result() == QDialog.Accepted
    assert _stored_name(dialog) == "After"


@WAYS_OUT
def test_a_failed_save_keeps_the_dialog_open(qtbot, dialog, leave):
    dialog.edtObjectName.setText("After")
    dialog.edtSequence.setText("not a number")

    _leave(qtbot, dialog, leave, QMessageBox.Save)

    assert dialog.isVisible()
    assert _stored_name(dialog) == "Before"


def test_declining_to_delete_keeps_the_dialog_open(qtbot, dialog):
    """Answering No used to close the dialog anyway, dropping unsaved changes."""
    dialog.edtObjectName.setText("After")

    with patch("dialogs.object_dialog.QMessageBox.question", return_value=QMessageBox.No):
        dialog.btnDelete.click()

    assert dialog.isVisible()
    assert not dialog.object_deleted
    assert dialog.edtObjectName.text() == "After"
    assert _stored_name(dialog) == "Before"
