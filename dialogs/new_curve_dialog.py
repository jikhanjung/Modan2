"""Dialog asked when a new semi-landmark curve is traced."""

from PyQt5.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QSpinBox,
    QVBoxLayout,
)

import MdUtils as mu


class NewCurveDialog(QDialog):
    """How a new curve becomes semi-landmarks: how many, and along what line.

    Asked once per curve, when a trace grows the dataset's curve scheme. Both
    answers are dataset-wide and can be changed later in the object dialog's
    curve table:

    - the number of semi-landmarks on the curve, and
    - whether they are spaced along a polynomial fitted to the trace (with its
      degree) instead of along the trace itself.
    """

    def __init__(self, parent=None, n=10, fit_degree=None):
        """
        Args:
            parent: parent widget.
            n: initial semi-landmark count.
            fit_degree: initial polynomial degree, or None for no fit.
        """
        super().__init__(parent)
        self.setWindowTitle(self.tr("Semi-landmarks"))

        self.lblCount = QLabel(self.tr("Number of semi-landmarks on this curve:"))
        self.spnCount = QSpinBox()
        self.spnCount.setRange(2, 1000)
        self.spnCount.setValue(max(2, int(n)))

        self.cbxFit = QCheckBox(self.tr("Fit curve"))
        self.cbxFit.setToolTip(
            self.tr(
                "Fit a polynomial curve to the trace and place the semi-landmarks on it. "
                "The fitted curve keeps the trace's end points."
            )
        )
        self.lblDegree = QLabel(self.tr("Degree:"))
        self.spnDegree = QSpinBox()
        self.spnDegree.setRange(1, mu.CURVE_FIT_MAX_DEGREE)
        self.spnDegree.setValue(fit_degree if fit_degree is not None else mu.CURVE_FIT_DEFAULT_DEGREE)
        self.cbxFit.setChecked(fit_degree is not None)
        self.cbxFit.toggled.connect(self._update_degree_enabled)
        self._update_degree_enabled()

        count_row = QHBoxLayout()
        count_row.addWidget(self.lblCount)
        count_row.addWidget(self.spnCount)
        fit_row = QHBoxLayout()
        fit_row.addWidget(self.cbxFit)
        fit_row.addStretch(1)
        fit_row.addWidget(self.lblDegree)
        fit_row.addWidget(self.spnDegree)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(count_row)
        layout.addLayout(fit_row)
        layout.addWidget(buttons)

        # Typing a count and pressing Enter accepts, as the old count prompt did.
        self.spnCount.setFocus()
        self.spnCount.selectAll()

    def _update_degree_enabled(self):
        enabled = self.cbxFit.isChecked()
        self.lblDegree.setEnabled(enabled)
        self.spnDegree.setEnabled(enabled)

    def semi_landmark_count(self):
        """The chosen number of semi-landmarks."""
        return self.spnCount.value()

    def fit_degree(self):
        """The chosen polynomial degree, or None when the curve is not fitted."""
        return self.spnDegree.value() if self.cbxFit.isChecked() else None
