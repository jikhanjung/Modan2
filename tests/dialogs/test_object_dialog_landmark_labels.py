"""The object dialog's landmark table: the (i) name editor, the row-label
choice beside it, and each row's name/description tooltip."""

from unittest.mock import patch

import pytest
from PyQt5.QtWidgets import QPushButton

import MdModel
from dialogs.landmark_name_dialog import LandmarkNameDialog
from dialogs.object_dialog import ObjectDialog

NAMES = [
    {"name": "CR1", "desc": "Anterior tip of the cranidium"},
    {"name": "", "desc": "Unnamed, but described"},
    {"name": "G<1>", "desc": ""},
]


@pytest.fixture
def dialog(qtbot, mock_database):
    dataset = MdModel.MdDataset.create(dataset_name="DS", dataset_desc="", dimension=2, landmark_count=4)
    dataset.set_landmark_names(NAMES)
    dataset.save()
    obj = MdModel.MdObject.create(dataset=dataset, object_name="A", sequence=1, landmark_str="1\t2\n3\t4\n5\t6\n7\t8")
    dialog = ObjectDialog(parent=None)
    qtbot.addWidget(dialog)
    dialog.set_dataset(dataset)
    dialog.set_object(obj)
    return dialog


def _row_labels(dialog):
    table = dialog.edtLandmarkStr
    return [table.verticalHeaderItem(row).text() for row in range(table.rowCount())]


def _row_tooltips(dialog, row):
    """The tooltip of the row's header and of each of its cells."""
    table = dialog.edtLandmarkStr
    cells = [table.item(row, col).toolTip() for col in range(table.columnCount())]
    return [table.verticalHeaderItem(row).toolTip(), *cells]


def _show_by(dialog, mode):
    dialog.comboLandmarkLabel.setCurrentIndex(dialog.comboLandmarkLabel.findData(mode))


def test_rows_are_labelled_by_index_by_default(dialog):
    assert dialog.comboLandmarkLabel.currentData() == "index"
    assert _row_labels(dialog) == ["1", "2", "3", "4"]


def test_rows_can_be_labelled_by_name(dialog):
    _show_by(dialog, "name")
    # An unnamed landmark keeps its index.
    assert _row_labels(dialog) == ["CR1", "2", "G<1>", "4"]

    _show_by(dialog, "index")
    assert _row_labels(dialog) == ["1", "2", "3", "4"]


def test_every_cell_of_a_row_shows_its_name_and_description(dialog):
    assert set(_row_tooltips(dialog, 0)) == {"<b>CR1</b><br>Anterior tip of the cranidium"}
    assert set(_row_tooltips(dialog, 1)) == {"Unnamed, but described"}
    # Names are text, not markup.
    assert set(_row_tooltips(dialog, 2)) == {"<b>G&lt;1&gt;</b>"}
    # Neither: no tooltip at all.
    assert set(_row_tooltips(dialog, 3)) == {""}


def test_labels_and_tooltips_follow_the_landmarks(dialog):
    _show_by(dialog, "name")
    dialog.add_landmark(9, 10)

    assert _row_labels(dialog) == ["CR1", "2", "G<1>", "4", "5"]
    assert set(_row_tooltips(dialog, 0)) == {"<b>CR1</b><br>Anterior tip of the cranidium"}


def test_a_rejected_cell_edit_keeps_the_tooltip(dialog):
    """The rejected cell is replaced by a new item, which starts without one."""
    with patch("dialogs.object_dialog.QToolTip.showText"):
        dialog.edtLandmarkStr.item(0, 0).setText("not a number")

    assert dialog.edtLandmarkStr.item(0, 0).text() == "1.0"
    assert set(_row_tooltips(dialog, 0)) == {"<b>CR1</b><br>Anterior tip of the cranidium"}


def test_setting_labels_does_not_trip_the_cell_validator(dialog):
    with patch.object(dialog, "_reject_landmark_edit") as reject:
        _show_by(dialog, "name")
        _show_by(dialog, "index")

    assert not reject.called
    assert dialog.landmark_list[0] == [1.0, 2.0]


def test_info_button_opens_the_name_editor_and_relabels(dialog):
    def edit_and_save(editor):
        editor.table.item(3, 1).setText("LM4")
        editor.table.item(3, 2).setText("Fourth")
        editor.accept_names()
        return editor.result()

    _show_by(dialog, "name")
    with patch.object(LandmarkNameDialog, "exec_", edit_and_save):
        dialog.btnLandmarkInfo.click()

    assert dialog.dataset.get_landmark_names()[3] == {"name": "LM4", "desc": "Fourth"}
    assert _row_labels(dialog) == ["CR1", "2", "G<1>", "LM4"]
    assert set(_row_tooltips(dialog, 3)) == {"<b>LM4</b><br>Fourth"}


def test_cancelling_the_name_editor_changes_nothing(dialog):
    with patch.object(LandmarkNameDialog, "exec_", return_value=0):
        dialog.btnLandmarkInfo.click()

    assert dialog.dataset.get_landmark_names() == NAMES
    assert _row_labels(dialog) == ["1", "2", "3", "4"]


def test_the_landmark_names_button_is_gone(dialog):
    buttons = [button.text() for button in dialog.findChildren(QPushButton)]
    assert "Landmark Names" not in buttons
    assert not hasattr(dialog, "btnEditLandmarkNames")
