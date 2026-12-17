"""ObjectDialog state after an image / 3D model is loaded into an open dialog.

``set_object`` derives the tool state from what the object has *in the database*.
Loading a file happens later, with nothing saved yet, so each of these paths has
to bring the state up to date itself. They did not, and the Calibration button
stayed disabled for every newly added 2D object.
"""

import os
from unittest.mock import patch

import pytest
from PyQt5.QtCore import QMimeData, QUrl
from PyQt5.QtGui import QColor, QImage

import MdModel
from dialogs.object_dialog import ObjectDialog
from MdConstants import MODE

OBJ_TEXT = "v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 2 4\nf 1 3 4\nf 2 3 4\n"


class _DropEvent:
    """The one thing the viewers read from a QDropEvent."""

    def __init__(self, path):
        self._mime = QMimeData()
        self._mime.setText(QUrl.fromLocalFile(str(path)).toString())

    def mimeData(self):
        return self._mime


@pytest.fixture(autouse=True)
def _storage(mock_database, tmp_path, monkeypatch):
    """Attached files are copied into a throwaway storage directory."""
    storage = tmp_path / "storage"
    storage.mkdir()
    monkeypatch.setattr(MdModel.mu, "get_storage_directory", lambda: str(storage))
    return storage


def _image(path, width=60, height=40, color="red"):
    image = QImage(width, height, QImage.Format_RGB32)
    image.fill(QColor(color))
    assert image.save(str(path))
    return path


def _model(path):
    path.write_text(OBJ_TEXT)
    return path


def _dataset(dimension):
    return MdModel.MdDataset.create(dataset_name="DS", dataset_desc="", dimension=dimension)


def _object(dataset, name="", image=None, model=None, **fields):
    obj = MdModel.MdObject.create(dataset=dataset, object_name=name, sequence=1, **fields)
    if image is not None:
        obj.add_image(str(image)).save()
    if model is not None:
        obj.add_threed_model(str(model)).save()
    return obj


def _dialog(qtbot, dataset, obj):
    dialog = ObjectDialog(parent=None)
    qtbot.addWidget(dialog)
    dialog.set_dataset(dataset)
    dialog.set_object(obj)
    return dialog


def _load_with_button(dialog, path):
    with patch("dialogs.object_dialog.QFileDialog.getOpenFileName", return_value=(str(path), "")):
        dialog.btnAddFile_clicked()


def _load_by_drop(dialog, path):
    dialog.object_view.dropEvent(_DropEvent(path))


LOADERS = pytest.mark.parametrize("load", [_load_with_button, _load_by_drop], ids=["button", "drop"])


def _checked_tool(dialog):
    tools = {
        "landmark": dialog.btnLandmark,
        "wireframe": dialog.btnWireframe,
        "calibration": dialog.btnCalibration,
        "curve": dialog.btnCurve,
    }
    return [name for name, button in tools.items() if button.isChecked()]


@LOADERS
def test_loading_an_image_enables_calibration(qtbot, tmp_path, load):
    dataset = _dataset(2)
    dialog = _dialog(qtbot, dataset, _object(dataset))
    assert not dialog.btnCalibration.isEnabled()

    load(dialog, _image(tmp_path / "a.png"))

    assert dialog.btnCalibration.isEnabled()
    assert dialog.btnLandmark.isEnabled()
    dialog.btnCalibration.click()
    assert dialog.object_view.edit_mode == MODE["CALIBRATION"]


@LOADERS
def test_loading_a_model_enables_the_3d_model_checkbox(qtbot, tmp_path, load):
    dataset = _dataset(3)
    dialog = _dialog(qtbot, dataset, _object(dataset))
    assert not dialog.cbxShowModel.isEnabled()

    load(dialog, _model(tmp_path / "m.obj"))

    assert dialog.object_view.threed_model is not None
    assert dialog.cbxShowModel.isEnabled()
    assert dialog.cbxShowModel.isChecked()
    assert dialog.object_view.show_model is True
    assert not dialog.btnCalibration.isEnabled()  # calibration is 2D only


@LOADERS
def test_loading_an_image_leaves_one_tool_matching_the_viewer_mode(qtbot, tmp_path, load):
    """An uncalibrated object opens in calibration mode; loading moves the viewer
    to landmark mode, so the highlighted tool has to move with it."""
    dataset = _dataset(2)
    dialog = _dialog(qtbot, dataset, _object(dataset, image=_image(tmp_path / "a.png")))
    assert _checked_tool(dialog) == ["calibration"]

    load(dialog, _image(tmp_path / "b.png"))

    assert dialog.object_view.edit_mode == MODE["EDIT_LANDMARK"]
    assert _checked_tool(dialog) == ["landmark"]


def test_switching_objects_leaves_one_tool_matching_the_viewer_mode(qtbot, tmp_path):
    dataset = _dataset(2)
    uncalibrated = _object(dataset, "U", image=_image(tmp_path / "a.png"))
    calibrated = _object(dataset, "C", image=_image(tmp_path / "b.png"), pixels_per_mm=5.0)
    dialog = _dialog(qtbot, dataset, uncalibrated)

    dialog.set_object(calibrated)

    assert dialog.object_view.edit_mode == MODE["EDIT_LANDMARK"]
    assert _checked_tool(dialog) == ["landmark"]


@LOADERS
def test_show_original_goes_away_when_the_image_is_replaced(qtbot, tmp_path, load):
    """The archived original belongs to the image being replaced."""
    dataset = _dataset(2)
    obj = _object(dataset, image=_image(tmp_path / "a.png"))
    with patch.object(MdModel.MdImage, "has_archived_original", return_value=True):
        dialog = _dialog(qtbot, dataset, obj)
        assert not dialog.cbxUseOriginal.isHidden()

        load(dialog, _image(tmp_path / "b.png"))

    assert dialog.cbxUseOriginal.isHidden()
    assert not dialog.cbxUseOriginal.isChecked()


def test_toggling_estimated_keeps_unsaved_work(qtbot, tmp_path):
    """The checkbox is a display option; it must not reload the object."""
    dataset = _dataset(2)
    dialog = _dialog(qtbot, dataset, _object(dataset))
    _load_with_button(dialog, _image(tmp_path / "a.png"))
    dialog.add_landmark(1, 2)
    dialog.edtObjectDesc.setText("typed")

    dialog.cbxShowEstimated.setChecked(False)
    dialog.cbxShowEstimated.setChecked(True)

    assert dialog.landmark_list == [[1.0, 2.0]]
    assert dialog.object_view.landmark_list is dialog.landmark_list
    assert dialog.edtObjectName.text() == "a"
    assert dialog.edtObjectDesc.toPlainText() == "typed"
    assert dialog.object_view.orig_pixmap is not None
    assert dialog.btnCalibration.isEnabled()


def test_previous_objects_image_is_not_attached_to_the_next_one(qtbot, tmp_path):
    dataset = _dataset(2)
    with_image = _object(dataset, "A", image=_image(tmp_path / "a.png"))
    without = _object(dataset, "B")
    dialog = _dialog(qtbot, dataset, with_image)

    dialog.set_object(without)
    dialog.save_object()

    assert MdModel.MdObject.get_by_id(without.id).image.count() == 0


def test_previous_objects_model_is_not_attached_to_the_next_one(qtbot, tmp_path):
    dataset = _dataset(3)
    with_model = _object(dataset, "A", model=_model(tmp_path / "m.obj"))
    without = _object(dataset, "B")
    dialog = _dialog(qtbot, dataset, with_model)

    dialog.set_object(without)
    dialog.save_object()

    assert MdModel.MdObject.get_by_id(without.id).threed_model.count() == 0


@LOADERS
def test_image_replacing_a_lost_file_is_saved(qtbot, tmp_path, load):
    """The object has an image row but its file is gone: the replacement is a
    change, even though the viewer had nothing on screen to replace."""
    dataset = _dataset(2)
    obj = _object(dataset, "A", image=_image(tmp_path / "a.png"))
    os.remove(obj.image[0].get_file_path())
    dialog = _dialog(qtbot, dataset, obj)

    load(dialog, _image(tmp_path / "b.png"))
    dialog.save_object()

    saved = MdModel.MdObject.get_by_id(obj.id).image[0]
    assert saved.original_filename == "b.png"
    assert os.path.exists(saved.get_file_path())
