"""Tests for semi-landmark support -- step 1 (data model + resampling utils).

Covers the curve resampling utilities in MdUtils and the JSON accessors that
store curve configuration (dataset/analysis) and raw traces (object). Alignment-
time sliding is intentionally out of scope here (see devlog 237).
"""

import math
import os
import sys
import tempfile
from typing import ClassVar

import numpy as np
import pytest
from peewee import SqliteDatabase

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import contextlib

import MdModel as mm
import MdUtils as mu


@pytest.fixture
def test_database():
    """A temporary database with the models pointed at it (mirrors test_mdmodel)."""
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        path = tmp.name
    db = SqliteDatabase(path, pragmas={"foreign_keys": 1})
    original = mm.gDatabase
    mm.gDatabase = db
    models = [mm.MdDataset, mm.MdObject, mm.MdImage, mm.MdThreeDModel, mm.MdAnalysis]
    for model in models:
        model._meta.database = db
    db.connect()
    db.create_tables(models)
    yield db
    db.drop_tables(models)
    db.close()
    mm.gDatabase = original
    for model in models:
        model._meta.database = original
    with contextlib.suppress(OSError):
        os.unlink(path)


# --------------------------------------------------------------------------- #
# Resampling utilities
# --------------------------------------------------------------------------- #


class TestResampleEquidistant:
    def test_straight_line_is_evenly_spaced(self):
        # A line from (0,0) to (10,0) resampled to 6 points -> spacing of 2.
        pts = mu.resample_polyline([[0.0, 0.0], [10.0, 0.0]], 6)
        assert len(pts) == 6
        xs = [p[0] for p in pts]
        assert xs == pytest.approx([0.0, 2.0, 4.0, 6.0, 8.0, 10.0])
        assert all(abs(p[1]) < 1e-12 for p in pts)

    def test_endpoints_preserved_for_open_curve(self):
        pts = mu.resample_polyline([[1.0, 1.0], [4.0, 5.0]], 4)
        assert pts[0] == pytest.approx([1.0, 1.0])
        assert pts[-1] == pytest.approx([4.0, 5.0])

    def test_arc_length_spacing_on_L_shape(self):
        # Two unit-length legs: total length 2, 3 points -> at 0, 1 (the corner), 2.
        pts = mu.resample_polyline([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]], 3)
        assert pts[0] == pytest.approx([0.0, 0.0])
        assert pts[1] == pytest.approx([1.0, 0.0])
        assert pts[2] == pytest.approx([1.0, 1.0])

    def test_spacing_uniform_across_an_inflection(self):
        # An S-shaped curve (sine over one period) has an inflection at the middle
        # -- equal arc-length spacing must stay uniform straight through it, which
        # is exactly why equidistant (not equal-angle) is the right choice.
        raw = [[x, math.sin(x)] for x in np.linspace(0, 2 * math.pi, 600)]
        pts = np.array(mu.resample_polyline(raw, 20))
        # Compare arc length between consecutive outputs via a dense recompute.
        gaps = np.linalg.norm(np.diff(pts, axis=0), axis=1)
        # Chords slightly under-measure arc on curved bits, but uniformly, so the
        # spread stays small even across the inflection.
        assert (gaps.max() - gaps.min()) / gaps.mean() < 0.05

    def test_3d_curve(self):
        pts = mu.resample_polyline([[0, 0, 0], [0, 0, 4]], 5)
        assert len(pts) == 5
        assert all(len(p) == 3 for p in pts)
        assert [p[2] for p in pts] == pytest.approx([0, 1, 2, 3, 4])

    def test_closed_curve_count_and_no_duplicate_end(self):
        square = [[0, 0], [1, 0], [1, 1], [0, 1]]
        pts = mu.resample_polyline(square, 8, closed=True)
        assert len(pts) == 8
        # Closed loop omits the duplicated start/end, so first != last.
        assert pts[0] != pts[-1]

    def test_coincident_points_do_not_crash(self):
        pts = mu.resample_polyline([[2.0, 3.0], [2.0, 3.0]], 4)
        assert len(pts) == 4
        assert all(p == pytest.approx([2.0, 3.0]) for p in pts)


class TestResampleValidation:
    def test_too_few_input_points(self):
        with pytest.raises(ValueError):
            mu.resample_polyline([[0, 0]], 4)

    def test_n_too_small(self):
        with pytest.raises(ValueError):
            mu.resample_polyline([[0, 0], [1, 1]], 1)


class TestSmoothPolyline:
    def test_pins_endpoints(self):
        pts = [[0, 0], [1, 5], [2, 0], [3, 5], [4, 0]]
        out = mu.smooth_polyline(pts, iterations=3)
        assert out[0] == [0, 0]
        assert out[-1] == [4, 0]
        assert len(out) == len(pts)

    def test_reduces_jitter(self):
        # A straight line with one spike -- smoothing pulls the spike toward line.
        pts = [[0, 0], [1, 0], [2, 10], [3, 0], [4, 0]]
        out = mu.smooth_polyline(pts, iterations=2)
        assert abs(out[2][1]) < 10  # the spike is damped

    def test_short_input_unchanged(self):
        assert mu.smooth_polyline([[0, 0], [1, 1]]) == [[0.0, 0.0], [1.0, 1.0]]

    def test_zero_iterations_unchanged(self):
        pts = [[0, 0], [1, 5], [2, 0]]
        assert mu.smooth_polyline(pts, iterations=0) == [[0.0, 0.0], [1.0, 5.0], [2.0, 0.0]]

    def test_3d(self):
        pts = [[0, 0, 0], [1, 5, 1], [2, 0, 2], [3, 5, 3], [4, 0, 4]]
        out = mu.smooth_polyline(pts)
        assert len(out) == 5
        assert len(out[0]) == 3


class TestBuildLandmarksWithCurves:
    def test_fixed_landmarks_come_first_unchanged(self):
        fixed = [[0.0, 0.0], [1.0, 1.0]]
        curves = [{"id": "A", "n": 3, "raw": [[0, 0], [10, 0]]}]
        lms, config = mu.build_landmarks_with_curves(fixed, curves)
        assert lms[:2] == fixed
        assert len(lms) == 2 + 3

    def test_config_start_indices(self):
        fixed = [[0.0, 0.0], [1.0, 1.0]]
        curves = [
            {"id": "A", "n": 4, "raw": [[0, 0], [4, 0]]},
            {"id": "B", "n": 3, "raw": [[0, 5], [0, 8]]},
        ]
        lms, config = mu.build_landmarks_with_curves(fixed, curves)
        assert [c["start"] for c in config] == [2, 6]
        assert [c["n"] for c in config] == [4, 3]
        assert [c["id"] for c in config] == ["A", "B"]
        assert len(lms) == 2 + 4 + 3
        # Curve A occupies indices 2..5, curve B 6..8.
        assert lms[2] == pytest.approx([0, 0])
        assert lms[6] == pytest.approx([0, 5])

    def test_no_fixed_landmarks(self):
        curves = [{"id": "A", "n": 3, "raw": [[0, 0], [2, 0]]}]
        lms, config = mu.build_landmarks_with_curves([], curves)
        assert config[0]["start"] == 0
        assert len(lms) == 3

    def test_no_curves_returns_fixed_only(self):
        fixed = [[0.0, 0.0], [1.0, 1.0]]
        lms, config = mu.build_landmarks_with_curves(fixed, [])
        assert lms == fixed
        assert config == []

    def test_3d_curves(self):
        fixed = [[0.0, 0.0, 0.0]]
        curves = [{"id": "A", "n": 3, "raw": [[0, 0, 0], [0, 0, 2]]}]
        lms, config = mu.build_landmarks_with_curves(fixed, curves)
        assert all(len(p) == 3 for p in lms)
        assert lms[-1] == pytest.approx([0, 0, 2])

    def test_closed_curve_flag_passed_through(self):
        curves = [{"id": "A", "n": 4, "raw": [[0, 0], [1, 0], [1, 1], [0, 1]], "closed": True}]
        lms, config = mu.build_landmarks_with_curves([], curves)
        assert len(lms) == 4
        assert lms[0] != lms[-1]  # closed loop, no duplicated end


class TestBuildCurveConfig:
    def test_start_indices_from_fixed_count(self):
        config = mu.build_curve_config(5, [20, 12])
        assert config == [
            {"id": "curve1", "n": 20, "method": "equidistant", "start": 5, "name": "", "desc": ""},
            {"id": "curve2", "n": 12, "method": "equidistant", "start": 25, "name": "", "desc": ""},
        ]

    def test_preserves_name_from_dict_entries(self):
        config = mu.build_curve_config(0, [{"n": 5, "name": "margin"}, {"n": 3, "name": "suture"}])
        assert [c["name"] for c in config] == ["margin", "suture"]
        assert [c["id"] for c in config] == ["curve1", "curve2"]

    def test_no_curves(self):
        assert mu.build_curve_config(5, []) == []

    def test_zero_fixed_count(self):
        config = mu.build_curve_config(0, [8])
        assert config[0]["start"] == 0


# --------------------------------------------------------------------------- #
# Model JSON accessors
# --------------------------------------------------------------------------- #

CONFIG = [
    {"id": "A", "n": 10, "method": "equidistant", "start": 5},
    {"id": "B", "n": 8, "method": "equidistant", "start": 15},
]


class TestDatasetCurveConfig:
    def test_round_trip(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        ds.set_curve_config(CONFIG)
        ds.save()
        reloaded = mm.MdDataset.get_by_id(ds.id)
        assert reloaded.get_curve_config() == CONFIG

    def test_default_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        assert ds.get_curve_config() == []

    def test_set_empty_clears_column(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        ds.set_curve_config(CONFIG)
        ds.set_curve_config([])
        assert ds.curve_config_json is None
        assert ds.get_curve_config() == []

    def test_corrupt_json_yields_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        ds.curve_config_json = "{not valid json"
        assert ds.get_curve_config() == []

    def test_non_list_json_yields_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        ds.curve_config_json = '{"id": "A"}'
        assert ds.get_curve_config() == []


class TestObjectCurveRaw:
    def test_round_trip(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        raw = {"A": [[0.0, 0.0], [1.0, 2.0], [3.0, 3.0]]}
        obj.set_curve_raw(raw)
        obj.save()
        reloaded = mm.MdObject.get_by_id(obj.id)
        assert reloaded.get_curve_raw() == raw

    def test_default_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        assert obj.get_curve_raw() == {}

    def test_corrupt_json_yields_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        obj.curve_raw_json = "not json"
        assert obj.get_curve_raw() == {}

    def test_copy_object_carries_raw_traces(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        other = mm.MdDataset.create(dataset_name="DS2", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        raw = {"A": [[0.0, 0.0], [1.0, 1.0]]}
        obj.set_curve_raw(raw)
        obj.save()
        clone = obj.copy_object(other)
        assert clone.get_curve_raw() == raw


class TestObjectCurveAnchors:
    def test_round_trip(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        anchors = {"curve1": [[0.0, 0.0], [10.0, 5.0], [20.0, 0.0]]}
        obj.set_curve_anchors(anchors)
        obj.save()
        assert mm.MdObject.get_by_id(obj.id).get_curve_anchors() == anchors

    def test_default_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        assert obj.get_curve_anchors() == {}

    def test_corrupt_json_yields_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        obj.curve_anchor_json = "not json"
        assert obj.get_curve_anchors() == {}

    def test_copy_object_carries_anchors(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        other = mm.MdDataset.create(dataset_name="DS2", dimension=2)
        obj = mm.MdObject.create(object_name="O", dataset=ds)
        anchors = {"curve1": [[0.0, 0.0], [1.0, 1.0]]}
        obj.set_curve_anchors(anchors)
        obj.save()
        assert obj.copy_object(other).get_curve_anchors() == anchors


class TestAnalysisCurveConfigSnapshot:
    def test_round_trip(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        analysis = mm.MdAnalysis.create(dataset=ds, analysis_name="A", superimposition_method="procrustes")
        analysis.set_curve_config(CONFIG)
        analysis.save()
        reloaded = mm.MdAnalysis.get_by_id(analysis.id)
        assert reloaded.get_curve_config() == CONFIG

    def test_default_empty(self, test_database):
        ds = mm.MdDataset.create(dataset_name="DS", dimension=2)
        analysis = mm.MdAnalysis.create(dataset=ds, analysis_name="A", superimposition_method="procrustes")
        assert analysis.get_curve_config() == []


# --------------------------------------------------------------------------- #
# TPS curve import
# --------------------------------------------------------------------------- #

from ModanComponents import TPS  # noqa: E402
from ModanController import ModanController  # noqa: E402

TPS_WITH_CURVE = """LM=3
0 0
1 0
2 0
CURVES=1
POINTS=4
0 1
0 2
0 3
0 4
ID=obj1
LM=3
10 10
11 10
12 10
CURVES=1
POINTS=4
10 11
10 12
10 13
10 14
ID=obj2
"""

TPS_NO_CURVE = """LM=3
0 0
1 0
2 0
ID=a
LM=3
5 5
6 5
7 5
ID=b
"""


def _write_tps(tmp_path, content, name="in.tps"):
    path = tmp_path / name
    path.write_text(content)
    return str(path)


class TestTpsCurveParsing:
    def test_curve_points_kept_out_of_landmarks(self, tmp_path):
        tps = TPS(_write_tps(tmp_path, TPS_WITH_CURVE), "ds")
        # Landmarks are only the 3 fixed points, not the 4 curve points.
        assert tps.nlandmarks == 3
        assert len(tps.landmark_data["obj1"]) == 3
        assert tps.landmark_data["obj1"] == [[0, 0], [1, 0], [2, 0]]

    def test_curves_captured_per_object(self, tmp_path):
        tps = TPS(_write_tps(tmp_path, TPS_WITH_CURVE), "ds")
        assert list(tps.curve_data.keys()) == ["obj1", "obj2"]
        assert tps.curve_data["obj1"] == [[[0, 1], [0, 2], [0, 3], [0, 4]]]
        assert tps.curve_data["obj2"] == [[[10, 11], [10, 12], [10, 13], [10, 14]]]

    def test_landmark_only_file_has_no_curves(self, tmp_path):
        tps = TPS(_write_tps(tmp_path, TPS_NO_CURVE), "ds")
        assert tps.curve_data == {}
        assert len(tps.landmark_data["a"]) == 3

    def test_inverty_applies_to_curve_points(self, tmp_path):
        tps = TPS(_write_tps(tmp_path, TPS_WITH_CURVE), "ds", invertY=True)
        assert tps.curve_data["obj1"][0][0] == [0, -1]


class TestTpsCurveImport:
    def test_import_keeps_curves_as_raw_only(self, test_database, tmp_path):
        tps = TPS(_write_tps(tmp_path, TPS_WITH_CURVE), "ds")
        controller = ModanController()
        dataset = controller.import_dataset(tps, "Imported", str(tmp_path))

        # Dataset records one curve of 4 points starting after the 3 fixed ones.
        assert dataset.get_curve_config() == [
            {"id": "curve1", "n": 4, "method": "equidistant", "start": 3, "name": "", "desc": ""}
        ]

        obj = dataset.object_list.order_by(mm.MdObject.id).first()
        obj.unpack_landmark()
        # landmark_str holds only the 3 fixed landmarks (merge-at-analysis model).
        assert len(obj.landmark_list) == 3
        # Curve points are kept as a raw trace instead.
        assert obj.get_curve_raw() == {"curve1": [[0, 1], [0, 2], [0, 3], [0, 4]]}

    def test_datasetops_merges_curves_into_landmarks(self, test_database, tmp_path):
        tps = TPS(_write_tps(tmp_path, TPS_WITH_CURVE), "ds")
        controller = ModanController()
        dataset = controller.import_dataset(tps, "Imported", str(tmp_path))

        ds_ops = mm.MdDatasetOps(dataset)
        # Analysis view: 3 fixed + 4 resampled semi-landmarks.
        for ops in ds_ops.object_list:
            assert len(ops.landmark_list) == 7

    def test_import_without_curves_leaves_config_empty(self, test_database, tmp_path):
        tps = TPS(_write_tps(tmp_path, TPS_NO_CURVE), "ds")
        controller = ModanController()
        dataset = controller.import_dataset(tps, "Plain", str(tmp_path))
        assert dataset.get_curve_config() == []
        obj = dataset.object_list.first()
        assert obj.get_curve_raw() == {}


# --------------------------------------------------------------------------- #
# ObjectDialog curve tracing (finish_curve)
# --------------------------------------------------------------------------- #

from unittest.mock import patch  # noqa: E402

from PyQt5.QtWidgets import QDialog, QTableWidget  # noqa: E402

from dialogs.object_dialog import ObjectDialog  # noqa: E402


class _FakeDataset:
    def __init__(self, dimension=2):
        self.dimension = dimension
        self._config = []
        self.saved = 0

    def get_curve_config(self):
        return list(self._config)

    def set_curve_config(self, cfg):
        self._config = cfg

    def get_landmark_names(self):
        return []

    def save(self):
        self.saved += 1


class _FakeView:
    def __init__(self):
        self.landmark_list = None
        self.selected_curve_id = None
        self.edit_mode = None
        self.image_changed = False
        self.model_changed = False

    def set_mode(self, mode):
        self.edit_mode = mode

    def repaint(self):
        pass

    def update(self):
        pass


def _build_dialog(qtbot, landmarks=None):
    dlg = ObjectDialog.__new__(ObjectDialog)
    QDialog.__init__(dlg)
    dlg.remember_geometry = False
    qtbot.addWidget(dlg)
    dlg.dataset = _FakeDataset(2)
    dlg.object = None
    dlg.landmark_list = landmarks if landmarks is not None else [[1.0, 2.0], [3.0, 4.0]]
    dlg.curve_config = []
    dlg.curve_raw_map = {}
    dlg.curve_anchor_map = {}
    dlg._orig_curve_config = []
    dlg._orig_curve_raw = {}
    dlg._orig_curve_anchor = {}
    dlg._populating_landmark_table = False
    dlg.selected_landmark_index = -1
    dlg.object_view_2d = _FakeView()
    dlg.object_view_3d = _FakeView()
    table = QTableWidget()
    qtbot.addWidget(table)
    table.setColumnCount(2)
    dlg.edtLandmarkStr = table
    curve_table = QTableWidget()
    qtbot.addWidget(curve_table)
    curve_table.setColumnCount(4)
    dlg.curveTable = curve_table
    dlg._populating_curve_table = False
    curve_table.itemChanged.connect(dlg.on_curve_cell_changed)
    curve_table.itemSelectionChanged.connect(dlg.on_curve_selected)
    dlg.object_view = dlg.object_view_2d
    dlg.on_landmark_selected = lambda: None
    dlg.show_landmarks()
    return dlg


SCHEME = [
    {"id": "curve1", "n": 10, "method": "equidistant", "start": 2},
    {"id": "curve2", "n": 8, "method": "equidistant", "start": 12},
]


class TestObjectDialogFinishCurve:
    """Merge-at-analysis model: finish_curve stores only the raw trace."""

    def _dlg(self, qtbot, scheme):
        dlg = _build_dialog(qtbot)  # 2 fixed landmarks
        dlg.curve_config = [dict(c) for c in scheme]
        return dlg

    def test_stores_raw_for_next_curve_without_touching_landmarks(self, qtbot):
        dlg = self._dlg(qtbot, SCHEME)
        raw = [[0, 0], [10, 0], [10, 10]]
        dlg.finish_curve(raw)
        assert dlg.curve_raw_map == {"curve1": raw}
        # Landmark list (fixed only) is untouched -- semis are not stored.
        assert len(dlg.landmark_list) == 2

    def test_second_trace_fills_second_curve(self, qtbot):
        dlg = self._dlg(qtbot, SCHEME)
        dlg.finish_curve([[0, 0], [4, 0]])
        dlg.finish_curve([[0, 5], [0, 9]])
        assert set(dlg.curve_raw_map.keys()) == {"curve1", "curve2"}
        assert len(dlg.landmark_list) == 2

    def test_empty_scheme_creates_first_curve_and_asks_n(self, qtbot):
        dlg = _build_dialog(qtbot)  # empty curve config, 2 fixed landmarks
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=(15, None)):
            dlg.finish_curve([[0, 0], [1, 0]])
        config = dlg.curve_config
        assert [c["id"] for c in config] == ["curve1"]
        assert config[0]["n"] == 15  # count from the prompt
        assert config[0]["start"] == 2  # after the 2 fixed landmarks
        assert "curve1" in dlg.curve_raw_map

    def test_new_curve_prompt_cancelled_is_noop(self, qtbot):
        dlg = _build_dialog(qtbot)
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=None):
            dlg.finish_curve([[0, 0], [1, 0]])
        assert dlg.curve_raw_map == {}
        assert dlg.curve_config == []

    def test_trace_beyond_scheme_grows_it(self, qtbot):
        dlg = self._dlg(qtbot, [SCHEME[0]])  # one defined curve
        dlg.finish_curve([[0, 0], [1, 0]])  # fills curve1 (existing, no prompt)
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=(6, None)):
            dlg.finish_curve([[2, 2], [3, 3]])  # new curve -> prompt
        config = dlg.curve_config
        assert [c["id"] for c in config] == ["curve1", "curve2"]
        assert config[1]["n"] == 6
        assert set(dlg.curve_raw_map.keys()) == {"curve1", "curve2"}

    def test_too_few_points_is_noop(self, qtbot):
        dlg = self._dlg(qtbot, SCHEME)
        dlg.finish_curve([[0, 0]])
        assert dlg.curve_raw_map == {}

    def test_new_curve_keeps_existing_names(self, qtbot):
        """Adding a curve rebuilds the scheme; the existing curves' names and
        descriptions must survive it (they were once rebuilt from counts only)."""
        named = [dict(SCHEME[0], name="margin", desc="outer edge")]
        dlg = self._dlg(qtbot, named)
        dlg.finish_curve([[0, 0], [1, 0]])
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=(6, None)):
            dlg.finish_curve([[2, 2], [3, 3]])
        assert dlg.curve_config[0]["name"] == "margin"
        assert dlg.curve_config[0]["desc"] == "outer edge"


class TestObjectDialogCurveTable:
    def _dlg(self, qtbot, scheme):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = [dict(c) for c in scheme]
        return dlg

    def test_show_curves_lists_name_count_and_traced(self, qtbot):
        dlg = self._dlg(qtbot, SCHEME)
        dlg.curve_raw_map = {"curve1": [[0.0, 0.0], [5.0, 1.0], [10.0, 2.0]]}
        dlg.show_curves()
        assert dlg.curveTable.rowCount() == 2
        assert dlg.curveTable.item(0, 1).text() == "10"  # N
        assert dlg.curveTable.item(0, 3).text() == "✓"  # curve1 traced
        assert dlg.curveTable.item(1, 3).text() == ""  # curve2 not traced

    def test_editing_n_updates_config_dataset_wide(self, qtbot):
        dlg = self._dlg(qtbot, SCHEME)
        dlg.show_curves()
        # Simulate the user editing curve1's N (col 1) from 10 to 15.
        dlg.curveTable.item(0, 1).setText("15")
        config = dlg.curve_config
        assert config[0]["n"] == 15
        # Following curve's start index shifts accordingly (2 + 15).
        assert config[1]["start"] == 17

    def test_editing_n_to_invalid_reverts(self, qtbot):
        dlg = self._dlg(qtbot, SCHEME)
        dlg.show_curves()
        dlg.curveTable.item(0, 1).setText("abc")
        # Config unchanged.
        assert dlg.curve_config[0]["n"] == 10


# --------------------------------------------------------------------------- #
# DatasetDialog curve scheme (number of curves vs semi-landmarks per curve)
# --------------------------------------------------------------------------- #

from PyQt5.QtWidgets import QLineEdit, QTableWidgetItem  # noqa: E402

from dialogs.dataset_dialog import DatasetDialog  # noqa: E402


class TestDatasetDialogCurveScheme:
    def _dlg(self, qtbot, rows=()):
        dlg = DatasetDialog.__new__(DatasetDialog)
        dlg.edtFixedCount = QLineEdit()
        dlg.curveTable = QTableWidget(0, 4)
        qtbot.addWidget(dlg.edtFixedCount)
        qtbot.addWidget(dlg.curveTable)
        dlg.dataset = _FakeDataset(2)
        dlg.curveTable.setRowCount(len(rows))
        for i, (name, n) in enumerate(rows):
            dlg.curveTable.setItem(i, 0, QTableWidgetItem(f"curve{i + 1}"))
            dlg.curveTable.setItem(i, 1, QTableWidgetItem(name))
            dlg.curveTable.setItem(i, 3, QTableWidgetItem(str(n)))
        return dlg

    def test_build_from_table_preserves_name_and_count(self, qtbot):
        dlg = self._dlg(qtbot, rows=[("margin", 20), ("suture", 12)])
        dlg.edtFixedCount.setText("5")
        config = dlg._build_curve_config()
        assert [c["n"] for c in config] == [20, 12]
        assert [c["name"] for c in config] == ["margin", "suture"]
        assert [c["start"] for c in config] == [5, 25]

    def test_empty_table_no_curves(self, qtbot):
        dlg = self._dlg(qtbot)
        dlg.edtFixedCount.setText("5")
        assert dlg._build_curve_config() == []

    def test_count_clamped_to_two(self, qtbot):
        dlg = self._dlg(qtbot, rows=[("", 1)])
        dlg.edtFixedCount.setText("0")
        assert dlg._build_curve_config()[0]["n"] == 2


# --------------------------------------------------------------------------- #
# Curve point editing (viewer hit-testing + row selection)
# --------------------------------------------------------------------------- #

from ModanComponents import ObjectViewer2D  # noqa: E402


class _RawDlg:
    def __init__(self, raw_map, anchor_map=None):
        self.curve_raw_map = raw_map
        self.curve_anchor_map = anchor_map if anchor_map is not None else {}
        self.curve_config = [{"id": cid, "n": 5, "method": "equidistant", "start": 0} for cid in raw_map]
        self.curves_refreshed = 0

    def show_curves(self):
        self.curves_refreshed += 1


class TestCurvePointEditingHelpers:
    def _viewer(self, qtbot, raw):
        v = ObjectViewer2D()
        qtbot.addWidget(v)
        v.scale = 1.0
        v.pan_x = v.pan_y = v.temp_pan_x = v.temp_pan_y = 0
        v.image_canvas_ratio = 1.0
        v.object_dialog = _RawDlg({"curve1": raw})
        v.selected_curve_id = "curve1"
        return v

    def test_point_hit_test(self, qtbot):
        v = self._viewer(qtbot, [[0, 0], [10, 0], [20, 0]])
        assert v._curve_point_within_threshold([10, 0]) == 1
        assert v._curve_point_within_threshold([50, 50]) == -1

    def test_segment_hit_test(self, qtbot):
        v = self._viewer(qtbot, [[0, 0], [20, 0]])
        assert v._curve_segment_within_threshold([10, 0]) == 0
        assert v._curve_segment_within_threshold([10, 50]) == -1

    def test_selected_raw_is_the_live_list(self, qtbot):
        raw = [[0, 0], [10, 0]]
        v = self._viewer(qtbot, raw)
        assert v._selected_curve_raw() is raw

    def test_point_segment_distance(self):
        assert ObjectViewer2D._point_segment_distance([5, 3], [0, 0], [10, 0]) == pytest.approx(3.0)
        assert ObjectViewer2D._point_segment_distance([15, 0], [0, 0], [10, 0]) == pytest.approx(5.0)

    def test_curve_at_position_finds_nearby_curve(self, qtbot):
        v = self._viewer(qtbot, [[0, 0], [10, 0], [20, 0]])
        v.selected_curve_id = None  # trace mode: still finds the curve to select
        assert v._curve_at_position([10, 0]) == "curve1"
        assert v._curve_at_position([10, 50]) is None


class TestCurveRowSelection:
    def test_selecting_row_enables_curve_editing(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = [dict(c) for c in SCHEME]
        dlg.curve_raw_map = {"curve1": [[0, 0], [1, 1]]}
        dlg.show_curves()
        dlg.curveTable.selectRow(1)
        assert dlg.object_view.selected_curve_id == "curve2"
        assert dlg.object_view.edit_mode == mm_mode_edit_curve()


def mm_mode_edit_curve():
    from MdConstants import MODE

    return MODE["EDIT_CURVE"]


class TestCurveEditingHeldInMemory:
    def test_finish_curve_does_not_persist_until_save(self, qtbot, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        obj = mm.MdObject.create(object_name="o", dataset=ds, landmark_str="1\t1\n2\t2")
        dlg = _build_dialog(qtbot)
        dlg.dataset = ds
        dlg.object = obj
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=(4, None)):
            dlg.finish_curve([[10, 10], [20, 10], [30, 10]])
        # Held in the dialog's working copies...
        assert "curve1" in dlg.curve_raw_map
        assert dlg.curve_config[0]["n"] == 4
        # ...but not written to the database until Save.
        assert mm.MdObject.get_by_id(obj.id).get_curve_raw() == {}
        assert mm.MdDataset.get_by_id(ds.id).get_curve_config() == []

    def test_cancel_detects_unsaved_curve_edits(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg._orig_curve_raw = {}
        dlg._orig_curve_config = []
        assert dlg._has_unsaved_curve_changes() is False
        dlg.curve_raw_map = {"curve1": [[0, 0], [1, 1]]}
        assert dlg._has_unsaved_curve_changes() is True

    def test_cancel_detects_landmark_and_variable_edits(self, qtbot):
        from PyQt5.QtWidgets import QLineEdit, QTableWidgetItem, QTextEdit

        dlg = _build_dialog(qtbot)
        dlg.edtObjectName = QLineEdit("obj")
        dlg.edtSequence = QLineEdit("1")
        dlg.edtObjectDesc = QTextEdit("")
        dlg.edtPropertyList = [QLineEdit("a")]
        for w in (dlg.edtObjectName, dlg.edtSequence, dlg.edtObjectDesc, dlg.edtPropertyList[0]):
            qtbot.addWidget(w)

        dlg._saved_snapshot = dlg._snapshot_state()
        assert dlg._has_unsaved_changes() is False

        # A landmark-coordinate edit is now detected, not just curve edits.
        dlg.edtLandmarkStr.setItem(0, 0, QTableWidgetItem("99.0"))
        assert dlg._has_unsaved_changes() is True

        # Re-baseline, then a variable edit is likewise detected.
        dlg._saved_snapshot = dlg._snapshot_state()
        assert dlg._has_unsaved_changes() is False
        dlg.edtPropertyList[0].setText("b")
        assert dlg._has_unsaved_changes() is True


class TestExpectedLandmarks:
    def test_expected_filled_after_two_placed(self, qtbot, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        # Two complete 4-landmark specimens so a mean shape can be computed.
        mm.MdObject.create(object_name="a", dataset=ds, landmark_str="0\t0\n1\t0\n1\t1\n0\t1")
        mm.MdObject.create(object_name="b", dataset=ds, landmark_str="0.1\t0\n1.1\t0\n1\t1\n0\t1.1")
        dlg = _build_dialog(qtbot)
        dlg.dataset = ds
        dlg._aligned_mean_cache = None
        dlg.show_expected = True
        dlg.landmark_list = [[0.0, 0.0], [1.0, 0.0]]  # two placed on a new specimen
        dlg.update_expected_landmarks()
        # Full-length list; the two unplaced positions are filled in.
        assert dlg.expected_landmark_list is not None
        assert len(dlg.expected_landmark_list) == 4
        assert all(v is not None for v in dlg.expected_landmark_list[2])
        assert all(v is not None for v in dlg.expected_landmark_list[3])

    def test_no_expected_with_fewer_than_two_placed(self, qtbot, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        mm.MdObject.create(object_name="a", dataset=ds, landmark_str="0\t0\n1\t0\n1\t1\n0\t1")
        mm.MdObject.create(object_name="b", dataset=ds, landmark_str="0.1\t0\n1.1\t0\n1\t1\n0\t1.1")
        dlg = _build_dialog(qtbot)
        dlg.dataset = ds
        dlg._aligned_mean_cache = None
        dlg.show_expected = True
        dlg.landmark_list = [[0.0, 0.0]]  # only one placed
        dlg.update_expected_landmarks()
        assert dlg.expected_landmark_list is None

    def test_no_expected_when_disabled(self, qtbot, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        mm.MdObject.create(object_name="a", dataset=ds, landmark_str="0\t0\n1\t0\n1\t1\n0\t1")
        mm.MdObject.create(object_name="b", dataset=ds, landmark_str="0.1\t0\n1.1\t0\n1\t1\n0\t1.1")
        dlg = _build_dialog(qtbot)
        dlg.dataset = ds
        dlg._aligned_mean_cache = None
        dlg.show_expected = False
        dlg.landmark_list = [[0.0, 0.0], [1.0, 0.0]]
        dlg.update_expected_landmarks()
        assert dlg.expected_landmark_list is None


class TestExpectedFromLongerSpecimens:
    def test_predicts_landmark_that_only_longer_specimens_have(self, qtbot, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        # Two 7-landmark reference specimens; the current one (below) has only 6.
        mm.MdObject.create(
            object_name="l1", dataset=ds, landmark_str="0\t0\n1\t0\n1\t1\n0\t1\n0.5\t0.5\n0.2\t0.8\n0.9\t0.2"
        )
        mm.MdObject.create(
            object_name="l2", dataset=ds, landmark_str="0\t0\n1.1\t0\n1\t1.1\n0\t1\n0.5\t0.5\n0.2\t0.8\n0.9\t0.2"
        )
        dlg = _build_dialog(qtbot)
        dlg.dataset = ds
        dlg.object = None
        dlg._expected_reference_cache = None
        dlg.show_expected = True
        # Current specimen has 6 landmarks (matching the first 6 of the references).
        dlg.landmark_list = [[0, 0], [1, 0], [1, 1], [0, 1], [0.5, 0.5], [0.2, 0.8]]
        dlg.update_expected_landmarks()
        assert dlg.expected_landmark_list is not None
        assert len(dlg.expected_landmark_list) == 7  # reference length
        # The 7th landmark (index 6), which the current specimen lacks, is predicted.
        assert all(v is not None for v in dlg.expected_landmark_list[6])


class TestDeleteCurve:
    SCHEME3: ClassVar = [
        {"id": "curve1", "n": 5, "method": "equidistant", "start": 2},
        {"id": "curve2", "n": 8, "method": "equidistant", "start": 7},
        {"id": "curve3", "n": 4, "method": "equidistant", "start": 15},
    ]

    def test_delete_curve_clears_trace_keeps_scheme(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = [dict(c) for c in self.SCHEME3]
        dlg.curve_raw_map = {
            "curve1": [[0, 0], [1, 1]],
            "curve2": [[2, 2], [3, 3]],
            "curve3": [[4, 4], [5, 5]],
        }
        dlg.delete_curve("curve2")
        # Scheme (dataset-wide numbering + counts) is untouched -- only this
        # object's curve2 trace is cleared, leaving an empty slot.
        assert [c["id"] for c in dlg.curve_config] == ["curve1", "curve2", "curve3"]
        assert set(dlg.curve_raw_map.keys()) == {"curve1", "curve3"}

    def test_retrace_refills_the_emptied_slot_without_prompt(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = [dict(c) for c in self.SCHEME3]
        dlg.curve_raw_map = {
            "curve1": [[0, 0], [1, 1]],
            "curve2": [[2, 2], [3, 3]],
            "curve3": [[4, 4], [5, 5]],
        }
        dlg.delete_curve("curve2")
        # Re-tracing fills the emptied curve2 slot; no new-curve prompt because
        # the curve already exists in the scheme (its count is dataset-wide).
        with patch.object(ObjectDialog, "_ask_new_curve_settings") as prompt:
            dlg.finish_curve([[9, 9], [8, 8]])
        prompt.assert_not_called()
        assert dlg.curve_raw_map["curve2"] == [[9, 9], [8, 8]]
        assert set(dlg.curve_raw_map.keys()) == {"curve1", "curve2", "curve3"}

    def test_delete_untraced_curve_is_noop(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = [{"id": "curve1", "n": 5, "method": "equidistant", "start": 2}]
        dlg.curve_raw_map = {"curve1": [[0, 0], [1, 1]]}
        dlg.delete_curve("curve2")  # not traced on this object
        assert dlg.curve_raw_map == {"curve1": [[0, 0], [1, 1]]}


class TestDeleteCurveFromDataset:
    def test_removes_slot_renumbers_and_remaps_all_objects(self, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        ds.set_curve_config(
            [
                {"id": "curve1", "n": 5, "method": "equidistant", "start": 2, "name": "a"},
                {"id": "curve2", "n": 8, "method": "equidistant", "start": 7, "name": "b"},
                {"id": "curve3", "n": 4, "method": "equidistant", "start": 15, "name": "c"},
            ]
        )
        ds.save()
        o1 = mm.MdObject.create(object_name="o1", dataset=ds, landmark_str="0\t0\n1\t1")
        o1.set_curve_raw({"curve1": [[0, 0]], "curve2": [[2, 2]], "curve3": [[3, 3]]})
        o1.save()
        o2 = mm.MdObject.create(object_name="o2", dataset=ds, landmark_str="0\t0\n1\t1")
        o2.set_curve_raw({"curve3": [[9, 9]]})  # only traced curve3
        o2.save()

        mm.delete_curve_from_dataset(ds, 1)  # delete curve2 (index 1)

        cfg = mm.MdDataset.get_by_id(ds.id).get_curve_config()
        assert [c["id"] for c in cfg] == ["curve1", "curve2"]
        assert [c["name"] for c in cfg] == ["a", "c"]  # names travel; b removed
        assert [c["start"] for c in cfg] == [2, 7]
        # o1: curve2 dropped, curve3 -> curve2.
        assert mm.MdObject.get_by_id(o1.id).get_curve_raw() == {"curve1": [[0, 0]], "curve2": [[3, 3]]}
        # o2: its curve3 -> curve2.
        assert mm.MdObject.get_by_id(o2.id).get_curve_raw() == {"curve2": [[9, 9]]}

    def test_out_of_range_is_noop(self, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        ds.set_curve_config([{"id": "curve1", "n": 5, "method": "equidistant", "start": 2, "name": ""}])
        ds.save()
        mm.delete_curve_from_dataset(ds, 5)
        assert len(mm.MdDataset.get_by_id(ds.id).get_curve_config()) == 1


class TestObjectDialogCurveNameAndDelete:
    SCHEME2: ClassVar = [
        {"id": "curve1", "n": 5, "method": "equidistant", "start": 2, "name": ""},
        {"id": "curve2", "n": 8, "method": "equidistant", "start": 7, "name": ""},
    ]

    def test_editing_curve_name(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = [dict(c) for c in self.SCHEME2]
        dlg.show_curves()
        dlg.curveTable.item(0, 0).setText("margin")  # Name column
        assert dlg.curve_config[0]["name"] == "margin"

    def test_table_delete_is_dataset_wide(self, qtbot, test_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        o1 = mm.MdObject.create(object_name="o1", dataset=ds, landmark_str="0\t0\n1\t1")
        o2 = mm.MdObject.create(object_name="o2", dataset=ds, landmark_str="0\t0\n1\t1")
        o2.set_curve_raw({"curve2": [[9, 9]]})
        o2.save()
        dlg = _build_dialog(qtbot)
        dlg.dataset = ds
        dlg.object = o1
        dlg.curve_config = [dict(c) for c in self.SCHEME2]
        dlg.curve_raw_map = {"curve1": [[0, 0]]}
        dlg._orig_curve_config = []
        dlg._orig_curve_raw = {}
        dlg.delete_curve_dataset_wide(0)  # delete curve1 dataset-wide
        # Dataset scheme now has one curve (old curve2 renumbered to curve1).
        assert [c["id"] for c in mm.MdDataset.get_by_id(ds.id).get_curve_config()] == ["curve1"]
        # o2's curve2 trace was remapped to curve1.
        assert mm.MdObject.get_by_id(o2.id).get_curve_raw() == {"curve1": [[9, 9]]}
        # Dialog's in-memory copy re-synced.
        assert [c["id"] for c in dlg.curve_config] == ["curve1"]


# --------------------------------------------------------------------------- #
# End-to-end analysis on a semi-landmark dataset
#
# The merge-at-analysis model claims that once curves are resampled into the
# landmark list, semi-landmarks are "just coordinates" and every downstream
# statistic (Procrustes, PCA, CVA, MANOVA) works unchanged (devlog 237). These
# tests exercise that whole path on a dataset that only stores fixed landmarks
# plus raw traces, and pin the central claim by comparing against an equivalent
# plain-landmark dataset with the resampled points baked in.
# --------------------------------------------------------------------------- #

import MdStatistics as ms  # noqa: E402

# Three fixed anatomical landmarks and a raw arc traced above them. The raw
# trace has more points than the semi-landmark count, so resampling is real work.
_FIXED_2D = [[0.0, 0.0], [4.0, 0.0], [2.0, 3.0]]
_CURVE_RAW_2D = [[0.0, 4.0], [1.0, 4.8], [2.0, 5.0], [3.0, 4.8], [4.0, 4.0]]


def _specimen_shapes(n_per_group=4, dimension=2, seed=7):
    """Deterministically generate (fixed, raw, group) tuples for each specimen.

    Two groups ("A"/"B"); group B is shifted along y so the groups actually
    separate (meaningful CVA/MANOVA). Small per-specimen jitter gives PCA real
    variance instead of a degenerate rank-0 cloud.
    """
    rng = np.random.default_rng(seed)
    fixed_base = np.array(_FIXED_2D)
    raw_base = np.array(_CURVE_RAW_2D)
    if dimension == 3:
        fixed_base = np.hstack([fixed_base, np.zeros((len(fixed_base), 1))])
        raw_base = np.hstack([raw_base, np.zeros((len(raw_base), 1))])

    specimens = []
    for g, group in enumerate(("A", "B")):
        shift = np.zeros(dimension)
        shift[1] = 1.5 * g
        for _ in range(n_per_group):
            fixed = (fixed_base + rng.normal(0.0, 0.05, fixed_base.shape) + shift).tolist()
            raw = (raw_base + rng.normal(0.0, 0.05, raw_base.shape) + shift).tolist()
            specimens.append((fixed, raw, group))
    return specimens


def _make_curve_dataset(specimens, n_semi=5, dimension=2, drop_curve_on=None):
    """Dataset that stores fixed landmarks + a raw curve trace per object.

    ``drop_curve_on`` optionally leaves one object's curve untraced, so the
    imputation path (a block of missing semi-landmarks) is exercised.
    """
    n_fixed = len(_FIXED_2D)
    ds = mm.MdDataset.create(dataset_name="Curved", dimension=dimension)
    ds.variablename_list = ["Group"]
    ds.pack_variablename_str()
    ds.set_curve_config(
        [{"id": "c1", "n": n_semi, "method": "equidistant", "start": n_fixed, "name": "outline", "desc": ""}]
    )
    ds.save()

    for idx, (fixed, raw, group) in enumerate(specimens):
        obj = mm.MdObject.create(object_name=f"obj{idx}", dataset=ds, sequence=idx)
        obj.variable_list = [group]
        obj.pack_variable()
        obj.landmark_list = fixed
        obj.pack_landmark()
        if drop_curve_on != idx:
            obj.set_curve_raw({"c1": raw})
        obj.save()

    ds.get_variablename_list()  # populate ds.variablename_list for MdDatasetOps
    return ds


def _make_plain_dataset(specimens, n_semi=5, dimension=2):
    """Equivalent dataset with resampled semi-landmarks baked into landmark_str.

    No curve_config, no raw traces -- the resampled points are stored as ordinary
    landmarks. This is the reference the merge-at-analysis dataset must match.
    """
    ds = mm.MdDataset.create(dataset_name="Plain", dimension=dimension)
    ds.variablename_list = ["Group"]
    ds.pack_variablename_str()
    ds.save()

    for idx, (fixed, raw, group) in enumerate(specimens):
        semi = [list(p) for p in mu.resample_polyline(raw, n_semi)]
        obj = mm.MdObject.create(object_name=f"obj{idx}", dataset=ds, sequence=idx)
        obj.variable_list = [group]
        obj.pack_variable()
        obj.landmark_list = [list(p) for p in fixed] + semi
        obj.pack_landmark()
        obj.save()

    ds.get_variablename_list()
    return ds


class TestSemilandmarkEndToEndAnalysis:
    N_SEMI = 5
    N_FIXED = len(_FIXED_2D)

    def test_datasetops_merges_fixed_and_semilandmarks(self, test_database):
        ds = _make_curve_dataset(_specimen_shapes(), n_semi=self.N_SEMI)
        ds_ops = mm.MdDatasetOps(ds)
        expected = self.N_FIXED + self.N_SEMI
        for obj in ds_ops.object_list:
            assert len(obj.landmark_list) == expected

    def test_procrustes_aligns_the_merged_shapes(self, test_database):
        ds = _make_curve_dataset(_specimen_shapes(), n_semi=self.N_SEMI)
        ds_ops = mm.MdDatasetOps(ds)
        assert ds_ops.procrustes_superimposition() is True
        # Every aligned shape (fixed + semi-landmarks) is centred at the origin.
        for obj in ds_ops.object_list:
            centroid = obj.get_centroid_coord()
            assert abs(centroid[0]) < 1e-6
            assert abs(centroid[1]) < 1e-6

    def test_pca_consumes_the_semilandmark_coordinates(self, test_database):
        specimens = _specimen_shapes()
        ds = _make_curve_dataset(specimens, n_semi=self.N_SEMI)
        ds_ops = mm.MdDatasetOps(ds)
        assert ds_ops.procrustes_superimposition() is True

        pca = ms.PerformPCA(ds_ops)
        assert pca is not None
        n_coords = (self.N_FIXED + self.N_SEMI) * 2
        assert pca.nVariable == n_coords
        assert pca.rotated_matrix.shape == (len(specimens), n_coords)
        # Variance percentages are a proper distribution.
        assert abs(sum(pca.eigen_value_percentages) - 1.0) < 1e-6

    def test_cva_separates_groups_from_semilandmark_data(self, test_database):
        specimens = _specimen_shapes()
        ds = _make_curve_dataset(specimens, n_semi=self.N_SEMI)
        ds_ops = mm.MdDatasetOps(ds)
        assert ds_ops.procrustes_superimposition() is True

        cva = ms.PerformCVA(ds_ops, 0)  # classify by "Group"
        assert cva is not None
        assert cva.rotated_matrix.shape[0] == len(specimens)
        # Projected onto CV1 the two groups' means are clearly apart.
        cv1 = cva.rotated_matrix[:, 0]
        groups = np.array([g for _, _, g in specimens])
        sep = abs(cv1[groups == "A"].mean() - cv1[groups == "B"].mean())
        assert sep > cv1.std()

    def test_manova_runs_on_semilandmark_pca_scores(self, test_database):
        specimens = _specimen_shapes()
        ds = _make_curve_dataset(specimens, n_semi=self.N_SEMI)
        ds_ops = mm.MdDatasetOps(ds)
        assert ds_ops.procrustes_superimposition() is True

        pca = ms.PerformPCA(ds_ops)
        scores = pca.rotated_matrix[:, :2].tolist()  # first two PCs
        manova = ms.PerformManova(ds_ops, scores, 0)
        assert manova is not None
        # statsmodels populates a result table keyed by the grouping term; its
        # multivariate test stats (Wilks' lambda etc.) are present.
        group_result = manova.results["Group"]
        assert "stat" in group_result

    def test_matches_equivalent_plain_landmark_dataset(self, test_database):
        """The core merge-at-analysis claim: a curve dataset and a plain dataset
        with the resampled points baked in yield identical PCA results."""
        specimens = _specimen_shapes()
        curve_ds = _make_curve_dataset(specimens, n_semi=self.N_SEMI)
        plain_ds = _make_plain_dataset(specimens, n_semi=self.N_SEMI)

        curve_ops = mm.MdDatasetOps(curve_ds)
        plain_ops = mm.MdDatasetOps(plain_ds)
        assert curve_ops.procrustes_superimposition() is True
        assert plain_ops.procrustes_superimposition() is True

        curve_pca = ms.PerformPCA(curve_ops)
        plain_pca = ms.PerformPCA(plain_ops)
        assert np.allclose(curve_pca.rotated_matrix, plain_pca.rotated_matrix)
        assert np.allclose(curve_pca.eigen_value_percentages, plain_pca.eigen_value_percentages)

    def test_untraced_curve_is_imputed_end_to_end(self, test_database):
        specimens = _specimen_shapes()
        ds = _make_curve_dataset(specimens, n_semi=self.N_SEMI, drop_curve_on=0)
        ds_ops = mm.MdDatasetOps(ds)

        # The untraced object still occupies the full fixed+semi layout, with the
        # semi-landmark block left missing for imputation.
        expected = self.N_FIXED + self.N_SEMI
        assert len(ds_ops.object_list[0].landmark_list) == expected
        assert any(None in lm for lm in ds_ops.object_list[0].landmark_list)

        # procrustes_superimposition() routes missing data through imputation.
        assert ds_ops.procrustes_superimposition() is True
        assert ms.PerformPCA(ds_ops) is not None

    def test_3d_semilandmark_dataset_runs_through_pca(self, test_database):
        specimens = _specimen_shapes(dimension=3)
        ds = _make_curve_dataset(specimens, n_semi=self.N_SEMI, dimension=3)
        ds_ops = mm.MdDatasetOps(ds)
        assert ds_ops.procrustes_superimposition() is True

        pca = ms.PerformPCA(ds_ops)
        assert pca is not None
        assert pca.nVariable == (self.N_FIXED + self.N_SEMI) * 3

    def test_zero_fixed_landmarks_only_semilandmarks(self, test_database):
        """A dataset with no fixed landmarks -- only curve semi-landmarks -- still
        merges, aligns and analyzes (the semi-landmarks are ordinary coords)."""
        n_semi = 6
        ds = mm.MdDataset.create(dataset_name="OnlySemi", dimension=2)
        ds.set_curve_config([{"id": "c1", "n": n_semi, "method": "equidistant", "start": 0, "name": "", "desc": ""}])
        ds.save()
        rng = np.random.default_rng(1)
        raw_base = np.array([[0.0, 0.0], [1.0, 2.0], [2.0, 2.5], [3.0, 2.0], [4.0, 0.0]])
        for i in range(6):
            obj = mm.MdObject.create(object_name=f"o{i}", dataset=ds, sequence=i)
            obj.landmark_str = ""  # no fixed landmarks at all
            obj.set_curve_raw({"c1": (raw_base + rng.normal(0, 0.05, raw_base.shape)).tolist()})
            obj.save()

        ds_ops = mm.MdDatasetOps(ds)
        for ops in ds_ops.object_list:
            assert len(ops.landmark_list) == n_semi  # purely semi-landmarks
        assert ds_ops.procrustes_superimposition() is True
        pca = ms.PerformPCA(ds_ops)
        assert pca is not None
        assert pca.nVariable == n_semi * 2
