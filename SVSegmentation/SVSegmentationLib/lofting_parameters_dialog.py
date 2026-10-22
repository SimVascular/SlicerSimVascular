import qt

import slicer


class LoftingParametersDialog(qt.QDialog):
    """Dialog for editing lofting parameters, either a contour group's own or the uniform ones
    SVModeling applies to every group. Parameters go in and come out as strings keyed by
    LOFTING_PARAMETER_DEFAULTS name, as stored on a contour group."""

    def __init__(self, parameters: dict[str, str], parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.setWindowTitle("Lofting Parameters")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        # Input widget for each parameter, keyed by parameter name.
        self._widgets = {}
        self.setup()
        self._setParameters(parameters)

    def setup(self) -> None:
        methodLayout = qt.QFormLayout()
        methodCombo = qt.QComboBox()
        methodCombo.addItems(["nurbs", "spline"])
        methodLayout.addRow("Lofting method:", methodCombo)
        self._widgets["method"] = methodCombo

        nurbsPage = qt.QWidget()
        nurbsLayout = qt.QVBoxLayout(nurbsPage)
        for prefix, title in (("u", "Longitudinal Direction"), ("v", "Circumferential Direction")):
            groupBox = qt.QGroupBox(title)
            formLayout = qt.QFormLayout(groupBox)
            degreeSpinBox = qt.QSpinBox()
            degreeSpinBox.setRange(1, 99)
            formLayout.addRow("Degree:", degreeSpinBox)
            knotCombo = qt.QComboBox()
            knotCombo.addItems(["equal", "average", "derivative"])
            formLayout.addRow("Knot span type:", knotCombo)
            parametricCombo = qt.QComboBox()
            parametricCombo.addItems(["equal", "chord", "centripetal"])
            formLayout.addRow("Parametric span type:", parametricCombo)
            nurbsLayout.addWidget(groupBox)
            self._widgets[f"{prefix}_degree"] = degreeSpinBox
            self._widgets[f"{prefix}_knot_type"] = knotCombo
            self._widgets[f"{prefix}_parametric_type"] = parametricCombo

        splinePage = qt.QWidget()
        splineLayout = qt.QFormLayout(splinePage)
        samplingSpinBox = qt.QSpinBox()
        samplingSpinBox.setRange(0, 199)
        splineLayout.addRow("Sampling:", samplingSpinBox)
        samplePerSegSpinBox = qt.QSpinBox()
        splineLayout.addRow("Number of points per segment:", samplePerSegSpinBox)
        useLinearSampleCheckBox = qt.QCheckBox("Linear sample along length, factor:")
        linearMultiplierSpinBox = qt.QSpinBox()
        splineLayout.addRow(useLinearSampleCheckBox, linearMultiplierSpinBox)
        useFFTCheckBox = qt.QCheckBox("Use FFT, number of modes:")
        numModesSpinBox = qt.QSpinBox()
        splineLayout.addRow(useFFTCheckBox, numModesSpinBox)
        # sv.geometry.loft does not smooth with an FFT. The values are shown and kept as stored.
        for widget in (useFFTCheckBox, numModesSpinBox):
            widget.enabled = False
            widget.toolTip = "Not used by lofting."
        self._widgets.update({
            "sampling": samplingSpinBox,
            "sample_per_seg": samplePerSegSpinBox,
            "use_linear_sample": useLinearSampleCheckBox,
            "linear_multiplier": linearMultiplierSpinBox,
            "use_fft": useFFTCheckBox,
            "num_modes": numModesSpinBox,
        })

        # Page order matches methodCombo's item order, so the combo index selects the page.
        stackedWidget = qt.QStackedWidget()
        stackedWidget.addWidget(nurbsPage)
        stackedWidget.addWidget(splinePage)
        methodCombo.currentIndexChanged.connect(stackedWidget.setCurrentIndex)

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        buttonBox.accepted.connect(self.accept)
        buttonBox.rejected.connect(self.reject)

        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(methodLayout)
        mainLayout.addWidget(stackedWidget)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)

    def _setParameters(self, parameters: dict[str, str]) -> None:
        for name, widget in self._widgets.items():
            value = parameters[name]
            if isinstance(widget, qt.QComboBox):
                widget.setCurrentText(value)
            elif isinstance(widget, qt.QCheckBox):
                widget.checked = value == "1"
            else:
                widget.value = int(value)

    def _parameters(self) -> dict[str, str]:
        parameters = {}
        for name, widget in self._widgets.items():
            if isinstance(widget, qt.QComboBox):
                parameters[name] = widget.currentText
            elif isinstance(widget, qt.QCheckBox):
                parameters[name] = "1" if widget.checked else "0"
            else:
                parameters[name] = str(widget.value)
        return parameters

    def customexec_(self) -> tuple:
        """Returns (returncode, parameters)."""
        returncode = self.exec_()
        return (returncode, self._parameters())
