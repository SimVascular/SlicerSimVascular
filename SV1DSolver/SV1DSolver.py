import glob
import importlib
import importlib.util
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import types
from pathlib import Path
from typing import Annotated

import qt
import numpy as np
import vtk
from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.parameterNodeWrapper import (
    parameterNodeWrapper,
    Choice,
    WithinRange,
)

from slicer import vtkMRMLScriptedModuleNode

from SVModelingLib.models import faceColorTable, getModelFaceSettings

from SVHomeLib.utils import ras_to_lps_matrix
from SV1DSolverLib.legacy_romsimjob_io import read_legacy_job_file, write_legacy_job_file
# svromsetup and svmeshcomplete are SimVascular ROM Simulation's and SimVascular Mesh Prep's, installed beside this
# module. sv_rom_extract_results is copied from SimVascular (the changes are listed in the README), and results_1d,
# which calls it, is kept here so that svromsetup still needs only VTK and numpy.
from svromsetup import boundary_conditions as bcs
from svromsetup import case
from SV1DSolverLib import results_1d as solverResults

# svOneDSolver's input file, written in the job's simulation folder.
SOLVER_INPUT_NAME = "solver_1d.in"
SVROMUTILS_REQUIREMENT = "svromutils==0.1.2"
PWLF_REQUIREMENT = "pwlf==2.7.0"  # For adaptive meshing
# Where svOneDSolver is installed from, and the QSettings key of a solver path the user gives.
INSTALLERS_URL = "https://simtk.org/frs/?group_id=188"
SOLVER_PATH_SETTING = "SV1DSolver/SolverPath"


#
# SV1DSolver
#


class SV1DSolver(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SV1DSolver")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular-Kitware")]
        self.parent.dependencies = ["SVHome", "SVModeling", "SVMeshing"]
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Sets up, runs and reads back a 1D reduced-order blood flow simulation of an SVModeling model.
<ul>
<li><b>Job</b>: a simulation of one model, in the project's ROMSimulations folder, holding its settings.</li>
<li><b>Inputs</b>: the model's inlet cap, and centerlines from the inlet to the other caps.</li>
<li><b>Boundary conditions</b>: an inflow at the inlet and an RCR or resistance at each outlet.</li>
<li><b>Simulation files</b>: the 1D mesh and solver input, written with svromutils.</li>
<li><b>Run</b>: svOneDSolver, installed from the
<a href="{url}">SimVascular installers</a>.</li>
<li><b>Convert results</b>: flow and pressure mapped onto the centerlines.</li>
</ul>
""").format(url=INSTALLERS_URL)
        self.parent.acknowledgementText = _("""
1D simulation is provided by SimVascular (https://simvascular.github.io): svOneDSolver
(https://github.com/SimVascular/svOneDSolver) and svReducedOrderModelingUtils
(https://github.com/SimVascular/svReducedOrderModelingUtils).
""")


#
# SV1DSolverParameterNode
#


@parameterNodeWrapper
class SV1DSolverParameterNode:
    """The panel's state: the selected job and its simulation settings, which are copied to and from the
    job (see SV1DSolverLogic.get_job_parameters). Lengths are in the model's units, mm or cm."""

    job: vtkMRMLScriptedModuleNode
    units: Annotated[str, Choice(["mm", "cm"])] = "mm"
    elementSize: float = 0.01
    numberOfSegments: float = 1
    adaptiveMeshing: bool = False
    density: float = 1.06
    viscosity: float = 0.04
    materialModel: Annotated[str, Choice(["Linear", "Olufsen"])] = "Linear"
    ehR: float = 1.0e7
    olufsenK1: float = 0.0
    olufsenK2: float = -22.5267
    olufsenK3: float = 1.0e7
    olufsenExponent: float = 1.0
    pressure: float = 0.0
    numTimeSteps: float = 1000
    timeStepSize: float = 0.001
    numTimeStepsSavingData: float = 20


class CreateJobDialog(qt.QDialog):
    """Dialog for creating a ROM simulation job: prompts for its name and one of the project's models. A
    name in existingNames, the names already in the ROMSimulations folder, is refused while the dialog
    stays open."""

    def __init__(self, existingNames: set[str], projectID: str, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.existingNames = existingNames
        self.setWindowTitle("Create ROM Simulation Job")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        self.setup(projectID)

    def setup(self, projectID: str) -> None:
        formLayout = qt.QFormLayout()
        self.nameLineEdit = qt.QLineEdit()
        formLayout.addRow("Job Name:", self.nameLineEdit)
        self.modelComboBox = slicer.qMRMLNodeComboBox()
        self.modelComboBox.nodeTypes = ["vtkMRMLModelNode"]
        self.modelComboBox.showChildNodeTypes = False
        self.modelComboBox.addEnabled = False
        self.modelComboBox.removeEnabled = False
        self.modelComboBox.addAttribute("vtkMRMLModelNode", "SVModeling", projectID)
        self.modelComboBox.setMRMLScene(slicer.mrmlScene)
        formLayout.addRow("Model:", self.modelComboBox)

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        buttonBox.accepted.connect(self.validateInputs)
        buttonBox.rejected.connect(self.reject)

        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)

    def validateInputs(self) -> None:
        name = self.nameLineEdit.text.strip()
        if not name:
            slicer.util.warningDisplay("Please enter a job name.", windowTitle="Invalid Name")
            return
        if name in self.existingNames:
            slicer.util.warningDisplay(f"'{name}' already exists. Please use a different name.", windowTitle="Invalid Name")
            return
        if self.modelComboBox.currentNode() is None:
            slicer.util.warningDisplay("Please select a model.", windowTitle="No Model")
            return
        self.accept()

    def customexec_(self) -> tuple:
        """Returns (returncode, name, model node)."""
        returncode = self.exec_()
        return (returncode, self.nameLineEdit.text.strip(), self.modelComboBox.currentNode())


class CapBoundaryConditionDialog(qt.QDialog):
    """Dialog for setting one cap's boundary condition: an inflow typed as a steady Q or as a time/flow
    table, which a file can fill; an RCR or resistance typed one value to a box; or a coronary typed so
    with its intramyocardial pressure loaded from a file. Values are cgs."""

    def __init__(self, capName: str, condition, defaultKind: str, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.setWindowTitle("Set Inlet/Outlet BCs")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        # The waveform as read from its file, before any flip.
        self._waveform = None
        if isinstance(condition, bcs.Inflow):
            self._waveform = condition.flipped() if condition.negated else condition
        # A coronary's intramyocardial pressure as read from its file: (time, pressure, file name).
        self._pressure = None
        if isinstance(condition, bcs.Coronary):
            self._pressure = (condition.time, condition.pressure, condition.source)
        self.condition = None
        self.setup(capName, condition, condition.kind if condition else defaultKind)

    def setup(self, capName: str, condition, kind: str) -> None:
        formLayout = qt.QFormLayout()
        formLayout.addRow("Face Name:", qt.QLabel(capName))
        self.kindComboBox = qt.QComboBox()
        self.kindComboBox.addItems(list(bcs.KINDS))
        formLayout.addRow("BC Type:", self.kindComboBox)

        self.stackedWidget = qt.QStackedWidget()

        inflowPage = qt.QWidget()
        inflowLayout = qt.QVBoxLayout(inflowPage)
        inflowLayout.setContentsMargins(0, 0, 0, 0)
        self.steadyRadioButton = qt.QRadioButton("Steady")
        self.waveformRadioButton = qt.QRadioButton("Waveform")
        radioLayout = qt.QHBoxLayout()
        radioLayout.addWidget(self.steadyRadioButton)
        radioLayout.addWidget(self.waveformRadioButton)
        radioLayout.addStretch(1)
        inflowLayout.addLayout(radioLayout)

        steadyWidget = qt.QWidget()
        steadyLayout = qt.QFormLayout(steadyWidget)
        qLineEdit = qt.QLineEdit(bcs.fields_of(condition)[0] if isinstance(condition, bcs.Inflow) else "")
        qLineEdit.toolTip = "Constant flow, mL/s."
        steadyLayout.addRow("Q:", qLineEdit)
        self.valueLineEdits = {bcs.INFLOW: [qLineEdit]}
        inflowLayout.addWidget(steadyWidget)

        waveformWidget = qt.QWidget()
        waveformLayout = qt.QVBoxLayout(waveformWidget)
        fileLayout = qt.QHBoxLayout()
        self.flowFileLabel = qt.QLabel(self._waveform.source if self._waveform else "")
        browseButton = qt.QToolButton()
        browseButton.text = "..."
        browseButton.toolTip = "Load the waveform from a .flow file."
        browseButton.clicked.connect(self.onLoadFlowFile)
        fileLayout.addWidget(qt.QLabel("From file:"))
        fileLayout.addWidget(self.flowFileLabel, 1)
        fileLayout.addWidget(browseButton)
        waveformLayout.addLayout(fileLayout)
        self.flowTable = qt.QTableWidget(0, 2)
        self.flowTable.setHorizontalHeaderLabels(["Time (s)", "Flow (mL/s)"])
        self.flowTable.horizontalHeader().setSectionResizeMode(qt.QHeaderView.Stretch)
        self.flowTable.verticalHeader().hide()
        waveformLayout.addWidget(self.flowTable)
        rowButtonLayout = qt.QHBoxLayout()
        addRowButton = qt.QPushButton("Add row")
        addRowButton.clicked.connect(lambda: self.flowTable.insertRow(self.flowTable.rowCount))
        removeRowButton = qt.QPushButton("Remove row")
        removeRowButton.clicked.connect(self.onRemoveFlowRow)
        rowButtonLayout.addWidget(addRowButton)
        rowButtonLayout.addWidget(removeRowButton)
        rowButtonLayout.addStretch(1)
        waveformLayout.addLayout(rowButtonLayout)
        
        self.flipCheckBox = qt.QCheckBox("Flip sign")
        self.flipCheckBox.toolTip = "Use the flows multiplied by -1, for a waveform written with inflow negative."
        self.flipCheckBox.checked = isinstance(condition, bcs.Inflow) and condition.negated
        waveformLayout.addWidget(self.flipCheckBox)
        self.flipWarningLabel = qt.QLabel("Flip sign set: the waveform's mean flow is negative.")
        self.flipWarningLabel.setStyleSheet("color: red")
        self.flipWarningLabel.visible = False
        self.flipCheckBox.toggled.connect(lambda: self.flipWarningLabel.setVisible(False))
        waveformLayout.addWidget(self.flipWarningLabel)
        inflowLayout.addWidget(waveformWidget)
        self.stackedWidget.addWidget(inflowPage)

        self.steadyRadioButton.toggled.connect(steadyWidget.setVisible)
        self.waveformRadioButton.toggled.connect(waveformWidget.setVisible)
        # A steady flow typed as Q opens on Steady; a loaded or typed waveform on Waveform.
        isWaveform = isinstance(condition, bcs.Inflow) and not (condition.is_steady and not condition.source)
        self.waveformRadioButton.checked = isWaveform
        self.steadyRadioButton.checked = not isWaveform
        steadyWidget.visible = not isWaveform
        waveformWidget.visible = isWaveform
        if self._waveform:
            self._fillFlowTable(self._waveform)

        for outletKind in (bcs.RCR_KIND, bcs.RESISTANCE_KIND, bcs.CORONARY_KIND):
            page = qt.QWidget()
            pageLayout = qt.QFormLayout(page)
            fields = bcs.fields_of(condition) if condition is not None and condition.kind == outletKind else []
            self.valueLineEdits[outletKind] = []
            for index, name in enumerate(bcs.VALUE_ORDER[outletKind]):
                lineEdit = qt.QLineEdit(fields[index] if index < len(fields) else "")
                pageLayout.addRow(f"{name}:", lineEdit)
                self.valueLineEdits[outletKind].append(lineEdit)
            self.stackedWidget.addWidget(page)
        coronaryLayout = self.stackedWidget.widget(bcs.KINDS.index(bcs.CORONARY_KIND)).layout()
        pressureLayout = qt.QHBoxLayout()
        self.pressureFileLabel = qt.QLabel(self._pressure[2] if self._pressure else "")
        pressureButton = qt.QToolButton()
        pressureButton.text = "..."
        pressureButton.clicked.connect(self.onLoadPressureFile)
        pressureLayout.addWidget(self.pressureFileLabel, 1)
        pressureLayout.addWidget(pressureButton)
        coronaryLayout.addRow("Pim (from file):", pressureLayout)
        periodLineEdit, scalingLineEdit = self.valueLineEdits[bcs.CORONARY_KIND][-2:]
        periodLineEdit.toolTip = "Spreads the pressure over this period. Empty keeps the file's."
        scalingLineEdit.toolTip = "Multiplies the pressure. Empty is 1."

        self.kindComboBox.currentIndexChanged.connect(self.stackedWidget.setCurrentIndex)
        self.kindComboBox.currentIndex = bcs.KINDS.index(kind)
        self.stackedWidget.currentIndex = self.kindComboBox.currentIndex

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        buttonBox.accepted.connect(self.validateInputs)
        buttonBox.rejected.connect(self.reject)

        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(self.stackedWidget)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)

    def onLoadFlowFile(self) -> None:
        """Reads the inflow waveform from a .flow file."""
        path = qt.QFileDialog.getOpenFileName(self, "Load Flow Rate", "", "Flow files (*.flow *.dat *.txt);;All files (*)")
        if not path:
            return
        try:
            self._waveform = bcs.read_flow_file(path)
        except (bcs.BoundaryConditionError, OSError) as error:
            slicer.util.warningDisplay(str(error), windowTitle="Flow File Error")
            return
        self.flowFileLabel.text = self._waveform.source
        self._fillFlowTable(self._waveform)
        # A negative mean is a waveform written with inflow negative, as for the 3D solver.
        _inflow, negative = bcs.as_inflow(self._waveform)
        self.flipCheckBox.checked = negative
        self.flipWarningLabel.visible = negative

    def onRemoveFlowRow(self) -> None:
        """Removes the current row of the waveform table, or its last row."""
        row = self.flowTable.currentRow()
        self.flowTable.removeRow(row if row >= 0 else self.flowTable.rowCount - 1)

    def _fillFlowTable(self, waveform) -> None:
        self.flowTable.rowCount = len(waveform.time)
        for row, values in enumerate(zip(waveform.time, waveform.flow)):
            for column, value in enumerate(values):
                self.flowTable.setItem(row, column, qt.QTableWidgetItem(str(value)))

    def onLoadPressureFile(self) -> None:
        """Reads a coronary's intramyocardial pressure from a file of time / pressure pairs."""
        path = qt.QFileDialog.getOpenFileName(self, "Load Intramyocardial Pressure", "", "Pressure files (*.dat *.txt);;All files (*)")
        if not path:
            return
        try:
            # Read as a waveform, whose checks (two points at least, times from 0, increasing) hold for it too.
            waveform = bcs.read_flow_file(path)
        except (bcs.BoundaryConditionError, OSError) as error:
            slicer.util.warningDisplay(str(error), windowTitle="Pressure File Error")
            return
        self._pressure = (waveform.time, waveform.flow, waveform.source)
        self.pressureFileLabel.text = waveform.source

    def validateInputs(self) -> None:
        kind = self.kindComboBox.currentText
        if kind == bcs.INFLOW and self.waveformRadioButton.checked:
            times, flows = [], []
            for row in range(self.flowTable.rowCount):
                cells = [self.flowTable.item(row, column) for column in range(2)]
                try:
                    time, flow = (float(cell.text() if cell else "") for cell in cells)
                except ValueError:
                    slicer.util.warningDisplay(f"Row {row + 1}: please enter a time and a flow.", windowTitle="Invalid Value")
                    return
                times.append(time)
                flows.append(flow)
            # The file name is kept only while the table still holds the file's numbers.
            waveform = self._waveform
            source = waveform.source if waveform and (tuple(times), tuple(flows)) == (waveform.time, waveform.flow) else ""
            try:
                inflow = bcs.Inflow(tuple(times), tuple(flows), source)
            except bcs.BoundaryConditionError as error:
                slicer.util.warningDisplay(str(error), windowTitle="Invalid Value")
                return
            self.condition = inflow.flipped() if self.flipCheckBox.checked else inflow
        else:
            if kind == bcs.CORONARY_KIND and self._pressure is None:
                slicer.util.warningDisplay("Please load an intramyocardial pressure file.", windowTitle="No Pressure File")
                return
            fields = [lineEdit.text for lineEdit in self.valueLineEdits[kind]]
            try:
                self.condition = bcs.from_fields(kind, fields, pressure=self._pressure)
            except bcs.BoundaryConditionError as error:
                slicer.util.warningDisplay(str(error), windowTitle="Invalid Value")
                return
            if self.condition is None:
                missing = ", ".join(bcs.missing_fields(kind, fields))
                slicer.util.warningDisplay(f"Please enter {missing}.", windowTitle="Missing Value")
                return
        self.accept()

    def customexec_(self) -> tuple:
        """Returns (returncode, condition)."""
        returncode = self.exec_()
        return (returncode, self.condition)


#
# SV1DSolverWidget
#


class SV1DSolverWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    """Uses ScriptedLoadableModuleWidget base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent=None) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)  # needed for parameter node observation
        self.logic = None
        self._parameterNode = None
        self._parameterNodeGuiTag = None
        self._observedJobNode = None
        # The svOneDSolver process while a run is going, else None.
        self._process = None

    def setup(self) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.setup(self)

        # Load widget from .ui file (created by Qt Designer).
        # Additional widgets can be instantiated manually and added to self.layout.
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SV1DSolver.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)

        # Set scene in MRML widgets. Make sure that in Qt designer the top-level qMRMLWidget's
        # "mrmlSceneChanged(vtkMRMLScene*)" signal in is connected to each MRML widget's.
        # "setMRMLScene(vtkMRMLScene*)" slot.
        uiWidget.setMRMLScene(slicer.mrmlScene)

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SV1DSolverLogic()

        # Connections

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)
        self.addObserver(
            slicer.mrmlScene.GetSubjectHierarchyNode(),
            slicer.vtkMRMLSubjectHierarchyNode.SubjectHierarchyItemModifiedEvent,
            self.onSubjectHierarchyItemModified,
        )

        # Buttons

        # Shows "Select a Job" rather than the node class's name when no job is selected.
        self.ui.jobMRMLNodeComboBox.setNodeTypeLabel("Job", "vtkMRMLScriptedModuleNode")
        self.ui.newJobPushButton.clicked.connect(self.onNewJob)
        self.ui.materialModelComboBox.currentTextChanged.connect(self._updateMaterialModelFields)
        self.ui.inletCapComboBox.currentIndexChanged.connect(self.onInletCapChanged)
        self.ui.capBCTableWidget.cellDoubleClicked.connect(self.onCapBoundaryConditionDoubleClicked)
        self.ui.capBCTableWidget.currentCellChanged.connect(self.onCapBoundaryConditionRowChanged)
        self.ui.setCapBCPushButton.clicked.connect(self.onSetCapBoundaryCondition)
        self.ui.calculateCenterlinesPushButton.clicked.connect(self.onCalculateCenterlines)
        self.ui.createFilesforSimPushButton.clicked.connect(self.onCreateFiles)
        self.ui.solverPathLineEdit.currentPath = str(qt.QSettings().value(SOLVER_PATH_SETTING, "") or "")
        self.ui.solverPathLineEdit.currentPathChanged.connect(self.onSolverPathChanged)
        self.ui.runSimPushButton.clicked.connect(self.onRunSimulation)
        self.ui.convertPushButton.clicked.connect(self.onConvertResults)
        self.ui.numberOfSegmentsDoubleSpinBox.valueChanged.connect(self._updateAdaptiveMeshingCheckBox)
        self._updateSolverStatus()

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()
        self._updateMaterialModelFields(self.ui.materialModelComboBox.currentText)
        self._updateAdaptiveMeshingCheckBox(self.ui.numberOfSegmentsDoubleSpinBox.value)

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self.removeObservers()
        if self._process is not None:
            self._process.kill()

    def enter(self) -> None:
        """Called each time the user opens this module."""
        # Make sure parameter node exists and observed
        self.initializeParameterNode()

    def exit(self) -> None:
        """Called each time the user opens a different module."""
        # Do not react to parameter node changes (GUI will be updated when the user enters into the module)
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
        # Parameter node will be reset, do not use it anymore
        self.setParameterNode(None)

    def onSubjectHierarchyItemModified(self, caller, event) -> None:
        """Names each job node after its folder, so the job selector shows a renamed folder's name."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        for jobNode in slicer.util.getNodesByClass("vtkMRMLScriptedModuleNode"):
            # A job being created has no item yet.
            if jobNode.GetAttribute("SV1DSolverJob") is None or not shNode.GetItemByDataNode(jobNode):
                continue
            name = self.logic.get_job_name(jobNode)
            if name and jobNode.GetName() != name:
                jobNode.SetName(name)

    def onSceneEndClose(self, caller, event) -> None:
        """Called just after the scene is closed."""
        # If this module is shown while the scene is closed then recreate a new parameter node immediately
        if self.parent.isEntered:
            self.initializeParameterNode()

    def initializeParameterNode(self) -> None:
        """Ensure parameter node exists and observed, and the job selector follows SVHome's
        active project."""
        # Parameter node stores all user choices in parameter values, node selections, etc.
        # so that when the scene is saved and reloaded, these settings are restored.

        self.setParameterNode(self.logic.getParameterNode())

        svHomeParameterNode = slicer.util.getModuleLogic("SVHome").getParameterNode()
        self.removeObservers(self.onSVHomeParameterNodeModified)
        self.addObserver(svHomeParameterNode, vtk.vtkCommand.ModifiedEvent, self.onSVHomeParameterNodeModified)
        self.onSVHomeParameterNodeModified()

    def setParameterNode(self, inputParameterNode: SV1DSolverParameterNode | None) -> None:
        """
        Set and observe parameter node.
        Observation is needed because when the parameter node is changed then the GUI must be updated immediately.
        """

        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self._parameterNode = inputParameterNode
        if self._parameterNode:
            # Note: in the .ui file, a Qt dynamic property called "SlicerParameterName" is set on each
            # ui element that needs connection.
            self._parameterNodeGuiTag = self._parameterNode.connectGui(self.ui)
            self.addObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self._onParameterNodeModified()

    @staticmethod
    def _activeProjectID() -> str:
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        return shNode.GetItemAttribute(projectItemID, "SVProjectID") if projectItemID else ""

    def onSVHomeParameterNodeModified(self, caller=None, event=None) -> None:
        """Limits the job and mesh selectors to the active project's, selecting the first job if none is."""
        self.ui.projectResultsToMeshMRMLNodeComboBox.addAttribute("vtkMRMLModelNode", "SVMesh", self._activeProjectID())
        comboBox = self.ui.jobMRMLNodeComboBox
        comboBox.addAttribute("vtkMRMLScriptedModuleNode", "SV1DSolverJob", self._activeProjectID())
        if comboBox.currentNode() is None and comboBox.nodeCount():
            comboBox.setCurrentNode(comboBox.nodeFromIndex(0))

    def _onParameterNodeModified(self, caller=None, event=None) -> None:
        """Loads the panel from a newly selected job, or saves the panel's settings to the selected job."""
        jobNode = self._parameterNode.job if self._parameterNode else None
        if jobNode is not self._observedJobNode:
            self._observedJobNode = jobNode
            self.removeObservers(self.onJobsModelNodeChanged)
            modelNode = self.logic.get_job_model(jobNode) if jobNode else None
            if modelNode:
                # Face types are on the model, face names in its face color table.
                for node in (modelNode, faceColorTable(modelNode)):
                    if node:
                        self.addObserver(node, vtk.vtkCommand.ModifiedEvent, self.onJobsModelNodeChanged)
            self.onJobsModelNodeChanged()
            self._updateCenterlinesStatus()
            # The run's own folder, both to read the results from and to write the converted results to.
            simulationDirectory = (self.logic.get_simulation_directory(jobNode) or "") if jobNode else ""
            self.ui.resultsDirPathLineEdit.currentPath = simulationDirectory
            self.ui.convertDirPathLineEdit.currentPath = simulationDirectory
            if jobNode:
                self._restoreJobParameters(jobNode)
            self._updateTimeRange(resetStop=True)
        elif jobNode:
            p = self._parameterNode
            self.logic.set_job_parameters(
                jobNode, {name: getattr(p, name) for name in SV1DSolverParameterNode.allParameters if name != "job"}
            )
            self._updateTimeRange(resetStop=False)

    def onJobsModelNodeChanged(self, caller=None, event=None) -> None:
        """Shows the selected job's model name and caps."""
        modelNode = self.logic.get_job_model(self._observedJobNode) if self._observedJobNode else None
        self.ui.modelNameLabel.text = modelNode.GetName() if modelNode else ""
        self._populateInletCapComboBox()
        self._populateBoundaryConditionTable()

    def _updateTimeRange(self, resetStop: bool) -> None:
        """Limits the results' start and stop times to the simulated time, with stop at its end when resetStop
        is set or it was there already."""
        if self._parameterNode is None:
            return
        end = self._parameterNode.numTimeSteps * self._parameterNode.timeStepSize
        stopSpinBox = self.ui.stopTimeDoubleSpinBox
        atEnd = resetStop or stopSpinBox.value >= stopSpinBox.maximum
        for spinBox in (self.ui.startTimeDoubleSpinBox, stopSpinBox):
            spinBox.decimals = 4
            spinBox.maximum = end
        if atEnd:
            stopSpinBox.value = end

    def _restoreJobParameters(self, jobNode) -> None:
        """Sets the panel's settings to the job's, or to the defaults for those the job does not have."""
        values = self.logic.get_job_parameters(jobNode)
        p = self._parameterNode
        # One modified event once all are set, so that a half-restored panel is not saved to the job.
        wasModifying = p.parameterNode.StartModify()
        for name, info in SV1DSolverParameterNode.allParameters.items():
            if name != "job":
                setattr(p, name, values.get(name, info.default.value))
        p.parameterNode.EndModify(wasModifying)

    def _populateInletCapComboBox(self) -> None:
        """Lists the selected job's model's caps, each with its face ID, and selects the job's inlet."""
        comboBox = self.ui.inletCapComboBox
        jobNode = self._observedJobNode
        modelNode = self.logic.get_job_model(jobNode) if jobNode else None
        wasBlocked = comboBox.blockSignals(True)
        comboBox.clear()
        if modelNode is not None:
            inletFaceID = self.logic.get_inlet_face_id(jobNode)
            for faceID, name in self.logic.get_caps(modelNode).items():
                comboBox.addItem(name, faceID)
            comboBox.currentIndex = comboBox.findData(inletFaceID) if inletFaceID is not None else -1
        comboBox.blockSignals(wasBlocked)

    def onNewJob(self) -> None:
        """Creates a job from the dialog's name and model, and selects it."""
        returncode, name, modelNode = CreateJobDialog(self.logic.get_job_names(), self._activeProjectID()).customexec_()
        if returncode:
            with slicer.util.tryWithErrorDisplay(_("Failed to create the job."), waitCursor=True):
                self._parameterNode.job = self.logic.create_job(name, modelNode)

    def onInletCapChanged(self, index: int) -> None:
        """Stores the chosen inlet on the job."""
        if self._observedJobNode is not None and index >= 0:
            self.logic.set_inlet_face_id(self._observedJobNode, self.ui.inletCapComboBox.itemData(index))
            self._updateCreateFilesButton()

    def _populateBoundaryConditionTable(self) -> None:
        """Lists the selected job's model's caps, each with its face ID and boundary condition, in the
        table and in the cap combo box, keeping the combo box's cap if the model still has it."""
        table = self.ui.capBCTableWidget
        comboBox = self.ui.capBCComboBox
        jobNode = self._observedJobNode
        modelNode = self.logic.get_job_model(jobNode) if jobNode else None
        caps = self.logic.get_caps(modelNode) if modelNode else {}
        conditions = self.logic.get_boundary_conditions(jobNode) if jobNode else {}
        table.setRowCount(len(caps))
        for row, (faceID, name) in enumerate(caps.items()):
            condition = conditions.get(faceID)
            capItem = qt.QTableWidgetItem(name)
            capItem.setData(qt.Qt.UserRole, faceID)
            table.setItem(row, 0, capItem)
            table.setItem(row, 1, qt.QTableWidgetItem(condition.kind if condition else ""))
            table.setItem(row, 2, qt.QTableWidgetItem(bcs.to_text(condition)))

        selectedFaceID = comboBox.currentData
        comboBox.clear()
        for faceID, name in caps.items():
            comboBox.addItem(name, faceID)
        index = comboBox.findData(selectedFaceID) if selectedFaceID is not None else -1
        comboBox.currentIndex = index if index >= 0 else 0
        self.ui.setCapBCPushButton.enabled = bool(caps)
        self._updateCreateFilesButton()

    def _updateCreateFilesButton(self) -> None:
        """Enables Create Files when the selected job's boundary conditions close its model, else gives
        the reasons in its tooltip and the status line."""
        jobNode = self._observedJobNode
        if jobNode is None or self.logic.get_job_model(jobNode) is None:
            problems = [_("Select a job whose model exists.")]
        else:
            problems = self.logic.get_boundary_condition_problems(jobNode)
        problemsText = " ".join(problems)
        button = self.ui.createFilesforSimPushButton
        if button.toolTip and self.ui.statusLabel.text == button.toolTip:
            # Clears the problems this shows, but not a message from elsewhere.
            self.ui.statusLabel.text = ""
        button.enabled = not problems
        button.toolTip = problemsText or _("Write the case folder and svOneDSolver's input to the job's folder.")
        if problems and jobNode is not None:
            self.ui.statusLabel.text = problemsText

    def _editBoundaryCondition(self, faceID: int, capName: str) -> None:
        """Sets a cap's boundary condition from the dialog."""
        jobNode = self._observedJobNode
        condition = self.logic.get_boundary_conditions(jobNode).get(faceID)
        defaultKind = bcs.INFLOW if faceID == self.logic.get_inlet_face_id(jobNode) else bcs.RCR_KIND
        returncode, condition = CapBoundaryConditionDialog(capName, condition, defaultKind).customexec_()
        if returncode:
            self.logic.set_boundary_condition(jobNode, faceID, condition)
            self._populateBoundaryConditionTable()

    def onCapBoundaryConditionDoubleClicked(self, row: int, column: int) -> None:
        """Sets the double-clicked cap's boundary condition."""
        capItem = self.ui.capBCTableWidget.item(row, 0)
        self._editBoundaryCondition(capItem.data(qt.Qt.UserRole), capItem.text())

    def onCapBoundaryConditionRowChanged(self, row: int, column: int, previousRow: int, previousColumn: int) -> None:
        """Chooses the table's current cap in the cap combo box."""
        capItem = self.ui.capBCTableWidget.item(row, 0) if row >= 0 else None
        if capItem is not None:
            self.ui.capBCComboBox.currentIndex = self.ui.capBCComboBox.findData(capItem.data(qt.Qt.UserRole))

    def onSetCapBoundaryCondition(self) -> None:
        """Sets the boundary condition of the cap chosen in the combo box."""
        comboBox = self.ui.capBCComboBox
        if comboBox.currentIndex >= 0:
            self._editBoundaryCondition(comboBox.currentData, comboBox.currentText)

    def _updateCenterlinesStatus(self) -> None:
        """Shows whether the selected job has centerlines, and how many branches they have."""
        jobNode = self._observedJobNode
        self.ui.calculateCenterlinesPushButton.enabled = jobNode is not None
        centerlinesNode = self.logic.get_centerlines_node(jobNode) if jobNode else None
        if centerlinesNode is None or centerlinesNode.GetPolyData() is None:
            self.ui.centerlinesStatusLabel.text = _("Not calculated")
        else:
            # Bifurcation points have a BranchId of -1.
            branchIds = slicer.util.arrayFromModelPointData(centerlinesNode, "BranchId")
            branchCount = len(set(branchIds.tolist()) - {-1})
            self.ui.centerlinesStatusLabel.text = _("Calculated: {count} branches").format(count=branchCount)

    def onCalculateCenterlines(self) -> None:
        """Computes the selected job's centerlines, with a busy dialog while the computation runs."""
        jobNode = self._parameterNode.job
        if jobNode is None:
            return
        # sv.vmtk.centerlines reports no progress, so the bar is indeterminate and only says it is running.
        progressDialog = slicer.util.createProgressDialog(
            labelText=_("Computing centerlines..."), windowTitle=_("Centerlines"), maximum=0
        )
        slicer.app.processEvents()
        try:
            with slicer.util.tryWithErrorDisplay(_("Failed to compute centerlines."), waitCursor=True):
                self.logic.compute_centerlines(jobNode)
                self.ui.statusLabel.text = _("Computed the centerlines of {job}.").format(job=self.logic.get_job_name(jobNode))
        finally:
            progressDialog.close()
        self._updateCenterlinesStatus()

    def onSolverPathChanged(self, path: str) -> None:
        """Keeps the solver path for this computer and looks for the solver again."""
        qt.QSettings().setValue(SOLVER_PATH_SETTING, path or "")
        self._updateSolverStatus()

    def _updateSolverStatus(self) -> None:
        """Says which svOneDSolver will run, or where to get it, and enables Run only when there is one."""
        configured = self.ui.solverPathLineEdit.currentPath
        solver = self.logic.find_solver(configured)
        if solver:
            text = _("Found {path}.").format(path=solver)
            reason = ""
        elif configured:
            text = reason = _("There is no OneDSolver executable at {path}.").format(path=configured)
        elif sys.platform == "win32":
            text = reason = _(
                "svOneDSolver was not found. Give the path of a build of your own. (There is currently no Windows installer.)"
            )
        else:
            missing = _("svOneDSolver was not found. Install it from {url}, or give the path of a build of your own.")
            text = missing.format(url=f'<a href="{INSTALLERS_URL}">{INSTALLERS_URL}</a>')
            reason = missing.format(url=INSTALLERS_URL)
        self.ui.solverFoundLabel.text = text
        if self._process is None:
            self.ui.runSimPushButton.enabled = bool(solver)
            self.ui.runSimPushButton.toolTip = reason or _("Run svOneDSolver on the job's simulation files.")

    def onRunSimulation(self) -> None:
        """Runs svOneDSolver on the selected job's files, or stops the run going."""
        if self._process is not None:
            self._process.kill()
            return
        jobNode = self._parameterNode.job
        if jobNode is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to run svOneDSolver."), waitCursor=True):
            program, arguments, folder = self.logic.solver_command(jobNode, self.logic.find_solver(self.ui.solverPathLineEdit.currentPath))
            process = qt.QProcess()
            process.setWorkingDirectory(folder)
            # The environment Slicer was started with, not the one its launcher made for its own Python.
            environment = qt.QProcessEnvironment()
            for name, value in slicer.util.startupEnvironment().items():
                environment.insert(name, value)
            process.setProcessEnvironment(environment)
            process.setProcessChannelMode(qt.QProcess.MergedChannels)
            jobName = self.logic.get_job_name(jobNode)
            self.ui.runLogTextEdit.clear()

            def appendOutput(data):
                text = data.data()
                text = text.decode(errors="replace") if isinstance(text, bytes) else str(text)
                if text:
                    self.ui.runLogTextEdit.appendPlainText(text.rstrip("\r\n"))

            def onOutput():
                # Whole lines only: a partial line waits in the process's buffer.
                while process.canReadLine():
                    appendOutput(process.readLine())

            def onFinished(exitCode, exitStatus):
                # The last line, if it has no line break
                appendOutput(process.readAll())
                self._process = None
                self.ui.runSimPushButton.text = _("Run Simulation")
                self._updateSolverStatus()
                if exitStatus == qt.QProcess.NormalExit and exitCode == 0:
                    self.ui.statusLabel.text = _("svOneDSolver finished {job}.").format(job=jobName)
                else:
                    self.ui.statusLabel.text = _("svOneDSolver failed on {job} (exit {code}). See the log.").format(
                        job=jobName, code=exitCode
                    )

            process.readyReadStandardOutput.connect(onOutput)
            # finished is overloaded; the signature picks the one that says whether it crashed.
            process.connect("finished(int,QProcess::ExitStatus)", onFinished)
            process.start(program, arguments)
            if not process.waitForStarted():
                raise RuntimeError(f"svOneDSolver could not be started: {process.errorString()}")
            self._process = process
            self.ui.runSimPushButton.text = _("Stop Simulation")
            self.ui.runSimPushButton.toolTip = _("Stop the running simulation.")
            self.ui.statusLabel.text = _("Running svOneDSolver on {job}...").format(job=jobName)

    def _updateAdaptiveMeshingCheckBox(self, numberOfSegments: float) -> None:
        """Enables Adaptive meshing only with more than one segment per branch, the only case it applies to."""
        checkBox = self.ui.adaptiveMeshingCheckBox
        checkBox.enabled = numberOfSegments > 1
        checkBox.toolTip = (
            _("Place segment boundaries where the cross-section area changes along a branch.")
            if checkBox.enabled
            else _("Only applies with more than one segment per branch.")
        )

    def onConvertResults(self) -> None:
        """Converts the selected job's results as the Convert Results panel says."""
        jobNode = self._parameterNode.job
        if jobNode is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to convert the results."), waitCursor=True):
            outputFolder = self.logic.convert_results(
                jobNode,
                self.ui.resultsDirPathLineEdit.currentPath.strip(),
                self.ui.convertDirPathLineEdit.currentPath.strip(),
                [item.text() for item in self.ui.dataListWidget.selectedItems()],
                self.ui.startTimeDoubleSpinBox.value,
                self.ui.stopTimeDoubleSpinBox.value,
                outletSegments=self.ui.segmentsComboBox.currentText == "Outlets",
                projectToCenterlines=self.ui.projectResultsToCenterlineCheckBox.checked,
                projectToMesh=self.ui.projectResultsToMeshCheckBox.checked,
                meshNode=self.ui.projectResultsToMeshMRMLNodeComboBox.currentNode(),
            )
            self.ui.statusLabel.text = _("Wrote the converted results to {folder}.").format(folder=outputFolder)

    def onCreateFiles(self) -> None:
        """Writes the selected job's case folder and solver input."""
        jobNode = self._parameterNode.job
        if jobNode is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to create the simulation files."), waitCursor=True):
            folder = self.logic.write_case(jobNode)
            self.ui.statusLabel.text = _("Wrote the simulation files to {folder}.").format(folder=folder)

    def _updateMaterialModelFields(self, materialModel: str) -> None:
        """Shows the selected material model's parameters."""
        olufsen = materialModel == "Olufsen"
        self.ui.ehRLabel.visible = not olufsen
        self.ui.ehRDoubleSpinBox.visible = not olufsen
        for name in ("olufsenK1", "olufsenK2", "olufsenK3", "olufsenExponent"):
            getattr(self.ui, f"{name}Label").visible = olufsen
            getattr(self.ui, f"{name}DoubleSpinBox").visible = olufsen

#
# SV1DSolverLogic
#


class SV1DSolverLogic(ScriptedLoadableModuleLogic):
    """This class should implement all the actual
    computation done by your module.  The interface
    should be such that other python code can import
    this class and make use of the functionality without
    requiring an instance of the Widget.
    Uses ScriptedLoadableModuleLogic base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self) -> None:
        """Called when the logic class is instantiated. Can be used for initializing member variables."""
        ScriptedLoadableModuleLogic.__init__(self)

    def getParameterNode(self):
        return SV1DSolverParameterNode(super().getParameterNode())

    # A job is a folder in ROMSimulations holding its centerlines, results and a hidden job node. The job node
    # holds the job's settings as attributes and node references, which a folder cannot hold.

    @staticmethod
    def _get_jobs_folder(create: bool) -> int:
        """The ROMSimulations folder of the active project, or of the scene if no project is active.
        Created if absent and create is set, else 0 if absent."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        parentItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id() or shNode.GetSceneItemID()
        folderItemID = shNode.GetItemChildWithName(parentItemID, "ROMSimulations")
        if not folderItemID and create:
            folderItemID = shNode.CreateFolderItem(parentItemID, "ROMSimulations")
        return folderItemID

    def get_job_names(self, folderItemID: int = 0) -> set[str]:
        """The names already used in folderItemID, or in the active project's ROMSimulations folder."""
        folderItemID = folderItemID or self._get_jobs_folder(create=False)
        if not folderItemID:
            return set()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        childItemIDs = vtk.vtkIdList()
        shNode.GetItemChildren(folderItemID, childItemIDs)
        return {shNode.GetItemName(childItemIDs.GetId(i)) for i in range(childItemIDs.GetNumberOfIds())}

    def create_job(self, name: str, modelNode, folderItemID: int = 0):
        """Creates the job name simulating modelNode in folderItemID, or in the active project's
        ROMSimulations folder, and returns its node. Its settings start at the defaults."""
        folderItemID = folderItemID or self._get_jobs_folder(create=True)
        if name in self.get_job_names(folderItemID):
            raise ValueError(f"'{name}' already exists.")
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        jobNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScriptedModuleNode", name)
        jobNode.SetHideFromEditors(True)
        jobNode.SetAttribute("SV1DSolverJob", shNode.GetItemAttribute(shNode.GetItemParent(folderItemID), "SVProjectID"))
        jobNode.SetNodeReferenceID("SV1DSolverModel", modelNode.GetID())
        # The job node's item places it in its folder, and is excluded from the tree view.
        jobItemID = shNode.CreateItem(shNode.CreateFolderItem(folderItemID, name), jobNode)
        shNode.SetItemAttribute(jobItemID, slicer.vtkMRMLSubjectHierarchyConstants.GetSubjectHierarchyExcludeFromTreeAttributeName(), "1")
        logging.info(f"create_job: {name}, model={modelNode.GetName()}")
        return jobNode

    @staticmethod
    def get_job_folder(jobNode) -> int:
        """The subject hierarchy folder of a job, holding its centerlines and results."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        return shNode.GetItemParent(shNode.GetItemByDataNode(jobNode))

    @staticmethod
    def get_job_name(jobNode) -> str:
        """The name of a job: that of its folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        return shNode.GetItemName(SV1DSolverLogic.get_job_folder(jobNode))

    @staticmethod
    def get_job_model(jobNode):
        """The model a job simulates, or None if it was removed."""
        return jobNode.GetNodeReference("SV1DSolverModel")

    @staticmethod
    def get_job_parameters(jobNode) -> dict:
        """A job's settings, by SV1DSolverParameterNode field name. Empty for a new job."""
        return json.loads(jobNode.GetAttribute("SV1DSolver.Parameters") or "{}")

    @staticmethod
    def get_job_settings(jobNode) -> dict:
        """A job's settings, with the defaults for those it does not have."""
        values = {name: info.default.value for name, info in SV1DSolverParameterNode.allParameters.items() if name != "job"}
        values.update(SV1DSolverLogic.get_job_parameters(jobNode))
        return values

    @staticmethod
    def set_job_parameters(jobNode, values: dict) -> None:
        """Sets a job's settings, by SV1DSolverParameterNode field name."""
        valuesJSON = json.dumps(values)
        if jobNode.GetAttribute("SV1DSolver.Parameters") != valuesJSON:
            jobNode.SetAttribute("SV1DSolver.Parameters", valuesJSON)

    @staticmethod
    def get_boundary_conditions(jobNode) -> dict:
        """A job's boundary conditions, by face ID (see svromsetup.boundary_conditions)."""
        return bcs.from_json(jobNode.GetAttribute("SV1DSolver.BoundaryConditions"))

    def set_boundary_condition(self, jobNode, faceID: int, condition) -> None:
        """Sets the boundary condition of a job's cap faceID."""
        conditions = self.get_boundary_conditions(jobNode)
        conditions[faceID] = condition
        jobNode.SetAttribute("SV1DSolver.BoundaryConditions", bcs.to_json(conditions))

    def get_boundary_condition_problems(self, jobNode) -> list[str]:
        """What stops a job's boundary conditions from closing its model, in words. Empty when nothing does.
        On top of svromsetup's checks, a 1D model takes one inflow only, at its inlet."""
        caps = self.get_caps(self.get_job_model(jobNode))
        conditions = self.get_boundary_conditions(jobNode)
        inletFaceID = self.get_inlet_face_id(jobNode)
        problems = bcs.problems(conditions, caps, inletFaceID)
        outletInflows = [
            name for faceID, name in caps.items()
            if faceID != inletFaceID and isinstance(conditions.get(faceID), bcs.Inflow)
        ]
        if outletInflows:
            problems.append(f"Only the inlet can be an inflow; give these an RCR, a resistance or a coronary: {', '.join(outletInflows)}.")
        return problems

    @staticmethod
    def get_caps(modelNode) -> dict[int, str]:
        """A model's cap faces, by face ID, with their names."""
        return {
            faceID: face["name"] or str(faceID)
            for faceID, face in sorted(getModelFaceSettings(modelNode).items())
            if face["type"] == "cap"
        }

    @staticmethod
    def get_inlet_face_id(jobNode) -> int | None:
        """The face ID of a job's inlet cap on its model, or None if none is set."""
        faceID = jobNode.GetAttribute("SV1DSolver.InletFaceID")
        return int(faceID) if faceID else None

    @staticmethod
    def set_inlet_face_id(jobNode, faceID: int) -> None:
        """Sets a job's inlet cap. The model's other caps are its outlets."""
        jobNode.SetAttribute("SV1DSolver.InletFaceID", str(faceID))

    @staticmethod
    def get_simulation_directory(jobNode) -> str:
        """The folder a job's simulation files and solver results are written to: ROMSimulations/<job name>
        in the active project's folder, or "" if the project's folder is unknown."""
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        projectDirectory = svHomeLogic.get_project_directory(projectItemID) if projectItemID else ""
        return os.path.join(projectDirectory, "ROMSimulations", SV1DSolverLogic.get_job_name(jobNode)) if projectDirectory else ""

    def compute_centerlines(self, jobNode):
        """Computes the centerlines of a job's model from its inlet cap to the other caps, split into
        branches with the section arrays the 1D mesh is built from, and returns the model node holding
        them (see get_centerlines_node). They are also written to centerlines.vtp in the job's simulation
        folder, when it is known. The model is unchanged."""
        import sv

        modelNode = self.get_job_model(jobNode)
        if modelNode is None:
            raise ValueError("The job's model was removed.")
        inletFaceID = self.get_inlet_face_id(jobNode)
        if inletFaceID is None:
            raise ValueError("Select the inlet cap.")
        outletFaceIDs = [faceID for faceID in self.get_caps(modelNode) if faceID != inletFaceID]
        if not outletFaceIDs:
            raise ValueError("The model needs at least one outlet cap.")
        centerlines = sv.vmtk.centerlines(
            modelNode.GetPolyData(), [inletFaceID], outletFaceIDs, split=True, use_face_ids=True
        )
        # When VMTK's branch splitting fails, the centerlines come back unsplit.
        if centerlines.GetPointData().GetArray("BranchId") is None:
            raise ValueError("The centerlines could not be split into branches: they are not one connected piece.")

        centerlinesNode = self.get_centerlines_node(jobNode)
        if centerlinesNode is None:
            centerlinesNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", f"{self.get_job_name(jobNode)} centerlines")
            centerlinesNode.CreateDefaultDisplayNodes()
            shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
            shNode.SetItemParent(shNode.GetItemByDataNode(centerlinesNode), self.get_job_folder(jobNode))
            jobNode.SetNodeReferenceID("SV1DSolverCenterlines", centerlinesNode.GetID())
        centerlinesNode.SetAndObservePolyData(centerlines)

        simulationDirectory = self.get_simulation_directory(jobNode)
        if simulationDirectory:
            os.makedirs(simulationDirectory, exist_ok=True)
            slicer.util.saveNode(centerlinesNode, os.path.join(simulationDirectory, "centerlines.vtp"))
        logging.info(
            f"compute_centerlines: {self.get_job_name(jobNode)}, model={modelNode.GetName()}, "
            f"inletFaceID={inletFaceID}, outletFaceIDs={outletFaceIDs}"
        )
        return centerlinesNode

    @staticmethod
    def find_solver(configured: str = "") -> str | None:
        """The svOneDSolver executable to run, or None. A configured path is used as is, or not at all, so
        that a wrong one is reported rather than replaced. Otherwise the newest the installers put under
        /usr/local/sv/oneDSolver (Ubuntu and macOS; there is no Windows build), then OneDSolver on the PATH
        Slicer was started with, which is the environment the solver is run in."""

        def isExecutable(path) -> bool:
            return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)

        if configured:
            return configured if isExecutable(configured) else None
        root = "/usr/local/sv/oneDSolver"
        installed = []
        for version in sorted(os.listdir(root)) if os.path.isdir(root) else []:
            installed += [os.path.join(root, version, "OneDSolver"), os.path.join(root, version, "bin", "OneDSolver")]
        found = [path for path in installed if isExecutable(path)]
        return found[-1] if found else shutil.which("OneDSolver", path=slicer.util.startupEnvironment().get("PATH"))

    def solver_command(self, jobNode, solver: str | None) -> tuple[str, list[str], str]:
        """The program, arguments and working folder that run solver on a job's simulation files. The
        previous run's results are removed first, so that they cannot be read as this run's."""
        if not solver:
            raise ValueError("svOneDSolver was not found.")
        folder = self.get_simulation_directory(jobNode)
        if not folder or not os.path.isfile(os.path.join(folder, SOLVER_INPUT_NAME)):
            raise ValueError("Create the simulation files first.")
        for path in glob.glob(os.path.join(folder, "*branch*seg*_*.dat")):
            os.remove(path)
        logging.info(f"solver_command: {self.get_job_name(jobNode)}, solver={solver}, folder={folder}")
        return solver, [SOLVER_INPUT_NAME], folder

    def convert_results(self, jobNode, resultsFolder: str, convertFolder: str, fields: list[str], startTime: float,
                        stopTime: float, outletSegments: bool = True, projectToCenterlines: bool = False,
                        projectToMesh: bool = False, meshNode=None) -> str:
        """Converts the fields ("area", "flow", "pressure", "wss", "Re") of the run in resultsFolder from startTime
        to stopTime into <convertFolder>/<job>-converted-results_1d (see SV1DSolverLib.results_1d), and returns
        that folder: a CSV per field over the outlet segments, or all with outletSegments unset, and <job>.npy.

        With projectToCenterlines, also <job>.vtp, the job's centerlines with <field>_<time> point arrays, shown in
        "<job> results" under the job (its SV1DSolverResults node reference). With projectToMesh, also <job>.vtu,
        the volume of meshNode (an SVMeshing mesh of the job's model) with the same arrays and a velocity per flow,
        shown in "<job> 3D results" (SV1DSolverMeshResults). Both nodes are replaced on each conversion."""
        if not resultsFolder:
            raise ValueError("No results directory has been set.")
        if not convertFolder:
            raise ValueError("No convert directory has been set.")
        if stopTime < startTime:
            raise ValueError("The stop time must be larger than the start time.")
        if not fields:
            raise ValueError("No data names are selected to convert.")
        if projectToMesh and meshNode is None:
            raise ValueError("No mesh has been selected to project the results onto.")
        jobName = self.get_job_name(jobNode)
        outputFolder = os.path.join(convertFolder, f"{jobName}-converted-results_1d")
        os.makedirs(outputFolder, exist_ok=True)
        # The centerlines Create Files saved in the job folder, in LPS as the model is.
        centerlinesFile = os.path.join(self.get_simulation_directory(jobNode) or "", case.CENTERLINES_NAME)
        if (projectToCenterlines or projectToMesh) and not os.path.isfile(centerlinesFile):
            raise ValueError("Create the simulation files first.")
        rasToLps = vtk.vtkTransform()
        rasToLps.SetMatrix(ras_to_lps_matrix())

        with tempfile.TemporaryDirectory() as meshFolder:
            volumeFile = wallsFile = None
            if projectToMesh:
                if meshNode.GetNodeReference("SVMeshingSource") is not self.get_job_model(jobNode):
                    raise ValueError(f"{meshNode.GetName()} is not a mesh of the job's model.")
                volumeNode = slicer.util.getModuleLogic("SVMeshing").get_mesh_volume_node(meshNode)
                if volumeNode is None:
                    raise ValueError(f"{meshNode.GetName()} has no volume mesh.")
                wallFaceIDs = [faceID for faceID, face in getModelFaceSettings(meshNode).items() if face["type"] == "wall"]
                if not wallFaceIDs:
                    raise ValueError(f"{meshNode.GetName()} has no wall faces.")

                # The volume and its wall faces, in LPS as the centerlines are.
                volumeFilter = vtk.vtkTransformFilter()
                volumeFilter.SetTransform(rasToLps)
                volumeFilter.SetInputData(volumeNode.GetMesh())
                volumeFilter.Update()
                volume = volumeFilter.GetOutput()
                volumeFile = os.path.join(meshFolder, "mesh-complete.mesh.vtu")
                volumeWriter = vtk.vtkXMLUnstructuredGridWriter()
                volumeWriter.SetFileName(volumeFile)
                volumeWriter.SetInputData(volume)
                volumeWriter.Write()

                surfaceFilter = vtk.vtkTransformPolyDataFilter()
                surfaceFilter.SetTransform(rasToLps)
                surfaceFilter.SetInputData(meshNode.GetPolyData())
                surfaceFilter.Update()
                surface = surfaceFilter.GetOutput()
                faceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
                wallCellIDs = vtk.vtkIdList()
                for cellID in np.flatnonzero(np.isin(faceIDs, wallFaceIDs)):
                    wallCellIDs.InsertNextId(int(cellID))
                extractor = vtk.vtkExtractCells()
                extractor.SetInputData(surface)
                extractor.SetCellList(wallCellIDs)
                geometryFilter = vtk.vtkGeometryFilter()
                geometryFilter.SetInputConnection(extractor.GetOutputPort())
                geometryFilter.Update()
                walls = geometryFilter.GetOutput()
                # Each wall point's GlobalNodeID: the 1-based ID of the volume point at the same place.
                locator = vtk.vtkPointLocator()
                locator.SetDataSet(volume)
                locator.BuildLocator()
                globalNodeIDs = np.array(
                    [locator.FindClosestPoint(walls.GetPoint(pointID)) + 1 for pointID in range(walls.GetNumberOfPoints())]
                )
                globalNodeIDArray = numpy_to_vtk(globalNodeIDs, deep=1, array_type=vtk.VTK_INT)
                globalNodeIDArray.SetName("GlobalNodeID")
                walls.GetPointData().AddArray(globalNodeIDArray)
                wallsFile = os.path.join(meshFolder, "walls_combined.vtp")
                wallsWriter = vtk.vtkXMLPolyDataWriter()
                wallsWriter.SetFileName(wallsFile)
                wallsWriter.SetInputData(walls)
                wallsWriter.Write()

            solverResults.convert(
                resultsFolder, SOLVER_INPUT_NAME, outputFolder, jobName, fields, startTime, stopTime, outletSegments,
                self.get_job_settings(jobNode)["units"],
                centerlinesFile if projectToCenterlines or projectToMesh else None, volumeFile, wallsFile,
            )

        if projectToCenterlines:
            reader = vtk.vtkXMLPolyDataReader()
            reader.SetFileName(os.path.join(outputFolder, f"{jobName}.vtp"))
            # Back from LPS to the scene's RAS, the section normals with the points.
            transformFilter = vtk.vtkTransformFilter()
            transformFilter.SetTransform(rasToLps)
            transformFilter.TransformAllInputVectorsOn()
            transformFilter.SetInputConnection(reader.GetOutputPort())
            transformFilter.Update()
            resultsNode = self.get_results_node(jobNode, "SV1DSolverResults", f"{jobName} results")
            resultsNode.SetAndObservePolyData(transformFilter.GetPolyDataOutput())
            self._show_results(resultsNode, fields)
        if projectToMesh:
            reader = vtk.vtkXMLUnstructuredGridReader()
            reader.SetFileName(os.path.join(outputFolder, f"{jobName}.vtu"))
            # Back to RAS, the velocities with the points.
            transformFilter = vtk.vtkTransformFilter()
            transformFilter.SetTransform(rasToLps)
            transformFilter.TransformAllInputVectorsOn()
            transformFilter.SetInputConnection(reader.GetOutputPort())
            transformFilter.Update()
            meshResultsNode = self.get_results_node(jobNode, "SV1DSolverMeshResults", f"{jobName} 3D results")
            meshResultsNode.SetAndObserveMesh(transformFilter.GetOutput())
            self._show_results(meshResultsNode, fields)
        logging.info(f"convert_results: {jobName}, {', '.join(fields)} from {startTime:g} to {stopTime:g} s, to {outputFolder}")
        return outputFolder

    def get_results_node(self, jobNode, referenceRole: str, name: str):
        """The model node a job holds as its referenceRole node reference, such as its results or centerlines,
        created in the job's folder if absent."""
        resultsNode = jobNode.GetNodeReference(referenceRole)
        if resultsNode is None:
            resultsNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", name)
            resultsNode.CreateDefaultDisplayNodes()
            shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
            shNode.SetItemParent(shNode.GetItemByDataNode(resultsNode), self.get_job_folder(jobNode))
            jobNode.SetNodeReferenceID(referenceRole, resultsNode.GetID())
        return resultsNode

    @staticmethod
    def _show_results(resultsNode, fields: list[str]) -> None:
        """Colors resultsNode by the last time's array of pressure, or of the first field without it."""
        shownField = "pressure" if "pressure" in fields else fields[0]
        pointData = resultsNode.GetMesh().GetPointData()
        names = [pointData.GetArrayName(index) for index in range(pointData.GetNumberOfArrays())]
        displayNode = resultsNode.GetDisplayNode()
        displayNode.SetActiveScalar([name for name in names if name.startswith(f"{shownField}_")][-1],
                                    vtk.vtkAssignAttribute.POINT_DATA)
        displayNode.SetAndObserveColorNodeID("vtkMRMLColorTableNodeRainbow")
        displayNode.SetScalarVisibility(True)

    @staticmethod
    def get_centerlines_node(jobNode):
        """Returns the model node holding a job's centerlines, its SV1DSolverCenterlines node
        reference, or None if they have not been computed."""
        return jobNode.GetNodeReference("SV1DSolverCenterlines")

    def write_case(self, jobNode) -> str:
        """Writes a job's case folder, its simulation folder, and returns it: the centerlines, the model's
        surface and one file per face under mesh-complete (svromutils names the outlets from them), the
        boundary condition files, and svOneDSolver's input with the 1D mesh, written by svromutils from the
        job's settings. Files are written in LPS, the frame Slicer saves models in."""
        folder = self.get_simulation_directory(jobNode)
        if not folder:
            raise ValueError("Save the project first: the simulation files go in its folder.")
        centerlinesNode = self.get_centerlines_node(jobNode)
        if centerlinesNode is None:
            raise ValueError("Calculate the centerlines first.")
        problems = self.get_boundary_condition_problems(jobNode)
        if problems:
            raise ValueError(" ".join(problems))
        modelNode = self.get_job_model(jobNode)

        os.makedirs(folder, exist_ok=True)
        slicer.util.saveNode(centerlinesNode, os.path.join(folder, case.CENTERLINES_NAME))

        # In LPS, the frame centerlines.vtp is saved in, since the outlets are paired with the face files by position.
        transform = vtk.vtkTransform()
        transform.SetMatrix(ras_to_lps_matrix())
        transformFilter = vtk.vtkTransformPolyDataFilter()
        transformFilter.SetTransform(transform)
        transformFilter.SetInputData(modelNode.GetPolyData())
        transformFilter.Update()
        faces = getModelFaceSettings(modelNode)
        names = {faceID: face["name"] or f"face_{faceID}" for faceID, face in faces.items()}
        kinds = {faceID: face["type"] for faceID, face in faces.items()}
        case.write_surfaces(transformFilter.GetOutput(), names, folder, face_id_array_name="ModelFaceID", kinds=kinds)

        caps = self.get_caps(modelNode)
        conditions = self.get_boundary_conditions(jobNode)
        inletFaceID = self.get_inlet_face_id(jobNode)
        bcArguments = case.write_boundary_conditions(
            folder,
            {caps[faceID]: condition for faceID, condition in conditions.items() if faceID in caps},
            caps[inletFaceID],
        )

        self.import_svromutils()
        from svromutils.create_solver_file import create_solver_file

        values = self.get_job_settings(jobNode)
        if values["adaptiveMeshing"] and int(values["numberOfSegments"]) > 1:
            self.import_pwlf()
        surface, facesDirectory = case.surface_paths(folder)
        solverInput = os.path.join(folder, SOLVER_INPUT_NAME)
        if os.path.isfile(solverInput):
            os.remove(solverInput)
        # Values are passed as strings: svromutils skips a falsy argument, so a number 0 would leave its default.
        with case._package_errors("The solver input could not be written") as errors:
            result = create_solver_file(
                model_order=1,
                # svOneDSolver reads the name as one word and starts every results file with it.
                model_name=re.sub(r"[^A-Za-z0-9_]+", "_", self.get_job_name(jobNode)),
                output_directory=folder,
                solver_output_file=SOLVER_INPUT_NAME,
                surface_model=str(surface),
                boundary_surfaces_directory=str(facesDirectory),
                inlet_face_id=int(inletFaceID),
                centerlines_input_file=os.path.join(folder, case.CENTERLINES_NAME),
                units=values["units"],
                element_size=str(values["elementSize"]),
                seg_min_num=str(int(values["numberOfSegments"])),
                seg_size_adaptive="1" if values["adaptiveMeshing"] else "0",
                density=str(values["density"]),
                viscosity=str(values["viscosity"]),
                material_model=values["materialModel"].upper(),
                linear_material_ehr=str(values["ehR"]),
                linear_material_pressure=str(values["pressure"]),
                olufsen_material_k1=str(values["olufsenK1"]),
                olufsen_material_k2=str(values["olufsenK2"]),
                olufsen_material_k3=str(values["olufsenK3"]),
                olufsen_material_exp=str(values["olufsenExponent"]),
                olufsen_material_pressure=str(values["pressure"]),
                time_step=str(values["timeStepSize"]),
                num_time_steps=str(int(values["numTimeSteps"])),
                save_data_frequency=str(int(values["numTimeStepsSavingData"])),
                **bcArguments,
            )
        if not result or not os.path.isfile(solverInput):
            raise case.CaseError(case._message("The solver input could not be written", errors))
        logging.info(f"write_case: {self.get_job_name(jobNode)}, folder={folder}, {result.strip()}")
        return folder

    #
    # Legacy SimVascular jobs
    #

    @staticmethod
    def list_jobs(projectItemID: int) -> list:
        """The job nodes of the project at projectItemID."""
        projectID = slicer.mrmlScene.GetSubjectHierarchyNode().GetItemAttribute(projectItemID, "SVProjectID")
        return [
            node for node in slicer.util.getNodesByClass("vtkMRMLScriptedModuleNode")
            if node.GetAttribute("SV1DSolverJob") == projectID
        ]

    def read_legacy_job(self, jobPath: Path, folderItemID: int):
        """Loads a SimVascular .romsimjob as a job in the ROMSimulations folder folderItemID, returning the job node,
        or None if its model is not in the project (see legacy_romsimjob_io). SVHome calls this while loading a
        legacy project."""
        jobNode = read_legacy_job_file(self, jobPath, folderItemID)
        logging.info(f"read_legacy_job: {jobPath}, loaded={jobNode is not None}")
        return jobNode

    def write_legacy_job(self, jobNode, jobPath: Path) -> None:
        """Writes a job out as a SimVascular .romsimjob (see legacy_romsimjob_io). SVHome calls this while saving a
        legacy project."""
        write_legacy_job_file(self, jobNode, jobPath)
        logging.info(f"write_legacy_job: {self.get_job_name(jobNode)}, {jobPath}")

    @staticmethod
    def import_svromutils() -> None:
        """Makes svromutils importable, installing it if the user agrees. It imports vmtk.vtkvmtk but uses it only
        for centerlines, which come from sv.vmtk, so an empty module stands in when vtkvmtk cannot be imported."""
        try:
            from vmtk import vtkvmtk  # noqa: F401
        except ImportError:
            package = types.ModuleType("vmtk")
            package.__path__ = []
            package.vtkvmtk = types.ModuleType("vmtk.vtkvmtk")
            sys.modules["vmtk"] = package
            sys.modules["vmtk.vtkvmtk"] = package.vtkvmtk
        # Only a missing package is offered for install, so that any other failure to import it shows as it is.
        if importlib.util.find_spec("svromutils") is None:
            if not slicer.util.confirmOkCancelDisplay(
                _("Writing the solver input needs svromutils. Install it now?")
            ):
                raise RuntimeError("svromutils is not installed.")
            slicer.util.pip_install(f"--no-deps {SVROMUTILS_REQUIREMENT}")
            importlib.invalidate_caches()
        import svromutils  # noqa: F401

    @staticmethod
    def import_pwlf() -> None:
        """Makes pwlf, which svromutils uses for adaptive meshing, importable, installing it if the user agrees."""
        # Only a missing package is offered for install, so that any other failure to import it shows as it is.
        if importlib.util.find_spec("pwlf") is None:
            if not slicer.util.confirmOkCancelDisplay(
                _("Adaptive meshing needs pwlf. Install it now?")
            ):
                raise RuntimeError("Adaptive meshing needs pwlf.")
            slicer.util.pip_install(f"--no-deps {PWLF_REQUIREMENT}")
            importlib.invalidate_caches()
        import pwlf  # noqa: F401

#
# SV1DSolverTest
#


class SV1DSolverTest(ScriptedLoadableModuleTest):
    """Tests of the libraries SV1DSolver calls: svromsetup, svmeshcomplete, sv.vmtk's centerlines, svromutils and
    pwlf, and sv_rom_extract_results. svOneDSolver is not run: its output is written by _writeSolverOutput, in its
    file format, with values the conversion can be checked against."""

    def setUp(self):
        slicer.mrmlScene.Clear()
        self._installPackages()

    def runTest(self):
        for test in (
            self.test_coronary_cort,
            self.test_case_surfaces,
            self.test_centerlines,
            self.test_write_case,
            self.test_convert,
            self.test_convert_to_mesh,
            self.test_legacy_job,
        ):
            self.setUp()
            test()

    @staticmethod
    def _installPackages() -> None:
        """Installs svromutils and pwlf if they are missing, without asking."""
        for module, requirement in (("svromutils", SVROMUTILS_REQUIREMENT), ("pwlf", PWLF_REQUIREMENT)):
            if importlib.util.find_spec(module) is None:
                slicer.util.pip_install(f"--no-deps {requirement}")
        importlib.invalidate_caches()
        SV1DSolverLogic.import_svromutils()

    def _tempDir(self) -> str:
        # Removed after the tests; the converter's log file may still be open, so errors are ignored.
        path = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, path, True)
        return path

    @staticmethod
    def _path(points):
        """A Kochanek path through points with 101 path points."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        pathLogic = slicer.util.getModuleLogic("SVPathPlanning")
        pathNode = pathLogic.create_path("path", 2, "Total Number", 101, shNode.GetSceneItemID())
        for point in points:
            pathNode.AddControlPoint(*point)
        pathLogic.recompute_path_if_needed(pathNode)
        return pathNode

    @staticmethod
    def _capCenters(modelNode) -> dict:
        """{cap face ID: center} of a model's caps."""
        from SVModeling import SVModelingTest

        return {faceID: SVModelingTest._faceCellCenters(modelNode, faceID).mean(axis=0) for faceID in SV1DSolverLogic.get_caps(modelNode)}

    def _tJob(self):
        """A job in a new project simulating a T: a main vessel of radius 2 along A from y = 2 to 18, and a branch
        of radius 1 along R from inside it to x = 14.4, at y = 10. The inlet is the main vessel's cap at y = 2, with
        a steady inflow; the main outlet is a coronary and the branch outlet an RCR. Returns (job node, {"inlet",
        "main", "branch": cap face ID}); the centerlines are computed."""
        from SVModeling import SVModelingLogic, SVModelingTest

        projectItemID = slicer.util.getModuleLogic("SVHome").create_new_project("project", self._tempDir())
        groups = [
            SVModelingTest._circleGroup(SVModelingTest._straightPath(), "main"),
            SVModelingTest._circleGroup(self._path([(0, 10, 0), (8, 10, 0), (16, 10, 0)]), "branch", radius=1.0),
        ]
        # A model of the project, as a legacy job's model is looked up among them.
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        modelNode = SVModelingLogic().create_model("T", shNode.GetItemChildWithName(projectItemID, "Models"))
        SVModelingLogic().generate_polydata_model(modelNode, groups, 0)
        centers = self._capCenters(modelNode)
        self.assertEqual(len(centers), 3)
        caps = {
            "inlet": min(centers, key=lambda faceID: centers[faceID][1]),
            "main": max(centers, key=lambda faceID: centers[faceID][1]),
            "branch": max(centers, key=lambda faceID: centers[faceID][0]),
        }

        logic = SV1DSolverLogic()
        jobNode = logic.create_job("T job", modelNode)
        logic.set_inlet_face_id(jobNode, caps["inlet"])
        logic.set_boundary_condition(jobNode, caps["inlet"], bcs.Inflow.steady(5.0))
        logic.set_boundary_condition(jobNode, caps["branch"], bcs.RCR(100.0, 1.0e-4, 1000.0))
        logic.set_boundary_condition(jobNode, caps["main"], self._coronary())
        logic.set_job_parameters(jobNode, {"numTimeSteps": 100, "timeStepSize": 0.001, "numTimeStepsSavingData": 10})
        logic.compute_centerlines(jobNode)
        return jobNode, caps

    @staticmethod
    def _coronary(points: int = 3) -> bcs.Coronary:
        times = tuple(np.linspace(0.0, 1.0, points))
        return bcs.Coronary(1.28e3, 2.6e-5, 2.09e3, 2.14e-4, 6.4e2, 0.9, 2.0, times,
                            tuple(1.0e4 * np.sin(np.pi * t) for t in times), "pim.dat")

    @staticmethod
    def _readSolverInput(path: str) -> dict:
        """A solver input file's MODEL name, SOLVEROPTIONS (time step, save frequency, steps), NODE coordinates by
        ID, SEGMENT tokens by name, and DATATABLE rows by name."""
        found = {"nodes": {}, "segments": {}, "tables": {}}
        table = None
        with open(path) as file:
            for line in file:
                tokens = line.split()
                if not tokens:
                    continue
                if table is not None:
                    if tokens[0] == "ENDDATATABLE":
                        table = None
                    else:
                        found["tables"][table].append([float(value) for value in tokens])
                elif tokens[0] == "MODEL":
                    found["model"] = tokens[1]
                elif tokens[0] == "SOLVEROPTIONS":
                    found["options"] = (float(tokens[1]), int(tokens[2]), int(tokens[3]))
                elif tokens[0] == "NODE":
                    found["nodes"][tokens[1]] = np.array([float(value) for value in tokens[2:5]])
                elif tokens[0] == "SEGMENT":
                    found["segments"][tokens[1]] = tokens
                elif tokens[0] == "DATATABLE":
                    table = tokens[1]
                    found["tables"][table] = []
        return found

    @staticmethod
    def _fakeFlow(branch: int, column: int) -> float:
        return 1.0 + branch + column

    def _writeSolverOutput(self, folder: str) -> dict:
        """Writes svOneDSolver's flow and pressure files for the solver input in folder, as it writes them: per
        segment, <model><segment>_<field>.dat, a row per node and a column per saved step from time 0. A branch's
        flow is _fakeFlow, and its pressure at column c is c plus the node's fraction of the branch's length in
        1d_model.vtp. Returns {"columns": the saved step count, "branches": {segment: branch}}."""
        solverInput = self._readSolverInput(os.path.join(folder, SOLVER_INPUT_NAME))
        timeStep, saveFrequency, steps = solverInput["options"]
        columns = steps // saveFrequency + 1
        reader = vtk.vtkXMLPolyDataReader()
        reader.SetFileName(os.path.join(folder, "1d_model.vtp"))
        reader.Update()
        branchIDs = vtk_to_numpy(reader.GetOutput().GetPointData().GetArray("BranchId"))
        paths = vtk_to_numpy(reader.GetOutput().GetPointData().GetArray("Path"))
        branches = {}
        for name, tokens in solverInput["segments"].items():
            branch, segment = (int(number) for number in re.findall(r"\d+", name)[-2:])
            branches[name] = branch
            branchPath = paths[branchIDs == branch]
            nodes = int(tokens[4]) + 1
            fractions = np.linspace(branchPath[segment], branchPath[segment + 1], nodes) / branchPath[-1]
            for field, values in (
                ("flow", [[self._fakeFlow(branch, column) for column in range(columns)] for _ in fractions]),
                ("pressure", [[column + fraction for column in range(columns)] for fraction in fractions]),
            ):
                with open(os.path.join(folder, f"{solverInput['model']}{name}_{field}.dat"), "w") as file:
                    file.writelines(" ".join(repr(float(value)) for value in row) + "\n" for row in values)
        return {"columns": columns, "branches": branches, "times": [column * saveFrequency * timeStep for column in range(columns)]}

    def test_coronary_cort(self):
        """A coronary's constants written to cort.dat give its values back through svromutils' reader."""
        from svromutils.io_1d import read_variable_outflow_bcs

        self.delayDisplay("Writing and reading cort.dat")
        coronary, other = self._coronary(), self._coronary(points=5)
        # Saved with the job and read back unchanged.
        self.assertEqual(bcs.from_json(bcs.to_json({3: coronary}))[3], coronary)

        # Two outlets with different pressure point counts, read by svromutils as it reads them for svOneDSolver.
        folder = self._tempDir()
        bcs.write_cort(os.path.join(folder, "cort.dat"), {"cap_a": coronary, "cap_b": other})
        params = types.SimpleNamespace(outflow_bc_type=["cort.dat"], outflow_bc_file=folder)
        read, _kinds = read_variable_outflow_bcs(params)
        self.assertEqual(set(read), {"cap_a", "cap_b"})
        # svromutils recovers the values from the constants, and the pressure is respread and scaled.
        for name, written in (("cap_a", coronary), ("cap_b", other)):
            values = read[name]["var"]
            for key, expected in (("Ra1", written.Ra), ("Ca", written.Ca), ("Ra2", written.Ram), ("Cc", written.Cim), ("Rv1", written.Rv)):
                self.assertAlmostEqual(values[key] / expected, 1.0, places=9)
            np.testing.assert_allclose(read[name]["time"], np.array(written.time) * written.pim_period / written.time[-1])
            np.testing.assert_allclose(read[name]["pressure"], np.array(written.pressure) * written.pim_scaling)
        self.delayDisplay("Test passed")

    def test_case_surfaces(self):
        """Faces with a type are written by name whatever the name, and only the caps."""
        from SVModeling import SVModelingTest
        from svmeshcomplete.face_table import FaceTableError

        self.delayDisplay("Writing the case surfaces")
        modelNode, _pathNode = SVModelingTest()._vesselModel()
        surface = modelNode.GetPolyData()
        kinds = {1: "wall", 2: "cap", 3: "cap"}
        folder = self._tempDir()
        # Names without a cap_ or wall_ prefix; only the caps get a file.
        case.write_surfaces(surface, {1: "aorta", 2: "inlet", 3: "outlet"}, folder, "ModelFaceID", kinds=kinds)
        written = sorted(os.listdir(os.path.join(folder, case.MESH_COMPLETE_DIR_NAME, "mesh-surfaces")))
        self.assertEqual(written, ["inlet.vtp", "outlet.vtp"])
        # A name that is not a safe file name.
        with self.assertRaises(FaceTableError):
            case.write_surfaces(surface, {1: "aorta", 2: "in let", 3: "outlet"}, folder, "ModelFaceID", kinds=kinds)
        # A cap svromutils would take for a wall.
        with self.assertRaises(case.CaseError):
            case.write_surfaces(surface, {1: "aorta", 2: "wall_in", 3: "outlet"}, folder, "ModelFaceID", kinds=kinds)
        # A face with neither a type nor a prefix.
        with self.assertRaises(FaceTableError):
            case.write_surfaces(surface, {1: "aorta", 2: "inlet", 3: "outlet"}, folder, "ModelFaceID", kinds={2: "cap", 3: "cap"})
        self.delayDisplay("Test passed")

    def test_centerlines(self):
        """The centerlines of a T carry the arrays svromutils and sv_rom_extract_results read."""
        self.delayDisplay("Computing the centerlines of a T")
        jobNode, _caps = self._tJob()
        pointData = SV1DSolverLogic.get_centerlines_node(jobNode).GetPolyData().GetPointData()
        for name in ("BranchId", "Path", "BifurcationId", "CenterlineId", "CenterlineSectionArea", "CenterlineSectionNormal"):
            self.assertIsNotNone(pointData.GetArray(name), name)
        # The main vessel splits into two branches at the T, beside the side branch.
        self.assertEqual(sorted(set(vtk_to_numpy(pointData.GetArray("BranchId")).tolist()) - {-1}), [0, 1, 2])
        self.assertGreaterEqual(vtk_to_numpy(pointData.GetArray("BifurcationId")).max(), 0)
        self.delayDisplay("Test passed")

    def test_write_case(self):
        """svromutils writes the solver input with each outlet's condition on its own cap, with pwlf placing
        adaptive segments, and in cm for an mm or a cm model."""
        self.delayDisplay("Writing the solver input")
        logic = SV1DSolverLogic()
        jobNode, _caps = self._tJob()
        folder = logic.write_case(jobNode)
        self.assertTrue(os.path.isfile(os.path.join(folder, "1d_model.vtp")))
        # The job name made one word, and the job's time settings.
        solverInput = self._readSolverInput(os.path.join(folder, SOLVER_INPUT_NAME))
        self.assertEqual(solverInput["model"], "T_job")
        self.assertEqual(solverInput["options"], (0.001, 10, 100))
        mmExtent = np.abs(np.array(list(solverInput["nodes"].values()))).max()

        # The RCR ends at the branch's cap, far along R, and the coronary at the main vessel's, far along A.
        outlets = {tokens[15]: tokens for tokens in solverInput["segments"].values() if tokens[15] != "NOBOUND"}
        self.assertEqual(set(outlets), {"RCR", "CORONARY"})
        rcrEnd = np.abs(solverInput["nodes"][outlets["RCR"][6]])
        coronaryEnd = np.abs(solverInput["nodes"][outlets["CORONARY"][6]])
        self.assertGreater(rcrEnd[0], rcrEnd[1])
        self.assertGreater(coronaryEnd[1], coronaryEnd[0])
        # Each outlet's data table holds the values set for its cap.
        np.testing.assert_allclose([row[1] for row in solverInput["tables"][outlets["RCR"][16]]], [100.0, 1.0e-4, 1000.0, 0.0])
        coronary = self._coronary()
        np.testing.assert_allclose(
            [row[1] for row in solverInput["tables"][outlets["CORONARY"][16]][:5]],
            [coronary.Ra, coronary.Ram, coronary.Ca, coronary.Cim, coronary.Rv], rtol=1e-6,
        )

        self.delayDisplay("Writing the solver input with adaptive meshing")
        logic.set_job_parameters(jobNode, {**logic.get_job_parameters(jobNode), "numberOfSegments": 3, "adaptiveMeshing": True})
        logic.write_case(jobNode)
        segments = self._readSolverInput(os.path.join(folder, SOLVER_INPUT_NAME))["segments"]
        # Each branch is split into at least the three segments asked for.
        for branch in range(3):
            self.assertGreaterEqual(len([name for name in segments if re.findall(r"\d+", name)[-2] == str(branch)]), 3)

        self.delayDisplay("Writing the solver input of a cm model")
        logic.set_job_parameters(jobNode, {**logic.get_job_parameters(jobNode), "units": "cm"})
        logic.write_case(jobNode)
        nodes = self._readSolverInput(os.path.join(folder, SOLVER_INPUT_NAME))["nodes"]
        # The solver input is in cm: an mm model's coordinates are scaled by 0.1, a cm model's are not.
        self.assertAlmostEqual(np.abs(np.array(list(nodes.values()))).max() / mmExtent, 10.0, places=6)
        self.delayDisplay("Test passed")

    def test_legacy_job(self):
        """A job written as a SimVascular .romsimjob reads back with its settings, inlet, boundary conditions and
        centerlines, also with the waveforms' line breaks unescaped, as SimVascular writes them."""
        self.delayDisplay("Writing and reading a .romsimjob")
        logic = SV1DSolverLogic()
        jobNode, caps = self._tJob()
        logic.set_job_parameters(
            jobNode, {**logic.get_job_parameters(jobNode), "materialModel": "Olufsen", "adaptiveMeshing": True, "timeStepSize": 0.00025}
        )
        # An inflow whose file's flows are negated.
        logic.set_boundary_condition(jobNode, caps["inlet"], bcs.Inflow((0.0, 0.5, 1.0), (-1.0, -3.5, -1.0), "inflow.flow").flipped())
        folder = Path(self._tempDir())
        logic.write_legacy_job(jobNode, folder / "copy.romsimjob")
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        jobsFolderItemID = shNode.GetItemParent(logic.get_job_folder(jobNode))
        copyNode = logic.read_legacy_job(folder / "copy.romsimjob", jobsFolderItemID)
        self.assertIsNotNone(copyNode, "The job's model was not found among the project's models.")

        # The settings the file holds, Olufsen's and not Linear's, and cm, which SimVascular's jobs always are.
        expected = {**logic.get_job_settings(jobNode), "units": "cm"}
        read =logic.get_job_parameters(copyNode)
        self.assertEqual(read["materialModel"], "Olufsen")
        self.assertNotIn("ehR", read)
        for name, value in read.items():
            self.assertEqual(value, expected[name], name)
        self.assertEqual(logic.get_inlet_face_id(copyNode), caps["inlet"])
        conditions = logic.get_boundary_conditions(copyNode)
        self.assertEqual(conditions, logic.get_boundary_conditions(jobNode))
        self.assertTrue(conditions[caps["inlet"]].negated)
        self.assertEqual((conditions[caps["inlet"]].source, conditions[caps["main"]].source), ("inflow.flow", "pim.dat"))
        np.testing.assert_allclose(
            vtk_to_numpy(logic.get_centerlines_node(copyNode).GetPolyData().GetPoints().GetData()),
            vtk_to_numpy(logic.get_centerlines_node(jobNode).GetPolyData().GetPoints().GetData()), atol=1e-6,
        )

        # Without its folder, the inlet is the one the file names.
        rawPath = folder / "raw.romsimjob"
        rawPath.write_text((folder / "copy.romsimjob").read_text(encoding="utf-8").replace("&#10;", "\n"), encoding="utf-8")
        rawNode = logic.read_legacy_job(rawPath, jobsFolderItemID)
        self.assertEqual(logic.get_inlet_face_id(rawNode), caps["inlet"])
        self.assertEqual(logic.get_boundary_conditions(rawNode), conditions)
        self.delayDisplay("Test passed")

    def test_convert(self):
        """sv_rom_extract_results writes the segment CSVs, the NumPy file and the centerlines with the results."""
        self.delayDisplay("Converting fake svOneDSolver output")
        logic = SV1DSolverLogic()
        jobNode, _caps = self._tJob()
        folder = logic.write_case(jobNode)
        output = self._writeSolverOutput(folder)
        times = output["times"]
        outletSegments = [name for name, tokens in self._readSolverInput(os.path.join(folder, SOLVER_INPUT_NAME))["segments"].items() if tokens[15] != "NOBOUND"]

        outputFolder = logic.convert_results(jobNode, folder, self._tempDir(), ["flow", "pressure"], 0.0, 0.1,
                                             outletSegments=True, projectToCenterlines=True)
        # The outlet segments' CSV: a row per saved time from 0, each segment's last node value.
        with open(os.path.join(outputFolder, "T job_flow.csv")) as file:
            rows = [line.strip().split(",") for line in file]
        self.assertEqual(rows[0], ["time"] + outletSegments)
        self.assertEqual(len(rows) - 1, len(times))
        for row, time, column in zip(rows[1:], times, range(len(times))):
            self.assertAlmostEqual(float(row[0]), time)
            self.assertEqual([float(value) for value in row[1:]], [self._fakeFlow(output["branches"][name], column) for name in outletSegments])
        # The NumPy file holds every branch's results.
        results = np.load(os.path.join(outputFolder, "T job.npy"), allow_pickle=True).item()
        self.assertEqual(sorted(results["flow"]), [0, 1, 2])

        # On a branch, the flow is the branch's and the pressure is linear in the fraction of its length; within
        # the bifurcation, the flow lies between the branches'.
        reader = vtk.vtkXMLPolyDataReader()
        reader.SetFileName(os.path.join(outputFolder, "T job.vtp"))
        reader.Update()
        pointData = reader.GetOutput().GetPointData()
        branchIDs = vtk_to_numpy(pointData.GetArray("BranchId"))
        paths = vtk_to_numpy(pointData.GetArray("Path"))
        for column in range(1, len(times)):
            flow = vtk_to_numpy(pointData.GetArray(f"flow_{times[column]}"))
            pressure = vtk_to_numpy(pointData.GetArray(f"pressure_{times[column]}"))
            for branch in (0, 1, 2):
                onBranch = branchIDs == branch
                np.testing.assert_allclose(flow[onBranch], self._fakeFlow(branch, column))
                np.testing.assert_allclose(pressure[onBranch], column + paths[onBranch] / paths[onBranch].max(), atol=1e-9)
            inJunction = branchIDs == -1
            self.assertTrue(np.all(flow[inJunction] >= self._fakeFlow(0, column) - 1e-9))
            self.assertTrue(np.all(flow[inJunction] <= self._fakeFlow(2, column) + 1e-9))

        self.delayDisplay("Converting all segments over part of the time")
        outputFolder = logic.convert_results(jobNode, folder, self._tempDir(), ["pressure"], 0.02, 0.05, outletSegments=False)
        # Every segment, and only the times in the range.
        with open(os.path.join(outputFolder, "T job_pressure.csv")) as file:
            rows = [line.strip().split(",") for line in file]
        self.assertEqual(sorted(rows[0][1:]), sorted(output["branches"]))
        self.assertEqual([float(row[0]) for row in rows[1:]], [time for time in times if 0.02 <= time <= 0.05])
        self.delayDisplay("Test passed")

    def test_convert_to_mesh(self):
        """sv_rom_extract_results projects the results onto a TetGen volume mesh of the model, with a velocity whose
        mean over each centerline point's volume points is its flow over its section area, in cm² for an mm or a cm
        model."""
        from SVMeshing import SVMeshingLogic, TetGenMeshingOptions

        self.delayDisplay("Projecting fake svOneDSolver output onto a volume mesh")
        logic = SV1DSolverLogic()
        jobNode, _caps = self._tJob()
        folder = logic.write_case(jobNode)
        times = self._writeSolverOutput(folder)["times"]
        # A TetGen mesh of the job's model, with a volume.
        surfaceNode, _volumeNode = SVMeshingLogic().create_mesh(
            logic.get_job_model(jobNode), TetGenMeshingOptions(global_edge_size=0.6), "T mesh"
        )
        outputFolder = logic.convert_results(jobNode, folder, self._tempDir(), ["flow", "pressure"], 0.0, 0.1,
                                             projectToMesh=True, meshNode=surfaceNode)
        reader = vtk.vtkXMLUnstructuredGridReader()
        reader.SetFileName(os.path.join(outputFolder, "T job.vtu"))
        reader.Update()
        pointData = reader.GetOutput().GetPointData()
        for name in ("Pressure", "Velocity", "MapIds", f"velocity_{times[-1]}"):
            self.assertIsNotNone(pointData.GetArray(name), name)

        # MapIds gives each volume point's centerline point. The parabolic velocity of a centerline point's volume
        # points averages to its flow over its section area; points that are all on the wall have no velocity.
        mapIDs = vtk_to_numpy(pointData.GetArray("MapIds"))
        speed = np.linalg.norm(vtk_to_numpy(pointData.GetArray(f"velocity_{times[-1]}")), axis=1)
        # The flow in cm³/s over the area converted from the job's units to cm².
        areaToCm2 = 0.01 if logic.get_job_settings(jobNode)["units"] == "mm" else 1.0
        meanSpeed = vtk_to_numpy(pointData.GetArray(f"flow_{times[-1]}")) / (vtk_to_numpy(pointData.GetArray("CenterlineSectionArea")) * areaToCm2)
        checked = 0
        for mapID in np.unique(mapIDs):
            points = mapIDs == mapID
            if np.all(np.isfinite(speed[points])) and speed[points].max() > 0:
                self.assertAlmostEqual(speed[points].mean() / meanSpeed[points][0], 1.0, places=6)
                checked += 1
        self.assertGreater(checked, 0)

        self.delayDisplay("Projecting onto the mesh of a cm model")
        logic.set_job_parameters(jobNode, {**logic.get_job_parameters(jobNode), "units": "cm"})
        outputFolder = logic.convert_results(jobNode, folder, self._tempDir(), ["flow"], 0.0, 0.1,
                                             projectToMesh=True, meshNode=surfaceNode)
        reader.SetFileName(os.path.join(outputFolder, "T job.vtu"))
        reader.Update()
        cmSpeed = np.linalg.norm(vtk_to_numpy(reader.GetOutput().GetPointData().GetArray(f"velocity_{times[-1]}")), axis=1)
        # The same flow over the area read as cm² rather than mm².
        moving = np.isfinite(speed) & (speed > 0)
        np.testing.assert_allclose(cmSpeed[moving], speed[moving] * 0.01, rtol=1e-6)
        self.delayDisplay("Test passed")