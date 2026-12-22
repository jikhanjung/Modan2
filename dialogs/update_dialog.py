"""Offers a newer release, and downloads it if the user accepts.

The dialog only prepares the update (:func:`MdUpdate.prepare_update`). Putting it
in place needs Modan2 to have closed, so that is left to the main window, which
finds the verified download in :attr:`UpdateDialog.prepared`.
"""

import logging
import threading

from PyQt5.QtCore import QObject, QStandardPaths, Qt, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout

import MdUpdate
from MdHelpers import guard_slot

logger = logging.getLogger(__name__)


class _DownloadSignals(QObject):
    """Carries the download's progress and outcome from its thread to the GUI."""

    # object rather than int: a C++ int stops at 2 GB.
    progress = pyqtSignal(object, object)
    done = pyqtSignal(object, object)  # PreparedUpdate or None, exception or None


class UpdateDialog(QDialog):
    """ "A new version is available": update now, later, or skip this version.

    After ``exec_()``, ``prepared`` holds the verified update if there is one to
    install, and ``skipped`` says whether the user never wants to be told about
    this version again.
    """

    def __init__(self, parent, info, current_version):
        super().__init__(parent)
        self.setWindowTitle(self.tr("Modan2 Update"))
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)
        self.info = info
        self.method = MdUpdate.install_method() if info["asset_url"] else None
        self.prepared = None
        self.skipped = False
        self._cancel = None  # threading.Event while downloading
        self._signals = None

        self.lblMessage = QLabel(
            "<b>"
            + self.tr("A new version is available: v{}").format(info["version"])
            + "</b><br>"
            # The running version comes from version.py, the other from a tag
            # that parsed as semver: neither can carry markup.
            + self.tr("You have v{}.").format(current_version)
            + f' <a href="{info["page_url"]}">'
            + self.tr("Release notes")
            + "</a>"
        )
        self.lblMessage.setTextFormat(Qt.RichText)
        self.lblMessage.setOpenExternalLinks(True)
        self.lblExplanation = QLabel(self._explanation())
        self.lblExplanation.setTextFormat(Qt.PlainText)
        self.lblExplanation.setWordWrap(True)
        self.progressBar = QProgressBar()
        self.progressBar.hide()

        self.btnUpdate = QPushButton(self.tr("Update Now") if self.method else self.tr("Open Download Page"))
        self.btnUpdate.setDefault(True)
        self.btnUpdate.clicked.connect(self.on_btnUpdate_clicked)
        self.btnLater = QPushButton(self.tr("Later"))
        self.btnLater.clicked.connect(self.reject)
        self.btnSkip = QPushButton(self.tr("Skip This Version"))
        self.btnSkip.clicked.connect(self.on_btnSkip_clicked)

        button_layout = QHBoxLayout()
        button_layout.addWidget(self.btnSkip)
        button_layout.addStretch()
        button_layout.addWidget(self.btnLater)
        button_layout.addWidget(self.btnUpdate)
        layout = QVBoxLayout()
        layout.addWidget(self.lblMessage)
        layout.addWidget(self.lblExplanation)
        layout.addWidget(self.progressBar)
        layout.addLayout(button_layout)
        self.setLayout(layout)
        self.setMinimumWidth(460)

    def _explanation(self):
        if self.method is None:
            return self.tr(
                "This copy of Modan2 cannot update itself. Download the new version from its page and install it."
            )
        if self.method == MdUpdate.DISK_IMAGE:
            text = self.tr("Modan2 will download the new version and open its disk image for you to install.")
        else:
            text = self.tr("Modan2 will download the new version, close, install it and start again.")
        if self.info["asset_size"]:
            text += " " + self.tr("Download size: {} MB.").format(round(self.info["asset_size"] / 1e6))
        return text

    @guard_slot("Failed to update")
    def on_btnUpdate_clicked(self, *_args):
        if self.method is None:
            QDesktopServices.openUrl(QUrl(self.info["page_url"]))
            self.accept()
            return
        self._start_download()

    def on_btnSkip_clicked(self):
        self.skipped = True
        self.reject()

    def _start_download(self):
        self.btnUpdate.setEnabled(False)
        self.btnSkip.hide()
        self.btnLater.setText(self.tr("Cancel"))
        self.lblExplanation.setText(self.tr("Downloading..."))
        self.progressBar.setRange(0, 0)
        self.progressBar.show()

        # A fresh pair per attempt, so nothing from an abandoned download can
        # reach this one.
        self._cancel = cancel = threading.Event()
        self._signals = signals = _DownloadSignals()
        signals.progress.connect(self._on_progress)
        signals.done.connect(self._on_done)
        info, method = self.info, self.method
        downloads_dir = QStandardPaths.writableLocation(QStandardPaths.DownloadLocation)

        def run():
            prepared, error = None, None
            try:
                prepared = MdUpdate.prepare_update(
                    info, method, downloads_dir, progress=signals.progress.emit, cancelled=cancel.is_set
                )
                if cancel.is_set():
                    # Cancelled during the last step; nobody will install it.
                    MdUpdate.discard(prepared)
                    return
            except MdUpdate.UpdateCancelled:
                return
            except Exception as e:  # any failure is shown in the dialog
                logger.warning("Update: download failed: %s", e)
                error = e
            signals.done.emit(prepared, error)

        # A daemon thread, for the same reasons as the update check's.
        threading.Thread(target=run, name="update-download", daemon=True).start()

    def _on_progress(self, received, total):
        if total and received >= total:
            # Verifying, unpacking and trying it out take a while longer.
            self.progressBar.setRange(0, 0)
            self.lblExplanation.setText(self.tr("Preparing to install..."))
        elif total:
            self.progressBar.setRange(0, 100)
            self.progressBar.setValue(min(100, int(received * 100 / total)))

    def _on_done(self, prepared, error):
        if self._cancel is None or self._cancel.is_set():
            MdUpdate.discard(prepared)
            return
        self._cancel = None
        if error is None:
            self.prepared = prepared
            self.accept()
            return
        self.progressBar.hide()
        self.lblExplanation.setText(
            self.tr("The update could not be installed. Your installed version is unchanged.") + f"\n\n{error}"
        )
        self.btnUpdate.setText(self.tr("Try Again"))
        self.btnUpdate.setEnabled(True)
        self.btnLater.setText(self.tr("Close"))
        self.btnSkip.show()

    def reject(self):
        """Later, Cancel, Escape and the title bar's X all end up here."""
        if self._cancel is not None:
            self._cancel.set()
        super().reject()
