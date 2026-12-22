"""Structured record of why an analysis was refused, for the in-app help.

The analysis gates in :mod:`ModanController` tell the user what is wrong in a
warning, which is text: nothing afterwards can tell *which* check failed, on
which objects. This module keeps the last such refusal as data, so an offline
help panel (AppDocent) can answer "why won't my missing landmarks fill in?" from
what actually happened rather than from a guess.

The state handed over follows AppDocent's state format v1 (its
``docs/state-format.md``, the contract between the two repositories):

- References, never names or coordinates. Objects and datasets are
  ``"local:<id>"``; the app fills in names only when it shows an answer.
- Landmark numbers are the ones on screen, 1-based.
- Every diagnostic carries the dataset and the data revision
  (:func:`MdModel.data_revision`) it was made at. When either differs from the
  current state the help panel must not use it, which is what keeps it from
  answering about data the user has since fixed.

The record is process-wide, not held by a dialog: the analysis dialog is modal
and is gone by the time anyone asks.

Nothing here may change what the gates do. Recording is called just before a
gate warns or raises, and a failure to record is logged and swallowed by the
caller.
"""

import logging

import MdModel

logger = logging.getLogger(__name__)

STATE_FORMAT = 1
APP_NAME = "modan2"

# Where a diagnostic was recorded.
SOURCE_GENERAL_ANALYSIS = "general_analysis"  # ModanController._validate_dataset_for_general_analysis
SOURCE_ANALYSIS_RUN = "analysis_run"  # ModanController._prepare_landmarks, inside run_analysis

LANDMARK_COUNT_MISMATCH = "landmark_count_mismatch"
UNIMPUTABLE_LANDMARKS = "unimputable_landmarks"
UNFITTABLE_OBJECTS = "unfittable_objects"

_last_diagnostic = None


def ref(item):
    """``"local:<id>"`` for a dataset, an object (or its ``MdObjectOps``), or a bare id."""
    if item is None:
        return None
    return f"local:{getattr(item, 'id', item)}"


def object_id_from_ref(value):
    """The id in a ``"local:<id>"`` reference, or ``None`` if it is not one."""
    if not isinstance(value, str) or not value.startswith("local:"):
        return None
    try:
        return int(value[len("local:") :])
    except ValueError:
        return None


def _missing(obj, row, axis):
    landmarks = obj.landmark_list or []
    return row >= len(landmarks) or axis >= len(landmarks[row]) or landmarks[row][axis] is None


def landmark_count_mismatch_values(objects, mismatch):
    """Values for what :func:`MdModel.find_landmark_count_mismatch`` returned on ``objects`."""
    obj, expected, found = mismatch
    return {
        "object_ref": ref(obj),
        # find_landmark_count_mismatch measures everything against the first object.
        "reference_ref": ref(list(objects)[0]),
        "expected": expected,
        "found": found,
        "direction": "fewer" if found < expected else "more",
    }


def unimputable_landmarks_values(objects, rows, dimension):
    """Values for what :func:`MdModel.find_unimputable_landmarks`` returned on ``objects`.

    ``coverage`` is ``"whole"`` when every coordinate of every reported landmark is
    missing in every object, ``"partial"`` when for some of them only an axis is.
    """
    objects = list(objects)
    whole = all(_missing(obj, row, axis) for row in rows for obj in objects for axis in range(dimension))
    return {
        "landmarks": [row + 1 for row in rows],
        "coverage": "whole" if whole else "partial",
    }


def unfittable_objects_values(unfittable, dimension):
    """Values for what :func:`MdModel.find_unfittable_objects` returned."""
    return {
        "object_refs": [ref(obj) for obj, _ in unfittable],
        "first_object_ref": ref(unfittable[0][0]),
        "recorded": [recorded for _, recorded in unfittable],
        # The similarity fit needs as many shared landmarks as there are dimensions.
        "required": dimension,
        "dimension": dimension,
        "offenders": "one" if len(unfittable) == 1 else "many",
    }


def record(diagnostic_id, values, *, source, dataset):
    """Keep ``diagnostic_id`` as the last diagnostic, stamped with the current revision."""
    global _last_diagnostic
    _last_diagnostic = {
        "id": diagnostic_id,
        "source": source,
        "dataset_ref": ref(dataset),
        "revision": MdModel.data_revision(),
        "values": values,
    }
    logger.debug("Recorded diagnostic %s from %s", diagnostic_id, source)
    return _last_diagnostic


def last_diagnostic():
    """The last diagnostic recorded, or ``None``. A copy: callers cannot alter the record."""
    if _last_diagnostic is None:
        return None
    return {**_last_diagnostic, "values": dict(_last_diagnostic["values"])}


def discard_for(dataset):
    """Forget the last diagnostic if it is about ``dataset`` (which has just passed)."""
    global _last_diagnostic
    if _last_diagnostic is not None and _last_diagnostic["dataset_ref"] == ref(dataset):
        _last_diagnostic = None


def clear():
    """Forget the last diagnostic."""
    global _last_diagnostic
    _last_diagnostic = None


def current_state(dataset, ui_lang, actions=()):
    """The app's state in AppDocent's state format v1.

    Args:
        dataset: the dataset open now, or ``None``. The main window's selection,
            not ``ModanController.current_dataset``, which the main window does not
            keep in step with what is shown.
        ui_lang: the language the UI is shown in (``"en"``, ``"ko"``).
        actions: what the app can do for the user right now, by name.

    The diagnostic is the last one recorded, whatever dataset or revision it was
    made at; comparing those with ``dataset_ref`` and ``revision`` is the reader's
    job, by the format's rules.
    """
    return {
        "format": STATE_FORMAT,
        "app": APP_NAME,
        "ui_lang": ui_lang,
        "dataset_ref": ref(dataset),
        "revision": MdModel.data_revision(),
        "diagnostic": last_diagnostic(),
        "actions": list(actions),
    }
