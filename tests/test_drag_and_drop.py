"""Files dragged onto the object dialog and the main window.

The events go to the top-level window, as they do from a file manager, so that Qt
picks the widget. Calling a widget's ``dropEvent`` directly would not show that the
widget never gets the drop, or that another one takes it.
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from PyQt5.QtCore import QMimeData, QPointF, Qt, QUrl
from PyQt5.QtGui import QColor, QDragEnterEvent, QDropEvent, QImage
from PyQt5.QtWidgets import QApplication

import MdModel
import MdUtils as mu
from dialogs.object_dialog import ObjectDialog

OBJ_TEXT = "v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 1 3 4\nf 2 3 4\n"
AREAS = ["treeView", "tableView", "hsplitter", "toolbar", "statusBar"]


@pytest.fixture(autouse=True)
def _storage(mock_database, tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(MdModel.mu, "get_storage_directory", lambda: str(storage))


@pytest.fixture(autouse=True)
def _no_cursor_left_behind():
    yield
    left = QApplication.overrideCursor() is not None
    while QApplication.overrideCursor() is not None:
        QApplication.restoreOverrideCursor()
    assert not left, "the drag left its cursor behind"


def _mime(*paths, text=None):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    if text is not None:
        mime.setText(text)
    return mime


def _drop(window, widget, mime, action=Qt.CopyAction):
    """Drag over ``widget`` and drop there if the drag is accepted; return the drop, or None."""
    position = widget.mapTo(window, widget.rect().center())
    actions = Qt.CopyAction | Qt.MoveAction
    enter = QDragEnterEvent(position, actions, mime, Qt.LeftButton, Qt.NoModifier)
    enter.setDropAction(action)
    QApplication.sendEvent(window.windowHandle(), enter)
    if not enter.isAccepted():
        return None
    drop = QDropEvent(QPointF(position), actions, mime, Qt.LeftButton, Qt.NoModifier)
    drop.setDropAction(action)
    QApplication.sendEvent(window.windowHandle(), drop)
    return drop


def _media_file(directory, dimension, name="specimen"):
    if dimension == 3:
        path = directory / f"{name}.obj"
        path.write_text(OBJ_TEXT)
        return path
    path = directory / f"{name}.PNG"
    image = QImage(60, 40, QImage.Format_RGB32)
    image.fill(QColor("red"))
    assert image.save(str(path), "PNG")
    return path


@pytest.fixture
def dialog(qtbot, request):
    dataset = MdModel.MdDataset.create(dataset_name="DS", dataset_desc="", dimension=request.param)
    dialog = ObjectDialog(parent=None)
    qtbot.addWidget(dialog)
    dialog.set_dataset(dataset)
    dialog.set_object(MdModel.MdObject.create(dataset=dataset, object_name="", sequence=1))
    dialog.show()
    qtbot.waitExposed(dialog)
    return dialog


BOTH = pytest.mark.parametrize("dialog", [2, 3], indirect=True, ids=["2d", "3d"])


class TestObjectDialog:
    @BOTH
    @pytest.mark.parametrize("name", ["specimen", "a b 한글", "x#1%20"])
    @pytest.mark.parametrize("text", [None, "{path}", "{url}\r\n"], ids=["urls-only", "path-text", "text-with-newline"])
    def test_a_file_dropped_on_the_viewer_is_loaded(self, dialog, tmp_path, name, text):
        path = _media_file(tmp_path, dialog.dataset.dimension, name)
        if text is not None:
            text = text.format(path=path, url=QUrl.fromLocalFile(str(path)).toString())

        assert _drop(dialog, dialog.object_view, _mime(path, text=text)) is not None

        assert Path(dialog.object_view.fullpath) == path
        assert dialog.edtObjectName.text() == name
        tool = dialog.btnCalibration if dialog.dataset.dimension == 2 else dialog.cbxShowModel
        assert tool.isEnabled()

    @BOTH
    def test_the_button_and_a_drop_do_the_same(self, dialog, tmp_path):
        path = _media_file(tmp_path, dialog.dataset.dimension)
        with patch.object(dialog, "load_media_file") as load:
            _drop(dialog, dialog.object_view, _mime(path))
            with patch("dialogs.object_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
                dialog.btnAddFile_clicked()
        assert [Path(call.args[0]) for call in load.call_args_list] == [path, path]

    @BOTH
    def test_files_it_cannot_take_are_refused(self, dialog, tmp_path):
        dimension = dialog.dataset.dimension
        right, second = (_media_file(tmp_path, dimension, name) for name in ("one", "two"))
        wrong = _media_file(tmp_path, 5 - dimension)
        assert _drop(dialog, dialog.object_view, _mime(wrong)) is None
        assert _drop(dialog, dialog.object_view, _mime(right, second)) is None


@pytest.fixture
def package(tmp_path, sample_dataset):
    path = tmp_path / "exported.zip"
    mu.create_zip_package(sample_dataset.id, str(path))
    return path


@pytest.fixture
def import_dialog():
    with patch("Modan2.ImportDatasetDialog") as dialog_class:
        yield dialog_class


def _opened(import_dialog):
    return [Path(call.args[0]) for call in import_dialog.return_value.open_file2.call_args_list]


class TestMainWindow:
    @pytest.mark.parametrize("selected", [True, False], ids=["dataset-selected", "nothing-selected"])
    @pytest.mark.parametrize("area", AREAS)
    def test_a_package_is_imported_wherever_it_is_dropped(
        self, qtbot, main_window, sample_dataset, package, import_dialog, area, selected
    ):
        main_window.load_dataset()
        if selected:
            main_window.select_dataset(sample_dataset)

        drop = _drop(main_window, getattr(main_window, area), _mime(package))

        assert drop is not None
        assert not import_dialog.called, "opened during the drop, which blocks the file manager"
        qtbot.waitUntil(lambda: import_dialog.return_value.exec_.called)
        assert _opened(import_dialog) == [package]

    @pytest.mark.parametrize("dimension", [2, 3])
    def test_a_package_dropped_on_the_preview_is_imported(
        self, qtbot, main_window, sample_dataset, package, import_dialog, dimension
    ):
        main_window.load_dataset()
        main_window.select_dataset(sample_dataset)
        viewer = main_window.object_view_2d if dimension == 2 else main_window.object_view_3d
        main_window.object_view_2d.setVisible(dimension == 2)
        main_window.object_view_3d.setVisible(dimension == 3)
        parent = viewer.parentWidget()
        while parent is not main_window:
            parent.show()
            parent = parent.parentWidget()
        qtbot.waitUntil(lambda: viewer.isVisible() and viewer.width() > 20 and viewer.height() > 20)

        assert _drop(main_window, viewer, _mime(package)) is not None
        qtbot.waitUntil(lambda: import_dialog.return_value.exec_.called)

    def test_the_dataset_is_added(self, qtbot, main_window, sample_dataset, package):
        def click_import(dialog):
            dialog.import_file()

        with (
            patch("dialogs.import_dialog.QMessageBox"),
            patch("Modan2.ImportDatasetDialog.exec_", click_import),
        ):
            _drop(main_window, main_window.toolbar, _mime(package))
            qtbot.waitUntil(lambda: MdModel.MdDataset.select().count() == 2)

        added = MdModel.MdDataset.select().order_by(MdModel.MdDataset.id.desc()).get()
        assert added.dataset_name == f"{sample_dataset.dataset_name} (1)"
        assert added.object_list.count() == sample_dataset.object_list.count()

    def test_several_packages_are_imported_one_by_one(self, qtbot, main_window, package, import_dialog):
        second = package.with_name("second.zip")
        second.write_bytes(package.read_bytes())
        _drop(main_window, main_window.toolbar, _mime(package, second))
        qtbot.waitUntil(lambda: len(_opened(import_dialog)) == 2)
        assert _opened(import_dialog) == [package, second]

    def test_another_zip_file_is_explained(self, qtbot, main_window, tmp_path, import_dialog):
        other = tmp_path / "photos.zip"
        other.write_bytes(b"not a zip file at all")
        with patch("Modan2.QMessageBox.warning") as warning:
            _drop(main_window, main_window.toolbar, _mime(other))
            qtbot.waitUntil(lambda: warning.called)
        assert "photos.zip" in warning.call_args.args[2]
        assert not import_dialog.called

    def test_other_files_are_refused_outside_the_tree_and_the_table(self, main_window, tmp_path):
        assert _drop(main_window, main_window.toolbar, _mime(_media_file(tmp_path, 2))) is None

    def test_nothing_is_imported_behind_an_open_dialog(self, main_window, package):
        with patch("Modan2.QApplication.activeModalWidget", return_value=object()):
            assert _drop(main_window, main_window.toolbar, _mime(package)) is None

    @pytest.mark.parametrize("area", ["treeView", "tableView", "toolbar"])
    def test_a_dropped_package_is_never_taken_as_moved(self, qtbot, main_window, package, import_dialog, area):
        """A file manager may delete a file whose move was accepted."""
        drop = _drop(main_window, getattr(main_window, area), _mime(package), action=Qt.MoveAction)
        assert drop.dropAction() == Qt.CopyAction
        qtbot.waitUntil(lambda: import_dialog.return_value.exec_.called)

    def test_images_dropped_on_the_table_still_become_objects(self, main_window, sample_dataset, tmp_path):
        main_window.load_dataset()
        main_window.select_dataset(sample_dataset)
        _drop(main_window, main_window.tableView, _mime(*(_media_file(tmp_path, 2, name) for name in ("p", "q#1"))))
        names = [obj.object_name for obj in sample_dataset.object_list]
        assert names[-2:] == ["p", "q#1"]

    def test_landmark_files_dropped_on_the_tree_still_open_the_import_dialog(
        self, qtbot, main_window, tmp_path, import_dialog
    ):
        tps = tmp_path / "landmarks.tps"
        tps.write_text("LM=1\n1 2\nID=a\n")
        _drop(main_window, main_window.treeView, _mime(tps))
        qtbot.waitUntil(lambda: import_dialog.return_value.exec_.called)
        assert _opened(import_dialog) == [tps]

    def test_dragging_a_dataset_out_of_the_tree_restores_the_cursor(self, main_window):
        event = Mock()
        event.source.return_value = main_window.treeView
        main_window.treeView_drag_enter_event(event)
        assert QApplication.overrideCursor() is not None
        main_window.treeView_drag_leave_event(event)
        assert QApplication.overrideCursor() is None


class TestDroppedFilePaths:
    def test_a_network_folder_keeps_its_server(self):
        mime = QMimeData()
        mime.setUrls([QUrl("file://server/share/a.png")])
        assert mu.dropped_file_paths(mime) == ["//server/share/a.png"]

    def test_text_is_read_when_there_are_no_urls(self, tmp_path):
        paths = [tmp_path / "a.png", tmp_path / "b.png"]
        mime = QMimeData()
        mime.setText("".join(QUrl.fromLocalFile(str(path)).toString() + "\r\n" for path in paths))
        assert [Path(path) for path in mu.dropped_file_paths(mime)] == paths

    def test_a_web_address_is_not_a_file(self):
        """An image dragged out of a web browser."""
        mime = QMimeData()
        mime.setUrls([QUrl("https://example.com/a.png")])
        assert mu.dropped_file_paths(mime) == []
