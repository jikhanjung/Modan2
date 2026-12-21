"""Polynomial fitting of semi-landmark curves.

A curve in the dataset scheme may carry ``"fit": {"type": "polynomial",
"degree": d}``; its semi-landmarks are then spaced along a polynomial fitted to
the raw trace instead of along the trace. The raw trace is still what is stored,
so the fit can be changed or removed at any time.
"""

import math
from unittest.mock import patch

import numpy as np
import pytest
from peewee import SqliteDatabase
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QTableWidget

import MdModel as mm
import MdUtils as mu
from dialogs.curve_fit_dialog import CurveFitDialog
from dialogs.dataset_dialog import DatasetDialog
from dialogs.new_curve_dialog import NewCurveDialog
from dialogs.object_dialog import ObjectDialog
from ModanComponents import ObjectViewer2D
from tests.test_semilandmark import _build_dialog

FIT3 = {"type": "polynomial", "degree": 3}
# A wavy open trace from (0, 0) to (40, 0).
WAVY = [[0.0, 0.0], [10.0, 6.0], [20.0, -3.0], [30.0, 4.0], [40.0, 0.0]]


def _arc(n=60, radius=100.0, start=0.0, end=math.pi):
    """Points on a circular arc, from angle ``start`` to ``end``."""
    angles = np.linspace(start, end, n)
    return np.column_stack([radius * np.cos(angles), radius * np.sin(angles)])


def _distance_to_circle(points, radius=100.0):
    pts = np.asarray(points)
    return np.abs(np.hypot(pts[:, 0], pts[:, 1]) - radius)


# --------------------------------------------------------------------------- #
# fit_polyline_polynomial
# --------------------------------------------------------------------------- #


class TestFitPolylinePolynomial:
    def test_returns_samples_points_with_the_trace_endpoints(self):
        raw = [[0.0, 0.0], [3.0, 7.0], [5.0, -2.0], [9.0, 4.0]]
        out = mu.fit_polyline_polynomial(raw, 3, samples=50)
        assert len(out) == 50
        assert out[0] == [0.0, 0.0]
        assert out[-1] == [9.0, 4.0]  # exactly, not just close

    @pytest.mark.parametrize("degree", range(1, mu.CURVE_FIT_MAX_DEGREE + 1))
    def test_endpoints_pinned_at_every_degree(self, degree):
        raw = _arc(n=40) + np.random.default_rng(degree).normal(0, 3, (40, 2))
        out = np.array(mu.fit_polyline_polynomial(raw.tolist(), degree))
        np.testing.assert_allclose(out[0], raw[0])
        np.testing.assert_allclose(out[-1], raw[-1])

    def test_degree_one_is_the_chord(self):
        raw = [[0.0, 0.0], [5.0, 8.0], [10.0, 0.0]]
        out = np.array(mu.fit_polyline_polynomial(raw, 1, samples=11))
        np.testing.assert_allclose(out[:, 1], 0.0, atol=1e-12)
        np.testing.assert_allclose(out[:, 0], np.linspace(0, 10, 11))

    def test_a_straight_trace_stays_straight(self):
        raw = [[0.0, 0.0], [2.0, 1.0], [4.0, 2.0], [10.0, 5.0]]
        out = np.array(mu.fit_polyline_polynomial(raw, 5))
        # Every fitted point lies on y = x / 2.
        np.testing.assert_allclose(out[:, 1], out[:, 0] / 2.0, atol=1e-9)

    def test_removes_jitter_from_a_smooth_curve(self):
        # A live-wire-like staircase: every point between the two (clicked,
        # exact) ends is 1.5 px off the arc, alternately out and in.
        clean = _arc(n=200, start=0.2, end=1.4)
        offset = np.where(np.arange(200) % 2 == 0, 0.015, -0.015)
        offset[[0, -1]] = 0.0
        raw = clean * (1.0 + offset)[:, None]
        out = mu.fit_polyline_polynomial(raw.tolist(), 4)
        np.testing.assert_allclose(_distance_to_circle(raw[1:-1]), 1.5)
        assert _distance_to_circle(out).max() < 0.2

    def test_follows_a_curve_that_is_not_a_function_of_x(self):
        """A semicircle traced right -> top -> left has two y for most x, and a
        C shape two x for most y; y = f(x) could fit neither, the parametric
        fit fits both."""
        for start, end in ((0.0, math.pi), (math.pi / 2, 3 * math.pi / 2)):
            out = mu.fit_polyline_polynomial(_arc(start=start, end=end).tolist(), 6)
            assert _distance_to_circle(out).max() < 0.5

    def test_3d_trace(self):
        raw = [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [2.0, 2.0, 2.0], [3.0, 3.0, 3.0]]
        out = np.array(mu.fit_polyline_polynomial(raw, 3, samples=7))
        assert out.shape == (7, 3)
        np.testing.assert_allclose(out[:, 0], out[:, 2], atol=1e-9)

    def test_coincident_points(self):
        out = mu.fit_polyline_polynomial([[2.0, 3.0], [2.0, 3.0]], 3, samples=4)
        assert out == [[2.0, 3.0]] * 4

    def test_two_points_give_the_straight_segment(self):
        out = np.array(mu.fit_polyline_polynomial([[0.0, 0.0], [4.0, 0.0]], 3, samples=5))
        np.testing.assert_allclose(out, [[0, 0], [1, 0], [2, 0], [3, 0], [4, 0]], atol=1e-12)

    @pytest.mark.parametrize(
        ("points", "degree", "samples"),
        [
            ([[0.0, 0.0], [1.0, 1.0]], 0, 10),
            ([[0.0, 0.0]], 3, 10),
            ([[0.0, 0.0], [1.0, 1.0]], 3, 1),
        ],
    )
    def test_rejects_bad_input(self, points, degree, samples):
        with pytest.raises(ValueError):
            mu.fit_polyline_polynomial(points, degree, samples=samples)


# --------------------------------------------------------------------------- #
# Reading a curve's fit, and the semi-landmarks it yields
# --------------------------------------------------------------------------- #


class TestCurveFitDegree:
    @pytest.mark.parametrize(
        ("curve", "expected"),
        [
            ({"n": 5}, None),
            ({"n": 5, "fit": None}, None),
            ({"n": 5, "fit": FIT3}, 3),
            ({"n": 5, "fit": {"type": "polynomial", "degree": "4"}}, 4),
            ({"n": 5, "fit": {"type": "polynomial", "degree": 0}}, None),
            ({"n": 5, "fit": {"type": "polynomial", "degree": "x"}}, None),
            ({"n": 5, "fit": {"type": "polynomial"}}, None),
            ({"n": 5, "fit": {"type": "spline", "degree": 3}}, None),
            ({"n": 5, "fit": "polynomial"}, None),
            (7, None),
        ],
    )
    def test_reads_only_a_valid_polynomial_fit(self, curve, expected):
        assert mu.curve_fit_degree(curve) == expected


class TestCurveSemiLandmarks:
    def test_without_fit_is_the_plain_resample(self):
        curve = {"id": "curve1", "n": 7}
        assert mu.curve_semi_landmarks(WAVY, curve) == mu.resample_polyline(WAVY, 7)
        assert mu.curve_path(WAVY, curve) is WAVY

    def test_with_fit_spaces_n_points_along_the_fitted_curve(self):
        curve = {"id": "curve1", "n": 9, "fit": {"type": "polynomial", "degree": 2}}
        semis = np.array(mu.curve_semi_landmarks(WAVY, curve))
        assert semis.shape == (9, 2)
        np.testing.assert_allclose(semis[0], WAVY[0], atol=1e-9)
        np.testing.assert_allclose(semis[-1], WAVY[-1], atol=1e-9)
        # Equidistant along the (smooth) fitted curve: equal chords.
        chords = np.hypot(*np.diff(semis, axis=0).T)
        assert chords.max() / chords.min() < 1.01
        # ...and on it, not on the trace.
        path = np.array(mu.curve_path(WAVY, curve))
        for p in semis:
            assert np.hypot(*(path - p).T).min() < 0.5
        assert not np.allclose(semis, mu.resample_polyline(WAVY, 9))

    def test_bad_count_still_raises(self):
        with pytest.raises(ValueError):
            mu.curve_semi_landmarks(WAVY, {"n": 1, "fit": FIT3})


# --------------------------------------------------------------------------- #
# The fit is part of the curve scheme and survives rebuilding it
# --------------------------------------------------------------------------- #


class TestSchemeCarriesFit:
    def test_build_curve_config_keeps_a_fit(self):
        config = mu.build_curve_config(2, [{"n": 5, "fit": FIT3}, {"n": 4}])
        assert config[0]["fit"] == FIT3
        assert "fit" not in config[1]
        assert [c["start"] for c in config] == [2, 7]

    def test_build_curve_config_drops_an_unreadable_fit(self):
        config = mu.build_curve_config(0, [{"n": 5, "fit": {"type": "polynomial", "degree": -1}}])
        assert "fit" not in config[0]

    def test_scheme_entries_round_trip(self):
        config = mu.build_curve_config(
            3,
            [{"n": 5, "name": "a", "desc": "d", "fit": FIT3}, {"n": 8, "name": "b"}],
        )
        assert mu.build_curve_config(3, mu.curve_scheme_entries(config)) == config

    def test_scheme_entries_copy_the_fit(self):
        config = mu.build_curve_config(0, [{"n": 5, "fit": FIT3}])
        entries = mu.curve_scheme_entries(config)
        entries[0]["fit"]["degree"] = 9
        assert config[0]["fit"]["degree"] == 3


@pytest.fixture
def setup_database(bound_database):
    yield bound_database(SqliteDatabase(":memory:"), [mm.MdDataset, mm.MdObject])


class TestDatasetUsesFit:
    def test_analysis_merges_the_fitted_semi_landmarks(self, setup_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        curve = {"id": "curve1", "n": 6, "method": "equidistant", "start": 2, "fit": FIT3}
        ds.set_curve_config([curve])
        ds.save()
        obj = mm.MdObject.create(object_name="o", dataset=ds, landmark_str="0\t0\n40\t0")
        obj.set_curve_raw({"curve1": WAVY})
        obj.save()

        ops = mm.MdDatasetOps(ds)

        landmarks = ops.object_list[0].landmark_list
        assert len(landmarks) == 8
        np.testing.assert_allclose(landmarks[2:], mu.curve_semi_landmarks(WAVY, curve))

    def test_deleting_a_curve_keeps_the_others_fits(self, setup_database):
        ds = mm.MdDataset.create(dataset_name="D", dimension=2)
        ds.set_curve_config(mu.build_curve_config(2, [{"n": 5}, {"n": 4, "name": "b", "fit": FIT3}]))
        ds.save()

        mm.delete_curve_from_dataset(ds, 0)

        config = mm.MdDataset.get_by_id(ds.id).get_curve_config()
        assert [(c["id"], c["name"], c.get("fit")) for c in config] == [("curve1", "b", FIT3)]


# --------------------------------------------------------------------------- #
# The new-curve dialog
# --------------------------------------------------------------------------- #


class TestNewCurveDialog:
    def test_defaults_without_fit(self, qtbot):
        dlg = NewCurveDialog(n=12)
        qtbot.addWidget(dlg)
        assert dlg.semi_landmark_count() == 12
        assert dlg.fit_degree() is None
        assert not dlg.cbxFit.isChecked()
        assert not dlg.spnDegree.isEnabled()
        assert dlg.spnDegree.value() == mu.CURVE_FIT_DEFAULT_DEGREE

    def test_starts_from_a_given_fit(self, qtbot):
        dlg = NewCurveDialog(n=8, fit_degree=5)
        qtbot.addWidget(dlg)
        assert dlg.cbxFit.isChecked()
        assert dlg.spnDegree.isEnabled()
        assert dlg.fit_degree() == 5

    def test_checking_fit_enables_the_degree(self, qtbot):
        dlg = NewCurveDialog()
        qtbot.addWidget(dlg)
        dlg.cbxFit.setChecked(True)
        assert dlg.spnDegree.isEnabled()
        dlg.spnDegree.setValue(2)
        assert dlg.fit_degree() == 2
        dlg.cbxFit.setChecked(False)
        assert dlg.fit_degree() is None

    def test_ranges(self, qtbot):
        dlg = NewCurveDialog(n=1)
        qtbot.addWidget(dlg)
        assert dlg.semi_landmark_count() == 2
        assert (dlg.spnDegree.minimum(), dlg.spnDegree.maximum()) == (1, mu.CURVE_FIT_MAX_DEGREE)


# --------------------------------------------------------------------------- #
# Object dialog: asking for, showing and changing a curve's fit
# --------------------------------------------------------------------------- #


class TestObjectDialogFit:
    def test_new_curve_takes_the_fit_from_the_prompt(self, qtbot):
        dlg = _build_dialog(qtbot)
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=(8, 3)) as prompt:
            dlg.finish_curve([[0, 0], [5, 3], [10, 0]])
        prompt.assert_called_once_with(10, None)
        assert dlg.curve_config[0]["n"] == 8
        assert dlg.curve_config[0]["fit"] == FIT3

    def test_new_curve_without_fit_has_no_fit_key(self, qtbot):
        dlg = _build_dialog(qtbot)
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=(8, None)):
            dlg.finish_curve([[0, 0], [10, 0]])
        assert "fit" not in dlg.curve_config[0]

    def test_prompt_defaults_to_the_previous_curve(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = mu.build_curve_config(2, [{"n": 7, "name": "a", "fit": {"type": "polynomial", "degree": 4}}])
        dlg.curve_raw_map = {"curve1": [[0, 0], [1, 1]]}
        with patch.object(ObjectDialog, "_ask_new_curve_settings", return_value=(6, None)) as prompt:
            dlg.finish_curve([[2, 2], [3, 3]])
        prompt.assert_called_once_with(7, 4)
        # The existing curve keeps its name and fit through the rebuild.
        assert dlg.curve_config[0]["name"] == "a"
        assert dlg.curve_config[0]["fit"]["degree"] == 4
        assert "fit" not in dlg.curve_config[1]

    def test_table_shows_the_fit(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = mu.build_curve_config(2, [{"n": 5, "fit": FIT3}, {"n": 4}])
        dlg.show_curves()
        assert dlg.curveTable.cellWidget(0, 2).currentData() == 3
        assert dlg.curveTable.cellWidget(1, 2).currentData() is None

    def test_choosing_a_fit_in_the_table_updates_the_scheme(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = mu.build_curve_config(2, [{"n": 5}, {"n": 4}])
        dlg._orig_curve_config = [dict(c) for c in dlg.curve_config]
        dlg.show_curves()
        combo = dlg.curveTable.cellWidget(1, 2)
        combo.setCurrentIndex(combo.findData(2))
        assert dlg.curve_config[1]["fit"] == {"type": "polynomial", "degree": 2}
        assert "fit" not in dlg.curve_config[0]
        assert dlg._has_unsaved_curve_changes()
        combo.setCurrentIndex(0)
        assert "fit" not in dlg.curve_config[1]

    def test_editing_n_keeps_the_fit(self, qtbot):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = mu.build_curve_config(2, [{"n": 5, "fit": FIT3}, {"n": 4}])
        dlg.show_curves()
        dlg.curveTable.item(0, 1).setText("9")
        assert dlg.curve_config[0]["n"] == 9
        assert dlg.curve_config[0]["fit"] == FIT3
        assert dlg.curve_config[1]["start"] == 11

    def test_unlisted_degree_is_shown_as_is(self, qtbot):
        dlg = _build_dialog(qtbot)
        degree = mu.CURVE_FIT_MAX_DEGREE + 2
        dlg.curve_config = mu.build_curve_config(2, [{"n": 5, "fit": {"type": "polynomial", "degree": degree}}])
        dlg.show_curves()
        assert dlg.curveTable.cellWidget(0, 2).currentData() == degree


class TestDatasetDialogKeepsFit:
    def test_populate_then_build_keeps_the_fit(self, qtbot):
        dlg = DatasetDialog.__new__(DatasetDialog)
        dlg.edtFixedCount = QLineEdit()
        dlg.curveTable = QTableWidget(0, 4)
        qtbot.addWidget(dlg.edtFixedCount)
        qtbot.addWidget(dlg.curveTable)
        config = mu.build_curve_config(3, [{"n": 5, "name": "a", "fit": FIT3}, {"n": 4, "name": "b"}])
        dlg.edtFixedCount.setText("3")
        dlg._populate_curve_table(config)
        assert dlg.curveTable.item(0, 0).data(Qt.UserRole) == 3
        assert dlg._build_curve_config() == config


class _FitDlg:
    def __init__(self, raw, curve):
        self.curve_raw_map = {"curve1": raw}
        self.curve_anchor_map = {}
        self.curve_config = [curve]


class TestViewerUsesFit:
    def test_displayed_semi_landmarks_follow_the_fit(self, qtbot):
        curve = {"id": "curve1", "n": 6, "method": "equidistant", "start": 0, "fit": FIT3}
        v = ObjectViewer2D()
        qtbot.addWidget(v)
        v.object_dialog = _FitDlg(WAVY, curve)
        np.testing.assert_allclose(v._derived_semi_landmarks(), mu.curve_semi_landmarks(WAVY, curve))


# --------------------------------------------------------------------------- #
# The fitted curve as an equation
# --------------------------------------------------------------------------- #


def _evaluate(coefficients, t):
    return np.stack(
        [np.polynomial.polynomial.polyval(t, coefficients[:, j]) for j in range(coefficients.shape[1])], axis=1
    )


class TestPolynomialFitCoefficients:
    @pytest.mark.parametrize("degree", range(1, mu.CURVE_FIT_MAX_DEGREE + 1))
    def test_the_equation_is_the_fitted_curve(self, degree):
        coefficients = mu.polynomial_fit_coefficients(WAVY, degree)
        assert coefficients.shape == (degree + 1, 2)
        fitted = np.array(mu.fit_polyline_polynomial(WAVY, degree))
        np.testing.assert_allclose(_evaluate(coefficients, np.linspace(0, 1, len(fitted))), fitted, atol=1e-6)

    def test_passes_through_both_ends(self):
        coefficients = mu.polynomial_fit_coefficients(WAVY, 4)
        np.testing.assert_allclose(coefficients[0], WAVY[0], atol=1e-9)
        np.testing.assert_allclose(coefficients.sum(axis=0), WAVY[-1], atol=1e-9)

    def test_degree_one_is_the_chord(self):
        coefficients = mu.polynomial_fit_coefficients([[1.0, 2.0], [3.0, 7.0], [5.0, 4.0]], 1)
        np.testing.assert_allclose(coefficients, [[1.0, 2.0], [4.0, 2.0]])


class TestFormatPolynomial:
    @pytest.mark.parametrize(
        ("coefficients", "expected"),
        [
            ([1.0, -2.0, 0.0, 3.5], "1 - 2·t + 3.5·t³"),
            ([-1.5, 0.0, 2.0], "-1.5 + 2·t²"),
            ([0.0, 0.25], "0.25·t"),
            ([0.0, 0.0], "0"),
            ([0.0] * 10 + [1.0], "1·t¹⁰"),
            ([123456789.0], "1.23457e+08"),
        ],
    )
    def test_writes_lowest_power_first(self, coefficients, expected):
        assert mu.format_polynomial(coefficients) == expected


class TestCurveFitDialog:
    def _dialog(self, qtbot, raw=WAVY, degree=3):
        changes = []
        dlg = CurveFitDialog(None, "Curve 1", raw, degree, on_change=changes.append)
        qtbot.addWidget(dlg)
        return dlg, changes

    def test_shows_the_equation_and_coefficients(self, qtbot):
        dlg, changes = self._dialog(qtbot)
        text = dlg.edtEquation.toPlainText()
        coefficients = mu.polynomial_fit_coefficients(WAVY, 3)
        assert f"x(t) = {mu.format_polynomial(coefficients[:, 0])}" in text
        assert f"y(t) = {mu.format_polynomial(coefficients[:, 1])}" in text
        table = [line.split("\t") for line in text.splitlines() if line[:1].isdigit() and "\t" in line]
        assert len(table) == 4
        np.testing.assert_allclose([[float(v) for v in row[1:]] for row in table], coefficients, atol=1e-9)
        assert changes == []  # opening changes nothing

    def test_changing_the_degree_reports_it_and_rewrites_the_equation(self, qtbot):
        dlg, changes = self._dialog(qtbot)
        dlg.spnDegree.setValue(5)
        assert changes == [5]
        coefficients = mu.polynomial_fit_coefficients(WAVY, 5)
        assert f"x(t) = {mu.format_polynomial(coefficients[:, 0])}" in dlg.edtEquation.toPlainText()

    def test_turning_the_fit_off_and_on(self, qtbot):
        dlg, changes = self._dialog(qtbot)
        dlg.cbxFit.setChecked(False)
        assert not dlg.spnDegree.isEnabled()
        assert "x(t)" not in dlg.edtEquation.toPlainText()
        assert not dlg.btnCopy.isEnabled()
        dlg.cbxFit.setChecked(True)
        assert changes == [None, 3]

    def test_untraced_curve_has_no_equation_but_a_fit(self, qtbot):
        dlg, changes = self._dialog(qtbot, raw=None)
        assert "x(t)" not in dlg.edtEquation.toPlainText()
        dlg.spnDegree.setValue(2)
        assert changes == [2]

    def test_copy(self, qtbot):
        dlg, _ = self._dialog(qtbot)
        dlg.btnCopy.click()
        assert QApplication.clipboard().text() == dlg.edtEquation.toPlainText()


class _FakeFitDialog:
    """Stands in for CurveFitDialog: tries the given degrees, then OK or Cancel."""

    tries: tuple = ()
    result = QDialog.Accepted
    opened_with = None

    def __init__(self, parent, title, raw, degree, on_change=None):
        type(self).opened_with = (title, raw, degree)
        self.on_change = on_change

    def exec_(self):
        for degree in self.tries:
            self.on_change(degree)
        return self.result


class TestObjectDialogFitDialog:
    def _dlg(self, qtbot, curves):
        dlg = _build_dialog(qtbot)
        dlg.curve_config = mu.build_curve_config(2, curves)
        dlg.curve_raw_map = {"curve1": WAVY}
        dlg.show_curves()
        return dlg

    def _open(self, dlg, tries, result, curve_id="curve1"):
        fake = type("Fake", (_FakeFitDialog,), {"tries": tries, "result": result})
        with patch("dialogs.object_dialog.CurveFitDialog", fake):
            dlg.open_curve_fit_dialog(curve_id)
        return fake

    def test_opens_with_the_curve_trace_and_degree(self, qtbot):
        dlg = self._dlg(qtbot, [{"n": 5, "name": "margin", "fit": FIT3}])
        fake = self._open(dlg, (), QDialog.Accepted)
        assert fake.opened_with == ("Curve 1 (margin)", WAVY, 3)

    def test_ok_keeps_the_last_degree_tried(self, qtbot):
        dlg = self._dlg(qtbot, [{"n": 5, "fit": FIT3}])
        self._open(dlg, (4, 6), QDialog.Accepted)
        assert dlg.curve_config[0]["fit"] == {"type": "polynomial", "degree": 6}
        assert dlg.curveTable.cellWidget(0, 2).currentData() == 6

    def test_can_fit_a_curve_that_had_no_fit(self, qtbot):
        dlg = self._dlg(qtbot, [{"n": 5}])
        self._open(dlg, (2,), QDialog.Accepted)
        assert dlg.curve_config[0]["fit"] == {"type": "polynomial", "degree": 2}

    def test_cancel_puts_back_the_fit(self, qtbot):
        dlg = self._dlg(qtbot, [{"n": 5, "fit": FIT3}])
        self._open(dlg, (5, None), QDialog.Rejected)
        assert dlg.curve_config[0]["fit"] == FIT3
        assert dlg.curveTable.cellWidget(0, 2).currentData() == 3

    def test_cancel_leaves_an_unfitted_curve_unfitted(self, qtbot):
        dlg = self._dlg(qtbot, [{"n": 5}])
        self._open(dlg, (5,), QDialog.Rejected)
        assert "fit" not in dlg.curve_config[0]

    def test_cancel_keeps_a_fit_this_version_cannot_read(self, qtbot):
        dlg = self._dlg(qtbot, [{"n": 5}])
        foreign = {"type": "spline", "smoothing": 0.5}
        dlg.curve_config[0]["fit"] = dict(foreign)
        self._open(dlg, (3,), QDialog.Rejected)
        assert dlg.curve_config[0]["fit"] == foreign

    def test_unknown_curve_is_ignored(self, qtbot):
        dlg = self._dlg(qtbot, [{"n": 5}])
        fake = type("Fake", (_FakeFitDialog,), {"opened_with": None})
        with patch("dialogs.object_dialog.CurveFitDialog", fake):
            dlg.open_curve_fit_dialog("curve9")
        assert fake.opened_with is None
