import json
import logging

import numpy as np
import qt
import vtk
from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.parameterNodeWrapper import parameterNodeWrapper

from SVHomeLib.undo_history import UndoHistory, set_slicer_undo_shortcut_enabled
from SVSegmentationLib.contours import (
    LOFTING_PARAMETER_DEFAULTS,
    ContourType,
    get_lofting_parameters,
    get_or_create_segmentations_folder,
)
from SVSegmentationLib.lofting import fill_holes, loft_contour_group
from SVSegmentationLib.lofting_parameters_dialog import LoftingParametersDialog
from SVModelingLib.model_io import read_legacy_model_file, write_legacy_model_file
from SVModelingLib.models import (
    faceColorTable,
    get_blend_parameters,
    getModelFaceSettings,
    set_model_node_attributes,
    set_model_project,
    updateFaceColorTable,
)

SV_MODELING_UNDO_HISTORY_DEPTH = 6


#
# SVModeling
#


class SVModeling(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVModeling")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        self.parent.dependencies = ["SVHome", "SVPathPlanning", "SVSegmentation", "DynamicModeler"]
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Builds a vessel model from contour groups and prepares it for meshing.
<ul>
<li>A model is the union of its contour groups' lofted surfaces, divided into faces typed wall or cap.</li>
<li><b>Face Ops</b> delete, combine, fill, extract and remesh faces.</li>
<li><b>Global Ops</b> and <b>Local Ops</b> smooth, decimate, subdivide and remesh the whole model, or only
the faces selected or inside a box.</li>
<li><b>Trim</b> cuts the model with a plane or a box, and <b>Blend</b> rounds the junctions of faces.</li>
<li><b>Extract center lines</b> computes the centerlines from the selected caps to the others.</li>
</ul>
Operations can be undone and redone. SVMeshing meshes the models.
""")
        self.parent.acknowledgementText = _("""
The union, blending, local operations and centerlines are provided by SimVascular (https://simvascular.github.io),
remeshing by MMG (https://www.mmgtools.org) and centerlines by VMTK (http://www.vmtk.org).
""")


#
# SVModelingParameterNode
#


@parameterNodeWrapper
class SVModelingParameterNode:
    """
    The parameters needed by module.
    """

#
# SegmentationSelectionDialog
#


class SegmentationSelectionDialog(qt.QDialog):
    """Dialog for choosing what a model is generated from: which of the project's contour groups to
    use, the number of sampling points, and whether every group is lofted with the same parameters.
    Opens with the choices modelNode was last generated with."""

    def __init__(self, modelNode, groupItemIDs: list[int], parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.setWindowTitle("Create Model")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        # Contour group of each table row.
        self._groupItemIDs = groupItemIDs
        self._uniformLoftingParameters = {
            name: modelNode.GetAttribute(f"SVModeling.Lofting.{name}") or default
            for name, default in LOFTING_PARAMETER_DEFAULTS.items()
        }
        self.setup(modelNode)

    def setup(self, modelNode) -> None:
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        usedGroupNames = json.loads(modelNode.GetAttribute("SVModeling.Segmentations") or "[]")

        self.segmentationTable = qt.QTableWidget(len(self._groupItemIDs), 2)
        self.segmentationTable.setHorizontalHeaderLabels(["Segmentation", "Use"])
        self.segmentationTable.horizontalHeader().setSectionResizeMode(0, qt.QHeaderView.Stretch)
        self.segmentationTable.horizontalHeader().setSectionResizeMode(1, qt.QHeaderView.ResizeToContents)
        for row, groupItemID in enumerate(self._groupItemIDs):
            groupName = shNode.GetItemName(groupItemID)
            nameItem = qt.QTableWidgetItem(groupName)
            nameItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsSelectable)
            self.segmentationTable.setItem(row, 0, nameItem)
            useItem = qt.QTableWidgetItem()
            useItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsUserCheckable)
            useItem.setCheckState(qt.Qt.Checked if groupName in usedGroupNames else qt.Qt.Unchecked)
            self.segmentationTable.setItem(row, 1, useItem)

        self.numSamplingPointsSpinBox = qt.QSpinBox()
        self.numSamplingPointsSpinBox.setMaximum(10000)
        self.numSamplingPointsSpinBox.value = int(modelNode.GetAttribute("SVModeling.NumSampling") or 0)
        self.useUniformLoftingParamCheckBox = qt.QCheckBox("Use uniform lofting parameters")
        self.useUniformLoftingParamCheckBox.checked = modelNode.GetAttribute("SVModeling.UseUniform") == "1"
        setUniformLoftingParametersButton = qt.QPushButton("Set Uniform Lofting Parameters")
        setUniformLoftingParametersButton.clicked.connect(self.onSetUniformLoftingParametersButtonClicked)
        formLayout = qt.QFormLayout()
        formLayout.addRow("Number of sampling points:", self.numSamplingPointsSpinBox)
        formLayout.addRow(self.useUniformLoftingParamCheckBox, setUniformLoftingParametersButton)

        self.buttonBox = qt.QDialogButtonBox()
        self.buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        self.buttonBox.accepted.connect(self.accept)
        self.buttonBox.rejected.connect(self.reject)
        self.segmentationTable.itemChanged.connect(self._updateOkButtonState)
        self._updateOkButtonState()

        mainLayout = qt.QVBoxLayout()
        mainLayout.addWidget(self.segmentationTable)
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(self.buttonBox)
        self.setLayout(mainLayout)

    def _getUsedGroupItemIDs(self) -> list[int]:
        return [
            groupItemID
            for row, groupItemID in enumerate(self._groupItemIDs)
            if self.segmentationTable.item(row, 1).checkState() == qt.Qt.Checked
        ]

    def _updateOkButtonState(self, *args) -> None:
        self.buttonBox.button(qt.QDialogButtonBox.Ok).enabled = bool(self._getUsedGroupItemIDs())

    def onSetUniformLoftingParametersButtonClicked(self) -> None:
        dlg = LoftingParametersDialog(self._uniformLoftingParameters, parent=self)
        returncode, parameters = dlg.customexec_()
        if returncode:
            self._uniformLoftingParameters = parameters

    def customexec_(self) -> tuple:
        """Returns (returncode, groupItemIDs, numSamplingPts, uniformParameters). uniformParameters is
        None unless "Use uniform lofting parameters" is checked."""
        returncode = self.exec_()
        uniformParameters = self._uniformLoftingParameters if self.useUniformLoftingParamCheckBox.checked else None
        return (returncode, self._getUsedGroupItemIDs(), self.numSamplingPointsSpinBox.value, uniformParameters)


class CreateModelDialog(qt.QDialog):
    """Dialog for creating a new, empty PolyData model: prompts for its name. A name in existingNames,
    the names already in the Models folder, is refused while the dialog stays open."""

    def __init__(self, existingNames: set[str], parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.existingNames = existingNames
        self.setWindowTitle("Create PolyData Model")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        self.setup()

    def setup(self) -> None:
        formLayout = qt.QFormLayout()
        self.nameLineEdit = qt.QLineEdit()
        formLayout.addRow("Model Name:", self.nameLineEdit)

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
            slicer.util.warningDisplay("Please enter a model name.", windowTitle="Invalid Name")
            return
        if name in self.existingNames:
            slicer.util.warningDisplay(f"'{name}' already exists. Please use a different name.", windowTitle="Invalid Name")
            return
        self.accept()

    def customexec_(self) -> tuple:
        """Returns (returncode, name)."""
        returncode = self.exec_()
        return (returncode, self.nameLineEdit.text.strip())


#
# SVModelingWidget
#


class SVModelingWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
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
        # Whether a refresh of the model's details is already scheduled.
        self._modelDetailsRefreshScheduled = False
        self._shortcuts = []
        # (interactor, event name, observer tag) of each 3D view key observer (see _registerShortcuts).
        self._faceKeyObservations = []

    def setup(self) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.setup(self)

        # Load widget from .ui file (created by Qt Designer).
        # Additional widgets can be instantiated manually and added to self.layout.
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SVModeling.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)

        # Set scene in MRML widgets. Make sure that in Qt designer the top-level qMRMLWidget's
        # "mrmlSceneChanged(vtkMRMLScene*)" signal in is connected to each MRML widget's.
        # "setMRMLScene(vtkMRMLScene*)" slot.
        uiWidget.setMRMLScene(slicer.mrmlScene)

        # The undo key _registerShortcuts binds, shown as the platform writes it (Cmd on macOS)
        self._undoShortcutKey = "Ctrl+Z"
        undoKeyText = qt.QKeySequence(self._undoShortcutKey).toString(qt.QKeySequence.NativeText)
        self.ui.undoToolButton.toolTip = f"{self.ui.undoToolButton.toolTip} (Shortcut: {undoKeyText})"

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SVModelingLogic()

        # Connections
        self.ui.inputModelSelector.currentNodeChanged.connect(self._updateModelDetails)
        self.ui.inputModelSelector.nodeAddedByUser.connect(self.onModelNodeAddedByUser)
        self.ui.inputModelSelector.currentNodeChanged.connect(self._onInputModelSelected)
        self.ui.undoToolButton.setIcon(qt.QIcon(self.resourcePath("Icons/SlicerUndo.png")))
        self.ui.redoToolButton.setIcon(qt.QIcon(self.resourcePath("Icons/SlicerRedo.png")))
        self.ui.undoToolButton.clicked.connect(self.onUndoButtonClicked)
        self.ui.redoToolButton.clicked.connect(self.onRedoButtonClicked)
        self.ui.modelVisibilityCheckBox.toggled.connect(self.onModelVisibilityToggled)
        self.ui.modelOpacitySliderWidget.valueChanged.connect(self.onModelOpacityChanged)
        self.ui.modelRepresentationComboBox.currentIndexChanged.connect(self.onModelRepresentationChanged)

        # Face list. Each row's face ID is kept as the name item's user data.
        faceTable = self.ui.faceListTableWidget
        faceTable.horizontalHeader().setSectionResizeMode(0, qt.QHeaderView.Stretch)
        for column in (1, 2, 3):
            faceTable.horizontalHeader().setSectionResizeMode(column, qt.QHeaderView.ResizeToContents)
        faceTable.itemChanged.connect(self.onFaceItemChanged)
        faceTable.cellDoubleClicked.connect(self.onFaceCellDoubleClicked)
        faceTable.itemSelectionChanged.connect(self._updateFaceHighlight)
        faceTable.itemSelectionChanged.connect(self._updateFaceOpsButtons)

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartSaveEvent, self.onSceneStartSave)

        # Buttons
        self.ui.createModelPushButton.clicked.connect(self.onCreateModelButtonClicked)
        self.ui.deletePushButton.clicked.connect(self.onDeleteFacesButtonClicked)
        self.ui.fillHoleswIDsPushButton.clicked.connect(self.onFillHolesWithIDsButtonClicked)
        self.ui.combinePushButton.clicked.connect(self.onCombineFacesButtonClicked)
        self.ui.estimateSizePushButton.clicked.connect(lambda: self.onEstimateSizeButtonClicked(self.ui.edgeSizeLineEdit))
        self.ui.remeshPushButton.clicked.connect(self.onRemeshButtonClicked)
        self.ui.extractFacesPushButton.clicked.connect(self.onExtractFacesButtonClicked)

        # Global Ops
        self.ui.fillHolesWOIDPushButton.clicked.connect(self.onFillHolesButtonClicked)
        self.ui.selLgConnectedPushButton.clicked.connect(self.onKeepLargestRegionButtonClicked)
        self.ui.estimateSizeGlobalPushButton.clicked.connect(
            lambda: self.onEstimateSizeButtonClicked(self.ui.targetEdgeSizeLineEdit)
        )
        self.ui.remeshGlobalPushButton.clicked.connect(self.onRemeshGlobalButtonClicked)
        self.ui.decimatePushButton.clicked.connect(self.onDecimateButtonClicked)
        self.ui.subdividePushButton.clicked.connect(self.onDensifyButtonClicked)
        self.ui.lapSmoothPushButton.clicked.connect(self.onLaplacianSmoothButtonClicked)
        self.ui.wsSmoothPushButton.clicked.connect(self.onWindowedSincSmoothButtonClicked)
        self.ui.bfSubdividePushButton.clicked.connect(self.onButterflySubdivideButtonClicked)

        # Local Ops
        faceTable.itemSelectionChanged.connect(self._updateLocalOpsButtons)
        self.ui.regionBoxCheckBox.toggled.connect(self.onRegionBoxToggled)
        self.ui.blendRegionsCheckBox.toggled.connect(self._updateLocalOpsButtons)
        self.ui.smoothLapLocalPushButton.clicked.connect(self.onLocalLaplacianSmoothButtonClicked)
        self.ui.smoothCstrLocalPushButton.clicked.connect(self.onLocalConstrainedSmoothButtonClicked)
        self.ui.decimateLocalPushButton.clicked.connect(self.onLocalDecimateButtonClicked)
        self.ui.linearSubdivLocalPushButton.clicked.connect(self.onLocalLinearSubdivideButtonClicked)
        self.ui.subdivLoopLocalPushButton.clicked.connect(self.onLocalLoopSubdivideButtonClicked)

        # Blend. Each row's two face IDs are kept as the Face 1 and Face 2 items' user data.
        blendTable = self.ui.blendTableWidget
        blendTable.horizontalHeader().setSectionResizeMode(0, qt.QHeaderView.ResizeToContents)
        for column in (1, 2, 3):
            blendTable.horizontalHeader().setSectionResizeMode(column, qt.QHeaderView.Stretch)
        blendTable.itemSelectionChanged.connect(self.onBlendTableSelectionChanged)
        self.ui.setRadiusPushButton.clicked.connect(self.onSetRadiusButtonClicked)
        self.ui.blendFacesPushButton.clicked.connect(self.onBlendFacesButtonClicked)

        # Trim. Each path combo box item's node ID is kept as its item data.
        self.ui.inputModelSelector.currentNodeChanged.connect(self._hideHelperNodes)
        self.ui.selectPathByPlaneComboBox.currentIndexChanged.connect(
            lambda: self._onTrimPathChanged(self.ui.selectPathByPlaneComboBox, self.ui.pathByPlaneSliderWidget)
        )
        self.ui.selectPathByBoxComboBox.currentIndexChanged.connect(
            lambda: self._onTrimPathChanged(self.ui.selectPathByBoxComboBox, self.ui.pathByBoxSliderWidget)
        )
        self.ui.showPlaneCheckBox.toggled.connect(self.onShowPlaneToggled)
        self.ui.showBoxCheckBox.toggled.connect(self.onShowBoxToggled)
        self.ui.pathByPlaneSliderWidget.valueChanged.connect(self._placeTrimPlane)
        self.ui.pathByBoxSliderWidget.valueChanged.connect(self._placeTrimBox)
        self.ui.keepAbovePushButton.clicked.connect(lambda: self.onCutByPlaneButtonClicked(keepAbove=True))
        self.ui.keepBelowPushButton.clicked.connect(lambda: self.onCutByPlaneButtonClicked(keepAbove=False))
        self.ui.cutBoxPushButton.clicked.connect(self.onCutByBoxButtonClicked)

        # Extract center lines
        self.ui.extractCenterlinesPushButton.clicked.connect(self.onExtractCenterlinesButtonClicked)
        self.ui.centerlinesVisibilityCheckBox.toggled.connect(self.onCenterlinesVisibilityToggled)

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self._unregisterShortcuts()
        self.removeObservers()

    def enter(self) -> None:
        """Called each time the user opens this module."""
        # Make sure parameter node exists and observed
        self.initializeParameterNode()
        self._registerShortcuts()

    def exit(self) -> None:
        """Called each time the user opens a different module."""
        self._unregisterShortcuts()
        # Faces are highlighted, and the trim plane and boxes shown, only while this module is shown.
        self.ui.faceListTableWidget.clearSelection()
        self._hideHelperNodes()
        # Do not react to parameter node changes (GUI will be updated when the user enters into the module)
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None

    def _registerShortcuts(self) -> None:
        """Registers the Ctrl+Z undo shortcut and the 3D view face keys (S, Shift+S, D; see
        _onFaceKeyPress), scoped to this module."""
        self._unregisterShortcuts()
        set_slicer_undo_shortcut_enabled(False)
        shortcut = qt.QShortcut(slicer.util.mainWindow())
        shortcut.setKey(qt.QKeySequence(self._undoShortcutKey))
        shortcut.connect("activated()", self.ui.undoToolButton.click)
        self._shortcuts.append(shortcut)
        # Observing the view's interactor, rather than a QShortcut, leaves the keys to the face list's
        # editor while it has focus, and gives the cursor position. The key's char event is observed too,
        # so that it can be stopped before the view's interactor style uses S as its own shortcut.
        layoutManager = slicer.app.layoutManager()
        for i in range(layoutManager.threeDViewCount):
            interactor = layoutManager.threeDWidget(i).threeDView().interactor()
            for event in ("KeyPressEvent", "CharEvent"):
                tag = interactor.AddObserver(event, self._onFaceKeyPress, 1.0)
                self._faceKeyObservations.append((interactor, event, tag))

    def _unregisterShortcuts(self) -> None:
        """Tears down shortcuts created by _registerShortcuts()."""
        if self._shortcuts:
            set_slicer_undo_shortcut_enabled(True)
        for shortcut in self._shortcuts:
            shortcut.disconnect("activated()")
            shortcut.setParent(None)
            shortcut.deleteLater()
        self._shortcuts = []
        for interactor, _, tag in self._faceKeyObservations:
            interactor.RemoveObserver(tag)
        self._faceKeyObservations = []

    def _onFaceKeyPress(self, interactor, event) -> None:
        """Selects the face under the cursor in the face list: S selects only it (or nothing, over empty
        space), Shift+S adds it and D removes it. The key goes no further, so the view does not also use
        it as its own shortcut."""
        key = interactor.GetKeySym().lower()
        modelNode = self.ui.inputModelSelector.currentNode()
        if key not in ("s", "d") or not modelNode or not modelNode.GetPolyData():
            return
        tag = next(t for i, e, t in self._faceKeyObservations if i is interactor and e == event)
        interactor.GetCommand(tag).SetAbortFlag(1)
        # The selection is made once, on the key press. The char event is only stopped.
        if event == "CharEvent":
            return
        layoutManager = slicer.app.layoutManager()
        threeDView = next(
            layoutManager.threeDWidget(i).threeDView()
            for i in range(layoutManager.threeDViewCount)
            if layoutManager.threeDWidget(i).threeDView().interactor() is interactor
        )
        # Only the model's own actor is picked, so slice planes or other models in front are ignored.
        displayableManager = threeDView.displayableManagerByClassName("vtkMRMLModelDisplayableManager")
        picker = vtk.vtkCellPicker()
        picker.AddPickList(displayableManager.GetActorByID(modelNode.GetDisplayNodeID()))
        picker.PickFromListOn()
        renderer = threeDView.renderWindow().GetRenderers().GetFirstRenderer()
        faceID = None
        if picker.Pick(*interactor.GetEventPosition(), 0, renderer):
            faceID = int(modelNode.GetPolyData().GetCellData().GetArray("ModelFaceID").GetValue(picker.GetCellId()))

        if key == "s" and not interactor.GetShiftKey():
            self._selectFaces([faceID] if faceID is not None else [])
        faceTable = self.ui.faceListTableWidget
        row = next((r for r in range(faceTable.rowCount) if faceTable.item(r, 0).data(qt.Qt.UserRole) == faceID), None)
        if row is None:
            return
        if key == "d" or interactor.GetShiftKey():
            flag = qt.QItemSelectionModel.Deselect if key == "d" else qt.QItemSelectionModel.Select
            faceTable.selectionModel().select(faceTable.model().index(row, 0), flag | qt.QItemSelectionModel.Rows)
        faceTable.scrollToItem(faceTable.item(row, 0))

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
        self._hideHelperNodes()
        self.logic.clear_undo_history()
        # Parameter node will be reset, do not use it anymore
        self.setParameterNode(None)

    def onSceneStartSave(self, caller, event) -> None:
        """Called just before the scene is saved. Clears the face selection so that faces are saved
        with their own colors, not the highlight."""
        self.ui.faceListTableWidget.clearSelection()

    def onSceneEndClose(self, caller, event) -> None:
        """Called just after the scene is closed."""
        # If this module is shown while the scene is closed then recreate a new parameter node immediately
        if self.parent.isEntered:
            self.initializeParameterNode()

    def initializeParameterNode(self) -> None:
        """Ensure parameter node exists and observed."""
        # Parameter node stores all user choices in parameter values, node selections, etc.
        # so that when the scene is saved and reloaded, these settings are restored.

        self.setParameterNode(self.logic.getParameterNode())

        # Observe SVHome's parameter node to detect changes to the active project.
        svHomeParameterNode = slicer.util.getModuleLogic("SVHome").getParameterNode()
        self.removeObservers(self.onSVHomeParameterNodeModified)
        self.addObserver(svHomeParameterNode, vtk.vtkCommand.ModifiedEvent, self.onSVHomeParameterNodeModified)
        self.onSVHomeParameterNodeModified()

    def onSVHomeParameterNodeModified(self, caller=None, event=None) -> None:
        """Called when the active SimVascular project changes. Limits inputModelSelector to model nodes
        whose SVModeling attribute is the active project's SVProjectID (see set_model_project), selecting
        the first if none is. Models created from the selector get the same attribute. The Trim tab's
        path combo boxes list the project's paths."""
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectID = shNode.GetItemAttribute(projectItemID, "SVProjectID") if projectItemID else ""
        comboBox = self.ui.inputModelSelector
        comboBox.addAttribute("vtkMRMLModelNode", "SVModeling", projectID)
        # Nodes are being removed while the scene closes.
        if not slicer.mrmlScene.IsClosing() and comboBox.currentNode() is None and comboBox.nodeCount():
            comboBox.setCurrentNode(comboBox.nodeFromIndex(0))

        pathNodes = svHomeLogic.list_project_paths(projectItemID) if projectItemID else []
        for comboBox in (self.ui.selectPathByPlaneComboBox, self.ui.selectPathByBoxComboBox):
            # Keep the chosen path if it is still listed. No path is chosen at first.
            currentNodeID = comboBox.itemData(comboBox.currentIndex) if comboBox.currentIndex >= 0 else None
            wasBlocked = comboBox.blockSignals(True)
            comboBox.clear()
            for pathNode in pathNodes:
                comboBox.addItem(pathNode.GetName(), pathNode.GetID())
            comboBox.setCurrentIndex(comboBox.findData(currentNodeID) if currentNodeID else -1)
            comboBox.blockSignals(wasBlocked)
        self._onTrimPathChanged(self.ui.selectPathByPlaneComboBox, self.ui.pathByPlaneSliderWidget)
        self._onTrimPathChanged(self.ui.selectPathByBoxComboBox, self.ui.pathByBoxSliderWidget)

    def onModelNodeAddedByUser(self, modelNode) -> None:
        """Places a model created from inputModelSelector directly under the active project's Models
        folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        if not projectItemID:
            return
        modelsFolderItemID = shNode.GetItemChildWithName(projectItemID, "Models")
        shNode.SetItemParent(shNode.GetItemByDataNode(modelNode), modelsFolderItemID)

    def _updateModelDetails(self, *args) -> None:
        """Shows the selected model's segmentations and faces. createModelPushButton is enabled only
        while a model is selected."""
        modelNode = self.ui.inputModelSelector.currentNode()
        self.ui.createModelPushButton.enabled = modelNode is not None
        # The Display controls follow the model's display node, which can be changed outside this module.
        displayNode = modelNode.GetDisplayNode() if modelNode else None
        self.removeObservers(self.onModelDisplayNodeModified)
        if displayNode:
            self.addObserver(displayNode, vtk.vtkCommand.ModifiedEvent, self.onModelDisplayNodeModified)
        # The faces follow the model's surface, which operations change, from this panel or not.
        self.removeObservers(self.onModelMeshModified)
        if modelNode:
            self.addObserver(modelNode, slicer.vtkMRMLModelNode.MeshModifiedEvent, self.onModelMeshModified)
        self._updateModelDisplayControls()
        segmentationNames = json.loads(modelNode.GetAttribute("SVModeling.Segmentations") or "[]") if modelNode else []
        self.ui.modelSegmentationsLabel.text = ", ".join(segmentationNames)
        self._populateFaceTable()
        self._updateFaceOpsButtons()
        self._updateGlobalOpsButtons()
        self._updateLocalOpsButtons()
        self._updateTrimControls()
        self._updateCenterlinesControls()
        self._updateUndoRedoButtonStates()

    def onModelDisplayNodeModified(self, caller=None, event=None) -> None:
        self._updateModelDisplayControls()

    def onModelMeshModified(self, caller=None, event=None) -> None:
        """Refreshes the model's details once the change to its surface is complete: an operation sets
        the faces and attributes that go with a surface after the surface itself."""
        if not self._modelDetailsRefreshScheduled:
            self._modelDetailsRefreshScheduled = True
            qt.QTimer.singleShot(0, self._refreshModelDetails)

    def _refreshModelDetails(self) -> None:
        self._modelDetailsRefreshScheduled = False
        modelNode = self.ui.inputModelSelector.currentNode()
        # Each change to the surface is an undo step. After an undo or redo, the state is the history's
        # baseline, so no step is added.
        if modelNode:
            self.logic.undo_history(modelNode).record()
        self._updateModelDetails()

    def _onInputModelSelected(self, modelNode) -> None:
        """Takes the selected model's current state as the baseline of its undo history, shows it, and
        hides the project's other models and their centerlines."""
        if modelNode:
            self.logic.undo_history(modelNode).reset()
            if modelNode.GetDisplayNode():
                modelNode.GetDisplayNode().SetVisibility(True)
            projectID = modelNode.GetAttribute("SVModeling")
            for otherNode in slicer.util.getNodesByClass("vtkMRMLModelNode"):
                if otherNode is modelNode or otherNode.GetAttribute("SVModeling") != projectID:
                    continue
                for node in (otherNode, otherNode.GetNodeReference("SVModelCenterlines")):
                    if node and node.GetDisplayNode():
                        node.GetDisplayNode().SetVisibility(False)
        self._updateUndoRedoButtonStates()

    def _updateUndoRedoButtonStates(self) -> None:
        modelNode = self.ui.inputModelSelector.currentNode()
        history = self.logic.undo_history(modelNode) if modelNode else None
        self.ui.undoToolButton.enabled = history is not None and history.canUndo()
        self.ui.redoToolButton.enabled = history is not None and history.canRedo()

    def onUndoButtonClicked(self) -> None:
        self.logic.undo_history(self.ui.inputModelSelector.currentNode()).undo()
        self._updateUndoRedoButtonStates()

    def onRedoButtonClicked(self) -> None:
        self.logic.undo_history(self.ui.inputModelSelector.currentNode()).redo()
        self._updateUndoRedoButtonStates()

    def _updateModelDisplayControls(self) -> None:
        """Shows the selected model's visibility, opacity and representation in the Display controls.
        They are disabled for a model with no display node, which is one with no surface yet."""
        modelNode = self.ui.inputModelSelector.currentNode()
        displayNode = modelNode.GetDisplayNode() if modelNode else None
        self.ui.displayGroupBox.enabled = displayNode is not None
        if displayNode is None:
            return
        representation = displayNode.GetRepresentation()
        if representation == slicer.vtkMRMLDisplayNode.SurfaceRepresentation and displayNode.GetEdgeVisibility():
            representation = 3
        self.ui.modelVisibilityCheckBox.checked = bool(displayNode.GetVisibility())
        self.ui.modelOpacitySliderWidget.value = displayNode.GetOpacity()
        self.ui.modelRepresentationComboBox.currentIndex = representation

    def onModelVisibilityToggled(self, visible: bool) -> None:
        """Sets the model's visibility."""
        modelNode = self.ui.inputModelSelector.currentNode()
        modelNode.GetDisplayNode().SetVisibility(visible)
        if not visible:
            return
        # A hidden parent folder keeps the model hidden whatever its own visibility, so show it too.
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        itemID = shNode.GetItemParent(shNode.GetItemByDataNode(modelNode))
        while itemID and itemID != shNode.GetSceneItemID():
            folderDisplayNode = shNode.GetItemDataNode(itemID)
            if isinstance(folderDisplayNode, slicer.vtkMRMLFolderDisplayNode) and not folderDisplayNode.GetVisibility():
                folderDisplayNode.SetVisibility(True)
                logging.info(f"Showed the '{shNode.GetItemName(itemID)}' folder.")
            itemID = shNode.GetItemParent(itemID)

    def onModelOpacityChanged(self, opacity: float) -> None:
        self.ui.inputModelSelector.currentNode().GetDisplayNode().SetOpacity(opacity)

    def onModelRepresentationChanged(self, index: int) -> None:
        """Applies the representation chosen in modelRepresentationComboBox. Its first three items
        are in the order of vtkMRMLDisplayNode's representations (points, wireframe, surface); the
        fourth is a surface with its edges drawn."""
        displayNode = self.ui.inputModelSelector.currentNode().GetDisplayNode()
        displayNode.SetRepresentation(min(index, slicer.vtkMRMLDisplayNode.SurfaceRepresentation))
        displayNode.SetEdgeVisibility(index == 3)

    def onCreateModelButtonClicked(self) -> None:
        """Generates the selected model from the contour groups chosen in a
        SegmentationSelectionDialog.

        If the vessels are not intersecting, or a vessel end may not be enclosed in another vessel,
        the faces to check are selected in the face list and a warning lists them."""
        modelNode = self.ui.inputModelSelector.currentNode()
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        groupItemIDs = svHomeLogic.list_project_segmentations(projectItemID) if projectItemID else []
        dlg = SegmentationSelectionDialog(modelNode, groupItemIDs)
        returncode, usedGroupItemIDs, numSamplingPts, uniformParameters = dlg.customexec_()
        if not returncode:
            return
        check = None
        with slicer.util.tryWithErrorDisplay(_("Failed to create model."), waitCursor=True):
            check = self.logic.generate_polydata_model(modelNode, usedGroupItemIDs, numSamplingPts, uniformParameters)
        if check is None or not (check["pieces"] or check["capFaceIDs"]):
            return
        # After the face list is rebuilt for the new surface.
        qt.QTimer.singleShot(0, lambda: self._showModelProblems(modelNode, check))

    def _showModelProblems(self, modelNode, check: dict) -> None:
        """Selects the faces to check that generate_polydata_model returned in check, and lists them in a
        warning."""
        # Populate warning message if the unioned model is in separate pieces or has more caps than expected.
        # Select the faces to check in the face list.
        self._selectFaces(check["separateFaceIDs"] + check["capFaceIDs"])

        colorTableNode = faceColorTable(modelNode)
        problems = []
        details = []
        if check["pieces"]:
            problems.append(
                _("The model is in {count} separate pieces. Some vessels do not intersect any other vessel.").format(
                    count=len(check["pieces"])
                )
            )
            details += [f"Piece {i}: {', '.join(names)}" for i, names in enumerate(check["pieces"], start=1)]
        if check["capFaceIDs"]:
            problems.append(_("There may be vessels with an end not fully enclosed in an intersecting vessel."))
            details += [colorTableNode.GetColorName(faceID) for faceID in check["capFaceIDs"]]
        problems.append(_("Please check the faces listed under Details and highlighted in the face list."))
        slicer.util.warningDisplay(
            "\n\n".join(problems),
            windowTitle=_("A problem was encountered when creating the model"),
            detailedText="\n".join(details),
        )

    def _selectFaces(self, faceIDs: list[int]) -> None:
        """Selects the rows of the faces in faceIDs in the face list, and only those."""
        faceTable = self.ui.faceListTableWidget
        faceTable.clearSelection()
        for row in range(faceTable.rowCount):
            if faceTable.item(row, 0).data(qt.Qt.UserRole) in faceIDs:
                faceTable.selectionModel().select(
                    faceTable.model().index(row, 0), qt.QItemSelectionModel.Select | qt.QItemSelectionModel.Rows
                )

    def _selectedFaceIDs(self) -> list[int]:
        """Returns the face IDs of the rows selected in the face list, in row order."""
        faceTable = self.ui.faceListTableWidget
        rows = sorted({item.row() for item in faceTable.selectedItems()})
        return [faceTable.item(row, 0).data(qt.Qt.UserRole) for row in rows]

    def onDeleteFacesButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to delete the faces."), waitCursor=True):
            self.logic.delete_faces(self.ui.inputModelSelector.currentNode(), self._selectedFaceIDs())

    def onCombineFacesButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to combine the faces."), waitCursor=True):
            self.logic.combine_faces(self.ui.inputModelSelector.currentNode(), self._selectedFaceIDs())

    def onFillHolesWithIDsButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to fill the holes."), waitCursor=True):
            self.logic.fill_holes_with_ids(self.ui.inputModelSelector.currentNode())

    def onExtractFacesButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to extract the faces."), waitCursor=True):
            self.logic.extract_faces(self.ui.inputModelSelector.currentNode(), self.ui.sepAngleDoubleSpinBox.value)

    def onFillHolesButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to fill the holes."), waitCursor=True):
            self.logic.fill_holes(self.ui.inputModelSelector.currentNode())

    def onKeepLargestRegionButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to select the largest connected region."), waitCursor=True):
            self.logic.keep_largest_region(self.ui.inputModelSelector.currentNode())

    def onDecimateButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to decimate the model."), waitCursor=True):
            self.logic.decimate(self.ui.inputModelSelector.currentNode(), self.ui.targetRateDoubleSpinBox.value)

    def onDensifyButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to subdivide the model."), waitCursor=True):
            self.logic.densify(self.ui.inputModelSelector.currentNode(), self.ui.numDivisionsSpinBox.value)

    def onLaplacianSmoothButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to smooth the model."), waitCursor=True):
            self.logic.laplacian_smooth(
                self.ui.inputModelSelector.currentNode(),
                self.ui.numItersSpinBox.value,
                self.ui.relaxFactorDoubleSpinBox.value,
            )

    def onWindowedSincSmoothButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to smooth the model."), waitCursor=True):
            self.logic.windowed_sinc_smooth(
                self.ui.inputModelSelector.currentNode(),
                self.ui.numItersWsSmoothSpinBox.value,
                self.ui.bandsDoubleSpinBox.value,
            )

    def onButterflySubdivideButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to subdivide the model."), waitCursor=True):
            self.logic.butterfly_subdivide(
                self.ui.inputModelSelector.currentNode(), self.ui.numBfSubdivisionsSpinBox.value
            )

    def _getLocalRegion(self) -> dict | None:
        """Returns the Local Ops region as the faceIDs, roiNode and blendRadii arguments of the local
        operations: the faces selected in the face list, or instead the blend table's usable pairs if
        Blend Regions is ticked, and the box if Box is ticked. Returns None after a warning if Blend
        Regions is ticked with no usable pair."""
        blendRadii = None
        if self.ui.blendRegionsCheckBox.checked:
            blendRadii = self._usableBlendRadii()
            if not blendRadii:
                slicer.util.warningDisplay(
                    _("Blend Regions is checked, but no face pair in the Blend table is checked with a radius.")
                )
                return None
        return {
            "faceIDs": self._selectedFaceIDs(),
            "roiNode": self.logic.get_local_region_box() if self.ui.regionBoxCheckBox.checked else None,
            "blendRadii": blendRadii,
        }

    def onLocalLaplacianSmoothButtonClicked(self) -> None:
        region = self._getLocalRegion()
        if region is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to smooth the region."), waitCursor=True):
            self.logic.local_laplacian_smooth(
                self.ui.inputModelSelector.currentNode(),
                self.ui.numItersLapLocalSpinBox.value,
                self.ui.relaxFactorLapLocalDoubleSpinBox.value,
                **region,
            )

    def onLocalConstrainedSmoothButtonClicked(self) -> None:
        region = self._getLocalRegion()
        if region is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to smooth the region."), waitCursor=True):
            self.logic.local_constrained_smooth(
                self.ui.inputModelSelector.currentNode(),
                self.ui.numItersCstrLocalSpinBox.value,
                self.ui.constrainFactorLocalDoubleSpinBox.value,
                **region,
            )

    def onLocalDecimateButtonClicked(self) -> None:
        region = self._getLocalRegion()
        if region is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to decimate the region."), waitCursor=True):
            self.logic.local_decimate(
                self.ui.inputModelSelector.currentNode(), self.ui.targetRateDecLocalDoubleSpinBox.value, **region
            )

    def onLocalLinearSubdivideButtonClicked(self) -> None:
        region = self._getLocalRegion()
        if region is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to subdivide the region."), waitCursor=True):
            self.logic.local_linear_subdivide(
                self.ui.inputModelSelector.currentNode(), self.ui.numDivLocalSpinBox.value, **region
            )

    def onLocalLoopSubdivideButtonClicked(self) -> None:
        region = self._getLocalRegion()
        if region is None:
            return
        with slicer.util.tryWithErrorDisplay(_("Failed to subdivide the region."), waitCursor=True):
            self.logic.local_loop_subdivide(
                self.ui.inputModelSelector.currentNode(), self.ui.numSubdivLoopLocalSpinBox.value, **region
            )

    def onCutByPlaneButtonClicked(self, keepAbove: bool) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to cut the model."), waitCursor=True):
            self.logic.cut_by_plane(
                self.ui.inputModelSelector.currentNode(), self.logic.get_trim_node("vtkMRMLMarkupsPlaneNode"), keepAbove
            )

    def onExtractCenterlinesButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to extract the centerlines."), waitCursor=True):
            self.logic.extract_centerlines(self.ui.inputModelSelector.currentNode(), self._selectedFaceIDs())

    def _updateCenterlinesControls(self, *args) -> None:
        """Shows the selected model's centerlines' name and visibility. Observes the model's references,
        to follow extraction and deletion, and the centerlines and their display node, to follow
        renames and visibility changes made anywhere."""
        self.removeObservers(self._updateCenterlinesControls)
        modelNode = self.ui.inputModelSelector.currentNode()
        centerlinesNode = self.logic.get_centerlines_node(modelNode) if modelNode else None
        displayNode = centerlinesNode.GetDisplayNode() if centerlinesNode else None
        if modelNode:
            for event in (
                slicer.vtkMRMLNode.ReferenceAddedEvent,
                slicer.vtkMRMLNode.ReferenceModifiedEvent,
                slicer.vtkMRMLNode.ReferenceRemovedEvent,
            ):
                self.addObserver(modelNode, event, self._updateCenterlinesControls)
        for node in (centerlinesNode, displayNode):
            if node:
                self.addObserver(node, vtk.vtkCommand.ModifiedEvent, self._updateCenterlinesControls)
        self.ui.centerlinesStatusLabel.text = centerlinesNode.GetName() if centerlinesNode else _("No centerlines")
        self.ui.centerlinesVisibilityCheckBox.checked = bool(displayNode and displayNode.GetVisibility())

    def onCenterlinesVisibilityToggled(self, visible: bool) -> None:
        modelNode = self.ui.inputModelSelector.currentNode()
        centerlinesNode = self.logic.get_centerlines_node(modelNode) if modelNode else None
        if centerlinesNode and centerlinesNode.GetDisplayNode():
            centerlinesNode.GetDisplayNode().SetVisibility(visible)

    def onCutByBoxButtonClicked(self) -> None:
        with slicer.util.tryWithErrorDisplay(_("Failed to cut the model."), waitCursor=True):
            self.logic.cut_by_box(self.ui.inputModelSelector.currentNode(), self.logic.get_trim_node("vtkMRMLMarkupsROINode"))

    def _blendParameterSpinBoxes(self) -> dict:
        """The Blend panel's spin box for each BLEND_PARAMETER_DEFAULTS name."""
        return {
            "blend_iters": self.ui.blendItersSpinBox,
            "sub_blend_iters": self.ui.subBlendItersSpinBox,
            "cstr_smooth_iters": self.ui.cstrSmoothItersSpinBox,
            "lap_smooth_iters": self.ui.lapSmoothItersSpinBox,
            "subdivision_iters": self.ui.subdivisionItersSpinBox,
            "decimation": self.ui.decimationDoubleSpinBox,
        }

    def _populateBlendTable(self) -> None:
        """Rebuilds the blend table from the selected model's faces: a row for every pair of touching
        faces that are not caps, with a radius of 0 until one is set with Set Radius. A pair blended
        before is always listed and starts unchecked with its radius. Also shows the model's blend
        parameters."""
        blendTable = self.ui.blendTableWidget
        blendTable.setRowCount(0)
        modelNode = self.ui.inputModelSelector.currentNode()
        faces = getModelFaceSettings(modelNode) if modelNode else {}
        self.ui.blendFacesPushButton.enabled = bool(faces)
        if not faces:
            return
        radii = {
            (faceID1, faceID2): radius
            for faceID1, faceID2, radius in json.loads(modelNode.GetAttribute("SVModeling.BlendRadii") or "[]")
        }
        touchingPairs = self.logic.get_touching_face_pairs(modelNode)
        faceIDs = [faceID for faceID, face in faces.items() if face["type"] != "cap"]
        for i, faceID1 in enumerate(faceIDs):
            for faceID2 in faceIDs[i + 1 :]:
                pair = (min(faceID1, faceID2), max(faceID1, faceID2))
                if pair not in touchingPairs and (faceID1, faceID2) not in radii:
                    continue
                row = blendTable.rowCount
                blendTable.insertRow(row)
                useItem = qt.QTableWidgetItem()
                useItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsSelectable | qt.Qt.ItemIsUserCheckable)
                useItem.setCheckState(qt.Qt.Unchecked if (faceID1, faceID2) in radii else qt.Qt.Checked)
                blendTable.setItem(row, 0, useItem)
                for column, faceID in ((1, faceID1), (2, faceID2)):
                    faceItem = qt.QTableWidgetItem(faces[faceID]["name"])
                    faceItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsSelectable)
                    faceItem.setData(qt.Qt.UserRole, faceID)
                    blendTable.setItem(row, column, faceItem)
                radiusItem = qt.QTableWidgetItem(str(radii.get((faceID1, faceID2), 0)))
                radiusItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsSelectable)
                blendTable.setItem(row, 3, radiusItem)
        spinBoxes = self._blendParameterSpinBoxes()
        for name, value in get_blend_parameters(modelNode).items():
            spinBoxes[name].value = float(value) if name == "decimation" else int(float(value))

    def _usableBlendRadii(self) -> list:
        """Returns [face ID 1, face ID 2, radius] for each blend table row that is checked and has a
        radius greater than 0."""
        blendTable = self.ui.blendTableWidget
        blendRadii = []
        for row in range(blendTable.rowCount):
            radius = float(blendTable.item(row, 3).text())
            if blendTable.item(row, 0).checkState() == qt.Qt.Checked and radius > 0:
                faceIDs = [blendTable.item(row, column).data(qt.Qt.UserRole) for column in (1, 2)]
                blendRadii.append([*faceIDs, radius])
        return blendRadii

    def _selectedBlendRows(self) -> list[int]:
        """Returns the rows selected in the blend table, in order."""
        return sorted({item.row() for item in self.ui.blendTableWidget.selectedItems()})

    def onBlendTableSelectionChanged(self) -> None:
        """Selects the faces of the selected blend table rows in the face list, which highlights them."""
        blendTable = self.ui.blendTableWidget
        self._selectFaces(
            [blendTable.item(row, column).data(qt.Qt.UserRole) for row in self._selectedBlendRows() for column in (1, 2)]
        )

    def onSetRadiusButtonClicked(self) -> None:
        """Sets the radius of the selected blend table rows to the value of the radius spin box, 0
        clearing it."""
        for row in self._selectedBlendRows():
            self.ui.blendTableWidget.item(row, 3).setText(str(self.ui.blendRadiusDoubleSpinBox.value))

    def onBlendFacesButtonClicked(self) -> None:
        """Blends the blend table's usable pairs with the parameters shown, or warns if there are none."""
        blendRadii = self._usableBlendRadii()
        if not blendRadii:
            slicer.util.warningDisplay(_("Check a face pair in the Blend table and give it a radius."))
            return
        blendParameters = {name: spinBox.value for name, spinBox in self._blendParameterSpinBoxes().items()}
        with slicer.util.tryWithErrorDisplay(_("Failed to blend the model."), waitCursor=True):
            self.logic.blend_faces(self.ui.inputModelSelector.currentNode(), blendRadii, blendParameters)

    def onEstimateSizeButtonClicked(self, lineEdit) -> None:
        """Shows in lineEdit the edge size estimated for remeshing the selected model."""
        with slicer.util.tryWithErrorDisplay(_("Failed to estimate the edge size.")):
            lineEdit.text = str(self.logic.estimate_edge_size(self.ui.inputModelSelector.currentNode()))

    @staticmethod
    def _readEdgeSize(lineEdit):
        """Returns the edge size entered in lineEdit, or None after a warning if it is not a positive
        number."""
        try:
            edgeSize = float(lineEdit.text)
        except ValueError:
            edgeSize = 0.0
        if edgeSize <= 0:
            slicer.util.warningDisplay(_("The edge size must be a positive number."))
            return None
        return edgeSize

    def onRemeshButtonClicked(self) -> None:
        """Remeshes the faces selected in the face list to the edge size entered."""
        edgeSize = self._readEdgeSize(self.ui.edgeSizeLineEdit)
        if edgeSize:
            with slicer.util.tryWithErrorDisplay(_("Failed to remesh the faces."), waitCursor=True):
                self.logic.remesh_faces(self.ui.inputModelSelector.currentNode(), self._selectedFaceIDs(), edgeSize)

    def onRemeshGlobalButtonClicked(self) -> None:
        """Remeshes the whole model to the edge size entered in Global Ops."""
        edgeSize = self._readEdgeSize(self.ui.targetEdgeSizeLineEdit)
        if edgeSize:
            with slicer.util.tryWithErrorDisplay(_("Failed to remesh the model."), waitCursor=True):
                self.logic.remesh(self.ui.inputModelSelector.currentNode(), edgeSize)

    def _updateFaceOpsButtons(self) -> None:
        """Enables each Face Ops button only while it can be applied: Delete and Remesh need a
        selected face, Combine two, Fill Holes with IDs and Estimate size a model with faces and
        Extract faces a model with a surface."""
        modelNode = self.ui.inputModelSelector.currentNode()
        numSelectedFaces = len(self._selectedFaceIDs())
        hasFaces = self.ui.faceListTableWidget.rowCount > 0
        self.ui.deletePushButton.enabled = numSelectedFaces >= 1
        self.ui.combinePushButton.enabled = numSelectedFaces >= 2
        self.ui.remeshPushButton.enabled = numSelectedFaces >= 1
        self.ui.estimateSizePushButton.enabled = hasFaces
        self.ui.fillHoleswIDsPushButton.enabled = hasFaces
        self.ui.extractFacesPushButton.enabled = modelNode is not None and modelNode.GetPolyData() is not None

    def _updateGlobalOpsButtons(self) -> None:
        """Enables the Global Ops buttons once a model with a surface is chosen. Fill holes w/o ID,
        Remesh and Estimate size also need faces."""
        modelNode = self.ui.inputModelSelector.currentNode()
        hasSurface = modelNode is not None and modelNode.GetPolyData() is not None
        hasFaces = self.ui.faceListTableWidget.rowCount > 0
        self.ui.fillHolesWOIDPushButton.enabled = hasFaces
        self.ui.selLgConnectedPushButton.enabled = hasSurface
        self.ui.remeshGlobalPushButton.enabled = hasFaces
        self.ui.estimateSizeGlobalPushButton.enabled = hasFaces
        self.ui.decimatePushButton.enabled = hasSurface
        self.ui.subdividePushButton.enabled = hasSurface
        self.ui.lapSmoothPushButton.enabled = hasSurface
        self.ui.wsSmoothPushButton.enabled = hasSurface
        self.ui.bfSubdividePushButton.enabled = hasSurface

    def _updateLocalOpsButtons(self) -> None:
        """Enables Box and Blend Regions once a model with a surface is chosen, and the Local Ops
        buttons while there is a region: faces selected in the face list, Blend Regions ticked or Box
        ticked."""
        modelNode = self.ui.inputModelSelector.currentNode()
        hasSurface = modelNode is not None and modelNode.GetPolyData() is not None
        hasRegion = (
            len(self._selectedFaceIDs()) > 0 or self.ui.blendRegionsCheckBox.checked or self.ui.regionBoxCheckBox.checked
        )
        self.ui.regionBoxCheckBox.enabled = hasSurface
        self.ui.blendRegionsCheckBox.enabled = hasSurface
        self.ui.smoothLapLocalPushButton.enabled = hasSurface and hasRegion
        self.ui.smoothCstrLocalPushButton.enabled = hasSurface and hasRegion
        self.ui.decimateLocalPushButton.enabled = hasSurface and hasRegion
        self.ui.linearSubdivLocalPushButton.enabled = hasSurface and hasRegion
        self.ui.subdivLoopLocalPushButton.enabled = hasSurface and hasRegion

    def _trimPathNode(self, comboBox):
        """Returns the path chosen in one of the Trim tab's path combo boxes, or None."""
        nodeID = comboBox.itemData(comboBox.currentIndex) if comboBox.currentIndex >= 0 else None
        return slicer.mrmlScene.GetNodeByID(nodeID) if nodeID else None

    def _onTrimPathChanged(self, comboBox, slider) -> None:
        """Lets slider step through the points of the path chosen in comboBox, and places the shown
        plane and box again."""
        pathNode = self._trimPathNode(comboBox)
        slider.enabled = pathNode is not None
        if pathNode:
            wasBlocked = slider.blockSignals(True)
            slider.maximum = pathNode.GetCurve().GetNumberOfPoints() - 1
            slider.blockSignals(wasBlocked)
        self._updateTrimControls()
        self._placeTrimPlane()
        self._placeTrimBox()

    def _hideHelperNodes(self, *args) -> None:
        """Hides the trim plane and box and the Local Ops region box."""
        self.ui.showPlaneCheckBox.checked = False
        self.ui.showBoxCheckBox.checked = False
        self.ui.regionBoxCheckBox.checked = False

    def onRegionBoxToggled(self, checked: bool) -> None:
        """Shows or hides the Local Ops region box."""
        if checked:
            self.logic.show_local_region_box(self.ui.inputModelSelector.currentNode())
        else:
            self.logic.hide_local_region_box()
        self._updateLocalOpsButtons()

    def onShowPlaneToggled(self, checked: bool) -> None:
        """Shows or hides the trim plane."""
        if checked:
            self.logic.show_trim_plane(
                self.ui.inputModelSelector.currentNode(),
                self._trimPathNode(self.ui.selectPathByPlaneComboBox),
                int(self.ui.pathByPlaneSliderWidget.value),
            )
        else:
            self.logic.hide_trim_plane()
        self._updateTrimControls()

    def onShowBoxToggled(self, checked: bool) -> None:
        """Shows or hides the trim box."""
        if checked:
            self.logic.show_trim_box(
                self.ui.inputModelSelector.currentNode(),
                self._trimPathNode(self.ui.selectPathByBoxComboBox),
                int(self.ui.pathByBoxSliderWidget.value),
            )
        else:
            self.logic.hide_trim_box()
        self._updateTrimControls()

    def _placeTrimPlane(self, *args) -> None:
        """Places the trim plane, while shown, on the path point at the slider."""
        if self.ui.showPlaneCheckBox.checked:
            self.logic.place_trim_plane(
                self.ui.inputModelSelector.currentNode(),
                self._trimPathNode(self.ui.selectPathByPlaneComboBox),
                int(self.ui.pathByPlaneSliderWidget.value),
            )

    def _placeTrimBox(self, *args) -> None:
        """Places the trim box, while shown, on the path point at the slider."""
        if self.ui.showBoxCheckBox.checked:
            self.logic.place_trim_box(
                self.ui.inputModelSelector.currentNode(),
                self._trimPathNode(self.ui.selectPathByBoxComboBox),
                int(self.ui.pathByBoxSliderWidget.value),
            )

    def _updateTrimControls(self) -> None:
        """Enables Show plane and Show box once a model with a surface is chosen, and the cut buttons
        while their plane or box is shown."""
        modelNode = self.ui.inputModelSelector.currentNode()
        hasSurface = modelNode is not None and modelNode.GetPolyData() is not None
        self.ui.showPlaneCheckBox.enabled = hasSurface
        self.ui.showBoxCheckBox.enabled = hasSurface
        self.ui.keepAbovePushButton.enabled = self.ui.showPlaneCheckBox.checked
        self.ui.keepBelowPushButton.enabled = self.ui.showPlaneCheckBox.checked
        self.ui.cutBoxPushButton.enabled = self.ui.showBoxCheckBox.checked

    def _updateFaceHighlight(self) -> None:
        """Shows the faces selected in the face list yellow on the model."""
        modelNode = self.ui.inputModelSelector.currentNode()
        faceIDs = self._selectedFaceIDs()
        if faceIDs:
            self.logic.show_face_highlight(modelNode, faceIDs)
        else:
            self.logic.hide_face_highlight()

    def _populateFaceTable(self, *args) -> None:
        """Rebuilds the face list from the selected model's faces: name, type, a visibility checkbox
        and a color swatch per face. Empty if no model is selected or the model has no faces."""
        faceTable = self.ui.faceListTableWidget
        faceTable.clearSelection()
        modelNode = self.ui.inputModelSelector.currentNode()
        colorTableNode = faceColorTable(modelNode) if modelNode else None
        wasBlocked = faceTable.blockSignals(True)
        faceTable.setRowCount(0)
        if colorTableNode:
            for faceID, faceType in json.loads(modelNode.GetAttribute("SVModeling.FaceTypes")).items():
                faceID = int(faceID)
                rgba = [0.0] * 4
                colorTableNode.GetColor(faceID, rgba)
                row = faceTable.rowCount
                faceTable.insertRow(row)

                nameItem = qt.QTableWidgetItem(colorTableNode.GetColorName(faceID))
                nameItem.setData(qt.Qt.UserRole, faceID)
                faceTable.setItem(row, 0, nameItem)

                # An untyped face shows no type until one is picked.
                typeComboBox = qt.QComboBox()
                typeComboBox.addItems(["wall", "cap"])
                typeComboBox.setCurrentIndex(typeComboBox.findText(faceType))
                typeComboBox.currentTextChanged.connect(
                    lambda faceType, faceID=faceID: self.onFaceTypeChanged(faceID, faceType)
                )
                faceTable.setCellWidget(row, 1, typeComboBox)

                visibleItem = qt.QTableWidgetItem()
                visibleItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsUserCheckable)
                visibleItem.setCheckState(qt.Qt.Checked if rgba[3] > 0 else qt.Qt.Unchecked)
                faceTable.setItem(row, 2, visibleItem)

                colorItem = qt.QTableWidgetItem()
                colorItem.setFlags(qt.Qt.ItemIsEnabled)
                colorItem.setBackground(qt.QBrush(qt.QColor.fromRgbF(rgba[0], rgba[1], rgba[2])))
                faceTable.setItem(row, 3, colorItem)
        faceTable.blockSignals(wasBlocked)
        self._populateBlendTable()

    def onFaceItemChanged(self, item) -> None:
        """Applies an edited face name or a toggled visibility checkbox to the selected model's
        face color table. A hidden face has zero alpha."""
        colorTableNode = faceColorTable(self.ui.inputModelSelector.currentNode())
        faceID = self.ui.faceListTableWidget.item(item.row(), 0).data(qt.Qt.UserRole)
        if item.column() == 0:
            colorTableNode.SetColorName(faceID, item.text())
        elif item.column() == 2:
            rgba = [0.0] * 4
            colorTableNode.GetColor(faceID, rgba)
            alpha = 1.0 if item.checkState() == qt.Qt.Checked else 0.0
            colorTableNode.SetColor(faceID, rgba[0], rgba[1], rgba[2], alpha)
            # The highlight shows a copy of the face colors.
            self._updateFaceHighlight()

    def onFaceTypeChanged(self, faceID: int, faceType: str) -> None:
        """Records a face type picked in the face list in the selected model's SVModeling.FaceTypes,
        and rebuilds the blend table, which leaves out caps."""
        modelNode = self.ui.inputModelSelector.currentNode()
        faceTypes = json.loads(modelNode.GetAttribute("SVModeling.FaceTypes"))
        faceTypes[str(faceID)] = faceType
        modelNode.SetAttribute("SVModeling.FaceTypes", json.dumps(faceTypes))
        self._populateBlendTable()

    def onFaceCellDoubleClicked(self, row: int, column: int) -> None:
        """Picks a new color for a face when its color swatch is double-clicked. A highlighted face
        stays yellow on the model and shows the new color once it is no longer selected."""
        if column != 3:
            return
        colorTableNode = faceColorTable(self.ui.inputModelSelector.currentNode())
        faceID = self.ui.faceListTableWidget.item(row, 0).data(qt.Qt.UserRole)
        rgba = [0.0] * 4
        colorTableNode.GetColor(faceID, rgba)
        color = qt.QColorDialog.getColor(qt.QColor.fromRgbF(*rgba[:3]), slicer.util.mainWindow())
        if not color.isValid():
            return
        colorTableNode.SetColor(faceID, color.redF(), color.greenF(), color.blueF(), rgba[3])
        self.ui.faceListTableWidget.item(row, 3).setBackground(qt.QBrush(color))

    def setParameterNode(self, inputParameterNode: SVModelingParameterNode | None) -> None:
        """
        Set and observe parameter node.
        Observation is needed because when the parameter node is changed then the GUI must be updated immediately.
        """

        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
        self._parameterNode = inputParameterNode
        if self._parameterNode:
            # Note: in the .ui file, a Qt dynamic property called "SlicerParameterName" is set on each
            # ui element that needs connection.
            self._parameterNodeGuiTag = self._parameterNode.connectGui(self.ui)

#
# SVModelingLogic
#


class SVModelingLogic(ScriptedLoadableModuleLogic):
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
        # The Trim tab's plane and box and the Local Ops region box, added the first time they are shown.
        self.trimPlaneNode = None
        self.trimROINode = None
        self.localRegionROINode = None
        # The helper color table showing the selected faces yellow, added the first time, and the
        # model it is shown on.
        self.highlightColorTableNode = None
        self.highlightedModelNode = None
        self._undoHistories: dict[str, UndoHistory] = {}

    def getParameterNode(self):
        return SVModelingParameterNode(super().getParameterNode())

    def read_legacy_model(self, vtpPath, projectItemID: int):
        """Load a SimVascular PolyData model's .vtp surface, with the .mdl file next to it, as a model
        node of the project at projectItemID, returning the node. SVHome calls this while loading a
        legacy project."""
        return read_legacy_model_file(vtpPath, projectItemID)

    def create_model(self, name: str, modelsFolderItemID: int):
        """Creates an empty model named name under modelsFolderItemID, as a model of the folder's
        project. Its surface is generated afterwards with generate_polydata_model."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        modelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", name)
        set_model_project(modelNode, shNode.GetItemParent(modelsFolderItemID))
        shNode.CreateItem(modelsFolderItemID, modelNode)
        return modelNode

    def write_legacy_model(self, modelNode, vtpPath) -> None:
        """Write a model node out as a SimVascular .vtp surface with the .mdl file next to it. SVHome
        calls this while saving a legacy project."""
        write_legacy_model_file(modelNode, vtpPath)

    def generate_polydata_model(
        self, modelNode, groupItemIDs: list[int], numSamplingPts: int, uniformParameters: dict[str, str] | None = None
    ) -> dict:
        """Lofts each contour group into a capped vessel surface, unions them, and sets the result as
        modelNode's surface.

        Each group is lofted with uniformParameters if given, otherwise with its own lofting parameters.
        These choices are set as modelNode attributes (see set_model_node_attributes).
        Raises ValueError if a group cannot be lofted.

        Returns what to check in the model, as a dict with:
        - pieces: the group names of each separate piece, if the vessels do not all intersect into
          one. Empty for a model in one piece.
        - separateFaceIDs: the faces of the groups outside the piece with the most groups.
        - capFaceIDs: both caps of each vessel that kept both, in a piece with more caps than the
          one extra expected when every branch has an end inside another vessel. This
          marks a vessel end that may not be fully enclosed.
        """
        import sv

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        numGroups = len(groupItemIDs)
        groupNames = [shNode.GetItemName(groupItemID) for groupItemID in groupItemIDs]
        surfaces = []
        for groupItemID, groupName in zip(groupItemIDs, groupNames):
            parameters = uniformParameters or get_lofting_parameters(groupItemID)
            surface = loft_contour_group(groupItemID, parameters, numSamplingPts, addCaps=True)
            if surface is None:
                raise ValueError(f"Segmentation '{groupName}' needs at least two contours to be lofted.")
            # The boolean union needs closed, all-triangle meshes with no duplicate points.
            triangulate = vtk.vtkTriangleFilter()
            triangulate.SetInputData(surface)
            clean = vtk.vtkCleanPolyData()
            clean.SetInputConnection(triangulate.GetOutputPort())
            clean.Update()
            surfaces.append(clean.GetOutput())

        # The union sets ModelFaceID to the number, from 1, of the vessel each cell comes from and
        # keeps lofting's CapID: 0 on the wall, 1 on the first cap and 2 on the second. As in
        # SimVascular, the union's tolerance is 1e-6 and the result is cleaned and oriented.
        clean = vtk.vtkCleanPolyData()
        clean.SetInputData(sv.geometry.all_union(surfaces, tolerance=1e-6))
        clean.ConvertLinesToPointsOff()
        clean.ConvertPolysToLinesOff()
        clean.Update()
        unioned = self._orient_outwards(clean.GetOutput())
        vessels = vtk_to_numpy(unioned.GetCellData().GetArray("ModelFaceID")).copy()
        capIDs = vtk_to_numpy(unioned.GetCellData().GetArray("CapID")).copy()
        # The other arrays are the union's, lofting's and the normals.
        unioned.GetCellData().Initialize()
        unioned.GetPointData().Initialize()

        # Faces are numbered as SimVascular's sys_geom_set_ids_for_caps does: every vessel's wall, then
        # every vessel's cap, then the second caps of the vessels that kept both, in vessel order. The
        # union removes whatever lies inside another vessel, so a vessel that kept one cap has it as its
        # cap, whichever end it is at.
        hasCap1, hasCap2 = (np.isin(np.arange(numGroups + 1), vessels[capIDs == cap]) for cap in (1, 2))
        bothCaps = hasCap1 & hasCap2
        secondCapIDs = 2 * numGroups + np.cumsum(bothCaps)
        faceIDs = np.where(capIDs == 0, vessels, numGroups + vessels)
        faceIDs = np.where((capIDs == 2) & bothCaps[vessels], secondCapIDs[vessels], faceIDs)
        self._set_face_ids(unioned, faceIDs)

        faceIDsInModel = set(np.unique(faceIDs).tolist())
        faces = {}
        # The IDs of each vessel's faces in the model: wall, cap and second cap.
        vesselFaceIDs = {}
        for vessel, groupName in enumerate(groupNames, start=1):
            vesselFaces = {
                vessel: {"name": f"wall_{groupName}", "type": "wall"},
                numGroups + vessel: {"name": f"cap_{groupName}", "type": "cap"},
            }
            if bothCaps[vessel]:
                vesselFaces[int(secondCapIDs[vessel])] = {"name": f"cap_{groupName}_2", "type": "cap"}
            vesselFaces = {faceID: face for faceID, face in vesselFaces.items() if faceID in faceIDsInModel}
            faces.update(vesselFaces)
            vesselFaceIDs[vessel] = list(vesselFaces)

        modelNode.SetAndObservePolyData(unioned)
        modelNode.CreateDefaultDisplayNodes()
        updateFaceColorTable(modelNode, faces)
        set_model_node_attributes(modelNode, groupNames, numSamplingPts, uniformParameters)

        # The vessels of each separate piece of the model.
        regions = self._label_connected_regions(unioned)
        pieces = [np.unique(vessels[regions == region]).tolist() for region in np.unique(regions)]
        separateFaceIDs = []
        capFaceIDs = []
        largestPiece = max(pieces, key=len)
        for piece in pieces:
            pieceFaceIDs = [faceID for vessel in piece for faceID in vesselFaceIDs[vessel]]
            if piece is not largestPiece:
                separateFaceIDs += pieceFaceIDs
            elif len(pieceFaceIDs) > 2 * len(piece) + 1:
                for vessel in piece:
                    if bothCaps[vessel]:
                        capFaceIDs += vesselFaceIDs[vessel][1:]
        return {
            "pieces": [[groupNames[vessel - 1] for vessel in piece] for piece in pieces] if len(pieces) > 1 else [],
            "separateFaceIDs": separateFaceIDs,
            "capFaceIDs": capFaceIDs,
        }

    @staticmethod
    def snapshot_model(modelNode) -> tuple:
        """Returns modelNode's surface, faces and SVModeling.* attributes, as restore_model takes them.
        The face types attribute is part of the faces. Operations set a new surface rather than
        editing it, so the surface is kept by reference."""
        attributes = {
            name: modelNode.GetAttribute(name)
            for name in modelNode.GetAttributeNames()
            if name.startswith("SVModeling.") and name != "SVModeling.FaceTypes"
        }
        return modelNode.GetPolyData(), getModelFaceSettings(modelNode), attributes

    @staticmethod
    def restore_model(modelNode, snapshot: tuple) -> None:
        """Sets modelNode's surface, faces and SVModeling.* attributes to a snapshot_model snapshot."""
        surface, faces, attributes = snapshot
        for name in modelNode.GetAttributeNames():
            if name.startswith("SVModeling.") and name != "SVModeling.FaceTypes":
                modelNode.RemoveAttribute(name)
        for name, value in attributes.items():
            modelNode.SetAttribute(name, value)
        modelNode.SetAndObservePolyData(surface)
        modelNode.CreateDefaultDisplayNodes()
        updateFaceColorTable(modelNode, faces)

    def undo_history(self, modelNode) -> UndoHistory:
        """modelNode's undo/redo history of model operations, created on first use."""
        key = modelNode.GetID()
        if key not in self._undoHistories:
            self._undoHistories[key] = UndoHistory(
                lambda: self.snapshot_model(modelNode),
                lambda snapshot: self.restore_model(modelNode, snapshot),
                depth=SV_MODELING_UNDO_HISTORY_DEPTH,
            )
        return self._undoHistories[key]

    def clear_undo_history(self) -> None:
        self._undoHistories.clear()

    # Model operations. Each works on a copy of the model's surface from _get_surface_and_faces and
    # writes the result back with _update_model_node_surface, so the model is unchanged if it raises.

    @staticmethod
    def _get_surface_and_faces(modelNode) -> tuple:
        """Returns a copy of modelNode's surface and its faces, as getModelFaceSettings gives them."""
        surface = vtk.vtkPolyData()
        surface.DeepCopy(modelNode.GetPolyData())
        return surface, getModelFaceSettings(modelNode)

    @staticmethod
    def _update_model_node_surface(modelNode, surface, faces: dict[int, dict]) -> None:
        """Sets surface as modelNode's surface and faces as its faces, dropping the faces left without
        cells."""
        cellFaceIDs = surface.GetCellData().GetArray("ModelFaceID")
        if cellFaceIDs:
            remainingFaceIDs = set(np.unique(vtk_to_numpy(cellFaceIDs)).tolist())
            faces = {faceID: face for faceID, face in faces.items() if faceID in remainingFaceIDs}
        modelNode.SetAndObservePolyData(surface)
        modelNode.CreateDefaultDisplayNodes()
        updateFaceColorTable(modelNode, faces)

    @staticmethod
    def get_touching_face_pairs(modelNode) -> set[tuple[int, int]]:
        """Returns (face ID 1, face ID 2), lowest first, for each pair of faces whose cells share a point."""
        surface = modelNode.GetPolyData()
        polys = surface.GetPolys()
        pointIDs = vtk_to_numpy(polys.GetConnectivityArray())
        cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
        pointFaces = np.unique(
            np.stack([pointIDs, np.repeat(cellFaceIDs, np.diff(vtk_to_numpy(polys.GetOffsetsArray())))], axis=1),
            axis=0,
        )
        # pointFaces is sorted by point, so each point's faces are a contiguous run.
        _, starts, counts = np.unique(pointFaces[:, 0], return_index=True, return_counts=True)
        pairs = set()
        for start, count in zip(starts[counts > 1], counts[counts > 1]):
            faceIDs = pointFaces[start : start + count, 1].tolist()
            pairs.update((faceID1, faceID2) for i, faceID1 in enumerate(faceIDs) for faceID2 in faceIDs[i + 1 :])
        return pairs

    def delete_faces(self, modelNode, faceIDs: list[int]) -> None:
        """Removes the cells of the faces in faceIDs, leaving holes in the model."""
        surface, faces = self._get_surface_and_faces(modelNode)
        cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
        surface = self._extract_cells(surface, np.flatnonzero(~np.isin(cellFaceIDs, faceIDs)))
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"delete_faces: {modelNode.GetName()}, faceIDs={faceIDs}")

    def combine_faces(self, modelNode, faceIDs: list[int]) -> None:
        """Merges the faces in faceIDs into the first of them, which keeps its name, type and color."""
        surface, faces = self._get_surface_and_faces(modelNode)
        targetID, otherIDs = faceIDs[0], faceIDs[1:]
        cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
        self._set_face_ids(surface, np.where(np.isin(cellFaceIDs, otherIDs), targetID, cellFaceIDs))
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"combine_faces: {modelNode.GetName()}, faceIDs={faceIDs}")

    def fill_holes_with_ids(self, modelNode) -> None:
        """Fills every hole in the model. Each fill becomes a new face named face_<face ID>, with no
        type, numbered on from the highest existing face ID."""
        surface, faces = self._get_surface_and_faces(modelNode)
        cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
        filled, holes = fill_holes(surface)
        if filled is None:
            return
        fillFaceIDs = max(faces) + 1 + holes
        self._set_face_ids(filled, np.concatenate([cellFaceIDs, fillFaceIDs]))
        newFaces = {int(faceID): {"name": f"face_{faceID}", "type": ""} for faceID in np.unique(fillFaceIDs)}
        # The fill triangles are not oriented like their neighbors.
        self._update_model_node_surface(modelNode, self._orient_outwards(filled), {**faces, **newFaces})
        logging.info(f"fill_holes_with_ids: {modelNode.GetName()}")

    def extract_faces(self, modelNode, angle: float) -> None:
        """Replaces the faces with the regions the model divides into where neighboring cells meet at
        more than angle degrees. Faces are numbered from 1. Each takes the name and type of the old face
        most of its cells belonged to, with _2, _3, ... added when several take the same face, or is
        named face_<face ID>, with no type, if those cells had no face."""
        surface, oldFaces = self._get_surface_and_faces(modelNode)
        oldFaceIDArray = surface.GetCellData().GetArray("ModelFaceID")
        oldCellFaceIDs = vtk_to_numpy(oldFaceIDArray).copy() if oldFaceIDArray else None
        # Splitting gives each side of a sharp edge its own points, which disconnects the regions.
        # The cells stay in order.
        split = vtk.vtkPolyDataNormals()
        split.SetInputData(surface)
        split.SplittingOn()
        split.SetFeatureAngle(angle)
        split.ConsistencyOff()
        split.Update()
        cellFaceIDs = self._label_connected_regions(split.GetOutput()) + 1
        self._set_face_ids(surface, cellFaceIDs)
        faces = {int(faceID): {"name": f"face_{faceID}", "type": ""} for faceID in np.unique(cellFaceIDs)}
        if oldCellFaceIDs is not None:
            # Each new face votes with the old faces of its cells.
            votes, counts = np.unique(np.column_stack([cellFaceIDs, oldCellFaceIDs]), axis=0, return_counts=True)
            # How many new faces have taken each old face so far.
            timesTaken = {}
            for faceID in faces:
                isFace = votes[:, 0] == faceID
                oldFaceID = int(votes[isFace][np.argmax(counts[isFace]), 1])
                if oldFaceID not in oldFaces:
                    continue
                timesTaken[oldFaceID] = timesTaken.get(oldFaceID, 0) + 1
                name = oldFaces[oldFaceID]["name"]
                if timesTaken[oldFaceID] > 1:
                    name = f"{name}_{timesTaken[oldFaceID]}"
                faces[faceID] = {"name": name, "type": oldFaces[oldFaceID]["type"]}
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"extract_faces: {modelNode.GetName()}, angle={angle}")

    def estimate_edge_size(self, modelNode) -> float:
        """Returns the edge size for remeshing modelNode, suited to its smallest face. As in
        SimVascular, it is sqrt(smallest face area / pi) / 2.5, rounded to four decimals."""
        cellSize = vtk.vtkCellSizeFilter()
        cellSize.SetInputData(modelNode.GetPolyData())
        cellSize.ComputeVertexCountOff()
        cellSize.ComputeLengthOff()
        cellSize.ComputeVolumeOff()
        cellSize.Update()
        cellData = cellSize.GetOutput().GetCellData()
        faceAreas = np.bincount(
            vtk_to_numpy(cellData.GetArray("ModelFaceID")), weights=vtk_to_numpy(cellData.GetArray("Area"))
        )
        # Face IDs with no cells have no area.
        minFaceArea = faceAreas[faceAreas > 0].min()
        return round(float(np.sqrt(minFaceArea / np.pi) / 2.5), 4)

    def remesh_faces(self, modelNode, faceIDs: list[int], edgeSize: float) -> None:
        """Remeshes the faces in faceIDs to triangles with edges of about edgeSize, leaving the other
        faces as they are. The cells of the other faces and the points they share with the remeshed
        faces do not move, so a closed model stays closed. Of the surface's arrays, only ModelFaceID
        is kept.

        The result follows SlicerExtension-VMTK's ClipVessel module, so that either module can take the
        other's surfaces: all triangles, wound outwards, without normals arrays."""
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        # The remesher reads triangles only. Each triangle keeps the face ID of the cell it was cut from.
        triangulate = vtk.vtkTriangleFilter()
        triangulate.SetInputData(surface)
        triangulate.PassLinesOff()
        triangulate.PassVertsOff()
        triangulate.Update()
        remeshed = sv.mesh_utils.remesh_faces(
            surface=triangulate.GetOutput(), face_ids=[int(faceID) for faceID in faceIDs], edge_size=edgeSize
        )
        # The remeshed cells are not wound like their neighbors.
        surface = self._orient_outwards(remeshed)
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"remesh_faces: {modelNode.GetName()}, faceIDs={faceIDs}, edgeSize={edgeSize}")

    def fill_holes(self, modelNode) -> None:
        """Fills every hole in the model. Each fill joins the face most of the cells around it belong
        to, rather than becoming a new face."""
        surface, faces = self._get_surface_and_faces(modelNode)
        cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
        filled, holes = fill_holes(surface)
        if filled is None:
            return
        # The fill triangles only use points of the hole's rim. Each rim point votes with the faces of
        # the cells that use it.
        numCells = surface.GetNumberOfCells()
        polys = filled.GetPolys()
        connectivity = vtk_to_numpy(polys.GetConnectivityArray())
        cellOfEntry = np.repeat(np.arange(filled.GetNumberOfCells()), np.diff(vtk_to_numpy(polys.GetOffsetsArray())))
        pointHole = np.full(filled.GetNumberOfPoints(), -1)
        isFillEntry = cellOfEntry >= numCells
        pointHole[connectivity[isFillEntry]] = holes[cellOfEntry[isFillEntry] - numCells]
        votingEntries = ~isFillEntry & (pointHole[connectivity] >= 0)
        votes = np.column_stack([pointHole[connectivity[votingEntries]], cellFaceIDs[cellOfEntry[votingEntries]]])
        votes, counts = np.unique(votes, axis=0, return_counts=True)
        holeFaceIDs = np.zeros(holes.max() + 1, dtype=int)
        for hole in range(len(holeFaceIDs)):
            isHole = votes[:, 0] == hole
            holeFaceIDs[hole] = votes[isHole][np.argmax(counts[isHole]), 1]
        self._set_face_ids(filled, np.concatenate([cellFaceIDs, holeFaceIDs[holes]]))
        # The fill triangles are not oriented like their neighbors.
        self._update_model_node_surface(modelNode, self._orient_outwards(filled), faces)
        logging.info(f"fill_holes: {modelNode.GetName()}")

    def keep_largest_region(self, modelNode) -> None:
        """Keeps the largest connected region of the model, after merging coincident points, and
        removes the others, with the faces left without cells."""
        surface, faces = self._get_surface_and_faces(modelNode)
        clean = vtk.vtkCleanPolyData()
        clean.SetInputData(surface)
        clean.SetTolerance(np.finfo(float).eps)
        connectivity = vtk.vtkPolyDataConnectivityFilter()
        connectivity.SetInputConnection(clean.GetOutputPort())
        connectivity.SetExtractionModeToLargestRegion()
        # The connectivity filter keeps the points of the removed regions.
        clean2 = vtk.vtkCleanPolyData()
        clean2.SetInputConnection(connectivity.GetOutputPort())
        clean2.PointMergingOff()
        clean2.Update()
        self._update_model_node_surface(modelNode, clean2.GetOutput(), faces)
        logging.info(f"keep_largest_region: {modelNode.GetName()}")

    def remesh(self, modelNode, edgeSize: float) -> None:
        """Remeshes the whole model to triangles with edges of about edgeSize with MMG, keeping each
        face's cells together. The output follows remesh_faces's conventions."""
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        triangulate = vtk.vtkTriangleFilter()
        triangulate.SetInputData(surface)
        triangulate.PassLinesOff()
        triangulate.PassVertsOff()
        triangulate.Update()
        remeshed = sv.mesh_utils.remesh(
            triangulate.GetOutput(), hmin=edgeSize, hmax=edgeSize, angle=45.0, hgrad=1.1, hausd=0.01
        )
        surface = self._orient_outwards(remeshed)
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"remesh: {modelNode.GetName()}, edgeSize={edgeSize}")

    def decimate(self, modelNode, targetReduction: float) -> None:
        """Removes about targetReduction of the model's triangles by collapsing edges where the surface
        changes least. Each new triangle takes the face of the nearest original cell, so face borders
        can shift by about a triangle."""
        surface, faces = self._get_surface_and_faces(modelNode)
        decimation = vtk.vtkQuadricDecimation()
        decimation.SetInputData(surface)
        decimation.SetTargetReduction(targetReduction)
        decimation.Update()
        decimated = decimation.GetOutput()
        self._transfer_face_labels(surface, decimated, "ModelFaceID")
        self._remove_normals(decimated)
        self._update_model_node_surface(modelNode, decimated, faces)
        logging.info(f"decimate: {modelNode.GetName()}, targetReduction={targetReduction}")

    def densify(self, modelNode, numSubdivisions: int) -> None:
        """Splits every triangle into smaller ones, numSubdivisions times, without moving the surface.
        Each new triangle keeps the face of the triangle it came from."""
        surface, faces = self._get_surface_and_faces(modelNode)
        densify = vtk.vtkDensifyPolyData()
        densify.SetInputData(surface)
        densify.SetNumberOfSubdivisions(numSubdivisions)
        densify.Update()
        surface = densify.GetOutput()
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"densify: {modelNode.GetName()}, numSubdivisions={numSubdivisions}")

    def laplacian_smooth(self, modelNode, numIterations: int, relaxationFactor: float) -> None:
        """Moves each point towards the mean of its neighbors, numIterations times by relaxationFactor
        of the distance. Edges between faces are smoothed like any other point, and the rims of an open
        model stay where they are."""
        surface, faces = self._get_surface_and_faces(modelNode)
        smoother = vtk.vtkSmoothPolyDataFilter()
        smoother.SetInputData(surface)
        smoother.SetNumberOfIterations(numIterations)
        smoother.SetRelaxationFactor(relaxationFactor)
        smoother.FeatureEdgeSmoothingOff()
        smoother.BoundarySmoothingOff()
        smoother.Update()
        surface = smoother.GetOutput()
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"laplacian_smooth: {modelNode.GetName()}, "
            f"numIterations={numIterations}, relaxationFactor={relaxationFactor}"
        )

    def windowed_sinc_smooth(self, modelNode, numIterations: int, passBand: float) -> None:
        """Smooths the model with a windowed sinc filter, which shrinks it less than Laplacian
        smoothing. A lower passBand smooths more. Edges between faces are smoothed like any other
        point, and the rims of an open model stay where they are."""
        surface, faces = self._get_surface_and_faces(modelNode)
        smoother = vtk.vtkWindowedSincPolyDataFilter()
        smoother.SetInputData(surface)
        smoother.SetNumberOfIterations(numIterations)
        smoother.SetPassBand(passBand)
        smoother.FeatureEdgeSmoothingOff()
        smoother.BoundarySmoothingOff()
        smoother.Update()
        surface = smoother.GetOutput()
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"windowed_sinc_smooth: {modelNode.GetName()}, "
            f"numIterations={numIterations}, passBand={passBand}"
        )

    def butterfly_subdivide(self, modelNode, numSubdivisions: int) -> None:
        """Splits every triangle into four, numSubdivisions times. The new points lie on a smooth
        surface through the old ones, and each new triangle keeps the face of the triangle it came
        from. The model must be all triangles, as models made here are."""
        surface, faces = self._get_surface_and_faces(modelNode)
        subdivide = vtk.vtkButterflySubdivisionFilter()
        subdivide.SetInputData(surface)
        subdivide.SetNumberOfSubdivisions(numSubdivisions)
        subdivide.Update()
        surface = subdivide.GetOutput()
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"butterfly_subdivide: {modelNode.GetName()}, numSubdivisions={numSubdivisions}")

    def local_laplacian_smooth(
        self,
        modelNode,
        numIterations: int,
        relaxationFactor: float,
        faceIDs: list[int] | None = None,
        roiNode=None,
        blendRadii: list | None = None,
    ) -> None:
        """Smooths the region given by faceIDs, roiNode and blendRadii (see _get_local_region_cell_ids)
        with SimVascular's local Laplacian smoothing. The region's rim, the points it shares with the
        rest of the model, does not move, nor does anything outside it. The cells and faces are
        unchanged."""
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        surface = sv.geometry.local_smooth(
            surface,
            self._get_local_region_cell_ids(surface, faceIDs, roiNode, blendRadii),
            {"method": "laplacian", "num_iterations": numIterations, "relaxation_factor": relaxationFactor},
        )
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"local_laplacian_smooth: {modelNode.GetName()}, "
            f"numIterations={numIterations}, relaxationFactor={relaxationFactor}, faceIDs={faceIDs}, "
            f"roiNode={roiNode.GetName() if roiNode else None}, blendRadii={blendRadii}"
        )

    def local_constrained_smooth(
        self,
        modelNode,
        numIterations: int,
        constrainFactor: float,
        faceIDs: list[int] | None = None,
        roiNode=None,
        blendRadii: list | None = None,
    ) -> None:
        """Smooths the region given by faceIDs, roiNode and blendRadii (see _get_local_region_cell_ids)
        with SimVascular's local constrained smoothing, which pulls points back out as the region
        shrinks. A larger constrainFactor keeps the surface closer to where it was. The region's rim and
        everything outside it do not move, and the cells and faces are unchanged."""
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        surface = sv.geometry.local_smooth(
            surface,
            self._get_local_region_cell_ids(surface, faceIDs, roiNode, blendRadii),
            {
                "method": "constrained",
                "num_iterations": numIterations,
                "constrain_factor": constrainFactor,
                "num_cg_solves": 30,
            },
        )
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"local_constrained_smooth: {modelNode.GetName()}, "
            f"numIterations={numIterations}, constrainFactor={constrainFactor}, faceIDs={faceIDs}, "
            f"roiNode={roiNode.GetName() if roiNode else None}, blendRadii={blendRadii}"
        )

    def local_decimate(
        self,
        modelNode,
        targetReduction: float,
        faceIDs: list[int] | None = None,
        roiNode=None,
        blendRadii: list | None = None,
    ) -> None:
        """Decimates the region given by faceIDs, roiNode and blendRadii (see _get_local_region_cell_ids)
        with SimVascular's local quadric decimation. The region's rim and everything outside it do not
        change. As in SimVascular, targetReduction is the fraction of the whole model's triangles to
        remove, so decimation stops earlier if the region runs out of edges to collapse. The cells that
        remain keep their faces."""
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        surface = sv.geometry.local_decimation(
            surface, self._get_local_region_cell_ids(surface, faceIDs, roiNode, blendRadii), targetReduction
        )
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"local_decimate: {modelNode.GetName()}, targetReduction={targetReduction}, faceIDs={faceIDs}, "
            f"roiNode={roiNode.GetName() if roiNode else None}, blendRadii={blendRadii}"
        )

    def local_linear_subdivide(
        self,
        modelNode,
        numSubdivisions: int,
        faceIDs: list[int] | None = None,
        roiNode=None,
        blendRadii: list | None = None,
    ) -> None:
        """Subdivides the region given by faceIDs, roiNode and blendRadii (see
        _get_local_region_cell_ids) with SimVascular's local linear subdivision, numSubdivisions times.
        Edges inside the region are split at their middle, so the surface does not move, and the region's
        rim and everything outside it do not change. Each new triangle keeps the face of the triangle it
        came from."""
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        surface = sv.geometry.local_linear_subdivision(
            surface, self._get_local_region_cell_ids(surface, faceIDs, roiNode, blendRadii), numSubdivisions
        )
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"local_linear_subdivide: {modelNode.GetName()}, numSubdivisions={numSubdivisions}, "
            f"faceIDs={faceIDs}, roiNode={roiNode.GetName() if roiNode else None}, blendRadii={blendRadii}"
        )

    def local_loop_subdivide(
        self,
        modelNode,
        numSubdivisions: int,
        faceIDs: list[int] | None = None,
        roiNode=None,
        blendRadii: list | None = None,
    ) -> None:
        """Subdivides the region given by faceIDs, roiNode and blendRadii (see
        _get_local_region_cell_ids) with SimVascular's local Loop subdivision, numSubdivisions times. The
        new points and the points inside the region are placed by Loop's weights, which smooths the
        region, while its rim and everything outside it do not change. Each new triangle keeps the face
        of the triangle it came from."""
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        surface = sv.geometry.local_loop_subdivision(
            surface, self._get_local_region_cell_ids(surface, faceIDs, roiNode, blendRadii), numSubdivisions
        )
        self._remove_normals(surface)
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"local_loop_subdivide: {modelNode.GetName()}, numSubdivisions={numSubdivisions}, "
            f"faceIDs={faceIDs}, roiNode={roiNode.GetName() if roiNode else None}, blendRadii={blendRadii}"
        )

    def cut_by_plane(self, modelNode, planeNode, keepAbove: bool) -> None:
        """Keeps the part of the model behind planeNode (keepAbove), opposite its normal, or in front of it, where its
        normal points, then fills the openings
        smaller than vtkFillHolesFilter's default hole size. Each fill joins the face of the cells
        nearest to it. Faces left without cells are removed; the others are kept."""
        surface, faces = self._get_surface_and_faces(modelNode)
        cut = self._run_dynamic_modeler_cut(
            surface,
            "Plane cut",
            {"PlaneCut.InputModel": None, "PlaneCut.InputPlane": planeNode},
            {"CapSurface": "0"},
            "PlaneCut.OutputNegativeModel" if keepAbove else "PlaneCut.OutputPositiveModel",
        )
        fillHoles = vtk.vtkFillHolesFilter()
        fillHoles.SetInputData(cut)
        fillHoles.Update()
        surface = fillHoles.GetOutput()
        self._transfer_face_labels(cut, surface, "ModelFaceID")
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"cut_by_plane: {modelNode.GetName()}, "
            f"planeNode={planeNode.GetName() if planeNode else None}, keepAbove={keepAbove}"
        )

    def cut_by_box(self, modelNode, roiNode) -> None:
        """Removes the part of the model inside roiNode, leaving the openings. Faces left without cells
        are removed; the others are kept."""
        surface, faces = self._get_surface_and_faces(modelNode)
        cut = self._run_dynamic_modeler_cut(
            surface,
            "ROI cut",
            {"ROICut.InputModel": None, "ROICut.InputROI": roiNode},
            {"ROICut.CapSurface": "0"},
            "ROICut.OutputNegativeModel",
        )
        triangulate = vtk.vtkTriangleFilter()
        triangulate.SetInputData(cut)
        triangulate.Update()
        surface = triangulate.GetOutput()
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(f"cut_by_box: {modelNode.GetName()}, roiNode={roiNode.GetName() if roiNode else None}")

    def get_blend_parameters(self, modelNode) -> dict[str, str]:
        """Returns modelNode's blend parameters, with SimVascular's defaults for any it does not set
        (see models.get_blend_parameters)."""
        return get_blend_parameters(modelNode)

    def blend_faces(self, modelNode, blendRadii: list, blendParameters: dict) -> None:
        """Rounds the junction of each [face ID 1, face ID 2, radius] in blendRadii, one pair after
        another, with sv.geometry.local_blend, which runs SimVascular's own blend. The cells inside a
        sphere of the blend radius centered on the junction are smoothed, decimated and subdivided;
        the rest of the model and the faces are unchanged.

        blendParameters holds the .mdl blend_param values: blend_iters, sub_blend_iters,
        cstr_smooth_iters, lap_smooth_iters, subdivision_iters and decimation, the fraction of the
        region's triangles each decimation removes.

        What was used is recorded: each pair's radius is merged into
        SVModeling.BlendRadii, replacing the radius of a pair already there, and each of
        blendParameters is set as an SVModeling.Blend.<name> attribute.
        """
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        options = sv.geometry.BlendOptions()
        options.num_blend_operations = int(blendParameters["blend_iters"])
        options.num_subblend_operations = int(blendParameters["sub_blend_iters"])
        options.num_cgsmooth_iterations = int(blendParameters["cstr_smooth_iters"])
        options.num_lapsmooth_operations = int(blendParameters["lap_smooth_iters"])
        options.num_subdivision_operations = int(blendParameters["subdivision_iters"])
        # local_blend takes the decimation as a percent.
        options.target_decimation = 100.0 * float(blendParameters["decimation"])
        surface = sv.geometry.local_blend(
            surface,
            [
                {"face1": int(faceID1), "face2": int(faceID2), "radius": float(radius)}
                for faceID1, faceID2, radius in blendRadii
            ],
            options,
        )

        radii = {
            (faceID1, faceID2): radius
            for faceID1, faceID2, radius in json.loads(modelNode.GetAttribute("SVModeling.BlendRadii") or "[]")
        }
        radii.update({(faceID1, faceID2): radius for faceID1, faceID2, radius in blendRadii})
        modelNode.SetAttribute(
            "SVModeling.BlendRadii", json.dumps([[faceID1, faceID2, radius] for (faceID1, faceID2), radius in radii.items()])
        )
        for name, value in blendParameters.items():
            modelNode.SetAttribute(f"SVModeling.Blend.{name}", str(value))
        self._update_model_node_surface(modelNode, surface, faces)
        logging.info(
            f"blend_faces: {modelNode.GetName()}, "
            f"blendRadii={blendRadii}, blendParameters={blendParameters}"
        )

    def extract_centerlines(self, modelNode, sourceFaceIDs: list[int]):
        """Computes the centerlines of modelNode from the caps in sourceFaceIDs to every other cap, and
        returns the model node holding them (see get_centerlines_node). The model is unchanged.

        sv.modeling.PolyData.compute_centerlines removes the caps, caps each opening again with a point at its center and runs VMTK's centerlines between those points.
        """
        import sv

        surface, faces = self._get_surface_and_faces(modelNode)
        capFaceIDs = [faceID for faceID, face in faces.items() if face["type"] == "cap"]
        if not sourceFaceIDs:
            raise ValueError("Select the inlet caps in the face list.")
        notCaps = [faces[faceID]["name"] for faceID in sourceFaceIDs if faceID not in capFaceIDs]
        if notCaps:
            raise ValueError(f"A selected face is not a cap: {', '.join(notCaps)}.")
        targetFaceIDs = [faceID for faceID in capFaceIDs if faceID not in sourceFaceIDs]
        if not targetFaceIDs:
            raise ValueError("Leave at least one cap unselected as an outlet.")
        centerlines = sv.modeling.PolyData(surface).compute_centerlines(
            [int(faceID) for faceID in sourceFaceIDs], targetFaceIDs, use_face_ids=True
        )

        centerlinesNode = self.get_centerlines_node(modelNode)
        if centerlinesNode is None:
            centerlinesNode = slicer.mrmlScene.AddNewNodeByClass(
                "vtkMRMLModelNode", f"{modelNode.GetName()} centerlines"
            )
            centerlinesNode.CreateDefaultDisplayNodes()
            shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
            shNode.SetItemParent(shNode.GetItemByDataNode(centerlinesNode), shNode.GetItemByDataNode(modelNode))
            modelNode.SetNodeReferenceID("SVModelCenterlines", centerlinesNode.GetID())
        centerlinesNode.SetAndObservePolyData(centerlines)
        logging.info(
            f"extract_centerlines: {modelNode.GetName()}, "
            f"sourceFaceIDs={sourceFaceIDs}, targetFaceIDs={targetFaceIDs}"
        )
        return centerlinesNode

    @staticmethod
    def get_centerlines_node(modelNode):
        """Returns the model node holding modelNode's centerlines, its SVModelCenterlines node
        reference, or None if they have not been extracted."""
        return modelNode.GetNodeReference("SVModelCenterlines")

    # Geometry helpers of the model operations.

    @staticmethod
    def _set_face_ids(surface, faceIDs) -> None:
        """Sets a numpy array of each cell's face ID as surface's ModelFaceID cell array."""
        faceIDArray = numpy_to_vtk(np.asarray(faceIDs, dtype=np.int32), deep=True, array_type=vtk.VTK_INT)
        faceIDArray.SetName("ModelFaceID")
        surface.GetCellData().RemoveArray("ModelFaceID")
        surface.GetCellData().AddArray(faceIDArray)

    @staticmethod
    def _remove_normals(surface) -> None:
        """Removes surface's point and cell normals, which no longer fit once points have moved or
        been added."""
        for attributes in (surface.GetPointData(), surface.GetCellData()):
            attributes.SetNormals(None)
            attributes.RemoveArray("Normals")

    @staticmethod
    def _label_connected_regions(surface) -> np.ndarray:
        """Returns the index, from 0, of the connected region each cell of surface is in. Cells are
        connected when they share a point."""
        connectivity = vtk.vtkConnectivityFilter()
        connectivity.SetInputData(surface)
        connectivity.SetExtractionModeToAllRegions()
        connectivity.ColorRegionsOn()
        connectivity.Update()
        return vtk_to_numpy(connectivity.GetOutput().GetCellData().GetArray("RegionId"))

    @staticmethod
    def _orient_outwards(surface) -> vtk.vtkPolyData:
        """Returns surface with every cell wound like its neighbors and outwards, and with cell normals."""
        normals = vtk.vtkPolyDataNormals()
        normals.SetInputData(surface)
        normals.SplittingOff()
        normals.ConsistencyOn()
        normals.AutoOrientNormalsOn()
        normals.ComputePointNormalsOff()
        normals.ComputeCellNormalsOn()
        normals.Update()
        return normals.GetOutput()

    @staticmethod
    def _transfer_face_labels(sourcePolyData, targetPolyData, faceIdArrayName: str) -> None:
        """Gives every cell of targetPolyData the face ID of the nearest cell of sourcePolyData, as a
        cell array named faceIdArrayName. From SlicerExtension-VMTK's ClipVessel module, but nearest
        to the source cell itself rather than to its center, which holds where the two meshes differ
        in triangle size."""
        sourceFaceIds = sourcePolyData.GetCellData().GetArray(faceIdArrayName)
        locator = vtk.vtkStaticCellLocator()
        locator.SetDataSet(sourcePolyData)
        locator.BuildLocator()
        targetCenters = vtk.vtkCellCenters()
        targetCenters.SetInputData(targetPolyData)
        targetCenters.Update()
        centers = targetCenters.GetOutput().GetPoints()

        faceIdArray = vtk.vtkIntArray()
        faceIdArray.SetName(faceIdArrayName)
        faceIdArray.SetNumberOfTuples(targetPolyData.GetNumberOfCells())
        closestPoint = [0.0] * 3
        sourceCellId = vtk.reference(0)
        subId = vtk.reference(0)
        distance2 = vtk.reference(0.0)
        for cellIndex in range(targetPolyData.GetNumberOfCells()):
            locator.FindClosestPoint(centers.GetPoint(cellIndex), closestPoint, sourceCellId, subId, distance2)
            faceIdArray.SetValue(cellIndex, sourceFaceIds.GetValue(sourceCellId.get()))
        targetPolyData.GetCellData().AddArray(faceIdArray)

    @staticmethod
    def _extract_cells(surface, cellIDs) -> vtk.vtkPolyData:
        """Returns the cells of surface listed in cellIDs, in that order, with their cell data and the
        points they use.

        vtkPolyData.DeleteCell and RemoveDeletedCells are not used for this: in some VTK versions they
        leave the cell normals array at its old length, which shades the remaining cells wrongly.
        """
        cellList = vtk.vtkIdList()
        for cellID in cellIDs:
            cellList.InsertNextId(int(cellID))
        extract = vtk.vtkExtractCells()
        extract.SetInputData(surface)
        extract.SetCellList(cellList)
        geometry = vtk.vtkGeometryFilter()
        geometry.SetInputConnection(extract.GetOutputPort())
        geometry.MergingOff()
        geometry.Update()
        extracted = geometry.GetOutput()
        # Arrays added by vtkExtractCells.
        extracted.GetCellData().RemoveArray("vtkOriginalCellIds")
        extracted.GetPointData().RemoveArray("vtkOriginalPointIds")
        return extracted

    @staticmethod
    def _get_local_region_cell_ids(surface, faceIDs: list[int] | None, roiNode, blendRadii: list | None) -> list[int]:
        """Returns the IDs of the cells a local operation works on, as the sv.geometry local operations
        take them: the cells of the faces in faceIDs, or instead, for each [face ID 1, face ID 2,
        radius] in blendRadii, the cells sv.geometry.local_blend rounds, those inside a sphere of that
        radius centered on the junction of the two faces. If roiNode is given, the cells whose centers
        are inside that vtkMRMLMarkupsROINode are added."""
        import sv

        region = np.zeros(surface.GetNumberOfCells(), dtype=bool)
        if blendRadii:
            for faceID1, faceID2, radius in blendRadii:
                region[sv.geometry.blend_region(surface, int(faceID1), int(faceID2), float(radius))] = True
        elif faceIDs:
            region |= np.isin(vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID")), faceIDs)
        if roiNode:
            cellCenters = vtk.vtkCellCenters()
            cellCenters.SetInputData(surface)
            cellCenters.VertexCellsOff()
            cellCenters.Update()
            centers = vtk_to_numpy(cellCenters.GetOutput().GetPoints().GetData())
            # The ROI's object frame has the box center at its origin and the box axes as its axes.
            worldToObject = vtk.vtkMatrix4x4()
            vtk.vtkMatrix4x4.Invert(roiNode.GetObjectToWorldMatrix(), worldToObject)
            worldToObject = slicer.util.arrayFromVTKMatrix(worldToObject)
            localCenters = centers @ worldToObject[:3, :3].T + worldToObject[:3, 3]
            halfSize = 0.5 * np.array(roiNode.GetSize())
            region |= np.all(np.abs(localCenters) <= halfSize, axis=1)
        cellIDs = np.flatnonzero(region)
        if len(cellIDs) == 0:
            raise ValueError("The region has no cells.")
        return cellIDs.tolist()

    @staticmethod
    def _run_dynamic_modeler_cut(surface, toolName: str, inputRoles: dict, attributes: dict, outputRole: str):
        """Runs the Dynamic Modeler tool toolName once on surface and returns its output at outputRole.

        inputRoles maps the tool's input roles to their nodes, the surface's own role being given as
        None. attributes are the tool's parameters. The scene nodes this needs are removed afterwards.
        """
        inputModelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode")
        outputModelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode")
        dynamicModelerNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLDynamicModelerNode")
        try:
            inputModelNode.SetAndObservePolyData(surface)
            dynamicModelerNode.SetToolName(toolName)
            for role, node in inputRoles.items():
                dynamicModelerNode.SetNodeReferenceID(role, (node or inputModelNode).GetID())
            for name, value in attributes.items():
                dynamicModelerNode.SetAttribute(name, value)
            dynamicModelerNode.SetNodeReferenceID(outputRole, outputModelNode.GetID())
            slicer.modules.dynamicmodeler.logic().RunDynamicModelerTool(dynamicModelerNode)
            result = vtk.vtkPolyData()
            result.DeepCopy(outputModelNode.GetPolyData())
            return result
        finally:
            for node in (dynamicModelerNode, inputModelNode, outputModelNode):
                slicer.mrmlScene.RemoveNode(node)

    # Face highlight. The selected faces are shown yellow through a helper copy of the model's face
    # color table, so the face table itself always holds the faces' own colors.

    def show_face_highlight(self, modelNode, faceIDs: list[int]) -> None:
        """Shows the faces in faceIDs yellow on modelNode, and any face highlighted before on any model
        in its own color again. The helper color table is added the first time."""
        self.hide_face_highlight()
        if self.highlightColorTableNode is None or not slicer.mrmlScene.IsNodePresent(self.highlightColorTableNode):
            self.highlightColorTableNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLColorTableNode", "Face highlight")
            self.highlightColorTableNode.SetSaveWithScene(False)
            self.highlightColorTableNode.SetHideFromEditors(True)
            self.highlightColorTableNode.SetTypeToUser()
        faceTable = faceColorTable(modelNode)
        numberOfColors = faceTable.GetNumberOfColors()
        wasModifying = self.highlightColorTableNode.StartModify()
        self.highlightColorTableNode.SetNumberOfColors(numberOfColors)
        rgba = [0.0] * 4
        for faceID in range(numberOfColors):
            faceTable.GetColor(faceID, rgba)
            rgb = (1.0, 1.0, 0.0) if faceID in faceIDs else rgba[:3]
            self.highlightColorTableNode.SetColor(faceID, faceTable.GetColorName(faceID), *rgb, rgba[3])
        self.highlightColorTableNode.GetLookupTable().SetTableRange(0, numberOfColors)
        self.highlightColorTableNode.EndModify(wasModifying)
        modelNode.GetDisplayNode().SetAndObserveColorNodeID(self.highlightColorTableNode.GetID())
        self.highlightedModelNode = modelNode

    def hide_face_highlight(self) -> None:
        """Shows the highlighted model, if any, in its faces' own colors again."""
        modelNode = self.highlightedModelNode
        self.highlightedModelNode = None
        if modelNode is None or not slicer.mrmlScene.IsNodePresent(modelNode):
            return
        colorTableNode = faceColorTable(modelNode)
        displayNode = modelNode.GetDisplayNode()
        if colorTableNode and displayNode:
            displayNode.SetAndObserveColorNodeID(colorTableNode.GetID())

    def get_trim_node(self, className: str):
        """Returns the Trim tab's plane (vtkMRMLMarkupsPlaneNode) or box (vtkMRMLMarkupsROINode), or
        None if it has not been added or was removed with the scene."""
        node = self.trimPlaneNode if className == "vtkMRMLMarkupsPlaneNode" else self.trimROINode
        return node if node is not None and slicer.mrmlScene.IsNodePresent(node) else None

    @staticmethod
    def _add_helper_node(className: str, name: str):
        """Adds a markups node the user can move, rotate and resize, which is not saved with the
        scene or listed in the data tree."""
        node = slicer.mrmlScene.AddNewNodeByClass(className, name)
        node.SetSaveWithScene(False)
        node.SetHideFromEditors(True)
        node.CreateDefaultDisplayNodes()
        node.GetDisplayNode().SetHandlesInteractive(True)
        return node

    def show_trim_plane(self, modelNode, pathNode, pointIndex: int) -> None:
        """Shows the trim plane, placed by place_trim_plane, adding it the first time."""
        if self.get_trim_node("vtkMRMLMarkupsPlaneNode") is None:
            self.trimPlaneNode = self._add_helper_node("vtkMRMLMarkupsPlaneNode", "Trim plane")
            self.trimPlaneNode.SetSizeMode(slicer.vtkMRMLMarkupsPlaneNode.SizeModeAbsolute)
        # Placed before it is shown, so that it is not first drawn where it was.
        self.trimPlaneNode.GetDisplayNode().SetVisibility(False)
        self.place_trim_plane(modelNode, pathNode, pointIndex)
        self.trimPlaneNode.GetDisplayNode().SetVisibility(True)

    def show_trim_box(self, modelNode, pathNode, pointIndex: int) -> None:
        """Shows the trim box, placed by place_trim_box, adding it the first time."""
        if self.get_trim_node("vtkMRMLMarkupsROINode") is None:
            self.trimROINode = self._add_helper_node("vtkMRMLMarkupsROINode", "Trim box")
        # Placed before it is shown, so that it is not first drawn where it was.
        self.trimROINode.GetDisplayNode().SetVisibility(False)
        self.place_trim_box(modelNode, pathNode, pointIndex)
        self.trimROINode.GetDisplayNode().SetVisibility(True)

    def hide_trim_plane(self) -> None:
        node = self.get_trim_node("vtkMRMLMarkupsPlaneNode")
        if node:
            node.GetDisplayNode().SetVisibility(False)

    def hide_trim_box(self) -> None:
        node = self.get_trim_node("vtkMRMLMarkupsROINode")
        if node:
            node.GetDisplayNode().SetVisibility(False)

    def place_trim_plane(self, modelNode, pathNode, pointIndex: int) -> None:
        """Centers the trim plane on the path point at pointIndex with the path's tangent as its
        normal, or with no path at the center of modelNode's bounding box, facing +z. It is half as wide as the model's largest extent. Any
        change the user made to the plane is discarded."""
        planeNode = self.get_trim_node("vtkMRMLMarkupsPlaneNode")
        if planeNode is None:
            return
        bounds = [0.0] * 6
        modelNode.GetRASBounds(bounds)
        bounds = np.reshape(bounds, (3, 2))
        center, normal = bounds.mean(axis=1), (0.0, 0.0, 1.0)
        if pathNode:
            pathPoint = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pointIndex)
            center, normal = pathPoint.pos, pathPoint.tangent
        size = 0.5 * (bounds[:, 1] - bounds[:, 0]).max()
        planeNode.SetCenter(*center)
        planeNode.SetNormal(*normal)
        planeNode.SetSize(size, size)

    def place_trim_box(self, modelNode, pathNode, pointIndex: int) -> None:
        """Places the trim box as a 3 x 3 x 3 cube aligned with the path's frame, spanning 0 to 3
        along the tangent from the path point at pointIndex, or with no path as a box aligned with
        the axes at the center of modelNode's bounding box, half its size. Any change the user made
        to the box is discarded."""
        roiNode = self.get_trim_node("vtkMRMLMarkupsROINode")
        if roiNode is None:
            return
        if pathNode is None:
            self._place_box_on_bounds(roiNode, modelNode)
            return
        pathPoint = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pointIndex)
        xAxis, zAxis = pathPoint.rotation, pathPoint.tangent
        axes = np.column_stack([xAxis, np.cross(zAxis, xAxis), zAxis])
        self._place_box(roiNode, axes, pathPoint.pos + 1.5 * zAxis, (3.0, 3.0, 3.0))

    @staticmethod
    def _place_box(roiNode, axes, center, size) -> None:
        """Places roiNode with the columns of axes as its axes, centered on center, with size."""
        objectToNode = vtk.vtkMatrix4x4()
        for row in range(3):
            for column, value in enumerate((*axes[row], center[row])):
                objectToNode.SetElement(row, column, value)
        roiNode.GetObjectToNodeMatrix().DeepCopy(objectToNode)
        roiNode.SetSize(*size)

    def _place_box_on_bounds(self, roiNode, modelNode) -> None:
        """Places roiNode as a box aligned with the axes at the center of modelNode's bounding box,
        half its size."""
        bounds = [0.0] * 6
        modelNode.GetRASBounds(bounds)
        bounds = np.reshape(bounds, (3, 2))
        self._place_box(roiNode, np.eye(3), bounds.mean(axis=1), 0.5 * (bounds[:, 1] - bounds[:, 0]))

    def get_local_region_box(self):
        """Returns the Local Ops region box (vtkMRMLMarkupsROINode), or None if it has not been added
        or was removed with the scene."""
        node = self.localRegionROINode
        return node if node is not None and slicer.mrmlScene.IsNodePresent(node) else None

    def show_local_region_box(self, modelNode) -> None:
        """Shows the Local Ops region box at the center of modelNode's bounding box, half its size,
        adding it the first time."""
        if self.get_local_region_box() is None:
            self.localRegionROINode = self._add_helper_node("vtkMRMLMarkupsROINode", "Local region box")
        # Placed before it is shown, so that it is not first drawn where it was.
        self.localRegionROINode.GetDisplayNode().SetVisibility(False)
        self._place_box_on_bounds(self.localRegionROINode, modelNode)
        self.localRegionROINode.GetDisplayNode().SetVisibility(True)

    def hide_local_region_box(self) -> None:
        node = self.get_local_region_box()
        if node:
            node.GetDisplayNode().SetVisibility(False)


#
# SVModelingTest
#


class SVModelingTest(ScriptedLoadableModuleTest):
    """
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        slicer.mrmlScene.Clear()

    def runTest(self):
        for test in (
            self.test_generate_polydata_model,
            self.test_face_operations,
            self.test_global_operations,
            self.test_local_operations,
            self.test_cut_operations,
            self.test_extract_centerlines,
            self.test_undo,
        ):
            self.setUp()
            test()

    @staticmethod
    def _straightPath(x: float = 0.0):
        """A Kochanek path along A from y = 0 to 20 at x, with 101 path points."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        pathLogic = slicer.util.getModuleLogic("SVPathPlanning")
        pathNode = pathLogic.create_path("path", 2, "Total Number", 101, shNode.GetSceneItemID())
        for y in (0.0, 10.0, 20.0):
            pathNode.AddControlPoint(x, y, 0.0)
        pathLogic.recompute_path_if_needed(pathNode)
        return pathNode

    @staticmethod
    def _circleGroup(pathNode, name: str, pathPointIndices=(10, 50, 90), radius: float = 2.0) -> int:
        """A contour group of 16-point circles at pathPointIndices."""
        segmentationLogic = slicer.util.getModuleLogic("SVSegmentation")
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        groupItemID = segmentationLogic.create_contour_group(
            name, pathNode, get_or_create_segmentations_folder(shNode.GetSceneItemID())
        )
        angles = np.linspace(0.0, 2.0 * np.pi, 16, endpoint=False)
        points = [(radius * np.cos(a), radius * np.sin(a)) for a in angles]
        for pathPointIndex in pathPointIndices:
            segmentationLogic.paste_contour_points_in_path_frame(
                groupItemID, pathNode, ContourType.POLYGON, points, pathPointIndex
            )
        return groupItemID

    def _vesselModel(self):
        """A model lofted from circles along a straight path from y = 2 to 18, with faces 1 wall,
        2 cap and 3 cap_2. Returns the model and the path."""
        pathNode = self._straightPath()
        modelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "model")
        SVModelingLogic().generate_polydata_model(modelNode, [self._circleGroup(pathNode, "vessel")], 0)
        return modelNode, pathNode

    @staticmethod
    def _cellFaceIDs(modelNode) -> np.ndarray:
        return vtk_to_numpy(modelNode.GetPolyData().GetCellData().GetArray("ModelFaceID"))

    @staticmethod
    def _faceCellCenters(modelNode, faceID: int) -> np.ndarray:
        centers = vtk.vtkCellCenters()
        centers.SetInputData(modelNode.GetPolyData())
        centers.Update()
        points = vtk_to_numpy(centers.GetOutput().GetPoints().GetData())
        return points[SVModelingTest._cellFaceIDs(modelNode) == faceID]

    def assertFaces(self, modelNode, expected: dict) -> None:
        """modelNode's faces are expected, as {face ID: (name, type)}, and are its cells' face IDs."""
        faces = getModelFaceSettings(modelNode)
        self.assertEqual({faceID: (face["name"], face["type"]) for faceID, face in faces.items()}, expected)
        self.assertEqual(set(self._cellFaceIDs(modelNode).tolist()), set(expected))

    VESSEL_FACES = {1: ("wall_vessel", "wall"), 2: ("cap_vessel", "cap"), 3: ("cap_vessel_2", "cap")}

    def test_generate_polydata_model(self):
        """A lofted vessel has a wall and two caps; separate vessels are reported as pieces."""
        logic = SVModelingLogic()
        self.delayDisplay("Generating a model of one vessel")
        pathNode = self._straightPath()
        modelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "model")
        result = logic.generate_polydata_model(modelNode, [self._circleGroup(pathNode, "vessel")], 0)
        self.assertFaces(modelNode, self.VESSEL_FACES)
        self.assertEqual(result, {"pieces": [], "separateFaceIDs": [], "capFaceIDs": []})
        self.assertEqual(modelNode.GetAttribute("SVModeling.Segmentations"), '["vessel"]')

        self.delayDisplay("Generating a model of two separate vessels")
        groupItemIDs = [self._circleGroup(self._straightPath(x), name) for x, name in ((10.0, "a"), (20.0, "b"))]
        separateNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "separate")
        result = logic.generate_polydata_model(separateNode, groupItemIDs, 0)
        self.assertEqual(sorted(result["pieces"]), [["a"], ["b"]])
        self.assertEqual(len(result["separateFaceIDs"]), 3)

        with self.assertRaises(ValueError):
            logic.generate_polydata_model(
                separateNode, [self._circleGroup(pathNode, "single", pathPointIndices=(50,))], 0
            )
        self.delayDisplay("Test passed")

    def test_face_operations(self):
        """Touching face pairs, and combining, deleting, filling and extracting faces."""
        logic = SVModelingLogic()
        modelNode, _ = self._vesselModel()
        original = logic.snapshot_model(modelNode)
        self.assertEqual(logic.get_touching_face_pairs(modelNode), {(1, 2), (1, 3)})

        logic.combine_faces(modelNode, [2, 3])
        self.assertFaces(modelNode, {1: ("wall_vessel", "wall"), 2: ("cap_vessel", "cap")})

        logic.restore_model(modelNode, original)
        logic.delete_faces(modelNode, [3])
        self.assertFaces(modelNode, {1: ("wall_vessel", "wall"), 2: ("cap_vessel", "cap")})
        logic.fill_holes_with_ids(modelNode)
        self.assertFaces(modelNode, {1: ("wall_vessel", "wall"), 2: ("cap_vessel", "cap"), 3: ("face_3", "")})

        logic.restore_model(modelNode, original)
        logic.combine_faces(modelNode, [1, 2, 3])
        logic.extract_faces(modelNode, 60.0)
        self.assertEqual(len(getModelFaceSettings(modelNode)), 3)
        self.assertEqual(
            {face["name"] for face in getModelFaceSettings(modelNode).values()},
            {"wall_vessel", "wall_vessel_2", "wall_vessel_3"},
        )
        self.delayDisplay("Test passed")

    def test_global_operations(self):
        """Decimating, densifying and remeshing change the triangles and keep the faces."""
        logic = SVModelingLogic()
        modelNode, _ = self._vesselModel()
        original = logic.snapshot_model(modelNode)
        numCells = modelNode.GetPolyData().GetNumberOfCells()

        logic.decimate(modelNode, 0.5)
        self.assertLess(modelNode.GetPolyData().GetNumberOfCells(), 0.7 * numCells)
        self.assertFaces(modelNode, self.VESSEL_FACES)

        logic.restore_model(modelNode, original)
        logic.densify(modelNode, 1)
        self.assertGreater(modelNode.GetPolyData().GetNumberOfCells(), numCells)
        self.assertFaces(modelNode, self.VESSEL_FACES)

        logic.restore_model(modelNode, original)
        self.delayDisplay("Remeshing a model")
        logic.remesh(modelNode, logic.estimate_edge_size(modelNode))
        self.assertFaces(modelNode, self.VESSEL_FACES)
        self.delayDisplay("Test passed")

    def test_local_operations(self):
        """Local operations change only the region's faces."""
        logic = SVModelingLogic()
        modelNode, _ = self._vesselModel()
        original = logic.snapshot_model(modelNode)
        numCapCells = (self._cellFaceIDs(modelNode) == 2).sum()
        numWallCells = (self._cellFaceIDs(modelNode) == 1).sum()

        logic.local_linear_subdivide(modelNode, 1, faceIDs=[2])
        self.assertGreater((self._cellFaceIDs(modelNode) == 2).sum(), numCapCells)
        self.assertEqual((self._cellFaceIDs(modelNode) == 1).sum(), numWallCells)
        self.assertFaces(modelNode, self.VESSEL_FACES)

        logic.restore_model(modelNode, original)
        capCenters = self._faceCellCenters(modelNode, 2)
        wallCenters = self._faceCellCenters(modelNode, 1)
        logic.local_laplacian_smooth(modelNode, 20, 0.5, faceIDs=[1])
        np.testing.assert_allclose(self._faceCellCenters(modelNode, 2), capCenters, atol=1e-6)
        self.assertGreater(np.abs(self._faceCellCenters(modelNode, 1) - wallCenters).max(), 1e-3)
        self.delayDisplay("Test passed")

    def test_cut_operations(self):
        """Cutting by the trim box removes the cap inside it, and cutting by the trim plane keeps one
        side of it."""
        logic = SVModelingLogic()
        modelNode, pathNode = self._vesselModel()
        original = logic.snapshot_model(modelNode)

        # A box from y = -1.5 to 4.5 around the vessel's start at y = 2.
        logic.show_trim_box(modelNode, pathNode, 0)
        roiNode = logic.get_trim_node("vtkMRMLMarkupsROINode")
        roiNode.SetSize(6.0, 6.0, 6.0)
        logic.cut_by_box(modelNode, roiNode)
        self.assertEqual(len(getModelFaceSettings(modelNode)), 2)
        self.assertIn(1, getModelFaceSettings(modelNode))
        self.assertGreater(modelNode.GetPolyData().GetBounds()[2], 4.0)

        logic.restore_model(modelNode, original)
        logic.show_trim_plane(modelNode, pathNode, 50)
        logic.cut_by_plane(modelNode, logic.get_trim_node("vtkMRMLMarkupsPlaneNode"), True)
        self.assertEqual(len(getModelFaceSettings(modelNode)), 2)
        self.assertIn(1, getModelFaceSettings(modelNode))
        yMin, yMax = modelNode.GetPolyData().GetBounds()[2:4]
        self.assertTrue(yMax < 10.5 or yMin > 9.5)
        self.delayDisplay("Test passed")

    def test_extract_centerlines(self):
        """Centerlines are extracted from the selected cap, and need a cap left as an outlet."""
        logic = SVModelingLogic()
        modelNode, _ = self._vesselModel()
        self.delayDisplay("Extracting centerlines")
        centerlinesNode = logic.extract_centerlines(modelNode, [2])
        self.assertIs(logic.get_centerlines_node(modelNode), centerlinesNode)
        self.assertGreater(centerlinesNode.GetPolyData().GetNumberOfLines(), 0)

        with self.assertRaises(ValueError):
            logic.extract_centerlines(modelNode, [1])
        with self.assertRaises(ValueError):
            logic.extract_centerlines(modelNode, [2, 3])
        self.delayDisplay("Test passed")

    def test_undo(self):
        """Undo restores the model before an operation, and redo applies it again."""
        logic = SVModelingLogic()
        modelNode, _ = self._vesselModel()
        numCells = modelNode.GetPolyData().GetNumberOfCells()
        history = logic.undo_history(modelNode)
        history.reset()
        logic.decimate(modelNode, 0.5)
        history.record()
        decimatedCells = modelNode.GetPolyData().GetNumberOfCells()

        history.undo()
        self.assertEqual(modelNode.GetPolyData().GetNumberOfCells(), numCells)
        self.assertFaces(modelNode, self.VESSEL_FACES)
        history.redo()
        self.assertEqual(modelNode.GetPolyData().GetNumberOfCells(), decimatedCells)
        self.delayDisplay("Test passed")
