"""Pytest configuration and shared fixtures."""

import gc
import os
import sys
import tempfile
from pathlib import Path

import pytest

# Add project root to Python path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def pytest_runtest_logfinish(nodeid, location):
    """Actually delete widgets that pytest-qt scheduled for deletion.

    qtbot.addWidget teardown calls close() + deleteLater(), but DeferredDelete
    events are only delivered by a returning event loop or an explicit
    sendPostedEvents(None, DeferredDelete) — plain processEvents() skips them.
    No event loop runs between tests, so every qtbot-registered widget tree
    (dialogs with ~13 MB matplotlib Agg canvases included) survived the whole
    session: RSS climbed to ~800 MB and QApplication.allWidgets() to ~5000
    entries by the end of the suite. This hook runs after pytest-qt's teardown
    (logfinish follows the teardown phase), so the deletes are pending now.
    """
    try:
        from PyQt5.QtCore import QEvent
        from PyQt5.QtWidgets import QApplication
    except ImportError:
        return
    app = QApplication.instance()
    if app is None:
        return
    for _ in range(3):  # a delivered delete can schedule further deletes
        app.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
    # Young-generation collect breaks the fresh matplotlib Figure/canvas cycles
    # cheaply; a full gc.collect() here roughly doubled suite runtime.
    gc.collect(0)


@pytest.fixture(autouse=True)
def _restore_qt_translation_state():
    """Prevent a QTranslator installed mid-test from leaking into later tests.

    PreferencesDialog.comboLangIndexChanged installs a QTranslator on the shared
    QApplication singleton (and sets ``app.language``). Without cleanup, a test
    that switches the language to Korean makes every subsequent UI test observe
    Korean strings instead of English, causing order-dependent failures.
    """
    try:
        from PyQt5.QtWidgets import QApplication
    except ImportError:
        yield
        return

    app = QApplication.instance()
    saved_translator = getattr(app, "translator", None) if app is not None else None
    saved_language = getattr(app, "language", None) if app is not None else None

    yield

    app = QApplication.instance()
    if app is None:
        return
    current = getattr(app, "translator", None)
    if current is not None and current is not saved_translator:
        app.removeTranslator(current)
        app.translator = saved_translator
    app.language = saved_language if saved_language is not None else "en"


@pytest.fixture
def temp_dir():
    """Create a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir)


@pytest.fixture
def sample_tps_data():
    """Provide sample TPS format data."""
    return """LM=3
1.0 2.0
3.0 4.0
5.0 6.0
ID=specimen_001
"""


@pytest.fixture
def sample_nts_data():
    """Provide sample NTS format data."""
    return """1  3  2  0  DIM=2
specimen_001
1.0 2.0
3.0 4.0
5.0 6.0
"""


@pytest.fixture(scope="session")
def qt_app():
    """Create a QApplication for Qt tests."""
    from unittest.mock import Mock

    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])

    # Setup mock settings for all tests
    if not hasattr(app, "settings"):
        from PyQt5.QtCore import QRect

        def mock_settings_value(key, default=None):
            if "Geometry" in key:
                return QRect(100, 100, 600, 400)
            if "RememberGeometry" in key:
                return True
            if "LandmarkSize" in key:
                return 10
            if "width_scale" in key:
                return 1.0
            if "dataset_mode" in key:
                return 0
            return default if default is not None else True

        app.settings = Mock()
        app.settings.value = Mock(side_effect=mock_settings_value)
        app.settings.setValue = Mock()
        app.settings.sync = Mock()

    yield app
    # Don't quit the app here as it might be reused


@pytest.fixture(scope="session")
def qapp():
    """Global Qt Application fixture for pytest-qt."""
    from unittest.mock import Mock

    from PyQt5.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])

    # Setup mock settings for all tests
    if not hasattr(app, "settings"):
        from PyQt5.QtCore import QRect

        def mock_settings_value(key, default=None):
            if "Geometry" in key:
                return QRect(100, 100, 600, 400)
            if "RememberGeometry" in key:
                return True
            if "LandmarkSize" in key:
                return 10
            if "width_scale" in key:
                return 1.0
            if "dataset_mode" in key:
                return 0
            return default if default is not None else True

        app.settings = Mock()
        app.settings.value = Mock(side_effect=mock_settings_value)
        app.settings.setValue = Mock()
        app.settings.sync = Mock()

    yield app


@pytest.fixture
def temp_db(tmp_path):
    """Temporary database for testing."""
    db_path = tmp_path / "test_modan.db"
    return str(db_path)


@pytest.fixture(autouse=True)
def suppress_message_boxes(monkeypatch):
    """Automatically suppress all QMessageBox dialogs during tests."""
    from unittest.mock import Mock

    # Mock all QMessageBox methods that could show dialogs
    mock_msgbox = Mock()
    mock_msgbox.exec_ = Mock(return_value=1)  # Always return OK/Accept
    mock_msgbox.exec = Mock(return_value=1)  # Qt6 style
    mock_msgbox.information = Mock(return_value=1)
    mock_msgbox.warning = Mock(return_value=1)
    mock_msgbox.critical = Mock(return_value=1)
    mock_msgbox.question = Mock(return_value=1)

    # Patch the QMessageBox class
    monkeypatch.setattr("PyQt5.QtWidgets.QMessageBox.exec_", lambda self: 1)
    monkeypatch.setattr("PyQt5.QtWidgets.QMessageBox.exec", lambda self: 1)
    monkeypatch.setattr("PyQt5.QtWidgets.QMessageBox.information", lambda *args, **kwargs: 1)
    monkeypatch.setattr("PyQt5.QtWidgets.QMessageBox.warning", lambda *args, **kwargs: 1)
    monkeypatch.setattr("PyQt5.QtWidgets.QMessageBox.critical", lambda *args, **kwargs: 1)
    monkeypatch.setattr("PyQt5.QtWidgets.QMessageBox.question", lambda *args, **kwargs: 1)


@pytest.fixture(autouse=True)
def suppress_modal_dialogs(monkeypatch):
    """Stop any modal dialog from blocking the test run.

    ``QDialog.exec_`` spins its own event loop and only returns when something
    closes the dialog — which nothing does in a headless test, so a slot that
    opens one hangs forever. That is what kept the main-window menu, toolbar and
    tree-interaction suites switched off ("needs dialog mocking refactor"):
    patching it here fixes the whole category at once instead of per test.

    Returning ``Rejected`` means code proceeds down the "user cancelled" branch,
    which does nothing rather than committing changes. A test that wants the
    accepted path patches the dialog class itself, as these suites already do.
    """
    from PyQt5.QtWidgets import QDialog

    monkeypatch.setattr("PyQt5.QtWidgets.QDialog.exec_", lambda self: QDialog.Rejected)
    monkeypatch.setattr("PyQt5.QtWidgets.QDialog.exec", lambda self: QDialog.Rejected)
    monkeypatch.setattr("PyQt5.QtWidgets.QDialog.open", lambda self: None)


ALL_MODELS = ("MdDataset", "MdObject", "MdImage", "MdThreeDModel", "MdAnalysis")


@pytest.fixture(autouse=True)
def _no_network_update_check(monkeypatch):
    """Keep the About box's update check off the network.

    Opening the About box asks GitHub for newer releases. Tests open it, and a
    test suite must not depend on (or hit) the network; the check fails fast
    here instead, which the box reports as "could not check". Tests of the
    check itself replace ``fetch_releases`` or ``urlopen`` explicitly.
    """
    import MdUpdate

    def _offline(*_args, **_kwargs):
        raise OSError("network disabled in tests")

    monkeypatch.setattr(MdUpdate, "fetch_releases", _offline)
    # Every request, downloads included, goes through this one.
    monkeypatch.setattr(MdUpdate, "_open_url", _offline)


@pytest.fixture(autouse=True, scope="session")
def _never_touch_the_real_database(tmp_path_factory):
    """Make the user's real database unreachable for the whole test session.

    A safety net, not a convenience. Several fixtures used to rebind
    ``MdModel.gDatabase`` and nothing else, which does **not** redirect anything:
    peewee resolves ``create_tables``, ``drop_tables`` and every query through
    each model's own ``_meta.database``, still pointing at
    ``~/PaleoBytes/Modan2/Modan2.db``. Those fixtures were creating and dropping
    tables in the developer's actual library — a *passing* run of
    ``tests/test_landmark_parsing.py`` deleted the ``mddataset`` and ``mdobject``
    tables, and with them every dataset and object a real user had.

    The individual fixtures are fixed, but the failure mode is silent and easy to
    reintroduce, so the default binding is pointed at a throwaway file before any
    test runs. Anything that forgets to redirect now damages that file instead.
    """
    import MdModel

    MdModel.set_database_path(str(tmp_path_factory.mktemp("session-db") / "Modan2.db"))
    yield


@pytest.fixture
def bound_database():
    """Point the peewee models at a throwaway database, and put them back.

    Use this instead of assigning ``MdModel.gDatabase`` — see
    ``_never_touch_the_real_database`` for why that alone does nothing.

    Call as ``bound_database(db, [MdDataset, MdObject])``. Tables are created on
    entry, dropped on exit, and every model's original binding is restored even
    if the test fails.
    """
    import MdModel

    state = {}

    def _bind(db, models):
        state["db"] = db
        state["models"] = models
        state["original_g"] = MdModel.gDatabase
        state["originals"] = {m: m._meta.database for m in models}
        MdModel.gDatabase = db
        for model in models:
            model._meta.database = db
        db.create_tables(models)
        return db

    yield _bind

    if state:
        db, models = state["db"], state["models"]
        try:
            db.drop_tables(models)
        finally:
            db.close()
            MdModel.gDatabase = state["original_g"]
            for model, original in state["originals"].items():
                model._meta.database = original


@pytest.fixture
def mock_database(monkeypatch, temp_db):
    """Mock database operations."""
    from peewee import SqliteDatabase

    import MdModel

    # Create test database
    test_db = SqliteDatabase(temp_db, pragmas={"foreign_keys": 1})

    # Store original database
    original_db = MdModel.gDatabase

    # Set test database
    monkeypatch.setattr(MdModel, "gDatabase", test_db)

    # Update all model classes to use test database
    models = [MdModel.MdDataset, MdModel.MdObject, MdModel.MdImage, MdModel.MdThreeDModel, MdModel.MdAnalysis]
    for model in models:
        model._meta.database = test_db

    # Create tables
    test_db.connect()
    test_db.create_tables(models, safe=True)

    yield temp_db

    # Cleanup
    test_db.close()

    # Restore original database
    monkeypatch.setattr(MdModel, "gDatabase", original_db)
    for model in models:
        model._meta.database = original_db


@pytest.fixture
def main_window_factory(qtbot, mock_database):
    """Factory fixture for creating main windows with custom configs."""
    from Modan2 import ModanMainWindow

    windows = []

    def _create_window(custom_config=None):
        # Create test config
        test_config = {
            "language": "en",
            "ui": {
                "toolbar_icon_size": "Medium",
                "remember_geometry": False,
                "window_geometry": [100, 100, 1400, 800],
                "is_maximized": False,
            },
        }

        # Merge custom config if provided
        if custom_config:
            test_config.update(custom_config)

        # Create window with config
        window = ModanMainWindow(test_config)
        qtbot.addWidget(window)

        # Show window
        window.show()
        with qtbot.waitExposed(window):
            pass

        windows.append(window)
        return window

    yield _create_window

    # Cleanup all created windows
    for window in windows:
        window.close()


@pytest.fixture
def main_window(main_window_factory):
    """Main window fixture with mocked database."""
    return main_window_factory()


@pytest.fixture
def sample_dataset(mock_database):
    """Create a sample dataset with test objects for testing."""
    import MdModel

    dataset = MdModel.MdDataset.create(
        dataset_name="Test Dataset",
        dataset_desc="Dataset for testing",
        dimension=2,
        landmark_count=10,
        object_name="Test Object",
        object_desc="Test Description",
    )

    # Add test objects with landmarks to the dataset
    for i in range(3):  # Create 3 objects for testing
        obj = MdModel.MdObject.create(dataset=dataset, object_name=f"Test Object {i + 1}", sequence=i + 1)
        # Add sample landmark data (10 landmarks with x,y coordinates)
        landmark_str = "\n".join([f"{i + j * 10}.0\t{i + j * 10 + 5}.0" for j in range(10)])
        obj.landmark_str = landmark_str
        obj.save()

    return dataset


@pytest.fixture
def sample_tps_file(tmp_path, sample_tps_data):
    """Create a temporary TPS file."""
    tps_path = tmp_path / "test.tps"
    tps_path.write_text(sample_tps_data)
    return str(tps_path)


@pytest.fixture
def sample_nts_file(tmp_path, sample_nts_data):
    """Create a temporary NTS file."""
    nts_path = tmp_path / "test.nts"
    nts_path.write_text(sample_nts_data)
    return str(nts_path)


@pytest.fixture
def controller(mock_database):
    """Create a ModanController instance for testing."""
    from ModanController import ModanController

    return ModanController()


@pytest.fixture
def controller_with_data(controller, sample_dataset):
    """Controller with sample dataset loaded."""
    import MdModel

    # Add objects with landmarks to the dataset
    for i in range(5):  # Create 5 objects for analysis
        obj = MdModel.MdObject.create(dataset=sample_dataset, object_name=f"Object_{i + 1}", sequence=i + 1)
        # Add sample landmark data (5 landmarks with x,y coordinates)
        landmark_str = "\n".join([f"{i + j}.0\t{i + j + 1}.0" for j in range(5)])
        obj.landmark_str = landmark_str
        obj.save()

    controller.set_current_dataset(sample_dataset)
    return controller
