import glob
import importlib
import json
import logging
import os
import re
import shutil
import sys
import tempfile
import types
from typing import Annotated

import qt
import numpy as np
import vtk
from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy

# The svromsetup and svmeshcomplete packages in SV1DSolverLib are copied from SlicerSimVascular, and
# sv_rom_extract_results from SimVascular (the changes are listed in the README). They are top-level packages there,
# so their folder is put on the path.
_LIB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "SV1DSolverLib")
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)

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

from slicer import vtkMRMLTextNode

from SVModelingLib.models import getModelFaceSettings

from SVHomeLib.utils import ras_to_lps_matrix
from svromsetup import boundary_conditions as bcs
from svromsetup import case
from svromsetup import results_1d as solverResults

# svOneDSolver's input file, written in the job's simulation folder.
SOLVER_INPUT_NAME = "solver_1d.in"
# Pinned, since svromutils is called by its argument names.
SVROMUTILS_REQUIREMENT = "svromutils==0.1.2"
# For adaptive meshing. From 2.5.0 it needs only numpy and scipy (earlier versions also need pyDOE).
PWLF_REQUIREMENT = "pwlf==2.7.0"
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
    job (see SV1DSolverLogic.get_job_parameters). Defaults are SimVascular's; lengths are in the model's mm."""

    job: vtkMRMLTextNode
    elementSize: float = 1.0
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
    """Dialog for setting one cap's boundary condition: an inflow waveform loaded from a file, an RCR
    or resistance typed one value to a box, or a coronary typed so with its intramyocardial pressure
    loaded from a file. Values are cgs."""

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
        inflowLayout = qt.QFormLayout(inflowPage)
        fileLayout = qt.QHBoxLayout()
        self.flowFileLabel = qt.QLabel(self._waveform.source if self._waveform else "")
        browseButton = qt.QToolButton()
        browseButton.text = "..."
        browseButton.clicked.connect(self.onLoadFlowFile)
        fileLayout.addWidget(self.flowFileLabel, 1)
        fileLayout.addWidget(browseButton)
        inflowLayout.addRow("Flow rate (from file):", fileLayout)
        self.flipCheckBox = qt.QCheckBox("Flip sign")
        self.flipCheckBox.toolTip = "Use the file's flows multiplied by -1, for a file written with inflow negative."
        self.flipCheckBox.checked = isinstance(condition, bcs.Inflow) and condition.negated
        inflowLayout.addRow(self.flipCheckBox)
        self.stackedWidget.addWidget(inflowPage)

        self.valueLineEdits = {}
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
        if kind == bcs.INFLOW:
            if self._waveform is None:
                slicer.util.warningDisplay("Please load a flow file.", windowTitle="No Flow File")
                return
            self.condition = self._waveform.flipped() if self.flipCheckBox.checked else self._waveform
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

        # Buttons

        # Shows "Select a Job" rather than the node class's "Select a Text" when no job is selected.
        self.ui.jobMRMLNodeComboBox.setNodeTypeLabel("Job", "vtkMRMLTextNode")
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
        # Reloads the job on entering, so face edits made in SVModeling show.
        self._observedJobNode = None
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
        comboBox.addAttribute("vtkMRMLTextNode", "SV1DSolverJob", self._activeProjectID())
        if comboBox.currentNode() is None and comboBox.nodeCount():
            comboBox.setCurrentNode(comboBox.nodeFromIndex(0))

    def _onParameterNodeModified(self, caller=None, event=None) -> None:
        """Loads the panel from a newly selected job, or saves the panel's settings to the selected job."""
        jobNode = self._parameterNode.job if self._parameterNode else None
        if jobNode is not self._observedJobNode:
            self._observedJobNode = jobNode
            modelNode = self.logic.get_job_model(jobNode) if jobNode else None
            self.ui.modelNameLabel.text = modelNode.GetName() if modelNode else ""
            self._populateInletCapComboBox()
            self._populateBoundaryConditionTable()
            self._updateCenterlinesStatus()
            # The run's own folder to read from, and no folder to write to until one is chosen.
            self.ui.resultsDirPathLineEdit.currentPath = (self.logic.get_simulation_directory(jobNode) or "") if jobNode else ""
            self.ui.convertDirPathLineEdit.currentPath = ""
            if jobNode:
                self._restoreJobParameters(jobNode)
            self._updateTimeRange(resetStop=True)
        elif jobNode:
            p = self._parameterNode
            self.logic.set_job_parameters(
                jobNode, {name: getattr(p, name) for name in SV1DSolverParameterNode.allParameters if name != "job"}
            )
            self._updateTimeRange(resetStop=False)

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
                self.ui.statusLabel.text = _("Computed the centerlines of {job}.").format(job=jobNode.GetName())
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
            output = []
            jobName = jobNode.GetName()

            def onOutput():
                text = process.readAllStandardOutput().data()
                text = text.decode(errors="replace") if isinstance(text, bytes) else str(text)
                lines = [line for line in text.splitlines() if line.strip()]
                output.extend(lines)
                del output[:-20]
                if lines:
                    self.ui.statusLabel.text = f"{jobName}: {lines[-1].strip()}"

            def onFinished(exitCode, exitStatus):
                self._process = None
                self.ui.runSimPushButton.text = _("Run Simulation")
                self._updateSolverStatus()
                if exitStatus == qt.QProcess.NormalExit and exitCode == 0:
                    self.ui.statusLabel.text = _("svOneDSolver finished {job}.").format(job=jobName)
                else:
                    self.ui.statusLabel.text = _("svOneDSolver failed on {job} (exit {code}): {output}").format(
                        job=jobName, code=exitCode, output=" ".join(output[-5:])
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

    # A job is a text node in a project's ROMSimulations folder, as a SimVascular ROM job is. Its text is
    # unused: it holds its project (SV1DSolverJob), model, inlet, settings and centerlines as attributes
    # and node references, and its centerlines are shown under it in the data tree.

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
        jobNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTextNode", name)
        jobNode.SetAttribute("SV1DSolverJob", shNode.GetItemAttribute(shNode.GetItemParent(folderItemID), "SVProjectID"))
        jobNode.SetNodeReferenceID("SV1DSolverModel", modelNode.GetID())
        shNode.SetItemParent(shNode.GetItemByDataNode(jobNode), folderItemID)
        logging.info(f"create_job: {name}, model={modelNode.GetName()}")
        return jobNode

    @staticmethod
    def get_job_model(jobNode):
        """The model a job simulates, or None if it was removed."""
        return jobNode.GetNodeReference("SV1DSolverModel")

    @staticmethod
    def get_job_parameters(jobNode) -> dict:
        """A job's settings, by SV1DSolverParameterNode field name. Empty for a new job."""
        return json.loads(jobNode.GetAttribute("SV1DSolver.Parameters") or "{}")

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
        return os.path.join(projectDirectory, "ROMSimulations", jobNode.GetName()) if projectDirectory else ""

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

        centerlinesNode = self.get_centerlines_node(jobNode)
        if centerlinesNode is None:
            centerlinesNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", f"{jobNode.GetName()} centerlines")
            centerlinesNode.CreateDefaultDisplayNodes()
            shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
            shNode.SetItemParent(shNode.GetItemByDataNode(centerlinesNode), shNode.GetItemByDataNode(jobNode))
            jobNode.SetNodeReferenceID("SV1DSolverCenterlines", centerlinesNode.GetID())
        centerlinesNode.SetAndObservePolyData(centerlines)

        simulationDirectory = self.get_simulation_directory(jobNode)
        if simulationDirectory:
            os.makedirs(simulationDirectory, exist_ok=True)
            slicer.util.saveNode(centerlinesNode, os.path.join(simulationDirectory, "centerlines.vtp"))
        logging.info(
            f"compute_centerlines: {jobNode.GetName()}, model={modelNode.GetName()}, "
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
        logging.info(f"solver_command: {jobNode.GetName()}, solver={solver}, folder={folder}")
        return solver, [SOLVER_INPUT_NAME], folder

    def convert_results(self, jobNode, resultsFolder: str, convertFolder: str, fields: list[str], startTime: float,
                        stopTime: float, outletSegments: bool = True, projectToCenterlines: bool = False,
                        projectToMesh: bool = False, meshNode=None) -> str:
        """Converts the fields ("area", "flow", "pressure", "wss", "Re") of the run in resultsFolder from startTime
        to stopTime into <convertFolder>/<job>-converted-results_1d (see svromsetup.results_1d), and returns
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
        jobName = jobNode.GetName()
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
            resultsNode = self._get_results_node(jobNode, "SV1DSolverResults", f"{jobName} results")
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
            meshResultsNode = self._get_results_node(jobNode, "SV1DSolverMeshResults", f"{jobName} 3D results")
            meshResultsNode.SetAndObserveMesh(transformFilter.GetOutput())
            self._show_results(meshResultsNode, fields)
        logging.info(f"convert_results: {jobName}, {', '.join(fields)} from {startTime:g} to {stopTime:g} s, to {outputFolder}")
        return outputFolder

    @staticmethod
    def _get_results_node(jobNode, referenceRole: str, name: str):
        """The model node a job's results are shown in, its referenceRole node reference, created under the job
        if absent."""
        resultsNode = jobNode.GetNodeReference(referenceRole)
        if resultsNode is None:
            resultsNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", name)
            resultsNode.CreateDefaultDisplayNodes()
            shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
            shNode.SetItemParent(shNode.GetItemByDataNode(resultsNode), shNode.GetItemByDataNode(jobNode))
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
        job's settings. Files are written in LPS, as Slicer saves models and SimVascular reads them."""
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

        values = {name: info.default.value for name, info in SV1DSolverParameterNode.allParameters.items() if name != "job"}
        values.update(self.get_job_parameters(jobNode))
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
                model_name=re.sub(r"[^A-Za-z0-9_]+", "_", jobNode.GetName()),
                output_directory=folder,
                solver_output_file=SOLVER_INPUT_NAME,
                surface_model=str(surface),
                boundary_surfaces_directory=str(facesDirectory),
                inlet_face_id=int(inletFaceID),
                centerlines_input_file=os.path.join(folder, case.CENTERLINES_NAME),
                units="mm",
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
        logging.info(f"write_case: {jobNode.GetName()}, folder={folder}, {result.strip()}")
        return folder

    @staticmethod
    def import_svromutils() -> None:
        """Makes svromutils importable, installing it from PyPI if the user agrees.

        It is installed without its declared dependencies (numpy, scipy, vtk, vmtk), which would replace
        Slicer's own. It imports vmtk.vtkvmtk at the top but uses it only to compute centerlines, which
        SV1DSolver computes with sv.vmtk instead, so an empty module stands in for VMTK when it is absent.
        """
        try:
            import vmtk  # noqa: F401
        except ImportError:
            package = types.ModuleType("vmtk")
            package.__path__ = []
            package.vtkvmtk = types.ModuleType("vmtk.vtkvmtk")
            sys.modules["vmtk"] = package
            sys.modules["vmtk.vtkvmtk"] = package.vtkvmtk
        try:
            import svromutils  # noqa: F401
            return
        except ImportError:
            pass
        if not slicer.util.confirmOkCancelDisplay(
            _("Writing the solver input needs svromutils, which is not installed. Install it from PyPI now?")
        ):
            raise RuntimeError("svromutils is not installed.")
        slicer.util.pip_install(f"--no-deps {SVROMUTILS_REQUIREMENT}")
        importlib.invalidate_caches()
        import svromutils  # noqa: F401

    @staticmethod
    def import_pwlf() -> None:
        """Makes pwlf importable, installing it from PyPI if the user agrees. svromutils places adaptive
        mesh segments with it, and without it quietly spaces them evenly. Its dependencies, numpy and scipy,
        are Slicer's own, so it is installed without them."""
        try:
            import pwlf  # noqa: F401
            return
        except ImportError:
            pass
        if not slicer.util.confirmOkCancelDisplay(
            _("Adaptive meshing needs pwlf, which is not installed. Install it from PyPI now?")
        ):
            raise RuntimeError("Adaptive meshing needs pwlf.")
        slicer.util.pip_install(f"--no-deps {PWLF_REQUIREMENT}")
        importlib.invalidate_caches()
        import pwlf  # noqa: F401

#
# SV1DSolverTest
#


class SV1DSolverTest(ScriptedLoadableModuleTest):
    """
    This is the test case for your scripted module.
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        """Do whatever is needed to reset the state - typically a scene clear will be enough."""
        slicer.mrmlScene.Clear()

    def runTest(self):
        """Run as few or as many tests as needed here."""
        self.setUp()