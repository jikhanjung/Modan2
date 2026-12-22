import os
import sys

# Fix for Anaconda Python sys.version parsing issue with pandas/platform module
# This must be done before importing any module that uses platform.python_implementation()
if hasattr(sys, "version") and "| packaged by Anaconda" in sys.version:
    # Remove the Anaconda-specific part from sys.version
    original_version = sys.version
    parts = sys.version.split("|")
    if len(parts) >= 3:
        # Keep only the first part (version) and last part (compiler info)
        sys.version = parts[0].strip() + " " + parts[-1].strip()

import contextlib
import copy
import datetime
import logging
import threading
from pathlib import Path

import matplotlib
import matplotlib.pyplot as plt
from peewee import DoesNotExist
from PyQt5.QtCore import (
    QItemSelectionModel,
    QObject,
    QRect,
    QSize,
    QSortFilterProxyModel,
    Qt,
    QTimer,
    pyqtSignal,
    pyqtSlot,
)
from PyQt5.QtGui import QCursor, QIcon, QKeySequence, QStandardItem, QStandardItemModel
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QAction,
    QActionGroup,
    QApplication,
    QDockWidget,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QStatusBar,
    QToolBar,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

import MdDiagnostics
import MdDocent
import MdUpdate
import MdUtils as mu
from dialogs import (
    DataExplorationDialog,
    DatasetAnalysisDialog,
    DatasetDialog,
    ExportDatasetDialog,
    ImportDatasetDialog,
    NewAnalysisDialog,
    ObjectDialog,
    PreferencesDialog,
    ProgressDialog,
    UpdateDialog,
)
from MdConstants import ICONS as ICON_CONSTANTS
from MdConstants import MODE
from MdHelpers import guard_slot, show_error, show_warning
from MdModel import MdAnalysis, MdDataset, MdObject, gDatabase, landmark_position_count
from ModanComponents import (
    MISSING_COUNT_ROLE,
    AnalysisInfoWidget,
    MdLandmarkCountDelegate,
    MdSequenceDelegate,
    MdTableModel,
    MdTableView,
    MdTreeView,
    ObjectViewer2D,
    ObjectViewer3D,
    ResizableOverlayWidget,
)
from ModanController import ModanController

# Configure matplotlib to avoid font warnings
matplotlib.rcParams["font.family"] = ["DejaVu Sans", "sans-serif"]
matplotlib.rcParams["font.serif"] = ["DejaVu Serif", "serif"]
matplotlib.rcParams["font.sans-serif"] = ["DejaVu Sans", "Arial", "sans-serif"]

logger = logging.getLogger(mu.PROGRAM_NAME)


class SettingsWrapper:
    """QSettings-compatible wrapper backed by the JSON config dict.

    Maps QSettings-style keys (e.g. ``"WindowGeometry/MainWindow"``) to nested
    paths in the config dict and persists changes to the preferences file.
    Hoisted out of ``ModanMainWindow.read_settings`` (was an inline nested class).
    """

    def __init__(self, config, parent):
        self.config = config
        self.parent = parent  # ModanMainWindow instance for save_config
        # Complete key mapping for all settings
        self.key_map = {
            # Window geometry
            "WindowGeometry/RememberGeometry": ("ui", "remember_geometry"),
            "WindowGeometry/MainWindow": ("ui", "window_geometry", "main_window"),
            "WindowGeometry/ObjectDialog": ("ui", "window_geometry", "object_dialog"),
            "WindowGeometry/DatasetDialog": ("ui", "window_geometry", "dataset_dialog"),
            "WindowGeometry/DataExplorationWindow": ("ui", "window_geometry", "data_exploration_window"),
            "WindowGeometry/DatasetAnalysisWindow": ("ui", "window_geometry", "dataset_analysis_window"),
            "WindowGeometry/ExportDialog": ("ui", "window_geometry", "export_dialog"),
            "WindowGeometry/ImportDialog": ("ui", "window_geometry", "import_dialog"),
            "WindowGeometry/PreferencesDialog": ("ui", "window_geometry", "preferences_dialog"),
            # Maximized state
            "IsMaximized/MainWindow": ("ui", "is_maximized", "main_window"),
            "IsMaximized/DataExplorationWindow": ("ui", "is_maximized", "data_exploration_window"),
            # Calibration
            "Calibration/Unit": ("calibration", "unit"),
            # Where the database, attachments, backups and logs are kept. Empty
            # means "the default location"; it is deliberately not stored as a
            # resolved path, so a user who never chose one is not pinned to
            # whatever the default happened to be when they first launched.
            "Data/Directory": ("data", "directory"),
            # Updates
            "Update/CheckAutomatically": ("update", "check_automatically"),
            "Update/LastCheck": ("update", "last_check"),
            "Update/SkippedVersion": ("update", "skipped_version"),
            # UI settings
            "ToolbarIconSize": ("ui", "toolbar_icon_size"),
            "PlotSize": ("ui", "plot_size"),
            "BackgroundColor": ("ui", "background_color"),
            "Language": ("language",),
            # 2D settings
            "LandmarkSize/2D": ("ui", "landmark_size_2d"),
            "LandmarkColor/2D": ("ui", "landmark_color_2d"),
            "WireframeThickness/2D": ("ui", "wireframe_thickness_2d"),
            "WireframeColor/2D": ("ui", "wireframe_color_2d"),
            "IndexSize/2D": ("ui", "index_size_2d"),
            "IndexColor/2D": ("ui", "index_color_2d"),
            # 3D settings
            "LandmarkSize/3D": ("ui", "landmark_size_3d"),
            "LandmarkColor/3D": ("ui", "landmark_color_3d"),
            "WireframeThickness/3D": ("ui", "wireframe_thickness_3d"),
            "WireframeColor/3D": ("ui", "wireframe_color_3d"),
            "IndexSize/3D": ("ui", "index_size_3d"),
            "IndexColor/3D": ("ui", "index_color_3d"),
            # Object overlay settings
            "ObjectOverlay/AutoShow": ("ui", "object_overlay_auto_show"),
            "ObjectOverlay/Position": ("ui", "object_overlay_position"),
            "ObjectOverlay/Corner": ("ui", "object_overlay_corner"),
        }

        # Data point colors and markers (dynamic)
        for i in range(10):
            self.key_map[f"DataPointColor/{i}"] = ("ui", "data_point_colors", str(i))
            self.key_map[f"DataPointMarker/{i}"] = ("ui", "data_point_markers", str(i))

    def _get_nested_value(self, keys, default_value):
        """Get a value from nested dictionary."""
        try:
            value = self.config
            for k in keys:
                if isinstance(value, dict):
                    value = value.get(k, {})
                else:
                    return default_value
            return value if value != {} else default_value
        except (KeyError, TypeError, AttributeError):
            return default_value

    def _set_nested_value(self, keys, value):
        """Set a value in nested dictionary."""
        if not keys:
            return

        # Ensure all parent dictionaries exist
        current = self.config
        for key in keys[:-1]:
            if key not in current or not isinstance(current[key], dict):
                current[key] = {}
            current = current[key]

        # Set the final value
        current[keys[-1]] = value

    def _config_path(self):
        """The file to write, which must be the one that was loaded.

        Taken from the parent window, which carries whatever ``--config``
        resolved to. Falls back to the default for a parentless wrapper (tests,
        and any standalone use).
        """
        path = getattr(self.parent, "config_path", None)
        return Path(path) if path else Path(mu.DEFAULT_CONFIG_PATH)

    def value(self, key, default_value):
        """Get a setting value (QSettings compatible)."""
        if key in self.key_map:
            value = self._get_nested_value(self.key_map[key], default_value)
            # Handle WindowGeometry keys that should return QRect
            if key.startswith("WindowGeometry/") and key != "WindowGeometry/RememberGeometry":
                if isinstance(value, list) and len(value) == 4:
                    from PyQt5.QtCore import QRect

                    return QRect(*value)
                if hasattr(default_value, "x"):  # default_value is QRect
                    return default_value
            return value
        return default_value

    def setValue(self, key, value):
        """Set a setting value (QSettings compatible)."""
        # Convert QRect to list for JSON serialization
        if hasattr(value, "x"):  # QRect or similar
            value = [value.x(), value.y(), value.width(), value.height()]

        if key in self.key_map:
            self._set_nested_value(self.key_map[key], value)
            # Auto-save after each change
            self.save()

    def save(self):
        """Save settings to file atomically.

        Writes to a temp file in the same directory and ``os.replace``s it into
        place, so an interrupted or failing write can never leave a truncated /
        corrupt ``config.json`` behind. A corrupt file would make the next launch
        fall back to defaults in ``_load_settings`` — i.e. silently reset every
        preference — which is the intermittent "settings didn't reload" failure.
        """
        try:
            import json
            import os
            import tempfile

            config_path = self._config_path()
            config_path.parent.mkdir(parents=True, exist_ok=True)

            fd, tmp_path = tempfile.mkstemp(dir=str(config_path.parent), prefix=".config-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(self.config, f, indent=2, ensure_ascii=False)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, config_path)
            except Exception:
                with contextlib.suppress(OSError):
                    os.unlink(tmp_path)
                raise
        except Exception as e:
            logger.error(f"Failed to save config: {e}")

    def sync(self):
        """Force save settings to file (alias for save)."""
        self.save()


class _UpdateCheckSignals(QObject):
    """Carries the update check's answer from its worker thread to the GUI."""

    done = pyqtSignal(object)


class ModanMainWindow(QMainWindow):
    def __init__(self, config=None, config_path=None):
        super().__init__()
        self.config = config
        # Where `config` came from, so SettingsWrapper writes back to the same
        # file instead of assuming the default one.
        self.config_path = config_path or mu.DEFAULT_CONFIG_PATH
        self.init_done = False
        self.setWindowIcon(QIcon(ICON_CONSTANTS["app_icon_alt"]))
        self.setWindowTitle("{} v{}".format(self.tr("Modan2"), mu.PROGRAM_VERSION))

        # Initialize controller
        self.controller = ModanController()

        # Initialize widgets (temporary compatibility)
        self.tableView = MdTableView()
        # Item delegates must be parented (or otherwise referenced): Qt holds a
        # raw pointer, so an unparented delegate is garbage-collected out from
        # under it and the next paint of that column segfaults.
        self.sequence_delegate = MdSequenceDelegate(self.tableView)
        self.tableView.setItemDelegateForColumn(1, self.sequence_delegate)
        self.landmark_count_delegate = MdLandmarkCountDelegate(MISSING_COUNT_ROLE, self.tableView)
        self.tableView.setItemDelegateForColumn(3, self.landmark_count_delegate)
        self.treeView = MdTreeView()

        # Setup connections after widgets are created
        self.setup_controller_connections()

        self.toolbar = QToolBar(self.tr("Main Toolbar"))
        self.toolbar.setIconSize(QSize(32, 32))
        self.actionNewDataset = QAction(QIcon(ICON_CONSTANTS["new_dataset"]), self.tr("New Dataset\tCtrl+N"), self)
        self.actionNewDataset.triggered.connect(self.on_action_new_dataset_triggered)
        self.actionNewDataset.setShortcut(QKeySequence("Ctrl+N"))

        self.actionCellSelection = QAction(QIcon(ICON_CONSTANTS["cell_selection"]), self.tr("Cell selection"), self)
        self.actionCellSelection.triggered.connect(self.on_action_cell_selection_triggered)
        self.actionCellSelection.setCheckable(True)
        self.actionCellSelection.setChecked(True)
        self.actionRowSelection = QAction(QIcon(ICON_CONSTANTS["row_selection"]), self.tr("Row selection"), self)
        self.actionRowSelection.triggered.connect(self.on_action_row_selection_triggered)
        self.actionRowSelection.setCheckable(True)
        self.actionAddVariable = QAction(QIcon(ICON_CONSTANTS["add_variable"]), self.tr("Add variable"), self)
        self.actionAddVariable.triggered.connect(self.on_action_add_variable_triggered)
        self.actionSaveChanges = QAction(QIcon(ICON_CONSTANTS["save_changes"]), self.tr("Save changes\tCtrl+S"), self)
        self.actionSaveChanges.triggered.connect(self.on_btnSaveChanges_clicked)
        self.actionSaveChanges.setShortcut(QKeySequence("Ctrl+S"))

        self.selection_mode_group = QActionGroup(self)
        self.selection_mode_group.setExclusive(True)
        self.selection_mode_group.addAction(self.actionCellSelection)
        self.selection_mode_group.addAction(self.actionRowSelection)

        self.actionNewObject = QAction(QIcon(ICON_CONSTANTS["new_object"]), self.tr("New Object\tCtrl+Shift+N"), self)
        self.actionNewObject.triggered.connect(self.on_action_new_object_triggered)
        self.actionNewObject.setShortcut(QKeySequence("Ctrl+Shift+N"))
        self.actionEditObject = QAction(
            QIcon(ICON_CONSTANTS["edit_object"]), self.tr("Edit Object\tCtrl+Shift+O"), self
        )
        self.actionEditObject.triggered.connect(self.on_tableView_doubleClicked)
        self.actionEditObject.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self.actionImport = QAction(QIcon(ICON_CONSTANTS["import"]), self.tr("Import\tCtrl+I"), self)
        self.actionImport.triggered.connect(self.on_action_import_dataset_triggered)
        self.actionImport.setShortcut(QKeySequence("Ctrl+I"))
        self.actionExport = QAction(QIcon(ICON_CONSTANTS["export"]), self.tr("Export\tCtrl+E"), self)
        self.actionExport.triggered.connect(self.on_action_export_dataset_triggered)
        self.actionExport.setShortcut(QKeySequence("Ctrl+E"))
        self.actionBackupLibrary = QAction(self.tr("Back Up Library..."), self)
        self.actionBackupLibrary.triggered.connect(self.on_action_backup_library_triggered)
        self.actionRestoreLibrary = QAction(self.tr("Restore from Backup..."), self)
        self.actionRestoreLibrary.triggered.connect(self.on_action_restore_library_triggered)
        self.actionAnalyze = QAction(QIcon(ICON_CONSTANTS["analysis"]), self.tr("Analyze\tCtrl+G"), self)
        self.actionAnalyze.triggered.connect(self.on_action_analyze_dataset_triggered)
        self.actionAnalyze.setShortcut(QKeySequence("Ctrl+G"))
        self.actionPreferences = QAction(QIcon(ICON_CONSTANTS["preferences"]), self.tr("Preferences"), self)
        self.actionPreferences.triggered.connect(self.on_action_edit_preferences_triggered)
        self.actionExit = QAction(QIcon(), self.tr("Exit\tCtrl+W"), self)
        self.actionExit.triggered.connect(self.on_action_exit_triggered)
        self.actionExit.setShortcut(QKeySequence("Ctrl+W"))
        self.actionAbout = QAction(QIcon(ICON_CONSTANTS["about"]), self.tr("About\tF1"), self)
        self.actionAbout.triggered.connect(self.on_action_about_triggered)
        self.actionAbout.setShortcut(QKeySequence("F1"))
        self.actionTogglePreview = QAction(QIcon(ICON_CONSTANTS["preview"]), self.tr("Preview"), self)
        self.actionTogglePreview.triggered.connect(self.toggle_object_overlay_auto_show)
        self.actionTogglePreview.setShortcut(QKeySequence("Ctrl+P"))
        self.actionTogglePreview.setCheckable(True)
        self.actionTogglePreview.setChecked(True)  # Default: auto-show ON
        self.actionTogglePreview.setToolTip(self.tr("Toggle object preview overlay (Ctrl+P)"))

        self.toolbar.addAction(self.actionNewDataset)
        self.toolbar.addAction(self.actionNewObject)
        self.toolbar.addAction(self.actionEditObject)
        self.toolbar.addAction(self.actionCellSelection)
        self.toolbar.addAction(self.actionRowSelection)
        self.toolbar.addAction(self.actionAddVariable)
        self.toolbar.addAction(self.actionSaveChanges)
        self.toolbar.addAction(self.actionImport)
        self.toolbar.addAction(self.actionExport)
        self.toolbar.addAction(self.actionAnalyze)
        self.toolbar.addSeparator()  # Add separator before preview toggle
        self.toolbar.addAction(self.actionTogglePreview)
        self.toolbar.addSeparator()  # Add separator after preview toggle
        self.toolbar.addAction(self.actionPreferences)
        self.toolbar.addAction(self.actionAbout)
        self.addToolBar(self.toolbar)
        # Or use stylesheets for the toolbar
        self.toolbar.setStyleSheet("""
            QToolButton {
                border: 1px solid transparent;
                padding: 4px;
            }
            QToolButton:checked {
                background-color: #e0e0e0;
                border: 1px solid #c0c0c0;
                border-radius: 2px;
            }
            QToolButton:hover {
                border: 1px solid #c0c0c0;
                border-radius: 2px;
            }
        """)

        self.main_menu = self.menuBar()
        self.file_menu = self.main_menu.addMenu(self.tr("File"))
        self.file_menu.addAction(self.actionExit)
        self.edit_menu = self.main_menu.addMenu(self.tr("Edit"))
        self.edit_menu.addAction(self.actionPreferences)
        self.view_menu = self.main_menu.addMenu(self.tr("View"))
        self.view_menu.addAction(self.actionTogglePreview)
        self.data_menu = self.main_menu.addMenu(self.tr("Data"))
        self.data_menu.addAction(self.actionNewDataset)
        self.data_menu.addAction(self.actionNewObject)
        self.data_menu.addSeparator()
        self.data_menu.addAction(self.actionAnalyze)
        self.data_menu.addSeparator()
        self.data_menu.addAction(self.actionImport)
        self.data_menu.addAction(self.actionExport)
        self.data_menu.addSeparator()
        self.data_menu.addAction(self.actionBackupLibrary)
        self.data_menu.addAction(self.actionRestoreLibrary)
        self.help_menu = self.main_menu.addMenu(self.tr("Help"))
        self.help_menu.addAction(self.actionAbout)
        # Offline help (AppDocent). Optional: without the package or its bundle
        # there is no menu entry and nothing else changes (MdDocent).
        self.docent_panel = None
        self.actionAskQuestion = None
        if MdDocent.available():
            self.actionAskQuestion = QAction(self.tr("Ask a Question..."), self)
            self.actionAskQuestion.triggered.connect(self.on_action_ask_question_triggered)
            self.help_menu.insertAction(self.actionAbout, self.actionAskQuestion)

        self.m_app = QApplication.instance()
        self.m_app.toolbar_icon_size = "Small"

        self.read_settings()
        self.initUI()

        self._tree_drag_cursor_set = False
        self.setAcceptDrops(True)
        self.selected_dataset = None
        self.selected_object = None
        # Only ever assigned when something is picked in the tree, so anything
        # reading it before then hit an AttributeError rather than seeing None.
        self.selected_analysis = None

        # Initialize button states - disabled until dataset/object is selected
        self.actionNewObject.setEnabled(False)
        self.actionEditObject.setEnabled(False)
        self.actionExport.setEnabled(False)
        self.actionAnalyze.setEnabled(False)
        self.actionCellSelection.setEnabled(False)
        self.actionRowSelection.setEnabled(False)
        self.actionAddVariable.setEnabled(False)
        self.actionTogglePreview.setEnabled(False)

        self.reset_views()
        self.load_dataset()

        self.statusBar = QStatusBar()
        self.setStatusBar(self.statusBar)
        self.analysis_dialog = None
        self.data_changed = False
        self.remember_geometry = True

        self.set_toolbar_icon_size(self.m_app.toolbar_icon_size)
        self.init_done = True

    def set_splash(self, splash):
        """Set splash screen reference for progress updates"""
        self.splash = splash

    def setup_controller_connections(self):
        """Setup signal connections with the controller"""
        # Connect controller signals to UI updates
        self.controller.dataset_created.connect(self.on_dataset_created)
        self.controller.dataset_updated.connect(self.on_dataset_updated)
        self.controller.object_added.connect(self.on_object_added)
        self.controller.object_updated.connect(self.on_object_updated)
        self.controller.analysis_completed.connect(self.on_analysis_completed)
        self.controller.analysis_failed.connect(self.on_analysis_failed)
        self.controller.error_occurred.connect(self.on_controller_error)
        # The controller is the single source of the info/warning text (with the
        # dataset name, object counts, etc.); show it transiently in the status
        # bar rather than a modal popup. Errors stay modal (on_controller_error).
        self.controller.warning_occurred.connect(self.on_controller_warning)
        self.controller.info_message.connect(self.on_controller_info)

    def on_dataset_created(self, dataset):
        """Handle dataset creation from controller"""
        self.reload_dataset_tree()

    def on_dataset_updated(self, dataset):
        """Handle dataset update from controller"""
        self.reload_dataset_tree()

    def on_object_added(self, obj):
        """Handle object addition from controller"""
        self.reload_dataset_tree()

    def on_object_updated(self, obj):
        """Handle object update from controller"""
        self.reload_dataset_tree()

    def on_analysis_completed(self, analysis):
        """Handle analysis completion from controller"""
        self.reload_dataset_tree()

    def on_controller_info(self, message):
        """Show a transient info message from the controller in the status bar."""
        self.statusBar.showMessage(message, 5000)

    def on_controller_warning(self, message):
        """Show a transient warning message from the controller in the status bar."""
        self.statusBar.showMessage(message, 5000)

    def on_analysis_failed(self, error_msg):
        """Handle analysis failure from controller"""
        show_error(self, f"Analysis failed: {error_msg}")

    def on_controller_error(self, error_msg):
        """Handle controller errors"""
        show_error(self, error_msg)

    def on_dataset_selected_from_tree(self, dataset):
        """Handle dataset selection from tree widget"""
        self.selected_dataset = dataset
        if dataset is None:
            self.actionNewObject.setEnabled(False)
            self.actionEditObject.setEnabled(False)  # Disable Edit Object when no dataset
            self.actionExport.setEnabled(False)
            self.actionAnalyze.setEnabled(False)
            self.actionCellSelection.setEnabled(False)
            self.actionRowSelection.setEnabled(False)
            self.actionAddVariable.setEnabled(False)
            self.actionTogglePreview.setEnabled(False)
        else:
            self.actionNewObject.setEnabled(True)
            self.actionEditObject.setEnabled(False)  # Start with disabled until object is selected
            self.actionExport.setEnabled(True)
            self.actionAnalyze.setEnabled(True)
            self.actionCellSelection.setEnabled(True)
            self.actionRowSelection.setEnabled(True)
            self.actionAddVariable.setEnabled(True)
            self.actionTogglePreview.setEnabled(True)
            self.load_object()

    def on_analysis_selected_from_tree(self, analysis):
        """Handle analysis selection from tree widget"""
        logger.info(f"on_analysis_selected_from_tree called with: {analysis}")
        self.selected_analysis = analysis
        if analysis:
            logger.info(f"Analysis selected: {analysis.analysis_name}")

            # Disable all dataset-related buttons when analysis is selected
            self.actionCellSelection.setEnabled(False)
            self.actionRowSelection.setEnabled(False)
            self.actionAddVariable.setEnabled(False)
            self.actionTogglePreview.setEnabled(False)
            self.actionNewObject.setEnabled(False)
            self.actionEditObject.setEnabled(False)
            self.actionExport.setEnabled(False)
            self.actionAnalyze.setEnabled(False)

            # Switch to analysis view on right panel
            if hasattr(self, "hsplitter") and hasattr(self, "analysis_view"):
                logger.info(f"Switching to analysis view. Current widget: {self.hsplitter.widget(1)}")
                if self.hsplitter.widget(1) != self.analysis_view:
                    self.hsplitter.replaceWidget(1, self.analysis_view)
                    logger.info("Switched to analysis view")

            # Update analysis info widget
            if hasattr(self, "analysis_info_widget") and self.analysis_info_widget:
                logger.info("Setting analysis on analysis_info_widget")
                self.analysis_info_widget.set_analysis(analysis)
                self.analysis_info_widget.show_analysis_result()
                logger.info("Analysis info widget updated")
            else:
                logger.warning("analysis_info_widget not found or None")
        else:
            self.selected_analysis = None
            logger.info("Analysis selection cleared")

    def on_object_selected_from_table(self, obj):
        """Handle object selection from table widget"""
        self.selected_object = obj
        if obj:
            self.show_object(obj)

    def update_settings(self):
        size = self.m_app.toolbar_icon_size
        self.set_toolbar_icon_size(size)
        self.object_view_2d.read_settings()
        self.object_view_3d.read_settings()

    def set_toolbar_icon_size(self, size):
        if size.lower() == "small":
            self.toolbar.setIconSize(QSize(24, 24))
        elif size.lower() == "medium":
            self.toolbar.setIconSize(QSize(32, 32))
        else:
            self.toolbar.setIconSize(QSize(48, 48))

    def on_action_open_db_triggered(self):
        pass

    def on_action_new_db_triggered(self):
        pass

    def on_action_save_as_triggered(self):
        pass

    @staticmethod
    def resolve_data_directory(config):
        """The data directory per the config: ``(path, chosen_by_the_user)``.

        ``MdAppSetup`` has already applied this during startup -- it has to,
        since the database is opened there. This exists so the window can tell
        whether the location is the user's choice (worth checking and warning
        about) or the default (created on demand, absence means nothing).

        An absent or empty value means "the default", and is kept that way
        rather than resolved and written back: a user who never made a choice
        should keep following the default, not a snapshot of what it happened to
        be at first launch.
        """
        configured = (config.get("data") or {}).get("directory") or ""
        return os.path.abspath(configured or mu.DEFAULT_DB_DIRECTORY), bool(configured)

    def read_settings(self):
        """Read settings from config object"""
        if self.config is None:
            return

        self.m_app = QApplication.instance()

        # A mirror of MdUtils, never a second source of truth: MdAppSetup has
        # already resolved and applied the data directory (it had to -- the
        # database is opened there). Kept because dialogs pass it explicitly to
        # controller calls that take a storage root.
        self.m_app.storage_directory = mu.get_storage_directory()

        self.m_app.toolbar_icon_size = self.config.get("ui", {}).get("toolbar_icon_size", "Medium")

        # Create a complete settings wrapper for compatibility
        if not hasattr(self.m_app, "settings"):
            self.m_app.settings = SettingsWrapper(self.config, self)

        if not self.init_done:
            self.m_app.remember_geometry = self.config.get("ui", {}).get("remember_geometry", True)
            # Read object overlay auto-show preference (defaults to True)
            self.object_overlay_auto_show = self.config.get("ui", {}).get("object_overlay_auto_show", True)
            # Read object overlay position (None means use default bottom-right)
            self.object_overlay_position = self.config.get("ui", {}).get("object_overlay_position", None)
            # Corner the overlay snaps to (None -> default bottom-right)
            self.object_overlay_corner = self.config.get("ui", {}).get("object_overlay_corner", None)

            # Update toolbar button state to match loaded config
            if hasattr(self, "actionTogglePreview"):
                self.actionTogglePreview.setChecked(self.object_overlay_auto_show)

            logger.debug(f"READ_SETTINGS - Remember geometry: {self.m_app.remember_geometry}")
            logger.debug(f"READ_SETTINGS - Object overlay auto-show: {self.object_overlay_auto_show}")

            self._restore_main_window_geometry()

        self.m_app.language = self.config.get("language", "en")
        if self.init_done:
            self.update_language()

        # Latin renders in serif; the first installed CJK font follows so Korean
        # labels fall back per-glyph instead of drawing tofu. See the helper and
        # devlog 241 for why this must be an explicit list of installed names.
        from MdHelpers import resolve_matplotlib_font_family

        plt.rcParams["font.family"] = resolve_matplotlib_font_family()
        plt.rcParams["mathtext.fontset"] = "stix"
        plt.rcParams["font.size"] = 12

    def _restore_main_window_geometry(self):
        """Restore the main window geometry / maximized state from config.

        Extracted from ``read_settings``; runs only on the initial (pre-``init_done``)
        pass when ``remember_geometry`` handling applies.
        """
        if self.m_app.remember_geometry:
            geometry_data = self.config.get("ui", {}).get("window_geometry", {})
            logger.debug(f"READ_SETTINGS - Raw geometry data: {geometry_data}")

            # Handle both old list format and new dictionary format
            if isinstance(geometry_data, dict):
                geometry = geometry_data.get("main_window", [100, 100, 1400, 800])
            elif isinstance(geometry_data, list):
                geometry = geometry_data
            else:
                geometry = [100, 100, 1400, 800]

            logger.debug(f"READ_SETTINGS - Parsed geometry: {geometry}")

            # Ensure all values are integers
            geometry = [int(x) if isinstance(x, (int, float, str)) and str(x).isdigit() else x for x in geometry]

            # Get multi-monitor info for debugging
            from PyQt5.QtWidgets import QDesktopWidget

            desktop = QDesktopWidget()
            primary_screen = desktop.primaryScreen()
            primary_rect = desktop.screenGeometry(primary_screen)

            logger.debug(
                f"READ_SETTINGS - Using saved geometry: x={geometry[0]}, y={geometry[1]}, w={geometry[2]}, h={geometry[3]}"
            )
            logger.debug(f"READ_SETTINGS - Primary monitor size: {primary_rect.width()}x{primary_rect.height()}")
            logger.debug(f"READ_SETTINGS - Number of screens: {desktop.screenCount()}")

            # Show all screen geometries for debugging
            for i in range(desktop.screenCount()):
                screen_geom = desktop.screenGeometry(i)
                logger.debug(
                    f"READ_SETTINGS - Screen {i}: {screen_geom.width()}x{screen_geom.height()} at ({screen_geom.x()}, {screen_geom.y()})"
                )

            # Set geometry with window manager hints
            from PyQt5.QtCore import Qt

            # Store desired position for later enforcement
            self._desired_geometry = QRect(*geometry)

            # Set window flags to control positioning behavior
            current_flags = self.windowFlags()
            # Don't let window manager auto-position the window
            self.setWindowFlags(current_flags & ~Qt.WindowContextHelpButtonHint)

            # Set geometry
            self.setGeometry(QRect(*geometry))
            logger.debug(
                f"SET_GEOMETRY - Requested: {geometry}, After setGeometry(): {[self.geometry().x(), self.geometry().y(), self.geometry().width(), self.geometry().height()]}"
            )

            # Schedule position verification after window is fully shown
            from PyQt5.QtCore import QTimer

            def verify_position():
                actual = self.geometry()
                if abs(actual.x() - geometry[0]) > 10 or abs(actual.y() - geometry[1]) > 10:
                    logger.debug(
                        f"POSITION_DRIFT - Expected: ({geometry[0]}, {geometry[1]}), Got: ({actual.x()}, {actual.y()}), Correcting..."
                    )
                    self.move(geometry[0], geometry[1])
                    # Final check
                    final = self.geometry()
                    logger.debug(f"POSITION_FINAL - After move(): ({final.x()}, {final.y()})")

            QTimer.singleShot(100, verify_position)  # Check sooner

            is_maximized_data = self.config.get("ui", {}).get("is_maximized", False)
            # Handle both boolean and dict format
            if isinstance(is_maximized_data, dict):
                is_maximized = is_maximized_data.get("main_window", False)
            else:
                is_maximized = is_maximized_data

            logger.debug(f"READ_SETTINGS - Is maximized setting: {is_maximized}")

            if is_maximized:
                logger.debug("READ_SETTINGS - Showing maximized window")
                self.showMaximized()
            else:
                logger.debug("READ_SETTINGS - Showing normal window")
        else:
            logger.debug("READ_SETTINGS - Remember geometry disabled, using default")
            self.setGeometry(QRect(100, 100, 1400, 800))

    def write_settings(self):
        """Write settings using SettingsWrapper for proper JSON storage"""
        if not hasattr(self.m_app, "settings") or not hasattr(self.m_app, "remember_geometry"):
            return

        # Save remember geometry setting
        self.m_app.settings.setValue("WindowGeometry/RememberGeometry", self.m_app.remember_geometry)

        if self.m_app.remember_geometry:
            current_geometry = self.geometry()
            logger.debug(
                f"WRITE_SETTINGS - Current window geometry: x={current_geometry.x()}, y={current_geometry.y()}, w={current_geometry.width()}, h={current_geometry.height()}"
            )
            logger.debug(f"WRITE_SETTINGS - Is maximized: {self.isMaximized()}")

            # Save maximized state
            if self.isMaximized():
                self.m_app.settings.setValue("IsMaximized/MainWindow", True)
                logger.debug("WRITE_SETTINGS - Saved maximized state: True")
            else:
                self.m_app.settings.setValue("IsMaximized/MainWindow", False)
                # Save window geometry
                self.m_app.settings.setValue("WindowGeometry/MainWindow", current_geometry)
                logger.debug(
                    f"WRITE_SETTINGS - Saved geometry: [{current_geometry.x()}, {current_geometry.y()}, {current_geometry.width()}, {current_geometry.height()}]"
                )

        # Save language setting
        if hasattr(self.m_app, "language"):
            self.m_app.settings.setValue("Language", self.m_app.language)

        # Save object overlay auto-show preference
        if hasattr(self, "object_overlay_auto_show"):
            self.m_app.settings.setValue("ObjectOverlay/AutoShow", self.object_overlay_auto_show)

        # Save object overlay position
        if hasattr(self, "object_overlay_position") and self.object_overlay_position is not None:
            self.m_app.settings.setValue("ObjectOverlay/Position", self.object_overlay_position)
        if getattr(self, "object_overlay_corner", None):
            self.m_app.settings.setValue("ObjectOverlay/Corner", self.object_overlay_corner)

    def update_language(self):
        self.setWindowTitle(f"{self.tr(mu.PROGRAM_NAME)} v{mu.PROGRAM_VERSION}")

        self.file_menu.setTitle(self.tr("File"))
        self.edit_menu.setTitle(self.tr("Edit"))
        self.data_menu.setTitle(self.tr("Data"))
        self.help_menu.setTitle(self.tr("Help"))
        if self.actionAskQuestion is not None:
            self.actionAskQuestion.setText(self.tr("Ask a Question..."))
        if self.docent_panel is not None:
            self.docent_panel.update_language()
        self.btnSaveChanges.setText(self.tr("Save Changes"))
        self.btnEditObject.setText(self.tr("Edit Object"))
        self.btnAddObject.setText(self.tr("Add Object"))
        self.btnAddProperty.setText(self.tr("Add Variable"))
        # self.btnSaveAnalysis.setText(self.tr("Save"))
        self.btnAnalysisDetail.setText(self.tr("Analysis Details"))
        self.btnDataExploration.setText(self.tr("Data Exploration"))
        # self.lblSelect.setText(self.tr("Select"))
        # self.rbSelectCells.setText(self.tr("Cells"))
        # self.rbSelectRows.setText(self.tr("Rows"))
        self.analysis_info_widget.update_language()

        return

    def closeEvent(self, event):
        self.write_settings()
        if getattr(self, "docent_panel", None) is not None:
            self.docent_panel.stop()
        if self.analysis_dialog is not None:
            # Already deleted (WA_DeleteOnClose / deleteLater); the Python
            # wrapper outlives the C++ widget.
            with contextlib.suppress(RuntimeError):
                self.analysis_dialog.close()
        event.accept()

    @pyqtSlot()
    @guard_slot("Failed to open the question panel")
    def on_action_ask_question_triggered(self):
        """Open the offline help panel; its bundle is read the first time."""
        if self.docent_panel is None:
            from components.widgets.docent_panel import DocentPanel

            self.docent_panel = DocentPanel(
                self,
                get_state=self.help_state,
                name_of=self.help_object_name,
                open_object=self.open_object_from_help,
            )
            self.addDockWidget(Qt.RightDockWidgetArea, self.docent_panel)
        self.docent_panel.show()
        self.docent_panel.raise_()
        self.docent_panel.start_loading()

    def help_state(self):
        """The state the offline help answers about (AppDocent's state format v1).

        The dataset is the one selected in the tree, not the controller's
        ``current_dataset``, which does not follow the selection.
        """
        dataset = self.selected_dataset
        if isinstance(dataset, int):
            dataset = MdDataset.get_or_none(MdDataset.id == dataset)
        language = getattr(self.m_app, "language", None) or "en"
        return MdDiagnostics.current_state(dataset, language, actions=MdDocent.ACTIONS)

    def help_object_name(self, ref):
        """The name of the object ``ref`` points to, or None if there is none."""
        object_id = MdDiagnostics.object_id_from_ref(ref)
        if object_id is None:
            return None
        obj = MdObject.get_or_none(MdObject.id == object_id)
        return None if obj is None else obj.object_name

    def open_object_from_help(self, object_id):
        """Open an object in the object dialog, as double-clicking its row does.

        Selects its dataset and its row first, so the user sees which object it
        is and the usual refresh after the dialog closes applies.
        """
        obj = MdObject.get_or_none(MdObject.id == object_id)
        if obj is None:
            return False
        self.select_dataset(obj.dataset)
        self.select_object_in_table(obj.id)
        if self.selected_object is None or self.selected_object.id != obj.id:
            self.selected_object = obj
        self.on_tableView_doubleClicked()
        return True

    @pyqtSlot()
    def on_action_edit_preferences_triggered(self):
        # print("edit preferences")
        self.preferences_dialog = PreferencesDialog(self)
        # self.preferences_dialog.setWindowModality(Qt.ApplicationModal)
        self.preferences_dialog.exec()
        # Parented dialogs survive close (the parent owns them), so every
        # opened dialog accumulated as a hidden child of the main window for
        # the life of the app. Same pattern at every exec_() site below.
        self.preferences_dialog.deleteLater()
        self.read_settings()

    @pyqtSlot()
    def on_action_exit_triggered(self):
        self.close()

    def build_about_message(self, update_status=None):
        """The About box, as rich text so the project link is clickable.

        QMessageBox's label opens external links itself, so an anchor is all
        that is needed for the URL to reach the browser.

        Both licences are named because both are true and the difference decides
        what the reader may do. This said only "MIT" before, which is right for
        the source and wrong for the thing displaying the message: the released
        build includes PyQt5, available only under the GPL-3.0 or a commercial
        licence, so the binary as a whole is GPL-3.0. Someone reading this in an
        installed copy was being told they had permissive terms they did not
        have. See THIRD-PARTY-NOTICES.md.

        ``update_status`` is the rich-text line about newer releases (see
        :meth:`update_status_html`); omitted, the box has no update line.
        """
        msg = QMessageBox(self)
        msg.setWindowTitle(self.tr("About"))
        msg.setIcon(QMessageBox.Information)
        msg.setTextFormat(Qt.RichText)
        msg.setText(self._about_text(update_status))
        # Spelled out because a second button may join it (_add_update_button),
        # and with two buttons Qt no longer guesses which one Escape means.
        msg.setStandardButtons(QMessageBox.Ok)
        msg.setDefaultButton(QMessageBox.Ok)
        msg.setEscapeButton(QMessageBox.Ok)
        return msg

    def _add_update_button(self, box):
        """Give the About box an "Update..." button if there is an update that
        this copy of Modan2 can install by itself."""
        kind, info = getattr(self, "_update_result", None) or (None, None)
        if kind != "update" or not info["asset_url"] or MdUpdate.install_method() is None:
            return
        if getattr(self, "_about_update_button", None) is None:
            self._about_update_button = box.addButton(self.tr("Update..."), QMessageBox.ActionRole)

    def _about_text(self, update_status=None):
        update_line = f"{update_status}<br><br>" if update_status else ""
        return (
            f"<b>{mu.PROGRAM_NAME}</b> v{mu.PROGRAM_VERSION}<br><br>"
            "Morphometrics made easy<br><br>"
            f"{update_line}"
            f'<a href="{mu.PROGRAM_HOMEPAGE}">{mu.PROGRAM_HOMEPAGE}</a><br><br>'
            "Source code: MIT License.<br>"
            "This build: GNU General Public License v3, because it includes Qt "
            "via PyQt5.<br>"
            f'See <a href="{mu.PROGRAM_HOMEPAGE}/blob/main/THIRD-PARTY-NOTICES.md">'
            "THIRD-PARTY-NOTICES.md</a> for details.<br><br>"
            f"{mu.PROGRAM_COPYRIGHT}"
        )

    def update_status_html(self, result):
        """The About box's line about newer releases.

        ``result`` is ``None`` while checking, else ``("update", info)`` from
        :func:`MdUpdate.find_update`, ``("current", None)`` or ``("error", text)``.
        """
        if result is None:
            return self.tr("Checking for updates...")
        kind, info = result
        if kind == "update":
            link = info["asset_url"] or info["page_url"]
            label = self.tr("Download installer") if info["asset_url"] else self.tr("Download page")
            return (
                "<b>" + self.tr("A new version is available: v{}").format(info["version"]) + "</b><br>"
                f'<a href="{link}">{label}</a> · '
                f'<a href="{info["page_url"]}">' + self.tr("Release notes") + "</a>"
            )
        if kind == "current":
            return self.tr("You have the latest version.")
        return (
            self.tr("Could not check for updates.")
            + f' <a href="{MdUpdate.RELEASES_PAGE_URL}">'
            + self.tr("See all releases")
            + "</a>"
        )

    def _start_update_check(self):
        """Ask GitHub for a newer release on a background thread, once per session
        (again, though, if the last attempt could not reach GitHub).

        A daemon thread rather than a QThread: a slow or dead network must not
        hold up the About box, nor keep the application from quitting (a QThread
        still running at exit aborts the process). The answer is delivered to
        the GUI thread through a queued signal.
        """
        if getattr(self, "_update_checking", False):
            return
        if (getattr(self, "_update_result", None) or ("error", None))[0] != "error":
            return
        self._update_checking = True
        self._update_result = None
        if getattr(self, "_update_signals", None) is None:
            self._update_signals = _UpdateCheckSignals()
            self._update_signals.done.connect(self._on_update_check_done)
        signals = self._update_signals
        version = mu.PROGRAM_VERSION

        def run():
            try:
                info = MdUpdate.check_for_update(version)
                result = ("update", info) if info else ("current", None)
            except Exception as e:  # any failure is reported as "could not check"
                logger.info("Update check failed: %s", e)
                result = ("error", str(e))
            signals.done.emit(result)

        threading.Thread(target=run, name="update-check", daemon=True).start()

    def _on_update_check_done(self, result):
        self._update_checking = False
        self._update_result = result
        kind, info = result
        if kind != "error":
            now = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
            self.m_app.settings.setValue("Update/LastCheck", now)
        box = getattr(self, "_about_box", None)
        if box is not None:
            box.setText(self._about_text(self.update_status_html(result)))
            self._add_update_button(box)
        if (
            kind == "update"
            and getattr(self, "_offer_update_when_found", False)
            and info["version"] != self.m_app.settings.value("Update/SkippedVersion", "")
        ):
            self._offer_update_when_idle(info)

    def start_automatic_update_check(self):
        """The once-a-day check after launch. Called by ``main.py``, not by the
        constructor, so a window made by a test or by ``--self-test`` stays off
        the network.

        Only for released builds: a source checkout is updated with git. Finding
        nothing, or not reaching GitHub, is not reported.
        """
        threading.Thread(target=MdUpdate.clean_up, name="update-cleanup", daemon=True).start()
        settings = self.m_app.settings
        if not MdUpdate.is_packaged() or not mu.value_to_bool(settings.value("Update/CheckAutomatically", True)):
            return
        if not MdUpdate.is_check_due(settings.value("Update/LastCheck", "")):
            return
        self._offer_update_when_found = True
        self._start_update_check()

    def _offer_update_when_idle(self, info):
        """Offer the update once nothing else is waiting for the user, rather
        than on top of a dialog they are working in."""
        self._offer_update_when_found = False
        if not self.isVisible():
            return
        if QApplication.activeModalWidget() or QApplication.activePopupWidget():
            QTimer.singleShot(2000, lambda: self._offer_update_when_idle(info))
            return
        if info["version"] != getattr(self, "_update_offered", None):
            self.offer_update(info)

    @guard_slot("Failed to update")
    def offer_update(self, info):
        """Show the update dialog and act on the answer."""
        self._update_offered = info["version"]
        dialog = UpdateDialog(self, info, mu.PROGRAM_VERSION)
        dialog.exec_()
        prepared = dialog.prepared
        if dialog.skipped:
            self.m_app.settings.setValue("Update/SkippedVersion", info["version"])
        dialog.deleteLater()
        if prepared is None:
            return

        if prepared.method == MdUpdate.DISK_IMAGE:
            try:
                MdUpdate.install(prepared)
            except OSError as e:
                logger.error("Update: could not open the disk image: %s", e)
            QMessageBox.information(
                self,
                self.tr("Modan2 Update"),
                self.tr(
                    "The new version has been downloaded:\n{}\n\n"
                    "Quit Modan2, then drag the new Modan2 from the disk image to your Applications folder."
                ).format(prepared.path),
            )
            return

        # Installed by install_pending_update() once the event loop has ended.
        self._pending_update = prepared
        if not self._close_everything():
            self._pending_update = None
            MdUpdate.discard(prepared)

    def _close_everything(self):
        """Close every window for an update; ``False`` if one has to stay open."""
        if self.data_changed:
            ret = QMessageBox.warning(
                self,
                self.tr("Warning"),
                self.tr("Data has been changed. Do you want to save?"),
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            )
            if ret == QMessageBox.Cancel:
                return False
            if ret == QMessageBox.Yes:
                self.on_btnSaveChanges_clicked()
                if self.data_changed:
                    return False  # saving failed, and has said so
        # The main window goes last: it is the one to come back to.
        for window in QApplication.topLevelWidgets():
            if window is not self and window.isVisible() and not window.close():
                return False
        return self.close()

    def install_pending_update(self, arguments=()):
        """Install the update the user accepted, if any. ``main.py`` calls this
        after the event loop has ended, as the last thing before exiting."""
        prepared, self._pending_update = getattr(self, "_pending_update", None), None
        if prepared is None:
            return
        try:
            # The new version may open the library before this process is gone.
            gDatabase.close()
            MdUpdate.install(prepared, arguments)
        except Exception as e:
            logger.exception("Update: installation failed")
            QMessageBox.critical(
                None,
                self.tr("Modan2 Update"),
                self.tr("The update could not be installed. Your installed version is unchanged.") + f"\n\n{e}",
            )

    @pyqtSlot()
    def on_action_about_triggered(self):
        self._start_update_check()
        msg = self.build_about_message(self.update_status_html(getattr(self, "_update_result", None)))
        self._about_box = msg
        self._about_update_button = None
        self._add_update_button(msg)
        try:
            msg.exec_()
            button = self._about_update_button
            update_requested = button is not None and msg.clickedButton() is button
        finally:
            self._about_box = None
            self._about_update_button = None
            msg.deleteLater()
        if update_requested:
            self.offer_update(self._update_result[1])

    @pyqtSlot()
    def on_action_analyze_dataset_triggered(self):
        """Handle analyze dataset action using controller"""
        if self.selected_dataset is None:
            show_warning(self, "No dataset selected")
            return

        try:
            # Create and show analysis dialog
            # The dialog now handles validation, running analysis, and showing progress internally
            self.analysis_dialog = NewAnalysisDialog(self, self.selected_dataset)
            ret = self.analysis_dialog.exec_()
            self.analysis_dialog.deleteLater()
            logger.info("new analysis dialog return value %s", ret)
            # No refresh here: on success on_analysis_completed has already
            # rebuilt the tree, which now shows the new analysis.
        except Exception as e:
            show_error(self, f"Error opening analysis dialog: {str(e)}")

    def initUI(self):
        # add tableView and tableWidget to vertical layout
        # self.object_view_2d = LandmarkEditor(self)
        self.object_view_2d = ObjectViewer2D(self)
        self.object_view_2d.set_mode(MODE["VIEW"])
        self.object_view_3d = ObjectViewer3D(self)
        self.object_view = self.object_view_2d
        self.object_view_3d.hide()

        dockable_object_view = False

        if dockable_object_view:
            # Create dock widget for the viewer
            self.viewer_dock = QDockWidget(self.tr("Object Viewer"), self)
            self.viewer_dock.setAllowedAreas(Qt.AllDockWidgetAreas)
            self.viewer_dock.setFeatures(
                QDockWidget.DockWidgetMovable | QDockWidget.DockWidgetFloatable | QDockWidget.DockWidgetClosable
            )

            # Create container widget for both viewers
            self.viewer_container = QWidget()
            viewer_layout = QVBoxLayout(self.viewer_container)
            viewer_layout.addWidget(self.object_view_2d)
            viewer_layout.addWidget(self.object_view_3d)
            viewer_layout.setContentsMargins(0, 0, 0, 0)

            # Set the container as the dock widget's content
            self.viewer_dock.setWidget(self.viewer_container)

            # Add dock widget to main window
            self.addDockWidget(Qt.RightDockWidgetArea, self.viewer_dock)

        self.tableview_widget = QWidget()
        self.tableview_layout = QVBoxLayout()
        self.object_button_widget = QWidget()
        self.object_button_layout = QHBoxLayout()
        self.object_button_widget.setLayout(self.object_button_layout)

        # self.lblSelect = QLabel(self.tr("Select"))
        # self.rbSelectCells = QRadioButton(self.tr("Cells"))
        # self.rbSelectCells.setChecked(True)
        # self.rbSelectCells.clicked.connect(self.on_rbSelectCells_clicked)
        # self.rbSelectRows = QRadioButton(self.tr("Rows"))
        # self.rbSelectRows.clicked.connect(self.on_rbSelectRows_clicked)
        # self.select_layout = QHBoxLayout()
        # self.select_widget = QWidget()
        # self.select_widget.setLayout(self.select_layout)
        # self.select_layout.addWidget(self.lblSelect)
        # self.select_layout.addWidget(self.rbSelectCells)
        # self.select_layout.addWidget(self.rbSelectRows)

        self.btnSaveChanges = QPushButton(self.tr("Save Changes"))
        self.btnEditObject = QPushButton(self.tr("Edit Object"))
        self.btnAddObject = QPushButton(self.tr("Add Object"))
        self.btnAddProperty = QPushButton(self.tr("Add Variable"))
        # self.object_button_layout.addWidget(self.select_widget)
        self.object_button_layout.addWidget(self.btnAddObject)
        self.object_button_layout.addWidget(self.btnEditObject)
        self.object_button_layout.addWidget(self.btnAddProperty)
        self.object_button_layout.addWidget(self.btnSaveChanges)

        self.tableview_layout.addWidget(self.tableView)
        # self.tableview_layout.addWidget(self.object_button_widget)
        self.tableview_widget.setLayout(self.tableview_layout)
        self.btnSaveChanges.clicked.connect(self.on_btnSaveChanges_clicked)
        self.btnAddObject.clicked.connect(self.on_action_new_object_triggered)
        self.btnEditObject.clicked.connect(self.on_tableView_doubleClicked)
        self.btnAddProperty.clicked.connect(self.on_action_add_variable_triggered)

        self.hsplitter = QSplitter(Qt.Horizontal)

        # Create dataset view that contains table and overlay object viewer
        self.dataset_view = QWidget()
        self.dataset_view.setLayout(QVBoxLayout())
        self.dataset_view.layout().addWidget(self.tableview_widget)
        self.dataset_view.layout().setContentsMargins(0, 0, 0, 0)

        # Create overlay container for object viewers (initially hidden)
        self.object_overlay = ResizableOverlayWidget(self.dataset_view, main_window=self)
        self.object_overlay.resize(400, 300)  # Initial size for overlay
        # Background and border are now handled by paintEvent in ResizableOverlayWidget
        self.object_overlay.hide()

        # Initialize overlay auto-show state (if not already set from config)
        if not hasattr(self, "object_overlay_auto_show"):
            self.object_overlay_auto_show = True

        # Initialize overlay position (if not already set from config)
        if not hasattr(self, "object_overlay_position"):
            self.object_overlay_position = None
        if not hasattr(self, "object_overlay_corner"):
            self.object_overlay_corner = None

        # Layout for object viewers inside overlay
        overlay_layout = QVBoxLayout(self.object_overlay)
        overlay_layout.setContentsMargins(5, 5, 5, 5)

        # Add toggle button to overlay (replaces close button)
        self.overlay_toggle_button = QPushButton()
        self.overlay_toggle_button.setFixedSize(20, 20)
        # Set initial button appearance based on auto-show state
        if self.object_overlay_auto_show:
            self.overlay_toggle_button.setText("×")
            self.overlay_toggle_button.setStyleSheet("""
                QPushButton {
                    background-color: #ff6b6b;
                    color: white;
                    border: none;
                    border-radius: 10px;
                    font-weight: bold;
                    font-size: 14px;
                }
                QPushButton:hover {
                    background-color: #ff5252;
                }
            """)
        else:
            self.overlay_toggle_button.setText("👁")
            self.overlay_toggle_button.setStyleSheet("""
                QPushButton {
                    background-color: #4CAF50;
                    color: white;
                    border: none;
                    border-radius: 10px;
                    font-weight: bold;
                    font-size: 12px;
                }
                QPushButton:hover {
                    background-color: #45a049;
                }
            """)
        self.overlay_toggle_button.setToolTip(
            "Click to toggle automatic preview\n"
            "× = Auto-show ON (click to turn OFF)\n"
            "👁 = Auto-show OFF (click to turn ON)"
        )
        self.overlay_toggle_button.clicked.connect(self.toggle_object_overlay_auto_show)

        # Header layout with title and close button
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(8, 5, 5, 5)  # Add some padding

        # Title label for object name
        self.overlay_title_label = QLabel("Object")
        self.overlay_title_label.setStyleSheet("""
            QLabel {
                color: #333333;
                font-weight: bold;
                font-size: 12px;
            }
        """)
        self.overlay_title_label.setAlignment(Qt.AlignCenter)

        header_layout.addStretch()  # Push title to center
        header_layout.addWidget(self.overlay_title_label)
        header_layout.addStretch()  # Push toggle button to the right
        header_layout.addWidget(self.overlay_toggle_button)
        overlay_layout.addLayout(header_layout)

        if not dockable_object_view:
            # Add object viewers to the overlay instead of vsplitter
            overlay_layout.addWidget(self.object_view_2d)
            overlay_layout.addWidget(self.object_view_3d)

        # self.treeView = MyTreeView()
        self.hsplitter.addWidget(self.treeView)
        self.hsplitter.addWidget(self.dataset_view)
        self.hsplitter.setSizes([300, 800])

        # Create empty widget to show when nothing is selected
        self.empty_view = QWidget()
        empty_layout = QVBoxLayout()
        empty_label = QLabel(self.tr("No dataset or analysis selected"))
        empty_label.setAlignment(Qt.AlignCenter)
        empty_label.setStyleSheet("QLabel { color: gray; font-size: 14px; }")
        empty_layout.addWidget(empty_label)
        self.empty_view.setLayout(empty_layout)

        self.analysis_view = QWidget()
        self.analysis_view_layout = QVBoxLayout()
        self.analysis_view.setLayout(self.analysis_view_layout)
        self.analysis_info_widget = AnalysisInfoWidget(self)
        self.analysis_view_layout.addWidget(self.analysis_info_widget)

        self.btnSaveAnalysis = QPushButton(self.tr("Save"))
        self.btnSaveAnalysis.clicked.connect(self.btnSaveAnalysis_clicked)
        self.btnAnalysisDetail = QPushButton(self.tr("Analysis Details"))
        self.btnAnalysisDetail.clicked.connect(self.btnAnalysisDetail_clicked)
        self.btnDataExploration = QPushButton(self.tr("Data Exploration"))
        self.btnDataExploration.clicked.connect(self.btnDataExploration_clicked)
        self.analysis_button_layout = QHBoxLayout()
        self.analysis_button_layout.addWidget(self.btnSaveAnalysis)
        self.analysis_button_layout.addWidget(self.btnAnalysisDetail)
        self.analysis_button_layout.addWidget(self.btnDataExploration)
        self.analysis_button_widget = QWidget()
        self.analysis_button_widget.setLayout(self.analysis_button_layout)
        self.analysis_view_layout.addWidget(self.analysis_button_widget)

        self.setCentralWidget(self.hsplitter)

        self.treeView.doubleClicked.connect(self.on_treeView_doubleClicked)
        self.treeView.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.treeView.setContextMenuPolicy(Qt.CustomContextMenu)

        self.tableView.doubleClicked.connect(self.on_tableView_doubleClicked)
        self.treeView.customContextMenuRequested.connect(self.open_treeview_menu)

    def on_action_cell_selection_triggered(self):
        if self.actionCellSelection.isChecked():
            self.tableView.set_cells_selection_mode()

    def on_action_row_selection_triggered(self):
        if self.actionRowSelection.isChecked():
            self.tableView.set_rows_selection_mode()

    # def on_rbSelectCells_clicked(self):
    #    self.tableView.set_cells_selection_mode()

    # def on_rbSelectRows_clicked(self):
    #    self.tableView.set_rows_selection_mode()

    @guard_slot("Failed to open analysis detail")
    def btnAnalysisDetail_clicked(self):
        # self.detail_dialog = DatasetAnalysisDialog(self.parent)
        analysis = self.analysis_info_widget.analysis
        self.analysis_dialog = DatasetAnalysisDialog(self, analysis.dataset, analysis.superimposition_method)
        # Non-modal and parented: without this, every opened dialog (with its
        # large matplotlib canvases) would outlive its close until app exit.
        self.analysis_dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.analysis_dialog.show()

    def btnSaveAnalysis_clicked(self):
        pass

    @guard_slot("Failed to open data exploration")
    def btnDataExploration_clicked(self):
        # print("btnExplore_clicked")
        analysis = self.analysis_info_widget.analysis
        tab_text = self.analysis_info_widget.analysis_tab.tabText(self.analysis_info_widget.analysis_tab.currentIndex())
        if tab_text == "CVA" and not analysis.cva_analysis_result_json:
            # No CV scores to plot: the run had no CVA grouping variable, or CVA failed.
            QMessageBox.information(
                self,
                self.tr("Data Exploration"),
                self.tr("This analysis has no CVA results. Choose the PCA tab to explore it."),
            )
            return
        self.exploration_dialog = DataExplorationDialog(self)
        self.exploration_dialog.setAttribute(Qt.WA_DeleteOnClose)
        # print("exploration dialog created")
        group_by = ""
        ordination = tab_text
        if tab_text == "PCA":
            group_by = self.analysis_info_widget.comboPcaGroupBy.currentText()
        elif tab_text == "CVA":
            group_by = self.analysis_info_widget.comboCvaGroupBy.currentText()
        elif tab_text == "MANOVA":
            # MANOVA has no scores of its own (it tests on the PCA scores), and the
            # dialog only plots PCA or CVA: show the PCA scores, grouped by the
            # MANOVA variable.
            group_by = self.analysis_info_widget.comboManovaGroupBy.currentText()
            ordination = "PCA"

        # group_by = self.comboCvaGroupBy
        # print("going to call set_analysis")
        self.exploration_dialog.set_analysis(analysis, ordination, group_by)
        # print("going to update chart")
        # print("going to show")
        self.exploration_dialog.show()
        self.exploration_dialog.update_chart()
        # self.exploration_dialog.activateWindow()

    @guard_slot("Failed to add variable")
    def on_action_add_variable_triggered(self):
        if self.selected_dataset is None:
            return
        text, ok = QInputDialog.getText(self, self.tr("Add Variable"), self.tr("Enter new variable name"), text="")
        if ok:
            self.selected_dataset.add_variablename(text)
            ds = self.selected_dataset
            self.load_dataset()
            # select current dataset
            self.select_dataset(ds)
            self.load_object()

    @guard_slot("Failed to save changes")
    def on_btnSaveChanges_clicked(self):
        # save object info
        # get object info from tableview
        self.object_model.save_object_info()
        self.object_model.resetColors()
        self.data_changed = False
        self.btnSaveChanges.setEnabled(False)
        # indexes = self.tableView.selectedIndexes()

    @pyqtSlot()
    @guard_slot("Failed to delete object")
    def on_action_delete_object_triggered(self):
        ret = QMessageBox.warning(
            self,
            self.tr("Warning"),
            self.tr("Are you sure to delete the selected object?"),
            QMessageBox.Yes | QMessageBox.No,
        )
        if ret == QMessageBox.No:
            return

        selected_object_list = self.get_selected_object_list()
        if selected_object_list:
            # Through the controller so each object's image, archived original
            # and 3D model are removed too; deleting the row alone left them on
            # disk forever (devlog 228).
            storage_directory = getattr(self.m_app, "storage_directory", None)
            for obj in selected_object_list:
                self.controller.delete_object(obj.id, storage_directory)
            dataset = self.selected_dataset
            self.reset_treeView()
            self.load_dataset()
            self.reset_tableView()
            self.select_dataset(dataset)

    @guard_slot("Failed to open menu")
    def open_treeview_menu(self, position):
        indexes = self.treeView.selectedIndexes()
        if len(indexes) > 0:
            index = indexes[0]
            action_add_dataset = QAction(self.tr("Add child dataset"))
            action_add_dataset.triggered.connect(self.on_action_new_dataset_triggered)
            action_add_object = QAction(self.tr("Add object"))
            action_add_object.triggered.connect(self.on_action_new_object_triggered)
            action_add_analysis = QAction(self.tr("Add analysis"))
            action_add_analysis.triggered.connect(self.on_action_analyze_dataset_triggered)
            action_explore_data = QAction(self.tr("Explore data"))
            action_explore_data.triggered.connect(self.on_action_explore_data_triggered)
            action_delete_analysis = QAction(self.tr("Delete analysis"))
            action_delete_analysis.triggered.connect(self.on_action_delete_analysis_triggered)
            action_refresh_tree = QAction(self.tr("Reload"))
            # Not connected directly: triggered(bool) would pass its flag as the dataset.
            action_refresh_tree.triggered.connect(lambda: self.reload_dataset_tree())

            # get item
            item = self.dataset_model.itemFromIndex(index)
            if item is None:
                return
            obj = item.data()

            menu = QMenu()
            if isinstance(obj, MdDataset):
                self.selected_dataset = obj
                menu.addAction(action_add_dataset)
                menu.addAction(action_add_object)
                menu.addAction(action_add_analysis)
                menu.addAction(self.actionExport)
                menu.addAction(action_refresh_tree)
            elif isinstance(obj, MdAnalysis):
                # menu.addAction(action_explore_data)
                menu.addAction(action_delete_analysis)
                menu.addAction(action_refresh_tree)
            menu.exec_(self.treeView.viewport().mapToGlobal(position))

    @guard_slot("Failed to delete analysis")
    def on_action_delete_analysis_triggered(self):
        ret = QMessageBox.warning(
            self,
            self.tr("Warning"),
            self.tr("Are you sure to delete the selected analysis?"),
            QMessageBox.Yes | QMessageBox.No,
        )
        if ret == QMessageBox.No:
            return
        selected_indexes = self.treeView.selectionModel().selectedRows()
        if len(selected_indexes) == 0:
            return
        item = self.dataset_model.itemFromIndex(selected_indexes[0])
        analysis = item.data()
        dataset = analysis.dataset
        analysis.delete_instance()
        self.load_dataset()
        # Show the dataset it belonged to; left as it was, the right panel kept
        # showing the deleted analysis with nothing selected in the tree.
        self.select_dataset(dataset)

    @guard_slot("Failed to explore data")
    def on_action_explore_data_triggered(self):
        self.exploration_dialog = DataExplorationDialog(self)
        self.exploration_dialog.setAttribute(Qt.WA_DeleteOnClose)
        self.exploration_dialog.set_analysis(self.selected_analysis)
        self.exploration_dialog.show()

    @pyqtSlot()
    def on_action_import_dataset_triggered(self):
        """Handle import dataset action using controller"""
        dataset = self.selected_dataset
        self.dlg = ImportDatasetDialog(self)
        self.dlg.setModal(True)
        self.dlg.setWindowModality(Qt.ApplicationModal)
        self.dlg.exec_()
        self.dlg.deleteLater()
        self.reload_dataset_tree(dataset)

    @pyqtSlot()
    def on_action_export_dataset_triggered(self):
        """Handle export dataset action using controller"""
        if self.selected_dataset is None:
            return
        try:
            self.dlg = ExportDatasetDialog(self)
            self.dlg.setModal(True)
            self.dlg.set_dataset(self.selected_dataset)
            self.dlg.setWindowModality(Qt.ApplicationModal)
            self.dlg.exec_()
            self.dlg.deleteLater()
        except Exception as e:
            show_error(self, f"Error exporting dataset: {str(e)}")

    @guard_slot("Failed to back up the library")
    def on_action_backup_library_triggered(self):
        """Write the whole library to one archive the user can put anywhere.

        This exists because the rotating database backups protect against the
        wrong thing: they cover the database but not the images and 3D models,
        and they sit on the same disk as the library they are backing up, so the
        one failure they cannot survive is the likely one.

        The archive is a snapshot, which is what makes it safe to keep in a
        synchronised folder -- nothing is writing to it, unlike the live
        database (see ``MdUtils.describe_location_risk``).
        """
        default_name = f"Modan2-library-{datetime.datetime.now().astimezone().strftime('%Y%m%d')}.zip"
        path, _ = QFileDialog.getSaveFileName(
            self,
            self.tr("Back up library"),
            os.path.join(mu.get_data_directory(), default_name),
            self.tr("Modan2 library backup (*.zip)"),
        )
        if not path:
            return

        progress = QProgressDialog(self.tr("Backing up your library..."), self.tr("Stop"), 0, 100, self)
        progress.setWindowTitle(self.tr("Back up library"))
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def report(done, total, label):
            progress.setLabelText(self.tr("Backing up {}...").format(label) if label else self.tr("Finishing..."))
            progress.setValue(int(done * 100 / total) if total else 100)
            QApplication.processEvents()

        try:
            result = mu.create_library_backup(path, progress_callback=report, should_cancel=progress.wasCanceled)
        except mu.LibraryBackupError as e:
            QMessageBox.critical(self, self.tr("Could not back up the library"), str(e))
            return
        finally:
            progress.close()

        if result.cancelled:
            return

        summary = self.tr("Backed up {} dataset(s) to:\n{}").format(len(result.datasets), result.path)
        if result.missing_files:
            # Reported, not buried in the log. A backup with holes that presents
            # itself as complete is the failure this whole feature is against.
            shown = "\n".join(result.missing_files[:10])
            more = (
                self.tr("\n...and {} more.").format(len(result.missing_files) - 10)
                if len(result.missing_files) > 10
                else ""
            )
            QMessageBox.warning(
                self,
                self.tr("Backed up, with files missing"),
                self.tr(
                    "{}\n\nThese files are recorded in the database but were not on disk, "
                    "so they are not in the backup:\n{}{}"
                ).format(summary, shown, more),
            )
        else:
            QMessageBox.information(self, self.tr("Library backed up"), summary)

    @guard_slot("Failed to restore from backup")
    def on_action_restore_library_triggered(self):
        """Bring the datasets in a backup into this library.

        Restoring **adds**; it never replaces. The datasets arrive alongside
        what is already here, so a restore started by mistake cannot destroy
        anything -- which is the opposite of wiping the library first, where a
        mistaken restore causes the very loss it was meant to undo. The
        confirmation says which way it works, because "restore" ordinarily
        implies the other one.
        """
        path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("Restore from backup"),
            mu.get_data_directory(),
            self.tr("Modan2 library backup (*.zip)"),
        )
        if not path:
            return

        try:
            manifest = mu.read_library_backup_manifest(path)
        except mu.LibraryBackupError as e:
            QMessageBox.critical(self, self.tr("Not a library backup"), str(e))
            return

        answer = QMessageBox.question(
            self,
            self.tr("Restore from backup"),
            self.tr(
                "This backup holds {} dataset(s) and {} saved analysis(es), made on {}.\n\n"
                "They will be added to your library alongside what is already there — "
                "nothing is replaced or deleted. A dataset whose name is taken gets a new one.\n\n"
                "Continue?"
            ).format(
                manifest.get("dataset_count", len(manifest.get("datasets", []))),
                sum(d.get("analysis_count", 0) for d in manifest.get("datasets", [])),
                manifest.get("created", "?"),
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        progress = QProgressDialog(self.tr("Restoring..."), self.tr("Stop"), 0, 100, self)
        progress.setWindowTitle(self.tr("Restore from backup"))
        progress.setWindowModality(Qt.WindowModal)
        progress.setMinimumDuration(0)
        progress.setValue(0)

        def report(done, total, label):
            progress.setLabelText(self.tr("Restoring {}...").format(label))
            progress.setValue(int(done * 100 / total) if total else 100)
            QApplication.processEvents()

        try:
            result = mu.restore_library_backup(path, progress_callback=report, should_cancel=progress.wasCanceled)
        except mu.LibraryBackupError as e:
            QMessageBox.critical(self, self.tr("Could not restore the backup"), str(e))
            return
        finally:
            progress.close()

        self.reload_dataset_tree()
        if result.failed:
            QMessageBox.warning(
                self,
                self.tr("Restored, with failures"),
                self.tr("Restored {} dataset(s). These could not be restored:\n{}").format(
                    len(result.datasets),
                    "\n".join(f"{f['name']}: {f['error']}" for f in result.failed[:10]),
                ),
            )
        elif not result.cancelled:
            QMessageBox.information(
                self,
                self.tr("Backup restored"),
                self.tr("Restored {} dataset(s).").format(len(result.datasets)),
            )

    @pyqtSlot()
    def on_action_new_dataset_triggered(self):
        """Handle new dataset action using controller"""
        self.dlg = DatasetDialog(self)
        self.dlg.setModal(True)
        if self.selected_dataset:
            try:
                self.selected_dataset = self.selected_dataset.get_by_id(self.selected_dataset.id)
                self.dlg.set_parent_dataset(self.selected_dataset)
            except DoesNotExist:
                logger.error(f"Selected dataset {self.selected_dataset.id} no longer exists")
                self.selected_dataset = None
                self.dlg.set_parent_dataset(None)
            except Exception as e:
                logger.error(f"Error accessing selected dataset: {e}")
                self.dlg.set_parent_dataset(None)
        else:
            self.dlg.set_parent_dataset(None)

        self.dlg.exec_()
        self.dlg.deleteLater()
        # Controller signals will handle the UI updates automatically
        self.load_dataset()
        self.reset_tableView()

    def get_selected_dataset(self):
        selected_indexes = self.treeView.selectionModel().selectedRows()
        if len(selected_indexes) == 0:
            return None
        selected_dataset_list = []
        for index in selected_indexes:
            item = self.dataset_model.itemFromIndex(index)
            dataset = item.data()
            selected_dataset_list.append(dataset)
        return selected_dataset_list[0]

    @pyqtSlot()
    def on_treeView_clicked(self, event):
        event.accept()
        # The on_dataset_selection_changed handler will take care of button states
        # This handler is just for accepting the event

    @pyqtSlot()
    @guard_slot("Failed to open dataset")
    def on_treeView_doubleClicked(self):
        self.dlg = DatasetDialog(self)
        self.dlg.setModal(True)

        # print("wireframe 1:", self.selected_dataset.wireframe)
        self.selected_dataset = self.selected_dataset.get_by_id(self.selected_dataset.id)
        # print("wireframe 2:", self.selected_dataset.wireframe)
        self.selected_dataset.unpack_wireframe()

        self.dlg.set_dataset(self.selected_dataset)
        ret = self.dlg.exec_()
        # Deferred: actual deletion happens after this slot returns
        self.dlg.deleteLater()
        if ret == 0:
            return
        if ret == 1:
            if self.selected_dataset is None:  # deleted
                self.load_dataset()
                self.reset_tableView()
            else:
                # self.dlg.set_parent_dataset( self.selected_dataset )

                dataset = self.selected_dataset
                self.reset_treeView()
                self.load_dataset()
                self.reset_tableView()
                self.select_dataset(dataset)

    def select_dataset(self, dataset, node=None):
        if dataset is None:
            return
        if node is None:
            node = self.dataset_model.invisibleRootItem()

        for i in range(node.rowCount()):
            item = node.child(i, 0)
            if item.data() == dataset:
                self.treeView.setCurrentIndex(item.index())
                break
            self.select_dataset(dataset, node.child(i, 0))

    @pyqtSlot()
    def on_action_new_object_triggered(self):
        """Handle new object action using controller"""
        logger.debug(f"selected_dataset = {self.selected_dataset}")
        if not self.selected_dataset:
            return
        try:
            # Convert ID to dataset object if needed
            if isinstance(self.selected_dataset, int):
                try:
                    dataset = MdDataset.get_by_id(self.selected_dataset)
                except DoesNotExist:
                    logger.error(f"Dataset {self.selected_dataset} no longer exists")
                    return
            else:
                dataset = self.selected_dataset

            logger.debug(f"dataset object = {dataset}")

            # Stored only when the dialog saves it, so cancelling leaves nothing
            # behind (an empty row used to be created before the dialog opened).
            new_object = self.controller.new_object(dataset)
            logger.debug(f"new_object = {new_object}")

            self.dlg = ObjectDialog(self)
            self.dlg.set_dataset(dataset)
            self.dlg.set_object(new_object)
            ret = self.dlg.exec_()
            saved_object_id = None if self.dlg.object_deleted else getattr(self.dlg.object, "id", None)
            self.dlg.deleteLater()
            if ret == 0:
                return
            # Show the new object in the list (nothing refreshed it before) and
            # select it.
            self.reload_dataset_tree()
            self.select_object_in_table(saved_object_id)
        except Exception as e:
            show_error(self, f"Error creating new object: {str(e)}")

    @pyqtSlot()
    @guard_slot("Failed to open object")
    def on_tableView_doubleClicked(self):
        if self.selected_object is None:
            logger.warning("no object selected")
            return
        # Edit the object against its own dataset: saving writes that dataset's
        # id into the object, and selected_dataset can be None (or another
        # dataset) when the list has outlived the tree's selection.
        dataset = self.selected_dataset
        if dataset is None or dataset.id != self.selected_object.dataset_id:
            dataset = self.selected_object.dataset
        self.dlg = ObjectDialog(self)
        self.dlg.setModal(True)
        self.dlg.set_dataset(dataset)
        self.dlg.set_object(self.selected_object)
        self.dlg.set_tableview(self.tableView)
        ret = self.dlg.exec_()
        # Deferred: object_deleted below is still readable this slot
        edited_object_id = self.dlg.object.id if getattr(self.dlg, "object", None) is not None else None
        object_deleted = self.dlg.object_deleted
        self.dlg.deleteLater()
        if ret == 0:
            return
        if ret == 1:
            if object_deleted:
                dataset = self.selected_dataset
                self.load_dataset()
                self.reset_tableView()
                self.select_dataset(dataset)
                self.load_object()
            return
        dataset = self.selected_dataset
        self.reset_treeView()
        self.load_dataset()
        self.reset_tableView()
        self.select_dataset(dataset)
        self.load_object()
        # Keep the edited object selected across the rebuild (selecting it also
        # re-shows it); only clear the viewer if we cannot restore the selection.
        if edited_object_id is not None:
            self.select_object_in_table(edited_object_id)
        else:
            self.object_view.clear_object()

    def reset_treeView(self):
        self.dataset_model = QStandardItemModel()
        self.treeView.setModel(self.dataset_model)
        self.treeView.setHeaderHidden(True)
        self.dataset_selection_model = self.treeView.selectionModel()
        self.dataset_selection_model.selectionChanged.connect(self.on_dataset_selection_changed)
        self.treeView.header()
        self.treeView.setSelectionBehavior(QTreeView.SelectRows)

        self.treeView.setDragEnabled(True)
        self.treeView.setAcceptDrops(True)
        self.treeView.setDropIndicatorShown(True)
        self.treeView.dropEvent = self.treeView_drop_event
        self.treeView.dragEnterEvent = self.treeView_drag_enter_event
        self.treeView.dragLeaveEvent = self.treeView_drag_leave_event
        self.treeView.dragMoveEvent = self.treeView_drag_move_event

    def _dropped_packages(self, event):
        """The ZIP files being dropped from outside Modan2, if there is nothing else.

        This runs while the user is still dragging, so it goes by the names. What is
        in the files is checked when they are imported.
        """
        if event.source() is not None or QApplication.activeModalWidget() is not None:
            return []
        paths = mu.dropped_file_paths(event.mimeData())
        return paths if all(path.lower().endswith(".zip") for path in paths) else []

    def dragEnterEvent(self, event):
        """Take a dataset exported as JSON+ZIP anywhere in the window.

        Qt asks the widget under the pointer first, then those it is in. This is for
        all that do not take files themselves; the tree and the table do.
        """
        if self._dropped_packages(event):
            mu.accept_dropped_files(event)
        else:
            event.ignore()

    def dropEvent(self, event):
        packages = self._dropped_packages(event)
        if packages:
            mu.accept_dropped_files(event)
            self._import_after_drop(packages)

    def _import_after_drop(self, file_paths):
        """Import dropped files once the drop itself is over.

        The file manager waits for the drop to be handled. With the import dialog
        opened from there, it would hang until the dialog is closed.
        """
        QTimer.singleShot(0, lambda: self.import_dropped_files(file_paths))

    @guard_slot("Failed to import dropped file")
    def import_dropped_files(self, file_paths):
        """Open the import dialog for each file in turn."""
        for file_path in file_paths:
            if file_path.lower().endswith(".zip") and not mu.is_dataset_package(file_path):
                QMessageBox.warning(
                    self,
                    self.tr("Warning"),
                    self.tr("{} is not a dataset exported as JSON+ZIP.").format(Path(file_path).name),
                )
                continue
            dataset = self.selected_dataset
            self.import_dialog = ImportDatasetDialog(self)
            self.import_dialog.setModal(True)
            self.import_dialog.setWindowModality(Qt.ApplicationModal)
            self.import_dialog.open_file2(file_path)
            self.import_dialog.exec_()
            self.import_dialog.deleteLater()
            self.reload_dataset_tree(dataset)

    def _set_tree_drag_cursor(self, shape):
        """Show ``shape`` while something is dragged over the tree; None ends that."""
        if self._tree_drag_cursor_set:
            QApplication.restoreOverrideCursor()
        self._tree_drag_cursor_set = shape is not None
        if shape is not None:
            QApplication.setOverrideCursor(shape)

    def treeView_drag_enter_event(self, event):
        if event.source() is None:
            # Files: the application they come from shows the cursor.
            mu.accept_dropped_files(event)
            return
        event.accept()
        if QApplication.keyboardModifiers() & Qt.ControlModifier:
            self._set_tree_drag_cursor(Qt.DragCopyCursor)
        else:
            self._set_tree_drag_cursor(Qt.DragMoveCursor)

    def treeView_drag_leave_event(self, event):
        self._set_tree_drag_cursor(None)
        event.accept()

    def treeView_drag_move_event(self, event):
        if event.source() is None:
            mu.accept_dropped_files(event)
            return
        event.accept()
        target_index = self.treeView.indexAt(event.pos())
        target_item = self.dataset_model.itemFromIndex(target_index)
        if not target_item:
            return
        target_item.data()

        # Update cursor based on modifier keys
        if QApplication.keyboardModifiers() & Qt.ControlModifier:
            QApplication.changeOverrideCursor(Qt.DragCopyCursor)
        else:
            QApplication.changeOverrideCursor(Qt.DragMoveCursor)
        return

    def updateCursor(self, shift_pressed):
        if shift_pressed:
            QApplication.setOverrideCursor(Qt.DragCopyCursor)
        else:
            QApplication.setOverrideCursor(Qt.ClosedHandCursor)

    @guard_slot("Failed to import dropped item")
    def treeView_drop_event(self, event):
        self._set_tree_drag_cursor(None)
        if event.source() == self.treeView:
            target_index = self.treeView.indexAt(event.pos())
            target_item = self.dataset_model.itemFromIndex(target_index)
            target_dataset = target_item.data()

            source_index = event.source().currentIndex()
            source_item = self.dataset_model.itemFromIndex(source_index)
            source_dataset = source_item.data()

            source_dataset.parent = target_dataset
            source_dataset.save()
            self.load_dataset()
            self.reset_tableView()

        elif event.source() == self.tableView:
            shift_clicked = False
            modifiers = QApplication.keyboardModifiers()
            if modifiers == Qt.ShiftModifier:
                shift_clicked = True

            target_index = self.treeView.indexAt(event.pos())
            target_item = self.dataset_model.itemFromIndex(target_index)
            target_dataset = target_item.data()
            selected_object_list = self.get_selected_object_list()
            source_dataset = None
            total_count = len(selected_object_list)

            self.progress_dialog = ProgressDialog(self)
            self.progress_dialog.setModal(True)
            label_text = f"Moving {total_count} objects..." if shift_clicked else f"Copying {total_count} objects..."
            self.progress_dialog.lbl_text.setText(label_text)
            self.progress_dialog.pb_progress.setValue(0)
            self.progress_dialog.show()

            for current_count, source_object in enumerate(selected_object_list, start=1):
                source_dataset = source_object.dataset
                self.progress_dialog.pb_progress.setValue(int((current_count / float(total_count)) * 100))
                self.progress_dialog.update()
                QApplication.processEvents()
                if self.progress_dialog.stop_progress:
                    break

                if source_object.dataset.dimension == target_dataset.dimension:
                    # if shift is pressed, move instead of copy
                    if shift_clicked:
                        source_object.change_dataset(target_dataset)
                        source_object.save()
                    else:
                        # copy object
                        new_object = source_object.copy_object(target_dataset)
                        new_object.save()
                        if source_object.has_image():
                            new_image = source_object.get_image().copy_image(new_object)
                            new_image.save()
                        elif source_object.has_threed_model():
                            new_model = source_object.get_threed_model().copy_threed_model(new_object)
                            new_model.save()

                else:
                    QMessageBox.warning(self, self.tr("Warning"), self.tr("Dimension mismatch"))
                    break
            self.progress_dialog.close()
            self.progress_dialog.deleteLater()

            if source_dataset is not None:
                self.load_dataset()
                self.reset_tableView()
                self.select_dataset(source_dataset)
        elif event.mimeData().hasUrls() and QApplication.activeModalWidget() is None:
            mu.accept_dropped_files(event)
            self._import_after_drop(mu.dropped_file_paths(event.mimeData()))

    def get_selected_object_list(self):
        selected_indexes = self.tableView.selectionModel().selectedIndexes()
        if len(selected_indexes) == 0:
            return None

        new_index_list = []
        model = selected_indexes[0].model()
        if hasattr(model, "mapToSource"):
            for index in selected_indexes:
                new_index = model.mapToSource(index)
                new_index_list.append(new_index)
            selected_indexes = new_index_list

        selected_object_list = []
        for index in selected_indexes:
            try:
                object_id = int(self.object_model._data[index.row()][0]["value"])
                obj = MdObject.get_by_id(object_id)
            except (IndexError, KeyError, ValueError, TypeError, DoesNotExist) as e:
                logger.warning(f"Skipping unreadable table row {index.row()}: {e}")
                continue
            if obj is not None and obj not in selected_object_list:
                selected_object_list.append(obj)

        return selected_object_list

    def on_object_data_changed(self):
        self.data_changed = True
        self.btnSaveChanges.setEnabled(True)

    def reset_tableView(self):
        self.btnSaveChanges.setEnabled(False)
        self.btnAddObject.setEnabled(False)
        self.btnAddProperty.setEnabled(False)
        self.btnEditObject.setEnabled(False)
        self.object_model = MdTableModel()
        self.object_model.dataChangedCustomSignal.connect(self.on_object_data_changed)
        header_labels = ["ID", "Seq.", "Name", "LM Count", "Curve", "CSize"]
        if self.selected_dataset is not None:
            self.selected_dataset.unpack_variablename_str()
            if self.selected_dataset.variablename_list is not None and len(self.selected_dataset.variablename_list) > 0:
                header_labels.extend(self.selected_dataset.variablename_list)
            if self.selected_dataset.dimension == 2:
                self.object_view = self.object_view_2d
                self.object_view_2d.show()
                self.object_view_3d.hide()
            else:
                self.object_view = self.object_view_3d
                self.object_view_2d.hide()
                self.object_view_3d.show()
        self.object_model.setHorizontalHeader(header_labels)
        self.proxy_model = QSortFilterProxyModel()
        self.proxy_model.setSourceModel(self.object_model)
        self.tableView.setModel(self.proxy_model)
        header = self.tableView.horizontalHeader()
        header.resizeSection(1, 200)
        header.setDefaultSectionSize(15)
        self.object_selection_model = self.tableView.selectionModel()
        self.object_selection_model.selectionChanged.connect(self.on_object_selection_changed)

        self.tableView.setDragEnabled(True)
        self.tableView.setAcceptDrops(True)
        self.tableView.setDropIndicatorShown(True)
        self.tableView.dropEvent = self.tableView_drop_event
        self.tableView.dragEnterEvent = self.tableView_drag_enter_event
        self.tableView.dragMoveEvent = self.tableView_drag_move_event
        self.tableView.setSortingEnabled(True)
        self.tableView.sortByColumn(1, Qt.AscendingOrder)
        self.clear_object_view()

    @guard_slot("Failed to import dropped file")
    def tableView_drop_event(self, event):
        logger.debug(f"tableview drop event: {event.mimeData().text()}")
        packages = self._dropped_packages(event)
        if packages:
            mu.accept_dropped_files(event)
            self._import_after_drop(packages)
            return

        if self.selected_dataset is None:
            return

        file_name_list = mu.dropped_file_paths(event.mimeData())
        if len(file_name_list) == 0:
            return

        logger.debug(f"file name list: {file_name_list}")

        QApplication.setOverrideCursor(Qt.WaitCursor)
        total_count = len(file_name_list)
        self.progress_dialog = ProgressDialog(self)
        self.progress_dialog.setModal(True)
        if self.selected_dataset.dimension == 3:
            label_text = self.tr("Importing 3d model files...")
        else:
            label_text = self.tr("Importing image files...")
        self.progress_dialog.lbl_text.setText(label_text)
        self.progress_dialog.pb_progress.setValue(0)
        self.progress_dialog.show()

        for current_count, file_name in enumerate(file_name_list, start=1):
            self.progress_dialog.pb_progress.setValue(int((current_count / float(total_count)) * 100))
            self.progress_dialog.update()
            QApplication.processEvents()

            ext = file_name.split(".")[-1].lower()
            if ext in mu.IMAGE_EXTENSION_LIST:
                if self.selected_dataset.dimension != 2:
                    QMessageBox.warning(self, self.tr("Warning"), self.tr("Dimension mismatch."))
                    break
                obj = self.selected_dataset.add_object(object_name=Path(file_name).stem)
                obj.save()
                img = obj.add_image(file_name)
                img.save()

            elif ext in mu.MODEL_EXTENSION_LIST:
                if self.selected_dataset.dimension != 3:
                    QMessageBox.warning(self, self.tr("Warning"), self.tr("Dimension mismatch."))
                    break
                obj = self.selected_dataset.add_object(object_name=Path(file_name).stem)
                obj.save()
                mdl = obj.add_threed_model(file_name)
                mdl.save()

            elif os.path.isdir(file_name):
                self.statusBar.showMessage(self.tr("Cannot process directory..."), 2000)

            else:
                self.statusBar.showMessage(self.tr("Nothing to import."), 2000)

            self.load_object()

        self.progress_dialog.close()
        self.progress_dialog.deleteLater()

        dataset = self.selected_dataset
        self.load_dataset()
        self.reset_tableView()
        self.select_dataset(dataset)
        self.load_object()
        QApplication.restoreOverrideCursor()

    def tableView_drag_enter_event(self, event):
        event.accept()

    def tableView_drag_move_event(self, event):
        self.copy_cursor = QCursor(Qt.DragCopyCursor)
        self.move_cursor = QCursor(Qt.DragMoveCursor)
        # print("table view drag move event")
        # print("drag move", event.mimeData().text())

        # Check if Shift is pressed
        modifiers = QApplication.queryKeyboardModifiers()
        if bool(modifiers & Qt.ShiftModifier):
            logger.debug("copy cursor")
            # QApplication.restoreOverrideCursor()
            # QApplication.setOverrideCursor(Qt.CrossCursor)
            # QApplication.changeOverrideCursor(self.copy_cursor)
        else:
            logger.debug("move cursor")
            # QApplication.restoreOverrideCursor()
            # QApplication.setOverrideCursor(Qt.ClosedHandCursor)
            # QApplication.changeOverrideCursor(self.move_cursor)

        event.accept()

    def reset_views(self):
        self.reset_treeView()
        self.reset_tableView()

    def reload_dataset_tree(self, dataset=None):
        """Rebuild the dataset tree and keep the selected dataset selected.

        ``load_dataset`` clears the tree, which drops its selection without a
        selection signal: the object list kept showing the old dataset's
        objects while ``selected_dataset`` was None, and double-clicking one
        failed in ``ObjectDialog.set_dataset`` ("'NoneType' object has no
        attribute 'variablename_list'"). Selecting the dataset again reloads
        its objects; if it is gone, the object list is emptied instead.

        ``dataset`` defaults to the selected one. Pass it when the tree may
        already have been rebuilt, which leaves nothing selected: the import
        dialog rebuilds it before returning.
        """
        if dataset is None:
            dataset = self.selected_dataset
        self.load_dataset()
        self.select_dataset(dataset)
        # Not selected again: the dataset is gone, or the list holds unsaved
        # edits that the user chose to keep when asked (data_changed is still
        # set then). Only the first empties the list.
        if self.selected_dataset is None and not self.data_changed:
            self.load_object()

    @guard_slot("Failed to load dataset list")
    def load_dataset(self):
        self.dataset_model.clear()
        self.selected_dataset = None
        all_record = MdDataset.filter(parent=None)
        for rec in all_record:
            rec.unpack_wireframe()
            item1 = QStandardItem(rec.dataset_name + " (" + str(rec.object_list.count()) + ")")
            if rec.dimension == 2:
                item1.setIcon(QIcon(ICON_CONSTANTS["dataset_2d"]))
            else:
                item1.setIcon(QIcon(ICON_CONSTANTS["dataset_3d"]))
            item2 = QStandardItem(str(rec.id))
            item1.setData(rec)

            self.dataset_model.appendRow([item1, item2])
            if rec.analyses.count() > 0:
                self.load_analysis(item1, rec)
            if rec.children.count() > 0:
                self.load_subdataset(item1, item1.data())
        self.treeView.expandAll()
        self.treeView.hideColumn(1)

    def load_analysis(self, parent_item, dataset):
        all_record = MdAnalysis.filter(dataset=dataset)
        for rec in all_record:
            item1 = QStandardItem(rec.analysis_name)
            item1.setIcon(QIcon(ICON_CONSTANTS["analysis"]))
            item2 = QStandardItem(str(rec.id))
            item1.setData(rec)
            parent_item.appendRow([item1, item2])

    def load_subdataset(self, parent_item, dataset):
        all_record = MdDataset.filter(parent=dataset)
        for rec in all_record:
            rec.unpack_wireframe()
            item1 = QStandardItem(rec.dataset_name + " (" + str(rec.object_list.count()) + ")")
            if rec.dimension == 2:
                item1.setIcon(QIcon(ICON_CONSTANTS["dataset_2d"]))
            else:
                item1.setIcon(QIcon(ICON_CONSTANTS["dataset_3d"]))
            item2 = QStandardItem(str(rec.id))
            item1.setData(rec)
            parent_item.appendRow([item1, item2])  # ,item3] )
            if rec.analyses.count() > 0:
                self.load_analysis(item1, rec)
            if rec.children.count() > 0:
                self.load_subdataset(item1, item1.data())

    @guard_slot("Failed to change dataset selection")
    def on_dataset_selection_changed(self, selected, deselected):
        if self.data_changed:
            ret = QMessageBox.warning(
                self,
                self.tr("Warning"),
                self.tr("Data has been changed. Do you want to save?"),
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            )
            if ret == QMessageBox.Yes:
                self.on_btnSaveChanges_clicked()
            elif ret == QMessageBox.Cancel:
                # cancel selection change by selecting deselected
                self.treeView.selectionModel().selectionChanged.disconnect(self.on_dataset_selection_changed)
                self.treeView.selectionModel().clearSelection()
                self.treeView.selectionModel().select(deselected, QItemSelectionModel.Select)
                self.treeView.selectionModel().selectionChanged.connect(self.on_dataset_selection_changed)
                return
            else:
                self.data_changed = False

        indexes = selected.indexes()
        if indexes:
            self.object_model.clear()
            item1 = self.dataset_model.itemFromIndex(indexes[0])
            obj = item1.data()
            if isinstance(obj, MdDataset):
                self.selected_dataset = obj
                self.load_object()
                if self.hsplitter.widget(1) != self.dataset_view:
                    self.hsplitter.replaceWidget(1, self.dataset_view)
                self.actionAnalyze.setEnabled(True)
                self.actionNewObject.setEnabled(True)
                self.actionExport.setEnabled(True)
                # Enable column mode buttons for dataset
                self.actionCellSelection.setEnabled(True)
                self.actionRowSelection.setEnabled(True)
                self.actionAddVariable.setEnabled(True)
                self.actionTogglePreview.setEnabled(True)
                # Edit Object starts disabled until object is selected
                self.actionEditObject.setEnabled(False)
            elif isinstance(obj, MdAnalysis):
                self.selected_analysis = obj
                if self.hsplitter.widget(1) != self.analysis_view:
                    self.hsplitter.replaceWidget(1, self.analysis_view)
                self.analysis_info_widget.set_analysis(self.selected_analysis)
                self.analysis_info_widget.show_analysis_result()
                # Disable column mode buttons for analysis
                self.actionCellSelection.setEnabled(False)
                self.actionRowSelection.setEnabled(False)
                self.actionAddVariable.setEnabled(False)
                self.actionTogglePreview.setEnabled(False)
                # Also disable object-related and dataset-related buttons
                self.actionNewObject.setEnabled(False)
                self.actionEditObject.setEnabled(False)
                self.actionExport.setEnabled(False)
                self.actionAnalyze.setEnabled(False)
        else:
            # No selection - clear everything
            self.selected_dataset = None
            self.selected_analysis = None
            self.selected_object = None

            # Clear the right panel
            self.object_model.clear()
            self.reset_tableView()
            self.clear_object_view()

            # Show empty view
            if self.hsplitter.widget(1) != self.empty_view:
                self.hsplitter.replaceWidget(1, self.empty_view)

            # Disable all dataset/analysis related buttons
            self.actionAnalyze.setEnabled(False)
            self.actionNewObject.setEnabled(False)
            self.actionEditObject.setEnabled(False)
            self.actionExport.setEnabled(False)
            self.actionCellSelection.setEnabled(False)
            self.actionRowSelection.setEnabled(False)
            self.actionAddVariable.setEnabled(False)
            self.actionTogglePreview.setEnabled(False)

    def load_object(self):
        self.object_model.clear()
        self.reset_tableView()
        self.clear_object_view()
        self.selected_object = None  # Clear selected object
        self.actionEditObject.setEnabled(False)  # Disable Edit Object button

        if self.selected_dataset is None:
            return

        self.btnEditObject.setEnabled(False)
        self.btnAddProperty.setEnabled(True)
        self.btnAddObject.setEnabled(True)
        self.btnSaveChanges.setEnabled(False)

        rowdata_list = []
        for idx, obj in enumerate(self.selected_dataset.object_list):
            # Guard each object so one row with malformed landmark/variable data
            # can't silently kill the whole dataset load (a Qt slot swallows the
            # exception and the window appears to die on click).
            try:
                seq = obj.sequence
                if seq is None:
                    seq = idx + 1
                    obj.sequence = seq
                    obj.save()
                # Show recorded landmarks as the count; the delegate appends the
                # missing tally in red so a gap is visible without distorting
                # the number or the column's numeric sort.
                recorded = obj.count_landmarks()
                missing = landmark_position_count(obj) - recorded
                row_data = [
                    obj.id,
                    seq,
                    obj.object_name,
                    {"value": recorded, "missing": max(0, missing)},
                    len(obj.get_curve_raw()),
                    obj.get_centroid_size(),
                ]

                if len(self.selected_dataset.variablename_list) > 0:
                    variable_list = obj.unpack_variable()
                    for var_idx, _prop in enumerate(self.selected_dataset.variablename_list):
                        item = variable_list[var_idx] if var_idx < len(variable_list) else ""
                        row_data.append(item)
                rowdata_list.append(row_data)
            except Exception as e:
                logger.error(
                    f"Failed to load object id={getattr(obj, 'id', '?')} "
                    f"('{getattr(obj, 'object_name', '?')}') into the table: {e}"
                )
                continue
        self.object_model.appendRows(rowdata_list)

    def update_object_in_table(self, obj):
        """Refresh one object's row in place.

        Called after the object dialog saves (Save/Next/Previous) so what it
        changed shows in the list immediately, without rebuilding the table or
        disturbing the current row selection.
        """
        if obj is None or not hasattr(self, "object_model"):
            return
        obj.unpack_landmark()
        for row in range(len(self.object_model._data)):
            try:
                row_id = int(self.object_model._data[row][0]["value"])
            except (KeyError, ValueError, TypeError, IndexError):
                continue
            if row_id != obj.id:
                continue
            recorded = obj.count_landmarks()
            missing = landmark_position_count(obj) - recorded
            row_data = self.object_model._data[row]
            row_data[3] = {"value": recorded, "missing": max(0, missing), "changed": False}
            row_data[4] = {"value": len(obj.get_curve_raw()), "changed": False}
            row_data[5] = {"value": obj.get_centroid_size(), "changed": False}
            # Sequence, name and variables are edited in the dialog too. A cell
            # holding an unsaved edit made in the table itself is left alone.
            variable_list = obj.unpack_variable()
            edited = {2: obj.object_name}
            if obj.sequence is not None:  # load_object numbers a blank one by position
                edited[1] = obj.sequence
            for col in range(6, len(row_data)):
                var_idx = col - 6
                edited[col] = variable_list[var_idx] if var_idx < len(variable_list) else ""
            for col, value in edited.items():
                if col < len(row_data) and not row_data[col].get("changed"):
                    row_data[col] = {"value": value, "changed": False}
            top_left = self.object_model.index(row, 0)
            bottom_right = self.object_model.index(row, self.object_model.columnCount() - 1)
            self.object_model.dataChanged.emit(top_left, bottom_right)
            return

    def select_object_in_table(self, object_id):
        """Select the row for ``object_id`` in the object table (through the proxy)."""
        if object_id is None or not hasattr(self, "object_model"):
            return
        for row in range(len(self.object_model._data)):
            try:
                row_id = int(self.object_model._data[row][0]["value"])
            except (KeyError, ValueError, TypeError, IndexError):
                continue
            if row_id == object_id:
                proxy_index = self.proxy_model.mapFromSource(self.object_model.index(row, 0))
                self.tableView.selectRow(proxy_index.row())
                self.tableView.scrollTo(proxy_index)
                return

    @guard_slot("Failed to change object selection")
    def on_object_selection_changed(self, selected, deselected):
        selected_object_list = self.get_selected_object_list()
        if selected_object_list is None or len(selected_object_list) != 1:
            self.btnEditObject.setEnabled(False)
            self.actionEditObject.setEnabled(False)  # Disable Edit Object toolbar button
            self.selected_object = None
            # Reset overlay title when no object is selected
            if hasattr(self, "overlay_title_label"):
                self.overlay_title_label.setText("Object")
            # Clear selected object row highlighting
            if hasattr(self, "tableView"):
                self.tableView.setSelectedObjectRow(-1)
            # Hide overlay when no single object is selected
            self.hide_object_overlay()
            return

        self.btnEditObject.setEnabled(True)
        self.actionEditObject.setEnabled(True)  # Enable Edit Object toolbar button
        object_id = selected_object_list[0].id
        self.selected_object = MdObject.get_by_id(object_id)
        self.selected_object.unpack_landmark()

        # Highlight the selected object row in the table
        if hasattr(self, "tableView") and self.tableView.selectionModel():
            selected_indexes = self.tableView.selectionModel().selectedIndexes()
            if selected_indexes:
                selected_row = selected_indexes[0].row()
                self.tableView.setSelectedObjectRow(selected_row)

        self.show_object(self.selected_object)

    def show_object(self, obj):
        self.object_view.clear_object()
        self.object_view.landmark_list = copy.deepcopy(obj.landmark_list)
        self.object_view.set_object(obj)
        self.object_view.read_only = True
        self.object_view.update()

        # Update overlay title with object name
        if hasattr(self, "overlay_title_label") and obj:
            self.overlay_title_label.setText(obj.object_name)

        # Show the overlay only if auto-show is enabled
        if getattr(self, "object_overlay_auto_show", True):
            self.show_object_overlay()

    def clear_object_view(self):
        self.object_view.clear_object()
        # Hide the overlay when no object is selected
        self.hide_object_overlay()

    def _overlay_corner_pos(self, corner, parent_size, overlay_size):
        """Flush position of the overlay against ``corner`` of the parent."""
        right = parent_size.width() - overlay_size.width()
        bottom = parent_size.height() - overlay_size.height()
        return {
            "top_left": (0, 0),
            "top_right": (right, 0),
            "bottom_left": (0, bottom),
            "bottom_right": (right, bottom),
        }.get(corner, (right, bottom))

    def position_object_overlay(self):
        """Snap the object overlay flush to its saved corner.

        Positioning by corner (not an absolute point) keeps the overlay stuck to
        the corner whatever its current size is; a saved absolute top-left went
        stale as soon as the overlay was resized.
        """
        if hasattr(self, "object_overlay") and hasattr(self, "dataset_view"):
            corner = getattr(self, "object_overlay_corner", None) or "bottom_right"
            parent_size = self.dataset_view.size()
            overlay_size = self.object_overlay.size()
            x, y = self._overlay_corner_pos(corner, parent_size, overlay_size)
            self.object_overlay.current_corner = corner
            self.object_overlay.move(x, y)

    def show_object_overlay(self):
        """Show the object overlay and position it correctly"""
        if hasattr(self, "object_overlay"):
            # Always position using saved position or default
            self.position_object_overlay()
            self.object_overlay.show()
            self.object_overlay.raise_()  # Bring to front

    def hide_object_overlay(self):
        """Hide the object overlay"""
        if hasattr(self, "object_overlay"):
            self.object_overlay.hide()

    def toggle_object_overlay_auto_show(self):
        """Toggle auto-show behavior of object overlay"""
        self.object_overlay_auto_show = not self.object_overlay_auto_show

        # Update toolbar button check state
        if hasattr(self, "actionTogglePreview"):
            self.actionTogglePreview.setChecked(self.object_overlay_auto_show)

        # Save the preference to config
        if hasattr(self, "m_app") and hasattr(self.m_app, "settings"):
            self.m_app.settings.setValue("ObjectOverlay/AutoShow", self.object_overlay_auto_show)

        if self.object_overlay_auto_show:
            # Auto-show mode enabled - show overlay if object is selected
            if self.selected_object:
                self.show_object_overlay()
            # Change button icon to × (close/hide button)
            self.overlay_toggle_button.setText("×")
            self.overlay_toggle_button.setStyleSheet("""
                QPushButton {
                    background-color: #ff6b6b;
                    color: white;
                    border: none;
                    border-radius: 10px;
                    font-weight: bold;
                    font-size: 14px;
                }
                QPushButton:hover {
                    background-color: #ff5252;
                }
            """)
        else:
            # Manual mode - hide overlay
            self.hide_object_overlay()
            # Change button icon to 👁 (eye/show button)
            self.overlay_toggle_button.setText("👁")
            self.overlay_toggle_button.setStyleSheet("""
                QPushButton {
                    background-color: #4CAF50;
                    color: white;
                    border: none;
                    border-radius: 10px;
                    font-weight: bold;
                    font-size: 12px;
                }
                QPushButton:hover {
                    background-color: #45a049;
                }
            """)

    def on_overlay_moved(self):
        """Called by ResizableOverlayWidget after dragging or resizing finishes."""
        # Persist the corner the overlay snapped to; position is derived from it
        # (plus the current size) so it stays flush to the corner after resizes.
        pos = self.object_overlay.pos()
        self.object_overlay_position = [pos.x(), pos.y()]
        self.object_overlay_corner = getattr(self.object_overlay, "current_corner", "bottom_right")

        # Save to config immediately
        if hasattr(self, "m_app") and hasattr(self.m_app, "settings"):
            self.m_app.settings.setValue("ObjectOverlay/Position", self.object_overlay_position)
            self.m_app.settings.setValue("ObjectOverlay/Corner", self.object_overlay_corner)

    def resizeEvent(self, event):
        """Handle window resize - don't reposition overlay, it should stay where user put it"""
        super().resizeEvent(event)
        # Don't reposition overlay on window resize
        # The overlay position should persist where the user placed it


"""
How to make an exe file

pyinstaller --name "Modan2_v0.1.4_20250828.exe" --onefile --noconsole --add-data "icons/*.png;icons" --add-data "translations/*.qm;translations" --add-data "migrations/*;migrations" --icon="icons/Modan2_2.png" Modan2.py
pyinstaller --onedir --noconsole --add-data "icons/*.png;icons" --add-data "translations/*.qm;translations" --add-data "migrations/*;migrations" --icon="icons/Modan2_2.png" --noconfirm Modan2.py
#--upx-dir=/path/to/upx

for MacOS
pyinstaller --onefile --noconsole --add-data "icons/*.png:icons" --add-data "translations/*.qm:translations" --add-data "migrations/*:migrations" --icon="icons/Modan2_2.png" Modan2.py
pyinstaller --onedir --noconsole --add-data "icons/*.png:icons" --add-data "translations/*.qm:translations" --add-data "migrations/*:migrations" --icon="icons/Modan2_2.png" --noconfirm Modan2.py

pylupdate5 Modan2.py ModanComponents.py dialogs/*.py components/**/*.py -ts translations/Modan2_en.ts
pylupdate5 Modan2.py ModanComponents.py dialogs/*.py components/**/*.py -ts translations/Modan2_ko.ts
pylupdate5 Modan2.py ModanComponents.py dialogs/*.py components/**/*.py -ts translations/Modan2_ja.ts

linguist
"""
