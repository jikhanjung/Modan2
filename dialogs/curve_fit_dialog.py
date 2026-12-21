"""Dialog for a traced curve's polynomial fit: try degrees, see the equation."""

from PyQt5.QtGui import QFontDatabase
from PyQt5.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

import MdUtils as mu


class CurveFitDialog(QDialog):
    """Change a curve's fit and see the fitted curve's equation.

    Every change is reported through ``on_change(degree)`` at once (None means
    no fit), so the caller can redraw the curve while the user tries degrees.
    The dialog does not undo anything itself: on Cancel the caller restores
    what the curve had before.

    The equation is written for this object's trace: x(t) and y(t) as
    polynomials in t, which runs along the trace by length from 0 at its start
    to 1 at its end.
    """

    def __init__(self, parent, title, raw_points, fit_degree, on_change=None):
        """
        Args:
            parent: parent widget.
            title: window title naming the curve.
            raw_points: this object's trace of the curve, or None if untraced.
            fit_degree: the curve's current degree, or None for no fit.
            on_change: called with the new degree (or None) after each change.
        """
        super().__init__(parent)
        self.setWindowTitle(title)
        self.raw_points = raw_points if raw_points and len(raw_points) >= 2 else None
        self.on_change = on_change

        self.cbxFit = QCheckBox(self.tr("Fit curve"))
        self.lblDegree = QLabel(self.tr("Degree:"))
        self.spnDegree = QSpinBox()
        self.spnDegree.setRange(1, max(mu.CURVE_FIT_MAX_DEGREE, fit_degree or 1))
        self.spnDegree.setValue(fit_degree if fit_degree is not None else mu.CURVE_FIT_DEFAULT_DEGREE)
        self.cbxFit.setChecked(fit_degree is not None)

        self.edtEquation = QPlainTextEdit()
        self.edtEquation.setReadOnly(True)
        self.edtEquation.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.edtEquation.setMinimumSize(560, 260)

        self.btnCopy = QPushButton(self.tr("Copy"))
        self.btnCopy.clicked.connect(self.copy_to_clipboard)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        fit_row = QHBoxLayout()
        fit_row.addWidget(self.cbxFit)
        fit_row.addStretch(1)
        fit_row.addWidget(self.lblDegree)
        fit_row.addWidget(self.spnDegree)
        button_row = QHBoxLayout()
        button_row.addWidget(self.btnCopy)
        button_row.addStretch(1)
        button_row.addWidget(buttons)

        layout = QVBoxLayout(self)
        layout.addLayout(fit_row)
        layout.addWidget(self.edtEquation)
        layout.addLayout(button_row)

        self._update_view()
        # Connected after the initial state is set, so opening reports nothing.
        self.cbxFit.toggled.connect(self._changed)
        self.spnDegree.valueChanged.connect(self._changed)

    def fit_degree(self):
        """The chosen polynomial degree, or None when the curve is not fitted."""
        return self.spnDegree.value() if self.cbxFit.isChecked() else None

    def _changed(self, *_args):
        self._update_view()
        if self.on_change is not None:
            self.on_change(self.fit_degree())

    def _update_view(self):
        enabled = self.cbxFit.isChecked()
        self.lblDegree.setEnabled(enabled)
        self.spnDegree.setEnabled(enabled)
        self.edtEquation.setPlainText(self.equation_text())
        self.btnCopy.setEnabled(enabled and self.raw_points is not None)

    def equation_text(self):
        """The text shown: the equations, what t and the coordinates are, and
        a tab-separated coefficient table for pasting elsewhere."""
        degree = self.fit_degree()
        if degree is None:
            return self.tr("Not fitted: the semi-landmarks are spaced along the trace itself.")
        if self.raw_points is None:
            return self.tr(
                "This object has not traced this curve, so there is no equation to show. "
                "The fit applies to every object in the dataset."
            )
        coefficients = mu.polynomial_fit_coefficients(self.raw_points, degree)
        axes = ["x", "y", "z"][: coefficients.shape[1]]
        lines = [f"{axis}(t) = {mu.format_polynomial(coefficients[:, j])}" for j, axis in enumerate(axes)]
        lines += [
            "",
            self.tr("Polynomial of degree {}, fitted to this object's trace.").format(degree),
            self.tr("t runs along the trace by length: 0 at its start, 1 at its end."),
            self.tr("The curve passes through both ends of the trace."),
            self.tr("Coordinates are those of the landmark table."),
            "",
            "\t".join([self.tr("power")] + axes),
        ]
        lines += ["\t".join([str(i)] + [f"{c:.12g}" for c in row]) for i, row in enumerate(coefficients)]
        return "\n".join(lines)

    def copy_to_clipboard(self):
        QApplication.clipboard().setText(self.edtEquation.toPlainText())
