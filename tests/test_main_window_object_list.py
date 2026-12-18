"""The main window's object list after the dataset tree is rebuilt.

``load_dataset`` clears the tree, which drops its selection without a selection
signal: ``selected_dataset`` became None while the object list went on showing
the old objects. After Add Object -> Save the new object was missing from the
list, and double-clicking any object in it failed with "'NoneType' object has
no attribute 'variablename_list'" until another dataset was selected and back.
"""

from unittest.mock import Mock, patch

import pytest
from PyQt5.QtCore import QPoint
from PyQt5.QtWidgets import QMessageBox

import MdModel
from dialogs.object_dialog import ObjectDialog


@pytest.fixture
def dataset(mock_database):
    dataset = MdModel.MdDataset.create(dataset_name="DS", dataset_desc="", dimension=2, landmark_count=2)
    for i in range(2):
        MdModel.MdObject.create(dataset=dataset, object_name=f"Old {i + 1}", sequence=i + 1)
    return dataset


@pytest.fixture
def window(main_window, dataset):
    main_window.load_dataset()
    main_window.select_dataset(dataset)
    assert main_window.selected_dataset == dataset
    return main_window


@pytest.fixture
def error_box():
    """guard_slot reports a failed slot here."""
    with patch("MdHelpers.QMessageBox.critical") as critical:
        yield critical


def _listed_names(window):
    return [row[2]["value"] for row in window.object_model._data]


def _tree_selection(window):
    rows = window.treeView.selectionModel().selectedRows()
    return [window.dataset_model.itemFromIndex(index).data() for index in rows]


def _user(edit):
    """Stand in for the user at a modal ObjectDialog: ``edit(dialog)``, then
    report how it was closed, as exec_ would."""

    def exec_(dialog):
        edit(dialog)
        return dialog.result()

    return patch.object(ObjectDialog, "exec_", exec_)


def _rename_and_save(name):
    def edit(dialog):
        dialog.edtObjectName.setText(name)
        dialog.Okay()

    return edit


def _shows_the_dataset(window, dataset):
    assert window.selected_dataset == dataset
    assert _tree_selection(window) == [dataset]
    assert len(window.object_model._data) == dataset.object_list.count()


def test_a_saved_new_object_is_listed_and_selected(window, dataset):
    with _user(_rename_and_save("New one")):
        window.on_action_new_object_triggered()

    _shows_the_dataset(window, dataset)
    assert "New one" in _listed_names(window)
    assert window.selected_object.object_name == "New one"


def test_an_object_opens_after_adding_one(window, dataset, error_box):
    """The reported sequence: Add Object, Save, then double-click in the list."""
    with _user(_rename_and_save("New one")):
        window.on_action_new_object_triggered()

    opened = []
    window.select_object_in_table(MdModel.MdObject.get(object_name="Old 1").id)
    with _user(lambda dialog: opened.append(dialog.dataset)):
        window.on_tableView_doubleClicked()

    assert not error_box.called
    assert opened == [dataset]


@pytest.mark.parametrize("leave", ["reject", "close"])
def test_a_cancelled_new_object_is_not_stored(window, dataset, leave):
    with _user(lambda dialog: getattr(dialog, leave)()):
        window.on_action_new_object_triggered()

    assert dataset.object_list.count() == 2
    _shows_the_dataset(window, dataset)


def test_a_deleted_new_object_is_not_stored(window, dataset):
    def delete(dialog):
        with patch("dialogs.object_dialog.QMessageBox.question", return_value=QMessageBox.Yes):
            dialog.Delete()

    with _user(delete):
        window.on_action_new_object_triggered()

    assert dataset.object_list.count() == 2
    _shows_the_dataset(window, dataset)


def test_new_object_dialog_cannot_step_to_other_objects(window):
    """Previous/Next walk the main window's list, which it is not given."""
    seen = []
    with _user(lambda dialog: seen.append((dialog.btnPrevious.isEnabled(), dialog.btnNext.isEnabled()))):
        window.on_action_new_object_triggered()

    assert seen == [(False, False)]


def _reload_from_the_tree_menu(window):
    def choose_reload(menu, *args):
        next(action for action in menu.actions() if action.text() == "Reload").trigger()

    with patch("Modan2.QMenu.exec_", choose_reload):
        window.open_treeview_menu(QPoint(0, 0))


@pytest.mark.parametrize(
    "rebuild",
    [
        lambda window, obj: window.on_object_added(obj),
        lambda window, obj: window.on_object_updated(obj),
        lambda window, obj: window.on_dataset_updated(obj.dataset),
        lambda window, obj: window.on_analysis_completed(Mock()),
        lambda window, obj: _reload_from_the_tree_menu(window),
    ],
    ids=["object-added", "object-updated", "dataset-updated", "analysis-completed", "reload-menu"],
)
def test_rebuilding_the_tree_keeps_the_dataset_and_its_list(window, dataset, rebuild):
    obj = MdModel.MdObject.create(dataset=dataset, object_name="Added elsewhere", sequence=3)

    rebuild(window, obj)

    _shows_the_dataset(window, dataset)
    assert "Added elsewhere" in _listed_names(window)


def test_importing_keeps_the_dataset_and_its_list(window, dataset):
    with patch("Modan2.ImportDatasetDialog") as import_dialog:
        # The real dialog rebuilds the tree itself once the import is done.
        import_dialog.return_value.exec_.side_effect = window.load_dataset
        window.on_action_import_dataset_triggered()

    _shows_the_dataset(window, dataset)


def _edit_in_the_table(window, name):
    """A name typed into the list and not yet saved with Save Changes."""
    window.object_model._data[0][2] = {"value": name, "changed": True}
    window.data_changed = True


def test_unsaved_table_edits_kept_when_asked_survive_a_rebuild(window, dataset, error_box):
    _edit_in_the_table(window, "Typed in the table")

    with _user(_rename_and_save("New one")), patch("Modan2.QMessageBox.warning", return_value=QMessageBox.Cancel):
        window.on_action_new_object_triggered()

    assert "Typed in the table" in _listed_names(window)
    # The list has outlived the tree's selection, and still opens its objects.
    window.select_object_in_table(MdModel.MdObject.get(object_name="Old 2").id)
    opened = []
    with _user(lambda dialog: opened.append(dialog.dataset)):
        window.on_tableView_doubleClicked()
    assert not error_box.called
    assert opened == [dataset]


def test_unsaved_table_edits_discarded_when_asked_give_way_to_the_new_list(window, dataset):
    _edit_in_the_table(window, "Typed in the table")

    with _user(_rename_and_save("New one")), patch("Modan2.QMessageBox.warning", return_value=QMessageBox.No):
        window.on_action_new_object_triggered()

    _shows_the_dataset(window, dataset)
    assert "New one" in _listed_names(window)
    assert "Typed in the table" not in _listed_names(window)


def test_rebuilding_after_the_dataset_is_gone_empties_the_list(window, dataset):
    dataset.delete_instance(recursive=True)

    window.reload_dataset_tree()

    assert window.selected_dataset is None
    assert window.object_model._data == []


def test_an_object_opens_with_its_own_dataset(window, dataset, error_box):
    """Even if the list has outlived the tree's selection."""
    window.select_object_in_table(MdModel.MdObject.get(object_name="Old 1").id)
    window.selected_dataset = None

    opened = []
    with _user(lambda dialog: opened.append(dialog.dataset)):
        window.on_tableView_doubleClicked()

    assert not error_box.called
    assert opened == [dataset]


def test_saving_an_edit_updates_its_row(window):
    obj = MdModel.MdObject.get(object_name="Old 1")
    window.select_object_in_table(obj.id)

    def edit(dialog):
        dialog.edtSequence.setText("7")
        dialog.edtObjectName.setText("Renamed")
        dialog.Okay()

    with _user(edit):
        window.on_tableView_doubleClicked()

    row = next(r for r in window.object_model._data if int(r[0]["value"]) == obj.id)
    assert (row[1]["value"], row[2]["value"]) == (7, "Renamed")


def test_saving_an_edit_keeps_an_unsaved_table_edit(window):
    obj = MdModel.MdObject.get(object_name="Old 1")
    window.select_object_in_table(obj.id)
    row = next(r for r in window.object_model._data if int(r[0]["value"]) == obj.id)
    row[2] = {"value": "Typed in the table", "changed": True}

    with _user(lambda dialog: dialog.Okay()):
        window.on_tableView_doubleClicked()

    assert row[2]["value"] == "Typed in the table"


def test_deleting_an_analysis_shows_its_dataset(window, dataset):
    analysis = MdModel.MdAnalysis.create(analysis_name="A", dataset=dataset, superimposition_method="Procrustes")
    window.load_dataset()
    root = window.dataset_model.invisibleRootItem()
    analysis_item = root.child(0, 0).child(0, 0)
    assert analysis_item.data() == analysis
    window.treeView.setCurrentIndex(analysis_item.index())

    with patch("Modan2.QMessageBox.warning", return_value=QMessageBox.Yes):
        window.on_action_delete_analysis_triggered()

    assert MdModel.MdAnalysis.select().count() == 0
    _shows_the_dataset(window, dataset)
    assert window.hsplitter.widget(1) is window.dataset_view
