"""A JSON+ZIP package, and a library backup, keep everything a dataset holds.

The package is Modan2's complete-backup format, and the library backup is made
of packages, so anything left out of one is lost for good on restore. These
tests fill in every field a user can set, send the dataset through a package
and back, and compare. Before schema 1.4 the package lost the landmark names,
the object descriptions, the archived full-resolution originals of large
images, the CVA accuracy of saved analyses, the dataset tree of a backup, and
the dates and original file names.
"""

import datetime
import json
import os
import zipfile

import pytest
from peewee import SqliteDatabase

import MdModel as mm
import MdUtils as mu

MODELS = [mm.MdDataset, mm.MdObject, mm.MdImage, mm.MdThreeDModel, mm.MdAnalysis]

NAMES = [
    {"name": "CR1", "desc": "Anterior tip"},
    {"name": "", "desc": "Unnamed but described"},
    {"name": "GL", "desc": ""},
]
CREATED = datetime.datetime(2025, 3, 4, 5, 6, 7)
MODIFIED = datetime.datetime(2025, 6, 7, 8, 9, 10)


@pytest.fixture
def storage(tmp_path, monkeypatch):
    directory = str(tmp_path / "storage")
    os.makedirs(directory)
    monkeypatch.setattr(mu, "get_storage_directory", lambda: directory)
    return directory


@pytest.fixture
def db(bound_database, tmp_path):
    return bound_database(SqliteDatabase(str(tmp_path / "test.db"), pragmas={"foreign_keys": 1}), MODELS)


def _png(path, size):
    from PIL import Image

    Image.new("RGB", size, (200, 40, 40)).save(str(path))
    os.utime(path, (1700000000, 1700000000))
    return str(path)


@pytest.fixture
def dataset(db, storage, tmp_path):
    ds = mm.MdDataset.create(
        dataset_name="Trilobites",
        dataset_desc="Cambrian",
        dimension=2,
        created_at=CREATED,
        modified_at=MODIFIED,
    )
    ds.variablename_list = ["sex", "site"]
    ds.pack_variablename_str()
    ds.edge_list = [[1, 2], [2, 3]]
    ds.pack_wireframe()
    ds.set_landmark_names(NAMES)
    ds.set_curve_config(mu.build_curve_config(3, [{"n": 4, "name": "Margin", "desc": "Outer edge"}]))
    ds.save()

    obj = mm.MdObject(object_name="Specimen 1", dataset=ds, sequence=1, pixels_per_mm=12.5)
    obj.object_desc = "Holotype.\nSecond line."
    obj.landmark_list = [[1.0, 2.0], [None, None], [5.0, 6.0]]
    obj.pack_landmark()
    obj.variable_list = ["F", "Site A"]
    obj.pack_variable()
    obj.created_at = CREATED
    obj.modified_at = MODIFIED
    obj.save()
    obj.set_curve_raw({"curve1": [[0.0, 0.0], [1.0, 1.0], [2.0, 1.5], [3.0, 1.0]]})
    obj.set_curve_anchors({"curve1": [[0.0, 0.0], [3.0, 1.0]]})
    obj.save()

    # Wider than IMAGE_MAX_DIM, so the stored image is a downscaled working
    # copy and the original is archived beside it.
    source = _png(tmp_path / "big_scan.png", (mm.IMAGE_MAX_DIM + 400, 60))
    image = mm.MdImage()
    image.object = obj
    image.add_file(source)
    image.save()
    assert image.has_archived_original()

    mm.MdObject.create(object_name="Specimen 2", dataset=ds, sequence=2, landmark_str="7.0\t8.0")
    mm.MdAnalysis.create(
        dataset=ds,
        analysis_name="PCA 1",
        superimposition_method="Procrustes",
        cva_accuracy_json=json.dumps({"resubstitution": 0.9, "loo": 0.8}),
    )
    return ds


def _round_trip(ds, tmp_path, **kwargs):
    package = str(tmp_path / "package.zip")
    mu.create_zip_package(ds.id, package, include_files=True, **kwargs)
    return mm.MdDataset.get_by_id(mu.import_dataset_from_zip(package)), package


def _objects(ds):
    return list(ds.object_list.order_by(mm.MdObject.sequence))


class TestDataset:
    def test_landmark_names_survive(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        assert restored.get_landmark_names() == NAMES

    def test_curve_scheme_survives_with_its_name(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        assert restored.get_curve_config() == dataset.get_curve_config()
        assert restored.get_curve_config()[0]["name"] == "Margin"
        assert restored.get_curve_config()[0]["desc"] == "Outer edge"

    def test_settings_survive(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        assert restored.dataset_desc == "Cambrian"
        assert restored.get_variablename_list() == ["sex", "site"]
        assert restored.unpack_wireframe() == dataset.unpack_wireframe()

    def test_dates_survive(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        assert restored.created_at == CREATED
        assert restored.modified_at == MODIFIED


class TestObjects:
    def test_description_survives(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        assert _objects(restored)[0].object_desc == "Holotype.\nSecond line."
        assert _objects(restored)[1].object_desc is None

    def test_curves_survive(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        original, copy = _objects(dataset)[0], _objects(restored)[0]
        assert copy.get_curve_raw() == original.get_curve_raw()
        assert copy.get_curve_anchors() == original.get_curve_anchors()

    def test_landmarks_variables_and_scale_survive(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        copy = _objects(restored)[0]
        copy.unpack_landmark()
        copy.unpack_variable()
        assert copy.landmark_list == [[1.0, 2.0], [None, None], [5.0, 6.0]]
        assert copy.variable_list == ["F", "Site A"]
        assert copy.pixels_per_mm == 12.5
        assert [o.sequence for o in _objects(restored)] == [1, 2]

    def test_dates_survive(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path)
        copy = _objects(restored)[0]
        assert copy.created_at == CREATED
        assert copy.modified_at == MODIFIED


class TestImages:
    def test_archived_original_survives(self, dataset, tmp_path, storage):
        restored, package = _round_trip(dataset, tmp_path)
        source = _objects(dataset)[0].get_image()
        copy = _objects(restored)[0].get_image()
        assert copy.has_archived_original()
        with open(source.get_original_file_path(), "rb") as a, open(copy.get_original_file_path(), "rb") as b:
            assert a.read() == b.read()
        with zipfile.ZipFile(package) as zf:
            assert f"images/originals/{_objects(dataset)[0].id}.png" in zf.namelist()

    def test_working_copy_is_still_the_image(self, dataset, tmp_path):
        """The landmarks are on the working copy, so it must not be swapped for
        the original on the way back in."""
        restored, _ = _round_trip(dataset, tmp_path)
        source = _objects(dataset)[0].get_image()
        copy = _objects(restored)[0].get_image()
        with open(source.get_file_path(), "rb") as a, open(copy.get_file_path(), "rb") as b:
            assert a.read() == b.read()

    def test_record_still_describes_the_file_the_user_added(self, dataset, tmp_path):
        """Name, date, size and checksum are the original's, not the packaged
        working copy's (which import would otherwise read them from)."""
        restored, _ = _round_trip(dataset, tmp_path)
        source = _objects(dataset)[0].get_image()
        copy = _objects(restored)[0].get_image()
        assert copy.original_filename == "big_scan.png"
        assert copy.md5hash == source.md5hash
        assert copy.size == source.size
        assert copy.file_modified == pytest.approx(source.file_modified, abs=1)

    def test_exif_date_survives(self, dataset, tmp_path):
        image = _objects(dataset)[0].get_image()
        image.exifdatetime = "2024:05:06 07:08:09"
        image.save()
        restored, _ = _round_trip(dataset, tmp_path)
        assert str(_objects(restored)[0].get_image().exifdatetime) == "2024:05:06 07:08:09"

    def test_no_original_without_files(self, dataset, tmp_path):
        data = mu.serialize_dataset_to_json(dataset.id, include_files=False)
        assert all(not obj.get("files") for obj in data["objects"])

    def test_size_estimate_counts_the_original(self, dataset):
        image = _objects(dataset)[0].get_image()
        original = image.get_original_file_path()
        size = os.path.getsize(original)
        with_original = mu.estimate_package_size(dataset.id, include_files=True)
        os.remove(original)
        assert with_original - mu.estimate_package_size(dataset.id, include_files=True) >= size

    def test_backup_does_not_report_the_original_missing(self, dataset, tmp_path):
        package = str(tmp_path / "package.zip")
        mu.create_zip_package(dataset.id, package, include_files=True)
        assert mu._missing_from_package(dataset.id, package) == []


class TestAnalyses:
    def test_cva_accuracy_survives_a_backup_package(self, dataset, tmp_path):
        restored, _ = _round_trip(dataset, tmp_path, include_analyses=True)
        analysis = restored.analyses.get()
        assert json.loads(analysis.cva_accuracy_json) == {"resubstitution": 0.9, "loo": 0.8}

    def test_every_analysis_column_is_carried(self):
        """A column added to MdAnalysis must be carried by a backup, or be
        deliberately left out here. cva_accuracy_json was silently dropped."""
        not_carried = {"id", "dataset", "created_at", "modified_at"}
        columns = set(mm.MdAnalysis._meta.fields) - not_carried
        assert columns == set(mu.ANALYSIS_FIELDS)


class TestUntrustedManifest:
    def test_malformed_landmark_names_keep_their_positions(self):
        assert mu._landmark_names_from_manifest(["A", 5, {"name": "B"}, {"desc": 3}]) == [
            {"name": "A", "desc": ""},
            {"name": "", "desc": ""},
            {"name": "B", "desc": ""},
            {"name": "", "desc": "3"},
        ]

    def test_landmark_names_that_are_not_a_list_are_ignored(self):
        assert mu._landmark_names_from_manifest({"name": "A"}) == []
        assert mu._landmark_names_from_manifest(None) == []

    def test_bad_timestamps_are_ignored(self):
        assert mu._timestamp_from_manifest("not a date") is None
        assert mu._timestamp_from_manifest(None) is None

    def test_older_package_imports_without_the_new_keys(self, dataset, tmp_path):
        """A 1.3 package has none of the 1.4 keys; it imports as before."""
        package = str(tmp_path / "package.zip")
        mu.create_zip_package(dataset.id, package, include_files=False)
        with zipfile.ZipFile(package) as zf:
            data = json.loads(zf.read("dataset.json"))
        data["format_version"] = "1.3"
        for key in ("landmark_names", "created_at", "modified_at"):
            del data["dataset"][key]
        for obj in data["objects"]:
            for key in ("description", "created_at", "modified_at"):
                del obj[key]
        old = str(tmp_path / "old.zip")
        with zipfile.ZipFile(old, "w") as zf:
            zf.writestr("dataset.json", json.dumps(data))

        restored = mm.MdDataset.get_by_id(mu.import_dataset_from_zip(old))
        assert restored.get_landmark_names() == []
        assert _objects(restored)[0].object_desc is None
        assert restored.get_curve_config() == dataset.get_curve_config()


class TestLibraryBackupTree:
    def test_nested_datasets_are_nested_again(self, dataset, tmp_path):
        child = mm.MdDataset.create(dataset_name="Olenellus", dimension=2, parent=dataset)
        mm.MdDataset.create(dataset_name="Olenellus gilberti", dimension=2, parent=child)
        mm.MdDataset.create(dataset_name="Unrelated", dimension=2)

        backup = str(tmp_path / "library.zip")
        mu.create_library_backup(backup)
        result = mu.restore_library_backup(backup)
        assert result.complete

        new = {entry["name"]: mm.MdDataset.get_by_id(entry["id"]) for entry in result.datasets}
        assert new["Trilobites"].parent is None
        assert new["Olenellus"].parent_id == new["Trilobites"].id
        assert new["Olenellus gilberti"].parent_id == new["Olenellus"].id
        assert new["Unrelated"].parent is None

    def test_a_backup_without_the_tree_restores_flat(self, dataset, tmp_path):
        mm.MdDataset.create(dataset_name="Olenellus", dimension=2, parent=dataset)
        backup = str(tmp_path / "library.zip")
        mu.create_library_backup(backup)

        # Drop parent_id from the manifest, as a backup written before it was
        # recorded would have none.
        old = str(tmp_path / "old_library.zip")
        with zipfile.ZipFile(backup) as src, zipfile.ZipFile(old, "w") as dst:
            for item in src.infolist():
                data = src.read(item.filename)
                if item.filename == mu.LIBRARY_BACKUP_MANIFEST:
                    manifest = json.loads(data)
                    for entry in manifest["datasets"]:
                        entry.pop("parent_id", None)
                    data = json.dumps(manifest).encode("utf-8")
                dst.writestr(item, data)

        result = mu.restore_library_backup(old)
        assert result.complete
        assert all(mm.MdDataset.get_by_id(entry["id"]).parent is None for entry in result.datasets)
