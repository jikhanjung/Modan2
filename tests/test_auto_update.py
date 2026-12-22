"""Tests for downloading, verifying and installing an update, and the UI for it.

Nothing here touches the network or leaves a program running: ``_open_url`` and
``_start`` are replaced throughout. Only the trial start of a new AppImage runs
something, and that is a shell script.
"""

import datetime
import hashlib
import io
import os
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest
from PyQt5.QtCore import QEventLoop, QTimer
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QApplication, QDialog, QMessageBox, QWidget

import MdUpdate as upd

PREFIX = upd.DOWNLOAD_URL_PREFIX + "v9.9.9/"


class _Response(io.BytesIO):
    def __init__(self, content):
        super().__init__(content)
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _zip(*names):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in names:
            zf.writestr(name, b"installer:" + name.encode())
    return buffer.getvalue()


def _info(name, content, **overrides):
    info = {
        "version": "9.9.9",
        "tag": "v9.9.9",
        "page_url": "https://github.com/jikhanjung/Modan2/releases/tag/v9.9.9",
        "asset_name": name,
        "asset_url": PREFIX + name,
        "asset_size": len(content),
        "asset_sha256": hashlib.sha256(content).hexdigest(),
        "checksums_url": None,
    }
    return info | overrides


@pytest.fixture
def serve(monkeypatch):
    """Serve ``{url: bytes}`` in place of GitHub; returns the dict to fill in."""
    files = {}
    monkeypatch.setattr(upd, "_open_url", lambda url, timeout, accept="*/*": _Response(files[url]))
    return files


@pytest.fixture
def started(monkeypatch):
    """Record what would have been started."""
    calls = []
    monkeypatch.setattr(upd, "_start", lambda command, cwd: calls.append(command))
    return calls


@pytest.fixture
def temp_root(tmp_path, monkeypatch):
    """Point the system temp folder at an empty one."""
    root = tmp_path / "temp"
    root.mkdir()
    monkeypatch.setattr(upd.tempfile, "tempdir", str(root))
    return root


@pytest.fixture
def appimage(tmp_path, monkeypatch):
    """Pretend to run from an AppImage; returns the file."""
    folder, mount = tmp_path / "apps", tmp_path / "mount"
    folder.mkdir()
    mount.mkdir()
    target = folder / "Modan2-Linux-v0.2.2.AppImage"
    target.write_bytes(b"old version")
    target.chmod(0o755)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(mount / "Modan2"))
    monkeypatch.setenv("APPIMAGE", str(target))
    monkeypatch.setenv("APPDIR", str(mount))
    return target


class TestReleaseInformation:
    def _find(self, asset):
        release = {"tag_name": "v9.9.9", "html_url": "page", "assets": [asset]}
        return upd.find_update("0.2.2", [release], "linux")

    def test_size_and_checksum_are_carried_along(self):
        asset = {"name": "x.AppImage", "browser_download_url": "u", "size": 5, "digest": "sha256:" + "AB" * 32}
        info = self._find(asset)
        assert info["asset_size"] == 5
        assert info["asset_sha256"] == "ab" * 32

    @pytest.mark.parametrize("digest", [None, "", "md5:1234", "sha256:12", "sha256:" + "z" * 64])
    def test_an_unusable_digest_is_no_digest(self, digest):
        info = self._find({"name": "x.AppImage", "browser_download_url": "u", "digest": digest})
        assert info["asset_sha256"] is None


class TestCheckIsDue:
    NOW = datetime.datetime(2026, 12, 22, 12, tzinfo=datetime.UTC)

    @pytest.mark.parametrize(
        ("last", "due"),
        [
            ("", True),
            (None, True),
            ("garbage", True),
            ("2026-12-22T11:00:00", True),  # no time zone: not written by us
            ("2026-12-22T11:00:00+00:00", False),
            ("2026-12-21T12:00:00+00:00", True),
            ("2030-01-01T00:00:00+00:00", True),  # the clock was wrong back then
        ],
    )
    def test_is_check_due(self, last, due):
        assert upd.is_check_due(last, self.NOW) is due


class TestInstallMethod:
    def test_a_source_checkout_is_never_updated(self, monkeypatch):
        monkeypatch.delattr(sys, "frozen", raising=False)
        for platform in ("win32", "darwin", "linux"):
            assert upd.install_method(platform) is None

    def test_windows_only_where_the_installer_put_it(self, tmp_path, monkeypatch):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(tmp_path / "Modan2.exe"))
        assert upd.install_method("win32") is None
        (tmp_path / "unins000.exe").touch()
        assert upd.install_method("win32") == upd.WINDOWS_INSTALLER

    def test_macos(self, monkeypatch):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        assert upd.install_method("darwin") == upd.DISK_IMAGE

    def test_appimage(self, appimage):
        assert upd.install_method("linux") == upd.APPIMAGE

    def test_someone_elses_appimage_is_not_ours(self, appimage, tmp_path, monkeypatch):
        """Started from a terminal that is itself an AppImage: APPIMAGE is
        inherited and names the terminal."""
        monkeypatch.setattr(sys, "executable", str(tmp_path / "elsewhere" / "Modan2"))
        assert upd.install_method("linux") is None

    @pytest.mark.skipif(sys.platform == "win32" or os.environ.get("USER") == "root", reason="needs POSIX permissions")
    def test_appimage_in_a_read_only_folder(self, appimage, monkeypatch):
        monkeypatch.setattr(upd.os, "access", lambda path, mode: False)
        assert upd.install_method("linux") is None


class TestDownload:
    def test_verified_file_is_returned(self, tmp_path, serve):
        content = os.urandom(3 * upd.CHUNK_SIZE + 17)
        info = _info("a.zip", content)
        serve[info["asset_url"]] = content
        seen = []
        path = upd.download(info, str(tmp_path), progress=lambda *a: seen.append(a))
        assert Path(path).read_bytes() == content
        assert seen[-1] == (len(content), len(content))
        assert os.listdir(tmp_path) == ["a.zip"]

    @pytest.mark.parametrize("served", [b"tampered", b"", b"right content, then more"])
    def test_a_file_that_does_not_match_is_deleted(self, tmp_path, serve, served):
        info = _info("a.zip", b"right content")
        serve[info["asset_url"]] = served
        with pytest.raises(upd.UpdateError, match="checksum"):
            upd.download(info, str(tmp_path))
        assert os.listdir(tmp_path) == []

    def test_checksum_from_the_checksum_file(self, tmp_path, serve):
        content = b"content"
        sums = PREFIX + "SHA256SUMS.txt"
        info = _info("a.zip", content, asset_sha256=None, checksums_url=sums)
        serve[info["asset_url"]] = content
        digest = hashlib.sha256(content).hexdigest()
        serve[sums] = f"{'0' * 64}  other.zip\n{digest}  a.zip\n".encode()
        assert upd.download(info, str(tmp_path)).endswith("a.zip")

    def test_without_a_checksum_nothing_is_downloaded(self, tmp_path, serve):
        sums = PREFIX + "SHA256SUMS.txt"
        serve[sums] = f"{'0' * 64}  other.zip\n".encode()
        for checksums_url in (None, sums):
            info = _info("a.zip", b"content", asset_sha256=None, checksums_url=checksums_url)
            with pytest.raises(upd.UpdateError, match="no checksum"):
                upd.download(info, str(tmp_path))

    @pytest.mark.parametrize(
        "url", ["http://github.com/jikhanjung/Modan2/releases/download/v1/a.zip", "https://example.com/a.zip", None]
    )
    def test_only_from_this_projects_releases(self, tmp_path, url):
        with pytest.raises(upd.UpdateError, match="address"):
            upd.download(_info("a.zip", b"", asset_url=url), str(tmp_path))

    @pytest.mark.parametrize("name", ["../a.zip", "a/b.zip", "..\\a.zip", ".hidden", ""])
    def test_a_name_cannot_leave_the_folder(self, tmp_path, name):
        with pytest.raises(upd.UpdateError, match="file name"):
            upd.download(_info(name, b"", asset_url=PREFIX + "a.zip"), str(tmp_path))

    def test_cancel(self, tmp_path, serve):
        content = b"x" * (3 * upd.CHUNK_SIZE)
        info = _info("a.zip", content)
        serve[info["asset_url"]] = content
        received = []
        with pytest.raises(upd.UpdateCancelled):
            upd.download(info, str(tmp_path), lambda n, _t: received.append(n), lambda: bool(received))
        assert len(received) == 1
        assert os.listdir(tmp_path) == []


class TestWindows:
    def test_the_installer_is_unpacked_and_run_silently(self, temp_root, serve, started):
        content = _zip("Modan2_v9.9.9_build1_Installer.exe")
        info = _info("Modan2-Windows-Installer.zip", content)
        serve[info["asset_url"]] = content
        prepared = upd.prepare_update(info, upd.WINDOWS_INSTALLER)
        assert os.path.basename(prepared.path) == "Modan2_v9.9.9_build1_Installer.exe"
        assert os.listdir(prepared.work_dir) == ["Modan2_v9.9.9_build1_Installer.exe"]
        assert started == []

        upd.install(prepared)
        assert started == [[prepared.path, "/SILENT", "/NOCLOSEAPPLICATIONS", "/NORESTART"]]

    @pytest.mark.parametrize("names", [(), ("a.exe", "b.exe"), ("readme.txt",)])
    def test_an_unexpected_archive_is_refused(self, temp_root, serve, names):
        content = _zip(*names)
        info = _info("a.zip", content)
        serve[info["asset_url"]] = content
        with pytest.raises(upd.UpdateError, match="one installer"):
            upd.prepare_update(info, upd.WINDOWS_INSTALLER)
        assert os.listdir(temp_root) == []

    def test_a_path_in_the_archive_has_no_effect(self, tmp_path):
        archive = tmp_path / "a.zip"
        archive.write_bytes(_zip("../../evil.exe"))
        folder = tmp_path / "out"
        folder.mkdir()
        assert upd.extract_installer(str(archive), str(folder)) == str(folder / "evil.exe")

    def test_too_little_disk_space(self, temp_root, monkeypatch):
        monkeypatch.setattr(upd.shutil, "disk_usage", lambda _p: type("U", (), {"free": 10})())
        with pytest.raises(upd.UpdateError, match="disk space"):
            upd.prepare_update(_info("a.zip", b"x" * 8), upd.WINDOWS_INSTALLER)
        assert os.listdir(temp_root) == []


@pytest.mark.skipif(sys.platform == "win32", reason="AppImages are Linux only")
class TestAppImage:
    WORKS = b'#!/bin/sh\n[ "$1" = --self-test ] && echo started > "$HOME/library"\n'

    def _prepare(self, serve, content=WORKS):
        info = _info("Modan2-Linux-v9.9.9.AppImage", content)
        serve[info["asset_url"]] = content
        return upd.prepare_update(info, upd.APPIMAGE)

    def test_replaced_in_place_and_restarted(self, appimage, serve, started):
        prepared = self._prepare(serve)
        assert appimage.read_bytes() == b"old version"  # untouched while running

        upd.install(prepared, ["--lang", "ko"])
        assert appimage.read_bytes() == self.WORKS
        assert os.access(appimage, os.X_OK)
        assert started == [[str(appimage), "--lang", "ko"]]
        # The old one stays until the new one has started.
        assert sorted(os.listdir(appimage.parent)) == [appimage.name, appimage.name + ".previous"]
        upd.clean_up()
        assert os.listdir(appimage.parent) == [appimage.name]

    def test_a_version_that_does_not_start_here_is_refused(self, appimage, serve):
        """What 0.2.2 does on a distribution older than the one it was built on."""
        broken = (
            b"#!/bin/sh\n"
            b"echo \"ImportError: version 'GLIBC_2.43' not found\" >&2\n"
            b"echo \"[PYI-1:ERROR] Failed to execute script 'main'\" >&2\nexit 1\n"
        )
        with pytest.raises(upd.UpdateError, match="does not start.*GLIBC_2.43"):
            self._prepare(serve, broken)
        assert appimage.read_bytes() == b"old version"
        assert os.listdir(appimage.parent) == [appimage.name]

    def test_a_version_that_hangs_is_refused(self, appimage, serve, monkeypatch):
        monkeypatch.setattr(upd, "TRIAL_TIMEOUT", 0.3)
        with pytest.raises(upd.UpdateError, match="no response"):
            self._prepare(serve, b"#!/bin/sh\nsleep 60\n")
        assert os.listdir(appimage.parent) == [appimage.name]

    def test_the_trial_start_does_not_see_the_users_library(self, appimage, serve, tmp_path, monkeypatch):
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
        monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
        script = b'#!/bin/sh\n[ -z "$XDG_CONFIG_HOME" ] && [ "$XDG_SESSION_TYPE" = x11 ] && touch "$HOME/touched"\n'
        prepared = self._prepare(serve, script)
        assert os.listdir(home) == []
        assert os.listdir(prepared.work_dir) == ["Modan2-Linux-v9.9.9.AppImage"]

    def test_a_failed_replacement_puts_the_old_one_back(self, appimage, serve, started):
        prepared = self._prepare(serve)
        os.unlink(prepared.path)
        with pytest.raises(OSError):
            upd.install(prepared)
        assert appimage.read_bytes() == b"old version"
        assert started == []

    def test_a_failed_download_leaves_nothing_behind(self, appimage, serve):
        info = _info("new.AppImage", b"new version")
        serve[info["asset_url"]] = b"something else"
        with pytest.raises(upd.UpdateError):
            upd.prepare_update(info, upd.APPIMAGE)
        assert os.listdir(appimage.parent) == [appimage.name]


class TestDiskImage:
    def test_downloaded_beside_what_is_there_and_opened(self, tmp_path, serve, started):
        (tmp_path / "Modan2.dmg").write_bytes(b"the user's")
        info = _info("Modan2.dmg", b"image")
        serve[info["asset_url"]] = b"image"
        prepared = upd.prepare_update(info, upd.DISK_IMAGE, str(tmp_path))
        upd.install(prepared)
        assert Path(prepared.path).read_bytes() == b"image"
        assert (tmp_path / "Modan2.dmg").read_bytes() == b"the user's"
        assert started == [["/usr/bin/open", prepared.path]]


class TestEnvironmentOfTheNewVersion:
    def test_nothing_of_the_old_bundle_is_passed_on(self, monkeypatch, tmp_path):
        bundle = tmp_path / "bundle"
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
        monkeypatch.setenv("APPDIR", str(bundle))
        monkeypatch.setenv("APPIMAGE", "/x/Modan2.AppImage")
        monkeypatch.setenv("QT_PLUGIN_PATH", str(bundle / "PyQt5" / "plugins"))
        monkeypatch.setenv("PATH", os.pathsep.join([str(bundle), "/usr/bin", str(bundle) + "-other"]))
        monkeypatch.setenv("LD_LIBRARY_PATH", str(bundle))
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/opt/lib")
        monkeypatch.setenv("HTTPS_PROXY", "http://proxy:3128")
        env = upd._clean_environment()
        assert not {"APPDIR", "APPIMAGE", "QT_PLUGIN_PATH", "LD_LIBRARY_PATH_ORIG"} & env.keys()
        assert env["PATH"] == os.pathsep.join(["/usr/bin", str(bundle) + "-other"])
        assert env["LD_LIBRARY_PATH"] == "/opt/lib"
        assert env["HTTPS_PROXY"] == "http://proxy:3128"


class TestCleanUp:
    def test_only_old_working_folders(self, temp_root):
        old, new, other = (temp_root / n for n in ("modan2-update-old", "modan2-update-new", "something-else"))
        for folder in (old, new, other):
            folder.mkdir()
            (folder / "file").touch()
        two_days_ago = time.time() - 2 * 24 * 3600
        os.utime(old, (two_days_ago, two_days_ago))
        os.utime(other, (two_days_ago, two_days_ago))
        upd.clean_up()
        assert sorted(os.listdir(temp_root)) == ["modan2-update-new", "something-else"]


@pytest.fixture
def dialog_factory(qtbot, monkeypatch):
    from dialogs.update_dialog import UpdateDialog

    def make(method, info=None):
        monkeypatch.setattr(upd, "install_method", lambda platform=None: method)
        dialog = UpdateDialog(None, info or _info("a.zip", b"content"), "0.2.2")
        qtbot.addWidget(dialog)
        dialog.show()
        return dialog

    return make


class TestUpdateDialog:
    def test_success_hands_over_the_prepared_update(self, qtbot, dialog_factory, monkeypatch):
        prepared = upd.PreparedUpdate(upd.WINDOWS_INSTALLER, "x.exe")

        def prepare(info, method, downloads_dir, progress, cancelled):
            progress(50, 100)
            return prepared

        monkeypatch.setattr(upd, "prepare_update", prepare)
        dialog = dialog_factory(upd.WINDOWS_INSTALLER)
        with qtbot.waitSignal(dialog.accepted, timeout=5000):
            dialog.btnUpdate.click()
        assert dialog.prepared is prepared
        assert dialog.progressBar.value() == 50
        dialog._on_progress(100, 100)  # what follows has no known length
        assert dialog.progressBar.maximum() == 0

    def test_failure_is_shown_and_can_be_retried(self, qtbot, dialog_factory, monkeypatch):
        def fail(*_a, **_k):
            raise OSError("no route to host")

        monkeypatch.setattr(upd, "prepare_update", fail)
        dialog = dialog_factory(upd.WINDOWS_INSTALLER)
        dialog.btnUpdate.click()
        assert not dialog.btnUpdate.isEnabled()
        qtbot.waitUntil(dialog.btnUpdate.isEnabled, timeout=5000)
        assert "no route to host" in dialog.lblExplanation.text()
        assert dialog.isVisible() and dialog.prepared is None
        assert dialog.btnSkip.isVisible()  # or it would be offered, and fail, every day

    def test_cancelled_download_is_not_installed(self, qtbot, dialog_factory, monkeypatch):
        """Cancelled just as it finishes: the result has to be thrown away."""
        release, discarded = threading.Event(), threading.Event()

        def prepare(*_a, **_k):
            release.wait(5)
            return upd.PreparedUpdate(upd.WINDOWS_INSTALLER, "x.exe")

        monkeypatch.setattr(upd, "prepare_update", prepare)
        monkeypatch.setattr(upd, "discard", lambda _p: discarded.set())
        dialog = dialog_factory(upd.WINDOWS_INSTALLER)
        dialog.btnUpdate.click()
        dialog.btnLater.click()
        assert dialog.result() == QDialog.Rejected and not dialog.isVisible()
        release.set()
        assert discarded.wait(5)
        qtbot.wait(50)
        assert dialog.prepared is None

    def test_skip(self, dialog_factory):
        dialog = dialog_factory(upd.WINDOWS_INSTALLER)
        dialog.btnSkip.click()
        assert dialog.skipped and dialog.prepared is None

    @pytest.mark.parametrize("without_asset", [True, False])
    def test_a_copy_that_cannot_update_opens_the_page(self, dialog_factory, monkeypatch, without_asset):
        opened = []
        monkeypatch.setattr(
            "dialogs.update_dialog.QDesktopServices.openUrl", lambda url: opened.append(url.toString()) or True
        )
        info = _info("a.zip", b"")
        if without_asset:
            info["asset_url"] = None
        dialog = dialog_factory(upd.WINDOWS_INSTALLER if without_asset else None, info)
        dialog.btnUpdate.click()
        assert opened == [info["page_url"]]
        assert dialog.prepared is None


@pytest.fixture
def window(main_window, monkeypatch):
    """The main window of a released build that finds version 9.9.9."""
    info = _info("a.zip", b"content")
    monkeypatch.setattr(upd, "is_packaged", lambda: True)
    monkeypatch.setattr(upd, "clean_up", lambda: None)
    monkeypatch.setattr(upd, "check_for_update", lambda _version: info)
    stored = {}
    monkeypatch.setattr(main_window.m_app.settings, "value", lambda key, default: stored.get(key, default))
    monkeypatch.setattr(main_window.m_app.settings, "setValue", stored.__setitem__)
    main_window.stored = stored
    main_window.offers = []
    return main_window


@pytest.fixture
def record_offers(window, monkeypatch):
    monkeypatch.setattr(window, "offer_update", lambda info: window.offers.append(info["version"]))
    return window


class TestAutomaticCheck:
    def test_offers_and_remembers_when_it_checked(self, qtbot, record_offers):
        window = record_offers
        window.start_automatic_update_check()
        qtbot.waitUntil(lambda: window.offers == ["9.9.9"], timeout=5000)
        assert not upd.is_check_due(window.stored["Update/LastCheck"])

    @pytest.mark.parametrize(
        "stored",
        [
            {"Update/CheckAutomatically": False},
            {"Update/LastCheck": datetime.datetime.now(datetime.UTC).isoformat()},
        ],
    )
    def test_no_check_when_off_or_already_done_today(self, record_offers, monkeypatch, stored):
        calls = []
        monkeypatch.setattr(upd, "check_for_update", calls.append)
        record_offers.stored.update(stored)
        record_offers.start_automatic_update_check()
        assert not getattr(record_offers, "_update_checking", False)
        assert calls == []

    def test_no_check_from_source(self, record_offers, monkeypatch):
        monkeypatch.setattr(upd, "is_packaged", lambda: False)
        record_offers.start_automatic_update_check()
        assert not getattr(record_offers, "_update_checking", False)

    def test_a_skipped_version_is_not_offered(self, qtbot, record_offers):
        record_offers.stored["Update/SkippedVersion"] = "9.9.9"
        record_offers.start_automatic_update_check()
        qtbot.waitUntil(lambda: getattr(record_offers, "_update_result", None) is not None, timeout=5000)
        qtbot.wait(50)
        assert record_offers.offers == []

    def test_offline_says_nothing_and_tries_again_next_time(self, qtbot, record_offers, monkeypatch):
        def offline(_version):
            raise OSError("offline")

        monkeypatch.setattr(upd, "check_for_update", offline)
        record_offers.start_automatic_update_check()
        qtbot.waitUntil(lambda: getattr(record_offers, "_update_result", None) is not None, timeout=5000)
        assert record_offers._update_result[0] == "error"
        assert record_offers.offers == []
        assert "Update/LastCheck" not in record_offers.stored

    def test_waits_for_an_open_dialog(self, qtbot, record_offers):
        modal = QDialog(record_offers)
        modal.setModal(True)
        modal.show()
        qtbot.waitUntil(lambda: QApplication.activeModalWidget() is modal, timeout=5000)
        record_offers._offer_update_when_idle(_info("a.zip", b""))
        assert record_offers.offers == []
        modal.close()
        qtbot.waitUntil(lambda: record_offers.offers == ["9.9.9"], timeout=5000)


class _FakeDialog:
    """Stands in for UpdateDialog with a given answer."""

    prepared, skipped = None, False

    def __init__(self, *_args):
        pass

    def exec_(self):
        pass

    def deleteLater(self):  # noqa: N802
        pass


class TestAcceptingTheUpdate:
    @pytest.fixture
    def accept(self, window, monkeypatch):
        prepared = upd.PreparedUpdate(upd.WINDOWS_INSTALLER, "x.exe")
        monkeypatch.setattr("Modan2.UpdateDialog", type("D", (_FakeDialog,), {"prepared": prepared}))
        window.installed, window.discarded = [], []
        monkeypatch.setattr(upd, "install", lambda p, arguments=(): window.installed.append((p, arguments)))
        monkeypatch.setattr(upd, "discard", window.discarded.append)
        monkeypatch.setattr("Modan2.gDatabase", type("Db", (), {"close": lambda self: None})())
        return prepared

    def test_closes_first_and_installs_after(self, window, accept):
        window.offer_update(_info("a.zip", b""))
        assert not window.isVisible()
        assert window.installed == []  # not while Modan2 is running
        window.install_pending_update(["--lang", "ko"])
        assert window.installed == [(accept, ["--lang", "ko"])]
        window.install_pending_update()
        assert len(window.installed) == 1

    def test_unsaved_edits_cancel(self, window, accept, monkeypatch):
        window.data_changed = True
        monkeypatch.setattr(QMessageBox, "warning", lambda *_a: QMessageBox.Cancel)
        window.offer_update(_info("a.zip", b""))
        assert window.isVisible()
        assert window.discarded == [accept]
        window.install_pending_update()
        assert window.installed == []
        window.data_changed = False

    def test_unsaved_edits_are_saved(self, window, accept, monkeypatch):
        saved = []
        window.data_changed = True
        monkeypatch.setattr(QMessageBox, "warning", lambda *_a: QMessageBox.Yes)
        monkeypatch.setattr(window.object_model, "save_object_info", lambda: saved.append(True))
        window.offer_update(_info("a.zip", b""))
        assert saved == [True]
        assert not window.isVisible()

    def test_a_window_that_stays_open_stops_the_update(self, qtbot, window, accept):
        class Stubborn(QDialog):
            def closeEvent(self, event):  # noqa: N802
                event.ignore()

        other = Stubborn()
        qtbot.addWidget(other, before_close_func=lambda w: w.hide())
        other.show()
        window.offer_update(_info("a.zip", b""))
        assert window.isVisible()
        assert window.discarded == [accept]
        other.hide()

    def test_a_failed_installation_is_reported(self, window, accept, monkeypatch):
        def fail(*_a):
            raise OSError("denied")

        shown = []
        monkeypatch.setattr(upd, "install", fail)
        monkeypatch.setattr(QMessageBox, "critical", lambda *a: shown.append(a[2]))
        window.offer_update(_info("a.zip", b""))
        window.install_pending_update()
        assert "denied" in shown[0]

    def test_a_disk_image_leaves_modan2_running(self, window, accept):
        accept.method = upd.DISK_IMAGE
        window.offer_update(_info("a.zip", b""))
        assert window.isVisible()
        assert window.installed == [(accept, ())]

    def test_skipping_is_remembered(self, window, monkeypatch):
        monkeypatch.setattr("Modan2.UpdateDialog", type("D", (_FakeDialog,), {"skipped": True}))
        window.offer_update(_info("a.zip", b""))
        assert window.stored["Update/SkippedVersion"] == "9.9.9"


class TestAboutBoxButton:
    @pytest.mark.parametrize("answer_before_opening", [True, False])
    def test_starts_the_update(self, qtbot, record_offers, monkeypatch, answer_before_opening):
        window = record_offers
        monkeypatch.setattr(upd, "install_method", lambda platform=None: upd.APPIMAGE)

        def wait_for_a_button(box):
            """conftest makes exec_ return at once; wait, but without showing
            the box. On Windows, showing a QMessageBox crashes under the
            "offscreen" platform CI uses: Qt asks for the native window handle
            without checking that the platform has any."""
            loop = QEventLoop()
            box.finished.connect(loop.quit)
            loop.exec_()

        monkeypatch.setattr(QMessageBox, "exec_", wait_for_a_button)
        if answer_before_opening:
            window._update_result = ("update", _info("a.zip", b""))

        def press():
            button = getattr(window, "_about_update_button", None)
            if button is None:
                QTimer.singleShot(20, press)
            else:
                button.click()

        QTimer.singleShot(0, press)
        window.on_action_about_triggered()
        assert window.offers == ["9.9.9"]

    def test_absent_where_modan2_cannot_update_itself(self, window, monkeypatch):
        monkeypatch.setattr(upd, "install_method", lambda platform=None: None)
        window._update_result = ("update", _info("a.zip", b""))
        box = window.build_about_message()
        window._add_update_button(box)
        assert len(box.buttons()) == 1
        assert box.escapeButton() is not None
        box.deleteLater()


class TestPreference:
    def test_is_shown_and_saved(self, qtbot, window):
        from dialogs import PreferencesDialog

        window.stored["Update/CheckAutomatically"] = False
        dialog = PreferencesDialog(window)
        qtbot.addWidget(dialog)
        assert not dialog.chkAutoUpdate.isChecked()
        dialog.chkAutoUpdate.setChecked(True)
        dialog.write_settings()
        assert window.stored["Update/CheckAutomatically"] is True

    def test_does_not_make_the_dialog_wider_under_a_wide_font(self, qtbot, window):
        """Windows CI has a font wide enough for a long text here to push the
        dialog past an 800px screen; letter spacing brings that about anywhere."""
        from dialogs import PreferencesDialog

        dialog = PreferencesDialog(window)
        qtbot.addWidget(dialog)
        font = dialog.font()
        font.setLetterSpacing(QFont.AbsoluteSpacing, 6)
        dialog.setFont(font)
        for widget in (dialog, *dialog.findChildren(QWidget)):
            widget.setFont(font)

        def form_width():
            dialog.main_layout.invalidate()
            return dialog.scroll_area.widget().minimumSizeHint().width()

        with_the_row = form_width()
        dialog.main_layout.takeRow(dialog.lblAutoUpdate)  # not removeRow, which deletes the widgets
        assert with_the_row == form_width()
