"""The analysis gates leave a structured diagnostic behind, for the in-app help.

AppDocent (an offline help panel) answers "why won't this analyse?" from the
state in its format v1: the last diagnostic, stamped with the dataset and the
data revision it was made at. These tests pin the values each diagnostic
carries, that the gates' own behaviour -- warning text, return value, exception
-- is unchanged, and that every save or delete moves the revision, so a
diagnostic about data the user has since fixed can be recognised as stale.
"""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from peewee import SqliteDatabase

import MdDiagnostics
import MdModel
from MdModel import MdAnalysis, MdDataset, MdImage, MdObject, MdThreeDModel

test_db = SqliteDatabase(":memory:")

NAMES = ["Specimen-A", "Specimen-B", "Specimen-C", "Specimen-D", "Specimen-E"]


@pytest.fixture
def db(bound_database):
    yield bound_database(test_db, [MdDataset, MdObject, MdImage, MdThreeDModel, MdAnalysis])


@pytest.fixture(autouse=True)
def _fresh_record():
    MdDiagnostics.clear()
    yield
    MdDiagnostics.clear()


@pytest.fixture
def warnings(monkeypatch):
    """Capture the gate's warnings instead of showing them."""
    import MdHelpers

    shown = []
    monkeypatch.setattr(MdHelpers, "show_warning", lambda parent, message: shown.append(message))
    return shown


@pytest.fixture
def controller(qapp):
    import ModanController

    return ModanController.ModanController()


def _row(i, dimension, id_):
    return "\t".join(str(float((i * (d + 1)) % 7 + id_ / 10)) for d in range(dimension))


def _landmarks(count, dimension, id_, gaps=()):
    """`count` landmark rows; `gaps` holds (row, axis or None for the whole row)."""
    rows = [_row(i, dimension, id_).split("\t") for i in range(count)]
    for row, axis in gaps:
        for d in range(dimension) if axis is None else [axis]:
            rows[row][d] = "Missing"
    return "\n".join("\t".join(r) for r in rows)


def _dataset(count=12, dimension=2, counts=None, gaps=None):
    counts = counts or {}
    gaps = gaps or {}
    ds = MdDataset.create(dataset_name="d", dataset_desc="x", dimension=dimension)
    objects = []
    for i, name in enumerate(NAMES):
        landmark_str = _landmarks(counts.get(name, count), dimension, i + 1, gaps.get(name, ()))
        objects.append(MdObject.create(dataset=ds, object_name=name, sequence=i, landmark_str=landmark_str))
    return ds, objects


def ref(item):
    return f"local:{item.id}"


SHORT = [(i, None) for i in range(2, 8)]  # leaves rows 0 and 1 recorded

CASES = {
    "fewer": {"counts": {"Specimen-B": 11}},
    "more": {"counts": {"Specimen-B": 13}},
    "missing_everywhere": {"gaps": {n: [(6, None)] for n in NAMES}},
    "one_axis_missing_everywhere": {"gaps": {n: [(6, 1)] for n in NAMES}},
    "too_few_recorded_3d": {"count": 8, "dimension": 3, "gaps": {"Specimen-C": SHORT}},
    "too_few_recorded_3d_many": {"count": 8, "dimension": 3, "gaps": {"Specimen-C": SHORT, "Specimen-D": SHORT}},
}


def _expected(case, ds, objects):
    """The diagnostic AppDocent's fixtures expect for each case (modan2_states.json)."""
    a, b, c, d = objects[0], objects[1], objects[2], objects[3]
    return {
        "fewer": (
            "landmark_count_mismatch",
            {"object_ref": ref(b), "reference_ref": ref(a), "expected": 12, "found": 11, "direction": "fewer"},
        ),
        "more": (
            "landmark_count_mismatch",
            {"object_ref": ref(b), "reference_ref": ref(a), "expected": 12, "found": 13, "direction": "more"},
        ),
        "missing_everywhere": ("unimputable_landmarks", {"landmarks": [7], "coverage": "whole"}),
        "one_axis_missing_everywhere": ("unimputable_landmarks", {"landmarks": [7], "coverage": "partial"}),
        "too_few_recorded_3d": (
            "unfittable_objects",
            {
                "object_refs": [ref(c)],
                "first_object_ref": ref(c),
                "recorded": [2],
                "required": 3,
                "dimension": 3,
                "offenders": "one",
            },
        ),
        "too_few_recorded_3d_many": (
            "unfittable_objects",
            {
                "object_refs": [ref(c), ref(d)],
                "first_object_ref": ref(c),
                "recorded": [2, 2],
                "required": 3,
                "dimension": 3,
                "offenders": "many",
            },
        ),
    }[case]


class TestGeneralAnalysisGate:
    @pytest.mark.parametrize("case", list(CASES))
    def test_records_the_diagnostic(self, case, db, controller, warnings):
        ds, objects = _dataset(**CASES[case])
        assert controller.validate_dataset_for_analysis(ds) is False
        diagnostic_id, values = _expected(case, ds, objects)
        assert MdDiagnostics.last_diagnostic() == {
            "id": diagnostic_id,
            "source": "general_analysis",
            "dataset_ref": ref(ds),
            "revision": MdModel.data_revision(),
            "values": values,
        }

    def test_complete_data_records_nothing(self, db, controller, warnings):
        ds, _ = _dataset()
        assert controller.validate_dataset_for_analysis(ds) is True
        assert MdDiagnostics.last_diagnostic() is None
        assert warnings == []

    def test_two_recorded_landmarks_suffice_in_2d(self, db, controller, warnings):
        ds, _ = _dataset(count=8, gaps={"Specimen-C": SHORT})
        assert controller.validate_dataset_for_analysis(ds) is True
        assert MdDiagnostics.last_diagnostic() is None

    def test_warning_text_is_unchanged(self, db, controller, warnings):
        ds, _ = _dataset(counts={"Specimen-B": 11})
        controller.validate_dataset_for_analysis(ds)
        assert warnings == [
            "Object 'Specimen-B' has 11 landmarks but this dataset expects 12. "
            'Open the object and use "Insert Missing" to add a placeholder at each '
            "position that was not recorded."
        ]

    @pytest.mark.parametrize(
        "case, text",
        [
            ("missing_everywhere", "Landmark 7 is missing in every object, so there is nothing to estimate it from."),
            ("too_few_recorded_3d", "Object 'Specimen-C' records 2 landmarks, so its missing landmarks cannot be"),
        ],
    )
    def test_other_warnings_are_unchanged(self, case, text, db, controller, warnings):
        ds, _ = _dataset(**CASES[case])
        controller.validate_dataset_for_analysis(ds)
        assert len(warnings) == 1
        assert warnings[0].startswith(text)

    def test_a_fault_in_recording_does_not_change_the_gate(self, db, controller, warnings, monkeypatch):
        def broken(*_args):
            raise RuntimeError("boom")

        monkeypatch.setattr(MdDiagnostics, "landmark_count_mismatch_values", broken)
        ds, _ = _dataset(counts={"Specimen-B": 11})
        assert controller.validate_dataset_for_analysis(ds) is False
        assert len(warnings) == 1 and "Insert Missing" in warnings[0]
        assert MdDiagnostics.last_diagnostic() is None

    def test_passing_again_forgets_the_diagnostic(self, db, controller, warnings):
        ds, objects = _dataset(counts={"Specimen-B": 11})
        controller.validate_dataset_for_analysis(ds)
        assert MdDiagnostics.last_diagnostic() is not None
        objects[1].landmark_str = _landmarks(12, 2, 2)
        objects[1].save()
        assert controller.validate_dataset_for_analysis(ds) is True
        assert MdDiagnostics.last_diagnostic() is None

    def test_another_dataset_passing_keeps_it(self, db, controller, warnings):
        broken, _ = _dataset(counts={"Specimen-B": 11})
        fine, _ = _dataset()
        controller.validate_dataset_for_analysis(broken)
        controller.validate_dataset_for_analysis(fine)
        assert MdDiagnostics.last_diagnostic()["dataset_ref"] == ref(broken)


class TestAnalysisRunGate:
    """The same checks inside run_analysis raise rather than warn."""

    @pytest.mark.parametrize("case", list(CASES))
    def test_records_the_diagnostic(self, case, db, controller):
        from ModanController import landmark_mismatch_message, unfittable_objects_message, unimputable_landmarks_message

        ds, objects = _dataset(**CASES[case])
        controller.current_dataset = ds
        with pytest.raises(ValueError) as excinfo:
            controller._prepare_landmarks()
        diagnostic_id, values = _expected(case, ds, objects)
        diagnostic = MdDiagnostics.last_diagnostic()
        assert diagnostic["id"] == diagnostic_id
        assert diagnostic["source"] == "analysis_run"
        assert diagnostic["dataset_ref"] == ref(ds)
        assert diagnostic["values"] == values
        # The exception is what it was.
        message = str(excinfo.value)
        if diagnostic_id == "landmark_count_mismatch":
            assert message == landmark_mismatch_message(objects[1], 12, values["found"])
        elif diagnostic_id == "unimputable_landmarks":
            assert message == unimputable_landmarks_message([6])
        else:
            by_ref = {ref(o): o for o in objects}
            offenders = [(by_ref[r], n) for r, n in zip(values["object_refs"], values["recorded"], strict=True)]
            assert message == unfittable_objects_message(offenders, 3)

    def test_complete_data_records_nothing(self, db, controller):
        ds, _ = _dataset()
        controller.current_dataset = ds
        controller._prepare_landmarks()
        assert MdDiagnostics.last_diagnostic() is None


class TestDataRevision:
    def test_creating_saving_and_deleting_objects_moves_it(self, db):
        ds, objects = _dataset()
        before = MdModel.data_revision()
        objects[0].object_desc = "edited"
        objects[0].save()
        after_save = MdModel.data_revision()
        assert after_save > before
        objects[1].delete_instance()
        assert MdModel.data_revision() > after_save
        new = MdObject.create(dataset=ds, object_name="F", landmark_str=_landmarks(12, 2, 9))
        assert new.id is not None
        assert MdModel.data_revision() > after_save + 1

    def test_dataset_changes_move_it(self, db):
        ds, _ = _dataset()
        before = MdModel.data_revision()
        ds.dataset_desc = "edited"
        ds.save()
        mid = MdModel.data_revision()
        assert mid > before
        ds.delete_instance(recursive=True)
        assert MdModel.data_revision() > mid

    def test_controller_edits_move_it(self, db, controller):
        ds, objects = _dataset()
        before = MdModel.data_revision()
        assert controller.update_object(objects[0].id, object_desc="via controller")
        mid = MdModel.data_revision()
        assert mid > before
        controller.delete_object(objects[1].id)
        assert MdModel.data_revision() > mid

    def test_a_fix_makes_the_diagnostic_stale(self, db, controller, warnings):
        """Dialogs save straight through the model, so the revision is counted there."""
        ds, objects = _dataset(counts={"Specimen-B": 11})
        controller.validate_dataset_for_analysis(ds)
        recorded = MdDiagnostics.last_diagnostic()["revision"]
        assert MdDiagnostics.current_state(ds, "en")["revision"] == recorded
        # What ObjectDialog does on save: write the landmarks and save the object.
        objects[1].landmark_str = _landmarks(12, 2, 2)
        objects[1].save()
        state = MdDiagnostics.current_state(ds, "en")
        assert state["diagnostic"]["revision"] == recorded
        assert state["revision"] != recorded


class TestState:
    def test_shape_of_the_state(self, db, controller, warnings):
        ds, objects = _dataset(counts={"Specimen-B": 11})
        controller.validate_dataset_for_analysis(ds)
        state = MdDiagnostics.current_state(ds, "ko", actions=["open_object"])
        assert state == {
            "format": 1,
            "app": "modan2",
            "ui_lang": "ko",
            "dataset_ref": ref(ds),
            "revision": MdModel.data_revision(),
            "diagnostic": MdDiagnostics.last_diagnostic(),
            "actions": ["open_object"],
        }
        json.dumps(state)  # plain data only

    def test_no_names_or_coordinates(self, db, controller, warnings):
        ds, objects = _dataset(counts={"Specimen-B": 11})
        controller.validate_dataset_for_analysis(ds)
        text = json.dumps(MdDiagnostics.current_state(ds, "en"))
        for name in NAMES:
            assert name not in text
        assert objects[1].landmark_str.split("\t")[0] not in text

    def test_nothing_open_and_nothing_recorded(self):
        state = MdDiagnostics.current_state(None, "en")
        assert state["dataset_ref"] is None
        assert state["diagnostic"] is None
        assert state["actions"] == []

    def test_the_record_cannot_be_altered_through_the_state(self, db, controller, warnings):
        ds, _ = _dataset(counts={"Specimen-B": 11})
        controller.validate_dataset_for_analysis(ds)
        MdDiagnostics.current_state(ds, "en")["diagnostic"]["values"]["found"] = 99
        assert MdDiagnostics.last_diagnostic()["values"]["found"] == 11

    def test_the_diagnostic_outlives_the_controller(self, db, qapp, warnings):
        """The analysis dialog is modal and gone by the time anyone asks."""
        import ModanController

        ds, _ = _dataset(counts={"Specimen-B": 11})
        ModanController.ModanController().validate_dataset_for_analysis(ds)
        assert MdDiagnostics.current_state(ds, "en")["diagnostic"]["id"] == "landmark_count_mismatch"
