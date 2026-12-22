"""
Controller layer for Modan2 application.
Handles business logic and coordinates between View and Model.
"""

import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

from PyQt5.QtCore import QObject, pyqtSignal

import MdDiagnostics
import MdModel
import MdStatistics
import MdUtils as mu


def _record_diagnostic(diagnostic_id, make_values, source, dataset):
    """Keep a structured record of a gate's refusal (MdDiagnostics), never failing.

    `make_values` is called here rather than by the gate so that a fault in
    building the record cannot change what the gate does: the user must see the
    same warning, or get the same exception, as without it.
    """
    try:
        MdDiagnostics.record(diagnostic_id, make_values(), source=source, dataset=dataset)
    except Exception:
        logging.getLogger(__name__).exception("Could not record diagnostic %s", diagnostic_id)


def _discard_diagnostic(dataset):
    """The dataset has passed every check a diagnostic could be about; forget it."""
    try:
        MdDiagnostics.discard_for(dataset)
    except Exception:
        logging.getLogger(__name__).exception("Could not discard diagnostic")


def landmark_mismatch_message(obj, expected, found):
    """Explain a landmark-count mismatch and how to fix it.

    Every gate that can reject a dataset for this reason shares this wording, so
    the user is told the remedy — the "Insert Missing" button places a
    placeholder at a chosen position — rather than just that something is wrong.
    """
    return (
        f"Object '{getattr(obj, 'object_name', '?')}' has {found} landmarks "
        f"but this dataset expects {expected}. "
        f'Open the object and use "Insert Missing" to add a placeholder at each '
        f"position that was not recorded."
    )


def unimputable_landmarks_message(indices):
    """Explain landmarks that no object records, and how to resolve them.

    Shares one wording across every gate, like ``landmark_mismatch_message``.
    Landmark numbers are 1-based to match the object dialog's table.
    """
    numbers = ", ".join(str(i + 1) for i in indices)
    if len(indices) == 1:
        return (
            f"Landmark {numbers} is missing in every object, so there is nothing to "
            f"estimate it from. Record it in at least one object, or remove that "
            f"landmark from the dataset."
        )
    return (
        f"Landmarks {numbers} are missing in every object, so there is nothing to "
        f"estimate them from. Record each in at least one object, or remove those "
        f"landmarks from the dataset."
    )


def unfittable_objects_message(offenders, dimension):
    """Explain objects that record too few landmarks for their gaps to be estimated.

    ``offenders`` is what :func:`MdModel.find_unfittable_objects` returns. Shares
    one wording across every gate, like ``unimputable_landmarks_message``.
    """
    need = f"at least {dimension} recorded landmarks in {dimension}D data"
    if len(offenders) == 1:
        obj, recorded = offenders[0]
        return (
            f"Object '{getattr(obj, 'object_name', '?')}' records {recorded} "
            f"landmark{'' if recorded == 1 else 's'}, so its missing landmarks cannot be "
            f"estimated: that takes {need}. Record more landmarks on it, or remove it "
            f"from the dataset."
        )
    names = ", ".join(f"'{getattr(obj, 'object_name', '?')}' ({recorded})" for obj, recorded in offenders)
    return (
        f"Objects {names} record too few landmarks for their missing ones to be "
        f"estimated: that takes {need}. Record more landmarks on them, or remove them "
        f"from the dataset."
    )


class ModanController(QObject):
    """Main controller - handles business logic."""

    # Signals for View communication
    dataset_created = pyqtSignal(object)  # MdDataset
    dataset_updated = pyqtSignal(object)  # MdDataset
    dataset_deleted = pyqtSignal(int)  # dataset_id

    object_added = pyqtSignal(object)  # MdObject
    object_updated = pyqtSignal(object)  # MdObject
    object_deleted = pyqtSignal(int)  # object_id

    analysis_started = pyqtSignal(str)  # analysis_type
    analysis_progress = pyqtSignal(int)  # progress_percentage
    analysis_completed = pyqtSignal(object)  # MdAnalysis
    analysis_failed = pyqtSignal(str)  # error_message

    error_occurred = pyqtSignal(str)  # error_message
    warning_occurred = pyqtSignal(str)  # warning_message
    info_message = pyqtSignal(str)  # info_message

    def __init__(self, view=None):
        """Initialize controller.

        Args:
            view: Reference to main window (optional for testing)
        """
        super().__init__()
        self.view = view
        self.logger = logging.getLogger(__name__)

        # Current state
        self.current_dataset: MdModel.MdDataset | None = None
        self.current_object: MdModel.MdObject | None = None
        self.current_analysis: MdModel.MdAnalysis | None = None

        # Processing flags
        self._processing = False

    # ========== Dataset Operations ==========

    def create_dataset(
        self, name: str, desc: str, dimension: int, landmark_count: int, **kwargs
    ) -> MdModel.MdDataset | None:
        """Create a new dataset.

        Args:
            name: Dataset name
            desc: Dataset description
            dimension: 2 or 3
            landmark_count: Number of landmarks
            **kwargs: Additional parameters

        Returns:
            Created dataset or None if failed
        """
        try:
            self.logger.info(f"Creating dataset: {name} ({dimension}D, {landmark_count} landmarks)")

            # Validate inputs
            if not name.strip():
                raise ValueError("Dataset name cannot be empty")

            if dimension not in [2, 3]:
                raise ValueError("Dimension must be 2 or 3")

            if landmark_count < 0:
                raise ValueError("Landmark count must be non-negative")

            # Check for duplicate name
            existing = MdModel.MdDataset.select().where(MdModel.MdDataset.dataset_name == name)
            if existing.exists():
                raise ValueError(f"Dataset with name '{name}' already exists")

            # Create dataset. (landmark_count is validated/logged above but is not
            # a stored field — the count is derived from the dataset's objects.)
            dataset = MdModel.MdDataset.create(dataset_name=name, dataset_desc=desc, dimension=dimension, **kwargs)

            self.dataset_created.emit(dataset)
            self.info_message.emit(f"Dataset '{name}' created successfully")
            return dataset

        except Exception as e:
            self.logger.error(f"Failed to create dataset: {e}")
            self.error_occurred.emit(f"Failed to create dataset: {str(e)}")
            return None

    def update_dataset(self, dataset_id: int, **updates) -> bool:
        """Update dataset properties.

        Args:
            dataset_id: ID of dataset to update
            **updates: Fields to update

        Returns:
            True if successful, False otherwise
        """
        try:
            dataset = MdModel.MdDataset.get_by_id(dataset_id)

            for field, value in updates.items():
                if hasattr(dataset, field):
                    setattr(dataset, field, value)
                else:
                    self.logger.warning(f"Unknown dataset field: {field}")

            dataset.save()
            self.dataset_updated.emit(dataset)
            self.info_message.emit(f"Dataset '{dataset.dataset_name}' updated")
            return True

        except Exception as e:
            self.logger.error(f"Failed to update dataset {dataset_id}: {e}")
            self.error_occurred.emit(f"Failed to update dataset: {str(e)}")
            return False

    def delete_dataset(self, dataset_id: int, storage_directory: str | None = None) -> bool:
        """Delete dataset, all its objects, and their files.

        Args:
            dataset_id: ID of dataset to delete
            storage_directory: File storage root; defaults to the app's own

        Returns:
            True if successful, False otherwise
        """
        try:
            dataset = MdModel.MdDataset.get_by_id(dataset_id)
            dataset_name = dataset.dataset_name

            self.logger.info(f"Deleting dataset: {dataset_name}")

            objects_deleted = 0
            analyses_deleted = 0
            # Delete the dataset and all its children as a single transaction so a
            # mid-way failure cannot leave the database half-deleted.
            with MdModel.gDatabase.atomic():
                # Delete all related objects first
                for obj in dataset.object_list:
                    obj.delete_instance(recursive=True)
                    objects_deleted += 1

                # Delete all related analyses
                # Check if dataset has analyses (backref may be 'analysis_set' or similar)
                if hasattr(dataset, "analysis_set"):
                    for analysis in dataset.analysis_set:
                        analysis.delete_instance()
                        analyses_deleted += 1
                elif hasattr(dataset, "analyses"):
                    for analysis in dataset.analyses:
                        analysis.delete_instance()
                        analyses_deleted += 1

                # Delete the dataset itself
                dataset.delete_instance()

            # Every file of every object in this dataset lives under one
            # directory named after the dataset id, so the whole tree goes —
            # including the originals/ archive. Deleting the rows alone left it
            # on disk forever.
            self._remove_dataset_directory(dataset_id, storage_directory)

            # Clear current selection if it was the deleted dataset
            if self.current_dataset and self.current_dataset.id == dataset_id:
                self.current_dataset = None
                self.current_object = None
                self.current_analysis = None

            self.dataset_deleted.emit(dataset_id)
            self.info_message.emit(
                f"Dataset '{dataset_name}' deleted ({objects_deleted} objects, {analyses_deleted} analyses)"
            )
            return True

        except Exception as e:
            self.logger.error(f"Failed to delete dataset {dataset_id}: {e}")
            self.error_occurred.emit(f"Failed to delete dataset: {str(e)}")
            return False

    def set_current_dataset(self, dataset: MdModel.MdDataset | None):
        """Set currently selected dataset.

        Args:
            dataset: Dataset to select or None to clear selection
        """
        self.logger.debug(f"set_current_dataset called with: {dataset} (type: {type(dataset)})")
        self.current_dataset = dataset
        self.current_object = None  # Clear object selection

        if dataset:
            self.logger.debug(f"Current dataset set to: {dataset.dataset_name}")
        else:
            self.logger.debug("Dataset selection cleared")

    # ========== Object Operations ==========

    def new_object(self, dataset: MdModel.MdDataset) -> MdModel.MdObject:
        """An object for ``dataset`` that is not stored yet.

        For the object dialog, which stores it on Save (``save_object``):
        cancelling the dialog then leaves nothing behind, where creating the
        row first left an empty object in the dataset.
        """
        count = dataset.object_list.count()
        return MdModel.MdObject(dataset=dataset, object_name=f"Object_{count + 1}", sequence=count + 1)

    def create_object(self, object_name: str | None = None, object_desc: str = "") -> MdModel.MdObject | None:
        """Create a new empty object.

        Args:
            object_name: Name for the new object (auto-generated if None)
            object_desc: Description for the object

        Returns:
            Created object
        """
        self.logger.debug(f"create_object called, current_dataset: {self.current_dataset}")
        if not self.current_dataset:
            self.logger.error(f"No current dataset: {self.current_dataset}")
            self.error_occurred.emit("Please select a dataset first")
            return None

        try:
            # Generate name if not provided
            if not object_name:
                existing_count = len(self.current_dataset.object_list)
                object_name = f"Object_{existing_count + 1}"

            # Create object
            obj = MdModel.MdObject.create(
                dataset=self.current_dataset,
                object_name=object_name,
                object_desc=object_desc,
                sequence=len(self.current_dataset.object_list) + 1,
            )

            self.logger.info(f"Created new object: {object_name}")
            self.object_added.emit(obj)
            return obj

        except Exception as e:
            self.logger.error(f"Failed to create object: {e}")
            self.error_occurred.emit(f"Failed to create object: {str(e)}")
            return None

    def import_objects(self, file_paths: list[str]) -> list[MdModel.MdObject]:
        """Import objects from files.

        Args:
            file_paths: List of file paths to import

        Returns:
            List of successfully imported objects
        """
        if not self.current_dataset:
            self.error_occurred.emit("Please select a dataset first")
            return []

        if self._processing:
            self.warning_occurred.emit("Another operation is in progress")
            return []

        self._processing = True
        imported_objects = []

        try:
            self.logger.info(f"Importing {len(file_paths)} file(s)")

            for i, file_path in enumerate(file_paths):
                try:
                    # Update progress
                    progress = int((i / len(file_paths)) * 100)
                    self.analysis_progress.emit(progress)

                    objects = self._import_single_file(file_path)
                    imported_objects.extend(objects)

                except Exception as e:
                    self.logger.error(f"Failed to import {file_path}: {e}")
                    self.error_occurred.emit(f"Failed to import {Path(file_path).name}: {str(e)}")

            # Final progress
            self.analysis_progress.emit(100)

            self.info_message.emit(f"Imported {len(imported_objects)} object(s)")
            return imported_objects

        finally:
            self._processing = False

    def _import_single_file(self, file_path: str) -> list[MdModel.MdObject]:
        """Import objects from a single file.

        Args:
            file_path: Path to file to import

        Returns:
            List of imported objects
        """
        file_ext = Path(file_path).suffix.lower()

        self.logger.debug(f"Importing file: {file_path} (type: {file_ext})")

        if file_ext in [".tps", ".nts", ".txt"]:
            return self._import_landmark_file(file_path)
        if file_ext in [".jpg", ".jpeg", ".png", ".bmp", ".tiff"]:
            return [self._import_image_file(file_path)]
        if file_ext in [".obj", ".ply", ".stl"]:
            return [self._import_3d_file(file_path)]
        raise ValueError(f"Unsupported file type: {file_ext}")

    def _import_landmark_file(self, file_path: str) -> list[MdModel.MdObject]:
        """Import landmarks from TPS/NTS file.

        Args:
            file_path: Path to landmark file

        Returns:
            List of created objects
        """
        # Invariant: the public caller (import_objects) rejects a missing dataset
        # before delegating here. Also narrows the type for the checker below.
        assert self.current_dataset is not None  # noqa: S101 — type-narrowing invariant, not input validation
        try:
            # Read landmark data
            landmarks_data = mu.read_landmark_file(file_path)

            if not landmarks_data:
                raise ValueError("No landmarks found in file")

            objects = []
            # Import all specimens from this file as one transaction so a failure
            # part-way through does not leave the file half-imported.
            with MdModel.gDatabase.atomic():
                for idx, (specimen_name, landmarks) in enumerate(landmarks_data):
                    # Get expected landmark count from first object
                    first_obj = (
                        self.current_dataset.object_list.first()
                        if self.current_dataset.object_list.count() > 0
                        else None
                    )
                    # Positions, not recorded values — `landmarks` includes the
                    # missing ones, so the comparison must too.
                    expected_landmark_count = (
                        MdModel.landmark_position_count(first_obj) if first_obj else len(landmarks)
                    )

                    # Validate landmark count
                    if len(landmarks) != expected_landmark_count:
                        self.logger.warning(
                            f"Landmark count mismatch for {specimen_name}: "
                            f"expected {expected_landmark_count}, got {len(landmarks)}"
                        )

                    # Create object, then store the landmarks in the real
                    # `landmark_str` field via the model's packing helper.
                    obj = MdModel.MdObject.create(
                        dataset=self.current_dataset,
                        object_name=specimen_name or f"{Path(file_path).stem}_{idx + 1}",
                        object_desc=f"Imported from {Path(file_path).name}",
                    )
                    obj.landmark_list = landmarks
                    obj.pack_landmark()
                    obj.save()

                    objects.append(obj)

            # Notify observers only after the transaction has committed.
            for obj in objects:
                self.object_added.emit(obj)

            return objects

        except Exception as e:
            raise ValueError(f"Failed to read landmark file: {str(e)}") from e

    def _import_image_file(self, file_path: str) -> MdModel.MdObject:
        """Import image file.

        Args:
            file_path: Path to image file

        Returns:
            Created object
        """
        try:
            # Create the object first, then its image record (MdImage belongs to an
            # MdObject via the `object` FK — there is no `image` field on MdObject).
            # Wrapped in a transaction so a failure cannot orphan either row.
            with MdModel.gDatabase.atomic():
                obj = MdModel.MdObject.create(
                    dataset=self.current_dataset,
                    object_name=Path(file_path).stem,
                    object_desc=f"Image imported from {Path(file_path).name}",
                )
                MdModel.MdImage.create(object=obj, original_path=file_path, original_filename=Path(file_path).name)

            self.object_added.emit(obj)
            return obj

        except Exception as e:
            raise ValueError(f"Failed to import image: {str(e)}") from e

    def _import_3d_file(self, file_path: str) -> MdModel.MdObject:
        """Import 3D model file.

        Args:
            file_path: Path to 3D model file

        Returns:
            Created object
        """
        try:
            # Convert to OBJ format if needed (filesystem op, kept out of the txn)
            obj_path = mu.process_3d_file(file_path)

            # Create the object first, then its 3D-model record (MdThreeDModel
            # belongs to an MdObject via the `object` FK — there is no `model_3d`
            # field on MdObject). Wrapped in a transaction against orphan rows.
            with MdModel.gDatabase.atomic():
                obj = MdModel.MdObject.create(
                    dataset=self.current_dataset,
                    object_name=Path(file_path).stem,
                    object_desc=f"3D model imported from {Path(file_path).name}",
                )
                MdModel.MdThreeDModel.create(object=obj, original_path=obj_path, original_filename=Path(file_path).name)

            self.object_added.emit(obj)
            return obj

        except Exception as e:
            raise ValueError(f"Failed to import 3D model: {str(e)}") from e

    def update_object(self, object_id: int, **updates) -> bool:
        """Update object properties.

        Args:
            object_id: ID of object to update
            **updates: Fields to update

        Returns:
            True if successful, False otherwise
        """
        try:
            obj = MdModel.MdObject.get_by_id(object_id)

            for field, value in updates.items():
                if hasattr(obj, field):
                    setattr(obj, field, value)
                else:
                    self.logger.warning(f"Unknown object field: {field}")

            obj.save()
            self.object_updated.emit(obj)
            return True

        except Exception as e:
            self.logger.error(f"Failed to update object {object_id}: {e}")
            self.error_occurred.emit(f"Failed to update object: {str(e)}")
            return False

    def delete_object(self, object_id: int, storage_directory: str | None = None) -> bool:
        """Delete object and the files it owns.

        Args:
            object_id: ID of object to delete
            storage_directory: File storage root; defaults to the app's own

        Returns:
            True if successful, False otherwise
        """
        try:
            obj = MdModel.MdObject.get_by_id(object_id)
            obj_name = obj.object_name
            # Derived from the row, so read them while it still exists.
            file_paths = self.object_file_paths(obj, storage_directory)

            # recursive delete spans the object plus its image / 3D-model rows;
            # keep it atomic so a failure cannot orphan child records.
            with MdModel.gDatabase.atomic():
                obj.delete_instance(recursive=True)

            self._remove_files(file_paths)

            # Clear current selection if it was the deleted object
            if self.current_object and self.current_object.id == object_id:
                self.current_object = None

            self.object_deleted.emit(object_id)
            self.info_message.emit(f"Object '{obj_name}' deleted")
            return True

        except Exception as e:
            self.logger.error(f"Failed to delete object {object_id}: {e}")
            self.error_occurred.emit(f"Failed to delete object: {str(e)}")
            return False

    def save_object(
        self,
        obj,
        dataset,
        *,
        object_name,
        sequence,
        object_desc,
        landmark_str,
        property_str=None,
        image_path=None,
        image_changed=False,
        model_path=None,
        model_changed=False,
    ):
        """Persist an object and its optional image / 3D model to the database.

        Moved out of ``ObjectDialog.save_object`` so the dialog no longer performs
        DB/file I/O directly. ``property_str=None`` leaves that field untouched
        (matches the dialog only setting it when the dataset defines variables).
        An ``image_path`` is added (or updated when ``image_changed``) only if the
        object has no image; otherwise a ``model_path`` is added when the object has
        no 3D model (or replaces it when ``model_changed``).

        Returns the saved object.
        """
        if obj is None:
            obj = MdModel.MdObject()
        obj.dataset_id = dataset.id
        obj.object_name = object_name
        obj.sequence = sequence
        obj.object_desc = object_desc
        obj.landmark_str = landmark_str
        if property_str is not None:
            obj.property_str = property_str

        # Persist the object row and its media atomically: if attaching the image
        # or 3D model fails, the object row is rolled back too, so we never leave a
        # half-written object (row committed without its media). The exception
        # propagates to the caller's @guard_slot, which surfaces it to the user.
        with MdModel.gDatabase.atomic():
            obj.save()

            if image_path is not None:
                if not obj.has_image():
                    obj.add_image(image_path).save()
                elif image_changed:
                    obj.update_image(image_path).save()
            elif model_path is not None:
                if not obj.has_threed_model():
                    obj.add_threed_model(model_path).save()
                elif model_changed:
                    obj.update_threed_model(model_path).save()

        return obj

    @staticmethod
    def object_file_paths(obj, storage_directory=None):
        """Every file on disk that belongs to ``obj``.

        An object owns its image (a downscaled working copy since devlog 222,
        which archives the untouched original beside it) and its 3D model. The
        paths are derived from the object's row, so collect them *before*
        deleting it.
        """
        storage_directory = storage_directory or mu.get_storage_directory()
        paths = []
        for image in obj.image:
            paths.append(image.get_file_path(storage_directory))
            paths.append(image.get_original_file_path(storage_directory))
        paths.extend(model.get_file_path(storage_directory) for model in obj.threed_model)
        return paths

    def _remove_dataset_directory(self, dataset_id, storage_directory=None):
        """Remove the storage directory holding a dataset's files, if any."""
        storage_directory = storage_directory or mu.get_storage_directory()
        directory = os.path.join(storage_directory, str(dataset_id))
        try:
            if os.path.isdir(directory):
                shutil.rmtree(directory)
                self.logger.info(f"Removed dataset storage directory {directory}")
        except OSError as e:
            self.logger.warning(f"Could not remove dataset storage directory {directory}: {e}")

    def _remove_files(self, paths):
        """Delete files best-effort; a failure is logged, never raised.

        Called after the database change has committed, so a file that cannot
        be removed leaves a harmless orphan rather than a row pointing at a
        file that is already gone.
        """
        for path in paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError as e:
                self.logger.warning(f"Could not remove {path}: {e}")

    def delete_object_with_files(self, obj, storage_directory):
        """Delete an object and the files it owns.

        Moved out of ``ObjectDialog.Delete``. This is a non-recursive delete
        (matching the original dialog behavior); see ``delete_object`` for the
        recursive variant used elsewhere.
        """
        paths = self.object_file_paths(obj, storage_directory)
        obj.delete_instance()
        self._remove_files(paths)

    def import_dataset(self, import_data, dataset_name, storage_directory, progress_callback=None):
        """Persist a parsed import (dataset + objects + images) to the database.

        Moved out of ``ImportDatasetDialog`` so the dialog no longer performs DB/file
        I/O directly. ``progress_callback(done, total)`` is invoked after each object
        (for progress-bar updates). Returns the created dataset.
        """
        dataset = MdModel.MdDataset()
        dataset.dataset_name = dataset_name
        dataset.dimension = import_data.dimension
        if len(import_data.variablename_list) > 0:
            dataset.variablename_list = import_data.variablename_list
            dataset.pack_variablename_str()
        if len(import_data.edge_list) > 0:
            dataset.edge_list = import_data.edge_list
            dataset.wireframe = dataset.pack_wireframe()
        # Polygons (e.g. Morphologika [polygons]). The reader parses them, and the
        # dataset model / ZIP export both carry them, so persist them here too —
        # otherwise a polygon-bearing file silently imports with no polygons.
        if len(getattr(import_data, "polygon_list", []) or []) > 0:
            dataset.polygon_list = import_data.polygon_list
            dataset.polygons = dataset.pack_polygons()
        # Semi-landmark curve configuration (TPS CURVES=). The curve points
        # become semi-landmarks appended after the fixed landmarks, so record
        # where each curve's block starts and how many points it has. Taken from
        # the first object that carries curves (all objects share the layout).
        curve_data = getattr(import_data, "curve_data", {}) or {}
        canonical_curves = next((curves for curves in curve_data.values() if curves), None)
        if canonical_curves:
            config = mu.build_curve_config(import_data.nlandmarks, [len(curve) for curve in canonical_curves])
            dataset.set_curve_config(config)
        dataset.save()

        for i in range(import_data.nobjects):
            self._import_object(import_data, dataset, i, storage_directory)
            if progress_callback is not None:
                progress_callback(i + 1, import_data.nobjects)

        return dataset

    def _import_object(self, import_data, dataset, index, storage_directory):
        """Create and persist a single imported object (and its image, if any)."""
        obj = MdModel.MdObject()
        obj.object_name = import_data.object_name_list[index]

        # Set pixels per mm if available
        if hasattr(import_data, "ppmm_list") and len(import_data.ppmm_list) > 0:
            if mu.is_numeric(import_data.ppmm_list[index]):
                obj.pixels_per_mm = float(import_data.ppmm_list[index])

        obj.dataset = dataset

        # Set landmarks. Only the fixed landmarks go into landmark_str; TPS
        # CURVES= points are kept as raw curve traces (merge-at-analysis model)
        # and expanded into semi-landmarks at analysis time.
        # None means "not recorded" (e.g. a -999 sentinel the import resolved);
        # store the marker unpack_landmark expects, not the string "None".
        landmark_list = [
            "\t".join(["Missing" if x is None else str(x) for x in landmark])
            for landmark in import_data.landmark_data[obj.object_name]
        ]
        obj.landmark_str = "\n".join(landmark_list)
        curves = getattr(import_data, "curve_data", {}).get(obj.object_name, [])
        if curves:
            obj.set_curve_raw({f"curve{i + 1}": curve for i, curve in enumerate(curves)})

        # Set variables
        if len(import_data.variablename_list) > 0:
            obj.variable_list = import_data.property_list_list[index]
            obj.pack_variable()

        # Set description
        if obj.object_name in import_data.object_comment:
            obj.object_desc = import_data.object_comment[import_data.object_name_list[index]]

        obj.save()

        # Import image if available
        if obj.object_name in import_data.object_images:
            self._import_object_image(obj, import_data, storage_directory)

    def _import_object_image(self, obj, import_data, storage_directory):
        """Copy an imported object's image into storage and persist the record."""
        file_name = import_data.object_images[obj.object_name]
        if not os.path.exists(file_name):
            file_name = os.path.join(import_data.dirname, file_name)
        if not os.path.exists(file_name):
            self.logger.error(f"File not found: {file_name}")
            return

        new_image = MdModel.MdImage()
        new_image.object = obj
        # add_file handles storage-dir creation plus the oversized-image routine
        # (downscaled working copy + archived original)
        new_image.add_file(file_name, base_path=storage_directory)
        new_image.save()

    def set_current_object(self, obj: MdModel.MdObject | None):
        """Set currently selected object.

        Args:
            obj: Object to select or None to clear selection
        """
        self.current_object = obj

        if obj:
            self.logger.debug(f"Current object set to: {obj.object_name}")
        else:
            self.logger.debug("Object selection cleared")

    # ========== Analysis Operations ==========

    def run_analysis(
        self,
        dataset=None,
        analysis_name="",
        superimposition_method="",
        cva_group_by=None,
        manova_group_by=None,
        **kwargs,
    ) -> MdModel.MdAnalysis | None:
        """Run statistical analysis.

        Args:
            dataset: Dataset to analyze (defaults to current_dataset)
            analysis_name: Name for the analysis
            superimposition_method: Method for superimposition
            cva_group_by: Grouping variable for CVA
            manova_group_by: Grouping variable for MANOVA
            **kwargs: Additional parameters for backward compatibility

        Returns:
            Analysis result or None if failed
        """
        # Handle backward compatibility
        if isinstance(dataset, str):
            # Old signature: run_analysis(analysis_type, params)
            analysis_type = dataset
            params = analysis_name if isinstance(analysis_name, dict) else {}
            analysis_name = params.get("name", f"{analysis_type}_Analysis")
            dataset = self.current_dataset
        else:
            # New signature from UI: always the comprehensive PCA run (which also
            # performs CVA and MANOVA when grouping is requested).
            analysis_type = "PCA"
            if dataset:
                self.set_current_dataset(dataset)
            # Initialize params for new signature
            params = {}
        if not self.current_dataset:
            self.error_occurred.emit("Please select a dataset first")
            return None

        if self._processing:
            self.warning_occurred.emit("Another analysis is already running")
            return None

        self._processing = True

        try:
            self.logger.info(f"Starting {analysis_type} analysis")
            self.analysis_started.emit(analysis_type)

            ds_ops, landmarks_data = self._prepare_landmarks(superimposition_method)

            # Run analysis based on type
            self.analysis_progress.emit(25)

            # CVA/MANOVA results are only produced by the comprehensive PCA path;
            # initialize here so the save section below can test them directly
            # (the CVA-only / MANOVA-only branches never assign them).
            cva_result = None
            manova_result = None
            # Track requested-but-failed subordinate analyses so a partial run is
            # reported to the user instead of being silently logged as success.
            subordinate_failures = []

            # Run comprehensive analysis (PCA includes all three: PCA, CVA, MANOVA)
            if analysis_type.upper() == "PCA":
                pca_result = self._run_pca(landmarks_data, params)
                result = pca_result  # Primary result for compatibility

                # Build an id -> object map once so the CVA/MANOVA group-extraction
                # loops below don't issue one query per object (was an N+1 over the
                # dataset's objects, run for both CVA and MANOVA).
                objects_by_id = {}
                if cva_group_by is not None or manova_group_by is not None:
                    objects_by_id = {o.id: o for o in self.current_dataset.object_list}

                self.logger.info(f"CVA group_by parameter: {cva_group_by}")
                if cva_group_by is not None:
                    try:
                        self.logger.info("Running CVA analysis alongside PCA")

                        group_values = self._extract_group_values(cva_group_by, ds_ops, objects_by_id, "CVA")
                        cva_params = {"groups": group_values}
                        cva_result = self._run_cva(landmarks_data, cva_params)
                        self.logger.info("CVA analysis completed successfully")
                    except Exception as e:
                        self.logger.warning(f"CVA analysis failed: {e}")
                        import traceback

                        self.logger.warning(f"CVA error traceback: {traceback.format_exc()}")
                        subordinate_failures.append(f"CVA ({e})")
                else:
                    self.logger.warning("CVA group_by is None - skipping CVA analysis")

                if manova_group_by is not None:
                    try:
                        self.logger.info("Running MANOVA analysis alongside PCA")

                        manova_group_values = self._extract_group_values(
                            manova_group_by, ds_ops, objects_by_id, "MANOVA"
                        )

                        # MANOVA should use PCA scores, not raw landmarks
                        # Pass the PCA result for proper eigenvalue-based component selection
                        manova_params = {"groups": manova_group_values, "pca_result": pca_result}
                        manova_result = self._run_manova(landmarks_data, manova_params)
                        self.logger.info("MANOVA analysis completed successfully")
                        self.logger.info(f"MANOVA result type: {type(manova_result)}")
                        self.logger.info(
                            f"MANOVA result keys: {manova_result.keys() if isinstance(manova_result, dict) else 'Not a dict'}"
                        )
                        if isinstance(manova_result, dict) and "stat_dict" in manova_result:
                            self.logger.info(f"MANOVA stat_dict keys: {manova_result['stat_dict'].keys()}")
                    except Exception as e:
                        self.logger.warning(f"MANOVA analysis failed: {e}")
                        subordinate_failures.append(f"MANOVA ({e})")

            elif analysis_type.upper() == "CVA":
                result = self._run_cva(landmarks_data, params)
            elif analysis_type.upper() == "MANOVA":
                result = self._run_manova(landmarks_data, params)
            else:
                raise ValueError(f"Unknown analysis type: {analysis_type}")

            self.analysis_progress.emit(75)

            analysis = self._persist_analysis_results(
                analysis_type=analysis_type,
                analysis_name=analysis_name,
                superimposition_method=superimposition_method,
                cva_group_by=cva_group_by,
                manova_group_by=manova_group_by,
                result=result,
                cva_result=cva_result,
                manova_result=manova_result,
                ds_ops=ds_ops,
            )

            self.analysis_progress.emit(100)
            self.analysis_completed.emit(analysis)
            if subordinate_failures:
                # PCA succeeded but a requested CVA/MANOVA did not — tell the user
                # rather than reporting an unqualified success.
                self.warning_occurred.emit(
                    f"{analysis_type} completed, but the following requested "
                    f"analyses failed and were not saved: {', '.join(subordinate_failures)}"
                )
            else:
                self.info_message.emit(f"{analysis_type} analysis completed successfully")

            return analysis

        except Exception as e:
            self.logger.error(f"Analysis failed: {e}")
            self.analysis_failed.emit(str(e))
            self.error_occurred.emit(f"Analysis failed: {str(e)}")
            return None

        finally:
            self._processing = False

    def _resolve_group_by_name(self, group_by, variablename_list, label):
        """Resolve a group-by given as a variable index (or already a name) to a name.

        Returns None when unset, or when an index falls outside the variable list.
        """
        if group_by is None:
            return None
        if isinstance(group_by, int):
            if 0 <= group_by < len(variablename_list):
                name = variablename_list[group_by]
                self.logger.info(f"{label} group_by: index {group_by} -> variable '{name}'")
                return name
            return None
        return str(group_by)

    def _serialize_object_data(self, analysis, ds_ops):
        """Store per-object info plus raw and superimposed landmarks as JSON."""
        object_info_list = []
        raw_landmark_list = []
        property_len = len(self.current_dataset.get_variablename_list()) or 0
        for obj in self.current_dataset.object_list.order_by(MdModel.MdObject.sequence):
            raw_landmark_list.append(obj.get_landmark_list())
            object_info_list.append(
                {
                    "id": obj.id,
                    "name": obj.object_name,
                    "sequence": obj.sequence,
                    "csize": obj.get_centroid_size(),
                    "variable_list": obj.get_variable_list()[:property_len],
                }
            )
        analysis.raw_landmark_json = json.dumps(raw_landmark_list)
        analysis.object_info_json = json.dumps(object_info_list)
        # Superimposed objects come from ds_ops, not the dataset rows.
        analysis.superimposed_landmark_json = json.dumps([obj.landmark_list for obj in ds_ops.object_list])

    def _serialize_pca_result(self, analysis, result):
        """Store PCA scores, rotation matrix and eigenvalues as JSON."""
        self.logger.debug(f"PCA result keys: {list(result.keys())}")
        if "scores" in result:
            scores = result["scores"]
            scores_shape = f"{len(scores)}x{len(scores[0]) if scores and len(scores) > 0 else 0}"
            self.logger.debug(f"Saving PCA scores shape: {scores_shape}")
            analysis.pca_analysis_result_json = json.dumps(scores)
        if "rotation_matrix" in result:
            analysis.pca_rotation_matrix_json = json.dumps(result["rotation_matrix"])
        elif "eigenvectors" in result:
            # Fallback to eigenvectors if rotation_matrix not available
            analysis.pca_rotation_matrix_json = json.dumps(result["eigenvectors"])
        if "eigenvalues" in result and "explained_variance_ratio" in result:
            ratios = result["explained_variance_ratio"]
            analysis.pca_eigenvalues_json = json.dumps(
                [[val, ratios[i] if i < len(ratios) else 0] for i, val in enumerate(result["eigenvalues"])]
            )

    def _serialize_cva_result(self, analysis, cva_result):
        """Store CVA canonical variables / rotation matrix / eigenvalues as JSON."""
        if not cva_result:
            self.logger.warning("CVA result not available for saving")
            return
        self.logger.debug(f"Saving CVA results: keys={list(cva_result.keys())}")
        # Computed by every CVA run, and the honest measure of how well the groups
        # separate -- stored so the CVA tab can show it.
        if "resubstitution_accuracy" in cva_result:
            analysis.cva_accuracy_json = json.dumps({key: cva_result.get(key) for key in MdModel.CVA_ACCURACY_KEYS})
        # CVA uses 'canonical_variables' instead of 'scores'
        if "canonical_variables" in cva_result:
            analysis.cva_analysis_result_json = json.dumps(cva_result["canonical_variables"])
            self.logger.debug(f"CVA canonical variables saved: {len(cva_result['canonical_variables'])} objects")
        elif "scores" in cva_result:
            analysis.cva_analysis_result_json = json.dumps(cva_result["scores"])
            self.logger.debug(f"CVA scores saved: {len(cva_result['scores'])} objects")

        if "eigenvectors" in cva_result:
            analysis.cva_rotation_matrix_json = json.dumps(cva_result["eigenvectors"])

        if "eigenvalues" in cva_result:
            eigenvalues = cva_result["eigenvalues"]
            if isinstance(eigenvalues, list):
                # Simple eigenvalues list — no variance ratio for CVA
                analysis.cva_eigenvalues_json = json.dumps([[val, 0] for val in eigenvalues])
            elif isinstance(eigenvalues, dict) and "explained_variance_ratio" in cva_result:
                ratios = cva_result["explained_variance_ratio"]
                analysis.cva_eigenvalues_json = json.dumps(
                    [[val, ratios[i] if i < len(ratios) else 0] for i, val in enumerate(eigenvalues)]
                )

    def _serialize_manova_result(self, analysis, manova_result):
        """Store MANOVA stats as JSON (the UI expects the stat_dict unwrapped)."""
        if not manova_result:
            self.logger.warning("No MANOVA result to save")
            return
        self.logger.info("Saving MANOVA results...")
        self.logger.info(f"MANOVA result available: {type(manova_result)}")
        if isinstance(manova_result, dict) and "stat_dict" in manova_result:
            manova_json = json.dumps(manova_result["stat_dict"])
            analysis.manova_analysis_result_json = manova_json
            self.logger.info("MANOVA results saved to JSON (stat_dict format)")
        else:
            # Save as-is if it's not in expected format
            manova_json = json.dumps(manova_result)
            analysis.manova_analysis_result_json = manova_json
            self.logger.warning("MANOVA results saved in unexpected format")
        self.logger.info(f"MANOVA JSON length: {len(manova_json)}")

    def _persist_analysis_results(
        self,
        analysis_type,
        analysis_name,
        superimposition_method,
        cva_group_by,
        manova_group_by,
        result,
        cva_result,
        manova_result,
        ds_ops,
    ):
        """Create the MdAnalysis record for this run and serialize results to JSON.

        Resolves group-by indices to variable names, creates the MdAnalysis row,
        then best-effort serializes object info, raw/superimposed landmarks, and
        PCA/CVA/MANOVA results into the record's JSON columns. A serialization
        failure is logged and swallowed so the record still persists.

        Returns:
            The saved MdAnalysis instance.
        """
        # Convert group_by indices to variable names for storage
        variablename_list = self.current_dataset.get_variablename_list()
        cva_group_by_name = self._resolve_group_by_name(cva_group_by, variablename_list, "CVA")
        manova_group_by_name = self._resolve_group_by_name(manova_group_by, variablename_list, "MANOVA")

        # Create analysis record with JSON data
        analysis = MdModel.MdAnalysis.create(
            dataset=self.current_dataset,
            analysis_name=analysis_name or f"{analysis_type}_Analysis",
            superimposition_method=superimposition_method or "Procrustes",
            cva_group_by=cva_group_by_name,
            manova_group_by=manova_group_by_name,
            propertyname_str=self.current_dataset.propertyname_str,
            dimension=self.current_dataset.dimension,
            wireframe=self.current_dataset.wireframe,
            baseline=self.current_dataset.baseline,
            polygons=self.current_dataset.polygons,
        )

        # Generate and save JSON data for analysis results
        try:
            self._serialize_object_data(analysis, ds_ops)

            # Save analysis results based on type. Use .upper() to match the
            # dispatch check above; a case-sensitive "PCA" here previously dropped
            # results for old-signature lowercase calls (R02).
            if analysis_type.upper() == "PCA" and result:
                self._serialize_pca_result(analysis, result)
                self._serialize_cva_result(analysis, cva_result)
                self._serialize_manova_result(analysis, manova_result)

            # Save the analysis with JSON data
            analysis.save()
            self.logger.debug("Analysis results saved with JSON data")

        except Exception as e:
            self.logger.warning(f"Failed to generate JSON data for analysis: {e}")
            # Analysis record is still saved without JSON data

        return analysis

    def _prepare_landmarks(self, superimposition_method="Procrustes"):
        """Collect landmark-bearing objects, superimpose them, and return the
        superimposed dataset ops together with the superimposed landmark arrays.

        Args:
            superimposition_method: "Procrustes" (default) or "Bookstein".
                "Resistant Fit" is rejected — the method does not converge and is
                disabled in the UI. Anything else falls back to Procrustes.

        Returns:
            (ds_ops, landmarks_data): the ``MdDatasetOps`` holding the
            superimposed objects, and the list of superimposed landmark lists.

        Raises:
            ValueError: if fewer than 2 objects have landmarks, if superimposition
                fails, or if no landmark data results.
        """
        # Get objects with landmarks
        objects = list(self.current_dataset.object_list)
        objects_with_landmarks = []
        for obj in objects:
            obj.unpack_landmark()
            if obj.landmark_str and obj.landmark_list:
                objects_with_landmarks.append(obj)

        if len(objects_with_landmarks) < 2:
            raise ValueError(
                f"At least 2 objects with landmarks are required for analysis (found {len(objects_with_landmarks)} objects with landmarks out of {len(objects)} total objects)"
            )

        method = (superimposition_method or "Procrustes").strip().lower()
        method_labels = {"bookstein": "Bookstein", "resistant fit": "Resistant Fit"}
        method_label = method_labels.get(method, "Procrustes")
        self.logger.info(f"Found {len(objects_with_landmarks)} objects with landmarks before {method_label}")

        self.logger.info(f"Performing {method_label} superimposition")
        from MdModel import MdDatasetOps

        # Diagnose the one failure mode the user can actually act on before
        # falling back to the generic message.
        source = MdDiagnostics.SOURCE_ANALYSIS_RUN
        mismatch = MdModel.find_landmark_count_mismatch(objects_with_landmarks)
        if mismatch is not None:
            _record_diagnostic(
                MdDiagnostics.LANDMARK_COUNT_MISMATCH,
                lambda: MdDiagnostics.landmark_count_mismatch_values(objects_with_landmarks, mismatch),
                source,
                self.current_dataset,
            )
            raise ValueError(landmark_mismatch_message(*mismatch))

        # Bail out here rather than let an unimputable None reach the analysis
        # matrix, where it surfaces as an opaque float()/NoneType error.
        unimputable = MdModel.find_unimputable_landmarks(objects_with_landmarks)
        if unimputable:
            _record_diagnostic(
                MdDiagnostics.UNIMPUTABLE_LANDMARKS,
                lambda: MdDiagnostics.unimputable_landmarks_values(
                    objects_with_landmarks, unimputable, self.current_dataset.dimension
                ),
                source,
                self.current_dataset,
            )
            raise ValueError(unimputable_landmarks_message(unimputable))

        ds_ops = MdDatasetOps(self.current_dataset)
        # Likewise for an object that records too few landmarks to fit the mean
        # onto: its gaps would stay None. Checked on ds_ops, whose objects carry
        # the semi-landmark curves the analysis will see.
        unfittable = MdModel.find_unfittable_objects(ds_ops.object_list, ds_ops.dimension)
        if unfittable:
            _record_diagnostic(
                MdDiagnostics.UNFITTABLE_OBJECTS,
                lambda: MdDiagnostics.unfittable_objects_values(unfittable, ds_ops.dimension),
                source,
                self.current_dataset,
            )
            raise ValueError(unfittable_objects_message(unfittable, ds_ops.dimension))
        _discard_diagnostic(self.current_dataset)
        # Bookstein raises a ValueError with a specific reason (no baseline /
        # missing landmarks); Procrustes returns False on failure. Anything
        # unrecognized falls back to Procrustes.
        if method == "bookstein":
            ds_ops.bookstein_superimposition()
        elif method == "resistant fit":
            raise ValueError(
                "Resistant Fit is disabled: its iteration does not converge on real datasets. "
                "Use Procrustes or Bookstein."
            )
        elif not ds_ops.procrustes_superimposition():
            raise ValueError("Procrustes superimposition failed")

        self.logger.info(f"{method_label} completed - now have {len(ds_ops.object_list)} objects")

        # Extract landmarks from the superimposed objects
        landmarks_data = [obj.landmark_list for obj in ds_ops.object_list]

        if not landmarks_data:
            raise ValueError("No objects with landmarks found")

        return ds_ops, landmarks_data

    def _extract_group_values(self, group_by, ds_ops, objects_by_id, label):
        """Resolve per-object group values for a CVA/MANOVA run.

        If ``group_by`` is a valid variable index, read that variable from each
        superimposed object (falling back to ``"Unknown"`` when the object or
        variable is missing). Otherwise ``group_by`` is treated as a ready-made
        group list (or string) and returned unchanged.

        ``label`` ("CVA"/"MANOVA") is used only for log messages so the two runs
        stay distinguishable in the logs.
        """
        variable_names = self.current_dataset.get_variablename_list()

        if isinstance(group_by, int) and 0 <= group_by < len(variable_names):
            group_values = []
            for obj in ds_ops.object_list:  # Use superimposed objects from ds_ops
                obj_model = objects_by_id.get(obj.id)
                if obj_model:
                    variable_list = obj_model.get_variable_list()
                    if group_by < len(variable_list):
                        group_values.append(variable_list[group_by])
                    else:
                        group_values.append("Unknown")
                else:
                    group_values.append("Unknown")
        else:
            if isinstance(group_by, str):
                self.logger.warning(f"{label} group_by is string: {group_by}")
            group_values = group_by

        self.logger.debug(f"{label} groups extracted: {group_values[:5]}...")
        return group_values

    def _run_pca(self, landmarks_data: list[list], params: dict[str, Any]) -> dict[str, Any]:
        """Run PCA analysis.

        Args:
            landmarks_data: List of landmark arrays
            params: PCA parameters

        Returns:
            PCA results dictionary
        """
        self.logger.debug("Running PCA analysis")

        try:
            # Use existing PCA function
            pca_result = MdStatistics.do_pca_analysis(landmarks_data, n_components=params.get("n_components"))

            # Format results
            result = {
                "analysis_type": "PCA",
                "n_components": pca_result.get("n_components", len(landmarks_data[0])),
                "eigenvalues": pca_result.get("eigenvalues", []),
                "explained_variance": pca_result.get("eigenvalues", []),  # Add for MANOVA
                "eigenvectors": pca_result.get("eigenvectors", []),
                "scores": pca_result.get("scores", []),
                "explained_variance_ratio": pca_result.get("explained_variance_ratio", []),
                "cumulative_variance_ratio": pca_result.get("cumulative_variance_ratio", []),
                "mean_shape": pca_result.get("mean_shape", []),
            }

            return result

        except Exception as e:
            raise ValueError(f"PCA analysis failed: {str(e)}") from e

    def _run_cva(self, landmarks_data: list[list], params: dict[str, Any]) -> dict[str, Any]:
        """Run CVA analysis.

        Args:
            landmarks_data: List of landmark arrays
            params: CVA parameters

        Returns:
            CVA results dictionary
        """
        self.logger.info(f"Running CVA analysis with params: {params}")
        self.logger.info(
            f"Landmarks data shape: {len(landmarks_data)}x{len(landmarks_data[0]) if landmarks_data else 0}"
        )

        try:
            # Get group information
            groups = params.get("groups", [])
            if not groups:
                raise ValueError("Group information is required for CVA")

            # Use existing CVA function
            cva_result = MdStatistics.do_cva_analysis(landmarks_data, groups)

            # Anything the analysis needs the user to know reaches them here.
            # MdStatistics cannot show a message and must not try; it records
            # what happened and this is the layer with a way to say it.
            if cva_result.get("warning"):
                self.warning_occurred.emit(cva_result["warning"])

            return {
                "analysis_type": "CVA",
                "canonical_variables": cva_result.get("canonical_variables", []),
                "eigenvalues": cva_result.get("eigenvalues", []),
                "group_centroids": cva_result.get("group_centroids", []),
                "classification": cva_result.get("classification", []),
                # Indexed, not .get(..., 0.0). The old key was "accuracy", and a
                # default would have let its disappearance pass as a real score
                # of zero -- the silent kind of wrong this change exists to
                # remove. Anything reading these must say which one it means.
                "resubstitution_accuracy": cva_result["resubstitution_accuracy"],
                "cross_validated_accuracy": cva_result["cross_validated_accuracy"],
                "accuracy_method": cva_result["accuracy_method"],
                "chance_accuracy": cva_result["chance_accuracy"],
                "n_variables_total": cva_result["n_variables_total"],
                "n_variables_used": cva_result["n_variables_used"],
                "reduced": cva_result["reduced"],
                "pca_solver": cva_result["pca_solver"],
                "warning": cva_result["warning"],
            }

        except Exception as e:
            raise ValueError(f"CVA analysis failed: {str(e)}") from e

    def _run_manova(self, landmarks_data: list[list], params: dict[str, Any]) -> dict[str, Any]:
        """Run MANOVA analysis.

        Args:
            landmarks_data: List of landmark arrays
            params: MANOVA parameters (including groups and pca_result)

        Returns:
            MANOVA results dictionary
        """
        self.logger.debug("Running MANOVA analysis")

        try:
            # Get group information
            groups = params.get("groups", [])
            if not groups:
                raise ValueError("Group information is required for MANOVA")

            # Get PCA result for eigenvalue-based component selection
            pca_result = params.get("pca_result")

            if pca_result and "scores" in pca_result and "explained_variance" in pca_result:
                # Use PCA scores with proper eigenvalue-based selection
                self.logger.info("Using PCA scores for MANOVA")

                # How many components to keep is MdStatistics' decision, not this
                # module's. The rule used to live here in its own copy, which had
                # drifted from CVA's (CVA had none at all) and was missing the
                # n - g - 1 term that keeps the residual covariance invertible.
                # One analysis run showed MANOVA 13 dimensions and CVA 216.
                eigenvalues = pca_result["explained_variance"]
                pca_scores = pca_result["scores"]
                effective_components = MdStatistics.effective_component_count(
                    eigenvalues, n_samples=len(pca_scores), n_groups=len(set(groups))
                )
                manova_data = [score[:effective_components] for score in pca_scores]

                total_variance = sum(eigenvalues)
                cumulative_var_explained = sum(eigenvalues[:effective_components]) / total_variance * 100
                self.logger.info(
                    f"MANOVA using {effective_components} PCA components ({cumulative_var_explained:.1f}% variance)"
                )

                # Use PCA-based MANOVA
                manova_result = MdStatistics.do_manova_analysis_on_pca(manova_data, groups)

            else:
                # Fallback to Procrustes-aligned landmarks
                self.logger.warning("No PCA result available, using Procrustes-aligned landmarks")

                # Flatten the landmark data
                flattened_data = []
                for landmarks in landmarks_data:
                    flat_coords = []
                    for landmark in landmarks:
                        flat_coords.extend(landmark)
                    flattened_data.append(flat_coords)

                manova_result = MdStatistics.do_manova_analysis_on_procrustes(flattened_data, groups)

            self.logger.info(
                f"MANOVA returned: {type(manova_result)}, keys: {manova_result.keys() if isinstance(manova_result, dict) else 'N/A'}"
            )

            # Format results to match original structure
            stat_dict = {}
            column_names = ["", "Value", "Num DF", "Den DF", "F Value", "Pr > F"]

            # Convert test_statistics to the format expected by UI
            if "test_statistics" in manova_result:
                self.logger.info(f"Processing {len(manova_result['test_statistics'])} test statistics")
                for stat in manova_result["test_statistics"]:
                    stat_name = stat["name"]
                    stat_values = [stat["value"], stat["df_num"], stat["df_den"], stat["f_statistic"], stat["p_value"]]
                    stat_dict[stat_name] = stat_values
                    self.logger.info(f"Added stat: {stat_name}")
            else:
                self.logger.warning("No test_statistics in MANOVA result")

            stat_dict["column_names"] = column_names

            final_result = {
                "analysis_type": "MANOVA",
                "stat_dict": stat_dict,
                "group_means": manova_result.get("group_means", []),
                "overall_mean": manova_result.get("overall_mean", []),
                "n_groups": manova_result.get("n_groups", 0),
                "group_sizes": manova_result.get("group_sizes", []),
            }

            self.logger.info(f"Returning MANOVA result with stat_dict containing {len(stat_dict)} items")
            return final_result

        except Exception as e:
            raise ValueError(f"MANOVA analysis failed: {str(e)}") from e

    def delete_analysis(self, analysis_id: int) -> bool:
        """Delete analysis result.

        Args:
            analysis_id: ID of analysis to delete

        Returns:
            True if successful, False otherwise
        """
        try:
            analysis = MdModel.MdAnalysis.get_by_id(analysis_id)
            # MdAnalysis doesn't have analysis_type field, derive from analysis_name or results
            analysis_name = analysis.analysis_name

            analysis.delete_instance()

            # Clear current selection if it was the deleted analysis
            if self.current_analysis and self.current_analysis.id == analysis_id:
                self.current_analysis = None

            self.info_message.emit(f"Analysis '{analysis_name}' deleted")
            return True

        except Exception as e:
            self.logger.error(f"Failed to delete analysis {analysis_id}: {e}")
            self.error_occurred.emit(f"Failed to delete analysis: {str(e)}")
            return False

    # ========== Export Operations ==========

    # Note: export_dataset method removed - CSV/Excel export not implemented in UI
    # Export functionality is handled directly in ExportDatasetDialog for TPS, NTS, Morphologika, and JSON+ZIP formats

    # ========== State Management ==========

    def get_current_state(self) -> dict[str, Any]:
        """Get current application state.

        Returns:
            Dictionary containing current state
        """
        return {
            "current_dataset_id": self.current_dataset.id if self.current_dataset else None,
            "current_object_id": self.current_object.id if self.current_object else None,
            "current_analysis_id": self.current_analysis.id if self.current_analysis else None,
            "processing": self._processing,
        }

    def restore_state(self, state: dict[str, Any]):
        """Restore application state.

        Args:
            state: State dictionary to restore
        """
        try:
            # Restore dataset selection
            dataset_id = state.get("current_dataset_id")
            if dataset_id:
                try:
                    self.current_dataset = MdModel.MdDataset.get_by_id(dataset_id)
                except MdModel.MdDataset.DoesNotExist:
                    self.logger.warning(f"Dataset {dataset_id} not found")

            # Restore object selection
            object_id = state.get("current_object_id")
            if object_id:
                try:
                    self.current_object = MdModel.MdObject.get_by_id(object_id)
                except MdModel.MdObject.DoesNotExist:
                    self.logger.warning(f"Object {object_id} not found")

            # Restore analysis selection
            analysis_id = state.get("current_analysis_id")
            if analysis_id:
                try:
                    self.current_analysis = MdModel.MdAnalysis.get_by_id(analysis_id)
                except MdModel.MdAnalysis.DoesNotExist:
                    self.logger.warning(f"Analysis {analysis_id} not found")

            self.logger.debug("Application state restored")

        except Exception as e:
            self.logger.error(f"Failed to restore state: {e}")

    # ========== Utility Methods ==========

    def get_dataset_summary(self, dataset: MdModel.MdDataset) -> dict[str, Any]:
        """Get dataset summary information.

        Args:
            dataset: Dataset to summarize

        Returns:
            Summary dictionary
        """
        try:
            objects = list(dataset.object_list)
            # Handle analysis backref properly
            if hasattr(dataset, "analysis_set"):
                analyses = list(dataset.analysis_set)
            elif hasattr(dataset, "analyses"):
                analyses = list(dataset.analyses)
            else:
                analyses = []

            # Get landmark count from first object
            first_obj = dataset.object_list.first() if dataset.object_list.count() > 0 else None
            # The dataset's landmark count is how many positions a shape has, so
            # a specimen with a gap must not shrink the reported number.
            landmark_count = MdModel.landmark_position_count(first_obj) if first_obj else 0

            return {
                "name": dataset.dataset_name,
                "description": dataset.dataset_desc,
                "dimension": dataset.dimension,
                "landmark_count": landmark_count,
                "object_count": len(objects),
                "analysis_count": len(analyses),
                "created_at": dataset.created_at,
                "modified_at": dataset.modified_at,
                "has_images": any(hasattr(obj, "image") and obj.image for obj in objects),
                "has_3d_models": any(hasattr(obj, "threed_model") and obj.threed_model for obj in objects),
                "has_landmarks": any(obj.landmark_str for obj in objects),
            }

        except Exception as e:
            self.logger.error(f"Failed to get dataset summary: {e}")
            return {}

    def validate_dataset_for_analysis(self, dataset_or_analysis_type):
        """Validate that dataset is suitable for analysis.

        Args:
            dataset_or_analysis_type: Either a MdDataset object or analysis type string

        Returns:
            bool: True if dataset is valid for analysis, False otherwise
        """
        # Handle different parameter types for backward compatibility
        if isinstance(dataset_or_analysis_type, str):
            # Called with analysis_type string - use current_dataset
            return self._validate_dataset_for_analysis_type(dataset_or_analysis_type)
        # Called with dataset object - validate for general analysis
        return self._validate_dataset_for_general_analysis(dataset_or_analysis_type)

    def _validate_dataset_for_analysis_type(self, analysis_type: str) -> tuple[bool, str]:
        """Validate that current dataset is suitable for specific analysis type.

        Args:
            analysis_type: Type of analysis to validate for

        Returns:
            Tuple of (is_valid, error_message)
        """
        if not self.current_dataset:
            return False, "No dataset selected"

        objects_with_landmarks = list(
            self.current_dataset.object_list.where(
                (MdModel.MdObject.landmark_str.is_null(False)) & (MdModel.MdObject.landmark_str != "")
            )
        )

        min_objects = {
            "PCA": 2,
            "CVA": 6,  # At least 2 per group, minimum 3 groups
            "MANOVA": 6,
            "PROCRUSTES": 2,
        }

        required = min_objects.get(analysis_type.upper(), 2)

        if len(objects_with_landmarks) < required:
            return False, f"At least {required} objects with landmarks required for {analysis_type}"

        mismatch = MdModel.find_landmark_count_mismatch(objects_with_landmarks)
        if mismatch is not None:
            return False, landmark_mismatch_message(*mismatch)

        unimputable = MdModel.find_unimputable_landmarks(objects_with_landmarks)
        if unimputable:
            return False, unimputable_landmarks_message(unimputable)

        dimension = self.current_dataset.dimension
        unfittable = MdModel.find_unfittable_objects(MdModel.MdDatasetOps(self.current_dataset).object_list, dimension)
        if unfittable:
            return False, unfittable_objects_message(unfittable, dimension)

        return True, "Dataset is valid for analysis"

    def _validate_dataset_for_general_analysis(self, dataset) -> bool:
        """Validate that dataset is suitable for general analysis.

        Args:
            dataset: MdDataset object to validate

        Returns:
            bool: True if dataset is valid for analysis, False otherwise
        """
        from MdHelpers import show_warning

        if dataset is None:
            show_warning(None, "No dataset selected")
            return False

        # Check if dataset has objects with landmarks
        objects_with_landmarks = list(
            dataset.object_list.where(
                (MdModel.MdObject.landmark_str.is_null(False)) & (MdModel.MdObject.landmark_str != "")
            )
        )

        if len(objects_with_landmarks) < 5:
            show_warning(
                None,
                f"Dataset '{dataset.dataset_name}' has too few objects with landmarks ({len(objects_with_landmarks)}). At least 5 objects required for analysis.",
            )
            return False

        # A dataset without variables still runs: PCA needs no groups, and
        # run_analysis skips CVA and MANOVA when no grouping variable is given
        # (the analysis dialog offers none then). This used to refuse the run
        # outright while its own message promised a PCA-only analysis.

        source = MdDiagnostics.SOURCE_GENERAL_ANALYSIS
        mismatch = MdModel.find_landmark_count_mismatch(objects_with_landmarks)
        if mismatch is not None:
            _record_diagnostic(
                MdDiagnostics.LANDMARK_COUNT_MISMATCH,
                lambda: MdDiagnostics.landmark_count_mismatch_values(objects_with_landmarks, mismatch),
                source,
                dataset,
            )
            show_warning(None, landmark_mismatch_message(*mismatch))
            return False

        unimputable = MdModel.find_unimputable_landmarks(objects_with_landmarks)
        if unimputable:
            _record_diagnostic(
                MdDiagnostics.UNIMPUTABLE_LANDMARKS,
                lambda: MdDiagnostics.unimputable_landmarks_values(
                    objects_with_landmarks, unimputable, dataset.dimension
                ),
                source,
                dataset,
            )
            show_warning(None, unimputable_landmarks_message(unimputable))
            return False

        unfittable = MdModel.find_unfittable_objects(MdModel.MdDatasetOps(dataset).object_list, dataset.dimension)
        if unfittable:
            _record_diagnostic(
                MdDiagnostics.UNFITTABLE_OBJECTS,
                lambda: MdDiagnostics.unfittable_objects_values(unfittable, dataset.dimension),
                source,
                dataset,
            )
            show_warning(None, unfittable_objects_message(unfittable, dataset.dimension))
            return False

        _discard_diagnostic(dataset)
        return True

    def is_processing(self) -> bool:
        """Check if controller is currently processing."""
        return self._processing
