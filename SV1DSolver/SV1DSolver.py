import json
import logging
import os
from typing import Annotated

import qt
import vtk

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

from SV1DSolverLib.svromsetup import boundary_conditions as bcs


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
        self.parent.dependencies = ["SVHome", "SVModeling"]
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Sets up, runs and reads back a 1D reduced-order blood flow simulation of an SVModeling model.
<ul>
<li><b>Job</b>: a simulation of one model, in the project's ROMSimulations folder, holding its settings.</li>
<li><b>Inputs</b>: the model's inlet cap, and centerlines from the inlet to the other caps.</li>
<li><b>Boundary conditions</b>: an inflow at the inlet and an RCR or resistance at each outlet.</li>
<li><b>Simulation files</b>: the 1D mesh and solver input, written with svromutils.</li>
<li><b>Run</b>: svOneDSolver, installed from the
<a href="https://simtk.org/frs/?group_id=188">SimVascular installers</a>.</li>
<li><b>Convert results</b>: flow and pressure mapped onto the centerlines.</li>
</ul>
""")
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
    """Dialog for setting one cap's boundary condition: an inflow waveform loaded from a file, or an RCR
    or resistance typed one value to a box. Values are cgs."""

    def __init__(self, capName: str, condition, defaultKind: str, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.setWindowTitle("Set Inlet/Outlet BCs")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        # The waveform as read from its file, before any flip.
        self._waveform = None
        if isinstance(condition, bcs.Inflow):
            self._waveform = condition.flipped() if condition.negated else condition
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
        for outletKind in (bcs.RCR_KIND, bcs.RESISTANCE_KIND):
            page = qt.QWidget()
            pageLayout = qt.QFormLayout(page)
            fields = bcs.fields_of(condition) if condition is not None and condition.kind == outletKind else []
            self.valueLineEdits[outletKind] = []
            for index, name in enumerate(bcs.VALUE_ORDER[outletKind]):
                lineEdit = qt.QLineEdit(fields[index] if index < len(fields) else "")
                pageLayout.addRow(f"{name}:", lineEdit)
                self.valueLineEdits[outletKind].append(lineEdit)
            self.stackedWidget.addWidget(page)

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

    def validateInputs(self) -> None:
        kind = self.kindComboBox.currentText
        if kind == bcs.INFLOW:
            if self._waveform is None:
                slicer.util.warningDisplay("Please load a flow file.", windowTitle="No Flow File")
                return
            self.condition = self._waveform.flipped() if self.flipCheckBox.checked else self._waveform
        else:
            fields = [lineEdit.text for lineEdit in self.valueLineEdits[kind]]
            try:
                self.condition = bcs.from_fields(kind, fields)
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

        self.ui.newJobPushButton.clicked.connect(self.onNewJob)
        self.ui.materialModelComboBox.currentTextChanged.connect(self._updateMaterialModelFields)
        self.ui.inletCapComboBox.currentIndexChanged.connect(self.onInletCapChanged)
        self.ui.capBCTableWidget.cellDoubleClicked.connect(self.onCapBoundaryConditionDoubleClicked)
        self.ui.calculateCenterlinesPushButton.clicked.connect(self.onCalculateCenterlines)

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()
        self._updateMaterialModelFields(self.ui.materialModelComboBox.currentText)

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self.removeObservers()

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
        """Limits the job selector to the active project's jobs."""
        self.ui.jobMRMLNodeComboBox.addAttribute("vtkMRMLTextNode", "SV1DSolverJob", self._activeProjectID())

    def _onParameterNodeModified(self, caller=None, event=None) -> None:
        """Loads the panel from a newly selected job, or saves the panel's settings to the selected job."""
        jobNode = self._parameterNode.job if self._parameterNode else None
        if jobNode is not self._observedJobNode:
            self._observedJobNode = jobNode
            modelNode = self.logic.get_job_model(jobNode) if jobNode else None
            self.ui.modelNameLabel.text = modelNode.GetName() if modelNode else ""
            self._populateInletCapComboBox()
            self._populateBoundaryConditionTable()
            self.ui.resultsDirDirectoryButton.directory = self.logic.get_simulation_directory(jobNode) if jobNode else ""
            if jobNode:
                self._restoreJobParameters(jobNode)
        elif jobNode:
            p = self._parameterNode
            self.logic.set_job_parameters(
                jobNode, {name: getattr(p, name) for name in SV1DSolverParameterNode.allParameters if name != "job"}
            )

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

    def _populateBoundaryConditionTable(self) -> None:
        """Lists the selected job's model's caps, each with its face ID and boundary condition."""
        table = self.ui.capBCTableWidget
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

    def onCapBoundaryConditionDoubleClicked(self, row: int, column: int) -> None:
        """Sets the double-clicked cap's boundary condition from the dialog."""
        jobNode = self._observedJobNode
        capItem = self.ui.capBCTableWidget.item(row, 0)
        faceID = capItem.data(qt.Qt.UserRole)
        condition = self.logic.get_boundary_conditions(jobNode).get(faceID)
        defaultKind = bcs.INFLOW if faceID == self.logic.get_inlet_face_id(jobNode) else bcs.RCR_KIND
        returncode, condition = CapBoundaryConditionDialog(capItem.text(), condition, defaultKind).customexec_()
        if returncode:
            self.logic.set_boundary_condition(jobNode, faceID, condition)
            self._populateBoundaryConditionTable()

    def onCalculateCenterlines(self) -> None:
        """Computes the selected job's centerlines."""
        jobNode = self._parameterNode.job
        if jobNode is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to compute centerlines."), waitCursor=True):
            self.logic.compute_centerlines(jobNode)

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
            problems.append(f"Only the inlet can be an inflow; give these an RCR or a resistance: {', '.join(outletInflows)}.")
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
    def get_centerlines_node(jobNode):
        """Returns the model node holding a job's centerlines, its SV1DSolverCenterlines node
        reference, or None if they have not been computed."""
        return jobNode.GetNodeReference("SV1DSolverCenterlines")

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