"""Export Dataset Dialog for exporting datasets to various formats."""

import contextlib
import datetime
import os
import shutil

from PyQt5.QtCore import QPoint, QRect, Qt
from PyQt5.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

import MdUtils as mu
from dialogs.base_dialog import BaseDialog
from dialogs.progress_dialog import ProgressDialog
from MdHelpers import guard_slot
from MdModel import MdDatasetOps, MdObject

NEWLINE = "\n"


def format_coordinate(value):
    """Text for one coordinate; a missing one (``None``) is the ``-999`` placeholder.

    ``str(None)`` used to be written, which no reader -- Modan2's included -- can
    parse back. ``-999`` is the morphometrics convention for "not recorded", and
    Modan2's import offers to turn it back into a missing landmark.
    """
    if value is None:
        return f"{mu.MISSING_SENTINEL:g}"
    return str(value)


def format_tps(rows, dimension):
    """Build TPS file text from ``(name, landmarks, curves)`` rows.

    ``landmarks`` are written under ``LM=``; ``curves`` (a list of raw
    point-lists) under ``CURVES=`` / ``POINTS=`` -- the inverse of the reader's
    parsing, so a semi-landmark curve dataset round-trips through export/import.
    An empty ``curves`` writes no CURVES block. Coordinates are truncated to
    ``dimension`` components.
    """
    lines = []
    for name, landmarks, curves in rows:
        lines.append(f"LM={len(landmarks)}")
        lines.extend("\t".join(format_coordinate(c) for c in lm[:dimension]) for lm in landmarks)
        if curves:
            lines.append(f"CURVES={len(curves)}")
            for pts in curves:
                lines.append(f"POINTS={len(pts)}")
                lines.extend("\t".join(format_coordinate(c) for c in p[:dimension]) for p in pts)
        lines.append(f"ID={name}")
    return NEWLINE.join(lines) + NEWLINE


def format_x1y1(rows, dimension):
    """Build X1Y1 file text from ``(name, landmarks)`` rows.

    A tab-separated table: a header row (``name``, ``X1``, ``Y1`` [, ``Z1``], ...)
    then one row per object -- the layout Modan2's X1Y1 reader expects (it tells
    2D from 3D by whether the third coordinate column starts with ``X``).
    """
    axes = "XYZ"[:dimension]
    count = max((len(landmarks) for _, landmarks in rows), default=0)
    header = ["name"] + [f"{axis}{i + 1}" for i in range(count) for axis in axes]
    lines = ["\t".join(header)]
    for name, landmarks in rows:
        fields = [name] + [format_coordinate(c) for lm in landmarks for c in list(lm[:dimension])]
        lines.append("\t".join(fields))
    return NEWLINE.join(lines) + NEWLINE


class ExportDatasetDialog(BaseDialog):
    """Dialog for exporting datasets to various file formats.

    Supported formats:
    - TPS (landmark data)
    - X1Y1 (tab-separated landmark table)
    - Morphologika (with images and metadata)
    - JSON+ZIP (complete dataset package)

    Features:
    - Object selection for export (TPS, X1Y1, Morphologika; a JSON+ZIP package
      is always the whole dataset)
    - Optional Procrustes superimposition
    - File size estimation for ZIP exports
    """

    def __init__(self, parent):
        """Initialize export dialog.

        Args:
            parent: Parent window
        """
        super().__init__(parent, title="Modan2 - Export")
        self.setWindowTitle(self.tr("Modan2 - Export"))
        self.parent = parent
        self.remember_geometry = True
        self.m_app = QApplication.instance()
        self.read_settings()

        self._create_widgets()
        self._create_layout()

    def _create_widgets(self):
        """Create UI widgets."""
        # Dataset name
        self.lblDatasetName = QLabel(self.tr("Dataset Name"))
        self.lblDatasetName.setMaximumHeight(20)
        self.edtDatasetName = QLineEdit()
        self.edtDatasetName.setMaximumHeight(20)

        # Object lists
        self.lblObjectList = QLabel(self.tr("Object List"))
        self.lblExportList = QLabel(self.tr("Export List"))
        self.lblObjectList.setMaximumHeight(20)
        self.lblExportList.setMaximumHeight(20)
        self.lstObjectList = QListWidget()
        self.lstExportList = QListWidget()
        self.lstObjectList.setMinimumHeight(400)
        self.lstExportList.setMinimumHeight(400)

        # Buttons
        self.btnExport = QPushButton(self.tr("Export"))
        self.btnExport.clicked.connect(self.export_dataset)
        self.btnCancel = QPushButton(self.tr("Cancel"))
        self.btnCancel.clicked.connect(self.close)
        self.btnMoveRight = QPushButton(">")
        self.btnMoveRight.clicked.connect(self.move_right)
        self.btnMoveLeft = QPushButton("<")
        self.btnMoveLeft.clicked.connect(self.move_left)

        # Export format options
        self.lblExport = QLabel(self.tr("Export Format"))
        self.rbTPS = QRadioButton("TPS")
        self.rbTPS.clicked.connect(self.on_rbTPS_clicked)
        self.rbX1Y1 = QRadioButton("X1Y1")
        self.rbX1Y1.clicked.connect(self.on_rbX1Y1_clicked)
        self.rbMorphologika = QRadioButton("Morphologika")
        self.rbMorphologika.clicked.connect(self.on_rbMorphologika_clicked)

        # JSON+ZIP option: the default, as the one format that keeps everything
        # (landmark names, curves, descriptions, images).
        self.rbJSONZip = QRadioButton("JSON+ZIP")
        self.rbJSONZip.setChecked(True)
        self.rbJSONZip.clicked.connect(self.on_rbJSONZip_clicked)
        self.chkIncludeFiles = QCheckBox(self.tr("Include image and model files"))
        self.chkIncludeFiles.setChecked(True)
        self.chkIncludeFiles.setEnabled(False)
        self.chkIncludeFiles.toggled.connect(self.update_estimated_size)
        self.lblEstimatedSize = QLabel(self.tr("Estimated size: -"))

        # Superimposition options
        self.lblSuperimposition = QLabel(self.tr("Superimposition"))
        self.rbProcrustes = QRadioButton(self.tr("Procrustes"))
        self.rbProcrustes.clicked.connect(self.on_rbProcrustes_clicked)
        self.rbBookstein = QRadioButton(self.tr("Bookstein"))
        self.rbBookstein.clicked.connect(self.on_rbBookstein_clicked)
        self.rbBookstein.setEnabled(False)
        # Raw coordinates by default: an export is usually data to work on, and
        # only a raw TPS export can carry the traced curves.
        self.rbNone = QRadioButton(self.tr("None"))
        self.rbNone.setChecked(True)
        self.rbNone.clicked.connect(self.on_rbNone_clicked)

    def _create_layout(self):
        """Create dialog layout."""
        # Form layout
        self.form_layout = QGridLayout()
        self.form_layout.addWidget(self.lblDatasetName, 0, 0)
        self.form_layout.addWidget(self.edtDatasetName, 0, 1, 1, 2)
        self.form_layout.addWidget(self.lblObjectList, 1, 0)
        self.form_layout.addWidget(self.lstObjectList, 2, 0, 2, 1)
        self.form_layout.addWidget(self.btnMoveRight, 2, 1)
        self.form_layout.addWidget(self.btnMoveLeft, 3, 1)
        self.form_layout.addWidget(self.lblExportList, 1, 2)
        self.form_layout.addWidget(self.lstExportList, 2, 2, 2, 1)

        # Button layouts
        self.button_layout1 = QHBoxLayout()
        self.button_layout1.addWidget(self.btnExport)
        self.button_layout1.addWidget(self.btnCancel)

        # Export format button group
        self.button_layout2 = QHBoxLayout()
        self.button_layout2.addWidget(self.lblExport)
        self.button_layout2.addWidget(self.rbTPS)
        self.button_layout2.addWidget(self.rbX1Y1)
        self.button_layout2.addWidget(self.rbMorphologika)
        self.button_layout2.addWidget(self.rbJSONZip)
        self.button_layout2.addWidget(self.chkIncludeFiles)
        self.button_layout2.addWidget(self.lblEstimatedSize)
        self.button_group2 = QButtonGroup()
        self.button_group2.addButton(self.rbTPS)
        self.button_group2.addButton(self.rbX1Y1)
        self.button_group2.addButton(self.rbMorphologika)
        self.button_group2.addButton(self.rbJSONZip)
        self.button_group2.buttonToggled.connect(self.on_export_format_changed)

        # Superimposition button group
        self.button_layout3 = QHBoxLayout()
        self.button_layout3.addWidget(self.lblSuperimposition)
        self.button_layout3.addWidget(self.rbNone)
        self.button_layout3.addWidget(self.rbProcrustes)
        self.button_layout3.addWidget(self.rbBookstein)
        self.button_group3 = QButtonGroup()
        self.button_group3.addButton(self.rbNone)
        self.button_group3.addButton(self.rbProcrustes)
        self.button_group3.addButton(self.rbBookstein)
        self.on_export_format_changed()

        # Main layout
        self.layout = QVBoxLayout()
        self.layout.addLayout(self.form_layout)
        self.layout.addLayout(self.button_layout2)
        self.layout.addLayout(self.button_layout3)
        self.layout.addLayout(self.button_layout1)

        self.setLayout(self.layout)

    def read_settings(self):
        """Read window geometry from settings."""
        self._restore_geometry("WindowGeometry/ExportDialog", QRect(100, 100, 600, 400), QPoint(50, 50))

    def write_settings(self):
        """Save window geometry to settings."""
        if self.remember_geometry:
            self.m_app.settings.setValue("WindowGeometry/ExportDialog", self.geometry())

    def closeEvent(self, event):
        """Handle dialog close event.

        Args:
            event: QCloseEvent
        """
        self.write_settings()
        event.accept()

    def set_dataset(self, dataset):
        """Set the dataset to export.

        Args:
            dataset: MdDataset to export
        """
        self.dataset = dataset
        self.ds_ops = MdDatasetOps(dataset)
        self.edtDatasetName.setText(self.dataset.dataset_name)
        for obj in self.dataset.object_list:
            item = QListWidgetItem(obj.object_name)
            # Names need not be unique; the id is what the export filters on.
            item.setData(Qt.UserRole, obj.id)
            self.lstExportList.addItem(item)
        if self.rbJSONZip.isChecked():
            self.update_estimated_size()

    # Radio button handlers
    def on_rbProcrustes_clicked(self):
        """Handle Procrustes radio button click."""

    def on_rbBookstein_clicked(self):
        """Handle Bookstein radio button click."""

    def on_rbNone_clicked(self):
        """Handle None radio button click."""

    def on_rbTPS_clicked(self):
        """Handle TPS radio button click."""

    def on_rbNTS_clicked(self):
        """Handle NTS radio button click."""

    def on_rbX1Y1_clicked(self):
        """Handle X1Y1 radio button click."""

    def on_rbMorphologika_clicked(self):
        """Handle Morphologika radio button click."""

    def on_rbJSONZip_clicked(self):
        """Handle JSON+ZIP radio button click - enable file inclusion."""
        self.chkIncludeFiles.setEnabled(True)
        self.update_estimated_size()

    def on_export_format_changed(self, *_):
        """A JSON+ZIP package is the whole dataset as stored, so the object
        lists and the superimposition only apply to the other formats; the file
        option only to JSON+ZIP. (Bookstein is never offered.)"""
        package = self.rbJSONZip.isChecked()
        for widget in (
            self.lstObjectList,
            self.lstExportList,
            self.btnMoveRight,
            self.btnMoveLeft,
            self.lblSuperimposition,
            self.rbNone,
            self.rbProcrustes,
        ):
            widget.setEnabled(not package)
        self.chkIncludeFiles.setEnabled(package)

    def selected_object_ids(self):
        """Ids of the objects in the Export List."""
        return {self.lstExportList.item(i).data(Qt.UserRole) for i in range(self.lstExportList.count())}

    def update_estimated_size(self):
        """Update estimated package size for ZIP export."""
        try:
            include_files = self.chkIncludeFiles.isChecked()
            size_bytes = mu.estimate_package_size(self.ds_ops.id, include_files=include_files)

            def fmt(sz):
                """Format bytes to human-readable size."""
                for unit in ["B", "KB", "MB", "GB", "TB"]:
                    if sz < 1024.0:
                        return f"{sz:3.1f} {unit}"
                    sz /= 1024.0
                return f"{sz:.1f} PB"

            self.lblEstimatedSize.setText(self.tr("Estimated size: ") + fmt(size_bytes))
        except Exception:
            self.lblEstimatedSize.setText(self.tr("Estimated size: -"))

    def move_right(self):
        """Move selected objects from object list to export list."""
        selected_items = self.lstObjectList.selectedItems()
        for item in selected_items:
            self.lstObjectList.takeItem(self.lstObjectList.row(item))
            self.lstExportList.addItem(item)

    def move_left(self):
        """Move selected objects from export list to object list."""
        selected_items = self.lstExportList.selectedItems()
        for item in selected_items:
            self.lstExportList.takeItem(self.lstExportList.row(item))
            self.lstObjectList.addItem(item)

    @guard_slot("Failed to export dataset")
    def export_dataset(self):
        """Export dataset to selected format."""
        today = datetime.datetime.now().astimezone()
        date_str = today.strftime("%Y%m%d_%H%M%S")

        if self.rbJSONZip.isChecked():
            self._export_json_zip(date_str)
            self.close()
            return

        # Only the objects moved to the Export List are written (the lists used
        # to be ignored). Filtering before the superimposition aligns the
        # exported objects with each other, so the file is self-consistent.
        selected = self.selected_object_ids()
        if not selected:
            QMessageBox.warning(self, self.tr("Export"), self.tr("The Export List is empty."))
            return
        self.ds_ops.object_list = [obj for obj in self.ds_ops.object_list if obj.id in selected]

        # Apply superimposition if selected
        if self.rbProcrustes.isChecked():
            self.ds_ops.procrustes_superimposition()

        object_list = self.ds_ops.object_list

        if self.rbTPS.isChecked():
            self._export_tps(date_str, object_list)
        elif self.rbX1Y1.isChecked():
            self._export_x1y1(date_str, object_list)
        elif self.rbMorphologika.isChecked():
            self._export_morphologika(date_str, object_list)

        self.close()

    def _export_tps(self, date_str, object_list):
        """Export dataset to TPS format.

        Args:
            date_str: Timestamp string for filename
            object_list: List of objects to export
        """
        filename_candidate = f"{self.ds_ops.dataset_name}_{date_str}.tps"
        filepath = os.path.join(mu.USER_PROFILE_DIRECTORY, filename_candidate)
        filename, _ = QFileDialog.getSaveFileName(self, "Save File As", filepath, "TPS format (*.tps)")
        if not filename:
            return
        with open(filename, "w", encoding="utf-8") as f:
            f.write(format_tps(self._tps_rows(object_list), self.ds_ops.dimension))

    def _export_x1y1(self, date_str, object_list):
        """Export dataset to X1Y1 format (written as merged landmarks, like a
        Procrustes TPS export: the format has no place for curves).

        Args:
            date_str: Timestamp string for filename
            object_list: List of objects to export
        """
        filename_candidate = f"{self.ds_ops.dataset_name}_{date_str}.x1y1"
        filepath = os.path.join(mu.USER_PROFILE_DIRECTORY, filename_candidate)
        filename, _ = QFileDialog.getSaveFileName(self, "Save File As", filepath, "X1Y1 format (*.x1y1)")
        if not filename:
            return
        rows = [(obj.object_name, obj.landmark_list) for obj in object_list]
        with open(filename, "w", encoding="utf-8") as f:
            f.write(format_x1y1(rows, self.ds_ops.dimension))

    def _tps_rows(self, object_list):
        """Assemble (name, landmarks, curves) rows for a TPS export.

        With semi-landmark curves, write the fixed landmarks under LM= and the
        raw traces as CURVES= so the file round-trips (the merge-at-analysis
        model stores only fixed landmarks + raw curves; ds_ops merges them). Raw
        traces are in image space, so curves are written only for a raw export --
        under Procrustes the aligned merged landmarks are written instead, as
        before. Without curves, behaviour is unchanged.
        """
        curve_config = self.dataset.get_curve_config() if self.dataset is not None else []
        include_curves = bool(curve_config) and not self.rbProcrustes.isChecked()
        fixed_count = curve_config[0].get("start", 0) if curve_config else 0
        rows = []
        for obj in object_list:
            if include_curves:
                landmarks = obj.landmark_list[:fixed_count]
                raw_map = MdObject.get_by_id(obj.id).get_curve_raw()
                curves = [raw_map[c["id"]] for c in curve_config if c.get("id") in raw_map]
            else:
                landmarks = obj.landmark_list
                curves = []
            rows.append((obj.object_name, landmarks, curves))
        return rows

    def _export_morphologika(self, date_str, object_list):
        """Export dataset to Morphologika format.

        Args:
            date_str: Timestamp string for filename
            object_list: List of objects to export
        """
        filename_candidate = f"{self.ds_ops.dataset_name}_{date_str}.txt"
        filepath = os.path.join(mu.USER_PROFILE_DIRECTORY, filename_candidate)
        filename, _ = QFileDialog.getSaveFileName(self, "Save File As", filepath, "Morphologika format (*.txt)")
        if not filename:
            return

        result_str = ""
        result_str += "[individuals]" + NEWLINE + str(len(self.ds_ops.object_list)) + NEWLINE
        result_str += "[landmarks]" + NEWLINE + str(len(self.ds_ops.object_list[0].landmark_list)) + NEWLINE
        result_str += "[dimensions]" + NEWLINE + str(self.ds_ops.dimension) + NEWLINE
        label_values = "[labels]" + NEWLINE + "\t".join(self.dataset.variablename_list) + NEWLINE
        label_values += "[labelvalues]" + NEWLINE
        rawpoint_values = "[rawpoints]" + NEWLINE
        name_values = "[names]" + NEWLINE

        for mo in self.ds_ops.object_list:
            label_values += "\t".join(mo.variable_list).strip() + NEWLINE
            name_values += mo.object_name + NEWLINE
            rawpoint_values += "'#" + mo.object_name + NEWLINE
            for lm in mo.landmark_list:
                rawpoint_values += "\t".join([format_coordinate(c) for c in lm])
                rawpoint_values += NEWLINE

        result_str += name_values + label_values + rawpoint_values

        if len(self.dataset.edge_list) > 0:
            result_str += "[wireframe]" + NEWLINE
            self.dataset.unpack_wireframe()
            for edge in self.dataset.edge_list:
                result_str += "\t".join([str(v) for v in edge]) + NEWLINE

        if len(self.dataset.polygon_list) > 0:
            result_str += "[polygons]" + NEWLINE
            self.dataset.unpack_polygons()
            for polygon in self.dataset.polygon_list:
                result_str += "\t".join([str(v) for v in polygon]) + NEWLINE

        # [images] and [pixelspermm] hold one line per individual, matched to
        # [names] by position, so each is written only when every object has a
        # value: a partial list would give images and scales to the wrong
        # specimens. (An object without one used to wipe the section written so
        # far, leaving its remaining lines under the previous header.)
        objects = [MdObject.get_by_id(obj_ops.id) for obj_ops in self.ds_ops.object_list]
        if objects and all(obj.has_image() for obj in objects):
            result_str += "[images]" + NEWLINE
            for obj in objects:
                img = obj.get_image()
                image_name = obj.get_name() + "." + img.get_file_path().split(".")[-1]
                result_str += image_name + NEWLINE
                shutil.copyfile(img.get_file_path(), os.path.join(os.path.dirname(filename), image_name))
        if objects and all(obj.pixels_per_mm is not None and obj.pixels_per_mm > 0 for obj in objects):
            result_str += "[pixelspermm]" + NEWLINE
            result_str += "".join(str(obj.pixels_per_mm) + NEWLINE for obj in objects)

        with open(filename, "w", encoding="utf-8") as f:
            f.write(result_str)

    def _export_json_zip(self, date_str):
        """Export dataset to JSON+ZIP format.

        Args:
            date_str: Timestamp string for filename
        """
        filename_candidate = f"{self.ds_ops.dataset_name}_{date_str}.zip"
        filepath = os.path.join(mu.USER_PROFILE_DIRECTORY, filename_candidate)
        filename, _ = QFileDialog.getSaveFileName(self, "Save File As", filepath, "ZIP archive (*.zip)")
        if not filename:
            return

        try:
            # Show progress dialog
            progress = ProgressDialog(self)
            progress.set_progress_text(self.tr("Exporting {}/{}..."))
            progress.set_max_value(100)
            progress.show()

            def progress_callback(curr, total):
                """Update progress bar."""
                try:
                    val = int((curr / float(total)) * 100) if total else 0
                except Exception:
                    val = 0
                progress.set_curr_value(val)

            include_files = self.chkIncludeFiles.isChecked()
            mu.create_zip_package(
                self.ds_ops.id, filename, include_files=include_files, progress_callback=progress_callback
            )
            progress.close()
            QMessageBox.information(self, self.tr("Export"), self.tr("Export completed."))
        except Exception as e:
            with contextlib.suppress(Exception):
                progress.close()
            QMessageBox.critical(self, self.tr("Export"), self.tr("Export failed: ") + str(e))
