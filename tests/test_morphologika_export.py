"""A Morphologika export reads back with what it was given.

``[images]`` and ``[pixelspermm]`` hold one line per individual, matched to
``[names]`` by position. An object without an image (or without a scale) used
to reset the section written so far to a blank line, so the header and the
earlier entries vanished and the later ones fell under the previous section.
"""

import os

import pytest
from peewee import SqliteDatabase
from PyQt5.QtWidgets import QFileDialog

import MdModel as mm
import MdUtils as mu
from components.formats.morphologika import Morphologika
from dialogs.export_dialog import ExportDatasetDialog

MODELS = [mm.MdDataset, mm.MdObject, mm.MdImage, mm.MdThreeDModel, mm.MdAnalysis]


@pytest.fixture
def storage(tmp_path, monkeypatch):
    directory = str(tmp_path / "storage")
    os.makedirs(directory)
    monkeypatch.setattr(mu, "get_storage_directory", lambda: directory)
    return directory


@pytest.fixture
def dataset(bound_database, tmp_path, storage):
    bound_database(SqliteDatabase(str(tmp_path / "test.db"), pragmas={"foreign_keys": 1}), MODELS)
    ds = mm.MdDataset.create(dataset_name="Morpho", dimension=2)
    ds.variablename_list = ["sex"]
    ds.pack_variablename_str()
    ds.edge_list = [[1, 2], [2, 3]]
    ds.pack_wireframe()
    ds.save()
    for i in range(3):
        obj = mm.MdObject(object_name=f"obj{i}", dataset=ds, sequence=i + 1, pixels_per_mm=10.0 + i)
        obj.landmark_str = "\n".join(f"{i + j}.0\t{j}.0" for j in range(3))
        obj.variable_list = ["F" if i % 2 else "M"]
        obj.pack_variable()
        obj.save()
    return ds


def _attach_image(obj, tmp_path):
    from PIL import Image

    source = tmp_path / f"{obj.object_name}_source.png"
    Image.new("RGB", (20, 10), (0, 0, 0)).save(str(source))
    image = mm.MdImage()
    image.object = obj
    image.add_file(str(source))
    image.save()


def _export(qtbot, dataset, monkeypatch, tmp_path):
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    out = out_dir / "morpho.txt"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), ""))
    dlg = ExportDatasetDialog(None)
    qtbot.addWidget(dlg)
    dlg.set_dataset(dataset)
    dlg.rbMorphologika.setChecked(True)
    dlg.rbNone.setChecked(True)
    dlg.export_dataset()
    return out


def _objects(dataset):
    return list(dataset.object_list.order_by(mm.MdObject.sequence))


def test_every_image_and_scale_reads_back(qtbot, dataset, monkeypatch, tmp_path):
    for obj in _objects(dataset):
        _attach_image(obj, tmp_path)
    out = _export(qtbot, dataset, monkeypatch, tmp_path)

    data = Morphologika(str(out), "copy")
    assert data.object_images == {"obj0": "obj0.png", "obj1": "obj1.png", "obj2": "obj2.png"}
    assert [float(v) for v in data.ppmm_list] == [10.0, 11.0, 12.0]
    assert all((out.parent / f"obj{i}.png").exists() for i in range(3))


def test_an_object_without_an_image_leaves_the_images_out(qtbot, dataset, monkeypatch, tmp_path):
    """The first object has none: its reset used to leave the other two image
    names with no header, under [wireframe], which the reader then failed on."""
    _, second, third = _objects(dataset)
    _attach_image(second, tmp_path)
    _attach_image(third, tmp_path)
    out = _export(qtbot, dataset, monkeypatch, tmp_path)

    text = out.read_text()
    assert "[images]" not in text
    assert ".png" not in text
    data = Morphologika(str(out), "copy")
    assert data.object_images == {}
    assert data.edge_list == [[1, 2], [2, 3]]
    # The scales are complete, so they are still written, under their own header.
    assert [float(v) for v in data.ppmm_list] == [10.0, 11.0, 12.0]


def test_an_object_without_a_scale_leaves_the_scales_out(qtbot, dataset, monkeypatch, tmp_path):
    """The first object has none: the other two scales used to land, without a
    header, under the previous section."""
    first = _objects(dataset)[0]
    first.pixels_per_mm = None
    first.save()
    out = _export(qtbot, dataset, monkeypatch, tmp_path)

    text = out.read_text()
    assert "[pixelspermm]" not in text
    assert "11.0" not in text
    data = Morphologika(str(out), "copy")
    assert data.ppmm_list == []
    assert data.edge_list == [[1, 2], [2, 3]]


def test_names_variables_and_wireframe_read_back(qtbot, dataset, monkeypatch, tmp_path):
    out = _export(qtbot, dataset, monkeypatch, tmp_path)
    data = Morphologika(str(out), "copy")
    assert data.object_name_list == ["obj0", "obj1", "obj2"]
    assert data.variablename_list == ["sex"]
    assert data.edge_list == [[1, 2], [2, 3]]
