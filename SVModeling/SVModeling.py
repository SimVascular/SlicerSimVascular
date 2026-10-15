import json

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

from SVSegmentationLib.contours import LOFTING_PARAMETER_DEFAULTS, get_lofting_parameters
from SVSegmentationLib.lofting import loft_contour_group
from SVSegmentationLib.lofting_parameters_dialog import LoftingParametersDialog
from SVModelingLib.model_io import read_legacy_model_file, write_legacy_model_file
from SVModelingLib.model_operations import (
    blend_faces,
    butterfly_subdivide,
    combine_faces,
    cut_by_box,
    cut_by_plane,
    decimate,
    delete_faces,
    densify,
    extract_faces,
    fill_holes,
    fill_holes_with_ids,
    keep_largest_region,
    laplacian_smooth,
    local_constrained_smooth,
    local_laplacian_smooth,
    remesh,
    remesh_faces,
    transferFaceLabels,
    windowed_sinc_smooth,
)
from SVModelingLib.models import (
    faceColorTable,
    get_blend_parameters,
    getModelFaceSettings,
    set_model_node_attributes,
    updateFaceColorTable,
)


#
# SVModeling
#


class SVModeling(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVModeling")  # TODO: make this more human readable by adding spaces
        # TODO: set categories (folders where the module shows up in the module selector)
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular-Kitware")]
        self.parent.dependencies = ["SVHome", "SVPathPlanning", "SVSegmentation", "DynamicModeler"]
        self.parent.contributors = ["John Doe (AnyWare Corp.)"]  # TODO: replace with "Firstname Lastname (Organization)"
        # TODO: update with short description of the module and a link to online module documentation
        # _() function marks text as translatable to other languages
        self.parent.helpText = _("""
This is an example of scripted loadable module bundled in an extension.
See more information in <a href="https://github.com/organization/projectname#SVModeling">module documentation</a>.
""")
        # TODO: replace with organization, grant and thanks
        self.parent.acknowledgementText = _("""
This file was originally developed by Jean-Christophe Fillion-Robin, Kitware Inc., Andras Lasso, PerkLab,
and Steve Pieper, Isomics, Inc. and was partially funded by NIH grant 3P41RR013218-12S1.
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
    Opens with the choices modelNode was last generated with. From SimVascular's
    sv4guiSegSelectionWidget."""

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
        # Own (r, g, b) of each face shown yellow, by face ID, and the color table they belong to.
        self._highlightedFaceColors = {}
        self._highlightedColorTableNode = None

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

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SVModelingLogic()

        # Connections
        self.ui.inputModelSelector.currentNodeChanged.connect(self._updateModelDetails)
        self.ui.inputModelSelector.nodeAddedByUser.connect(self.onModelNodeAddedByUser)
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
        self.ui.deletePushButton.clicked.connect(
            lambda: self._applyModelOperation(delete_faces, faceIDs=self._selectedFaceIDs())
        )
        self.ui.fillHoleswIDsPushButton.clicked.connect(lambda: self._applyModelOperation(fill_holes_with_ids))
        self.ui.combinePushButton.clicked.connect(
            lambda: self._applyModelOperation(combine_faces, faceIDs=self._selectedFaceIDs())
        )
        self.ui.estimateSizePushButton.clicked.connect(lambda: self.onEstimateSizeButtonClicked(self.ui.edgeSizeLineEdit))
        self.ui.remeshPushButton.clicked.connect(self.onRemeshButtonClicked)
        self.ui.extractFacesPushButton.clicked.connect(
            lambda: self._applyModelOperation(extract_faces, angle=self.ui.sepAngleDoubleSpinBox.value)
        )

        # Global Ops
        self.ui.fillHolesWOIDPushButton.clicked.connect(lambda: self._applyModelOperation(fill_holes))
        self.ui.selLgConnectedPushButton.clicked.connect(lambda: self._applyModelOperation(keep_largest_region))
        self.ui.estimateSizeGlobalPushButton.clicked.connect(
            lambda: self.onEstimateSizeButtonClicked(self.ui.targetEdgeSizeLineEdit)
        )
        self.ui.remeshGlobalPushButton.clicked.connect(self.onRemeshGlobalButtonClicked)
        self.ui.decimatePushButton.clicked.connect(
            lambda: self._applyModelOperation(decimate, targetReduction=self.ui.targetRateDoubleSpinBox.value)
        )
        self.ui.subdividePushButton.clicked.connect(
            lambda: self._applyModelOperation(densify, numSubdivisions=self.ui.numDivisionsSpinBox.value)
        )
        self.ui.lapSmoothPushButton.clicked.connect(
            lambda: self._applyModelOperation(
                laplacian_smooth,
                numIterations=self.ui.numItersSpinBox.value,
                relaxationFactor=self.ui.relaxFactorDoubleSpinBox.value,
            )
        )
        self.ui.wsSmoothPushButton.clicked.connect(
            lambda: self._applyModelOperation(
                windowed_sinc_smooth,
                numIterations=self.ui.numItersWsSmoothSpinBox.value,
                passBand=self.ui.bandsDoubleSpinBox.value,
            )
        )
        self.ui.bfSubdividePushButton.clicked.connect(
            lambda: self._applyModelOperation(
                butterfly_subdivide, numSubdivisions=self.ui.numBfSubdivisionsSpinBox.value
            )
        )

        # Local Ops
        faceTable.itemSelectionChanged.connect(self._updateLocalOpsButtons)
        self.ui.regionBoxCheckBox.toggled.connect(self.onRegionBoxToggled)
        self.ui.blendRegionsCheckBox.toggled.connect(self._updateLocalOpsButtons)
        self.ui.smoothLapLocalPushButton.clicked.connect(
            lambda: self._applyLocalOperation(
                local_laplacian_smooth,
                numIterations=self.ui.numItersLapLocalSpinBox.value,
                relaxationFactor=self.ui.relaxFactorLapLocalDoubleSpinBox.value,
            )
        )
        self.ui.smoothCstrLocalPushButton.clicked.connect(
            lambda: self._applyLocalOperation(
                local_constrained_smooth,
                numIterations=self.ui.numItersCstrLocalSpinBox.value,
                constrainFactor=self.ui.constrainFactorLocalDoubleSpinBox.value,
            )
        )

        # Blend. Each row's two face IDs are kept as the Face 1 and Face 2 items' user data.
        blendTable = self.ui.blendTableWidget
        blendTable.horizontalHeader().setSectionResizeMode(0, qt.QHeaderView.ResizeToContents)
        for column in (1, 2, 3):
            blendTable.horizontalHeader().setSectionResizeMode(column, qt.QHeaderView.Stretch)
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
        self.ui.cutAbovePushButton.clicked.connect(
            lambda: self._applyModelOperation(
                cut_by_plane, planeNode=self.logic.getTrimNode("vtkMRMLMarkupsPlaneNode"), above=True
            )
        )
        self.ui.cutBelowPushButton.clicked.connect(
            lambda: self._applyModelOperation(
                cut_by_plane, planeNode=self.logic.getTrimNode("vtkMRMLMarkupsPlaneNode"), above=False
            )
        )
        self.ui.cutBoxPushButton.clicked.connect(
            lambda: self._applyModelOperation(cut_by_box, roiNode=self.logic.getTrimNode("vtkMRMLMarkupsROINode"))
        )

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self.removeObservers()

    def enter(self) -> None:
        """Called each time the user opens this module."""
        # Make sure parameter node exists and observed
        self.initializeParameterNode()

    def exit(self) -> None:
        """Called each time the user opens a different module."""
        # Faces are highlighted, and the trim plane and boxes shown, only while this module is shown.
        self.ui.faceListTableWidget.clearSelection()
        self._hideHelperNodes()
        # Do not react to parameter node changes (GUI will be updated when the user enters into the module)
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
        self._hideHelperNodes()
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
        whose SVModeling attribute is the active project's SVProjectID (see set_model_project). Models
        created from the selector get the same attribute. The Trim tab's path combo boxes list the
        project's paths."""
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectID = shNode.GetItemAttribute(projectItemID, "SVProjectID") if projectItemID else ""
        self.ui.inputModelSelector.addAttribute("vtkMRMLModelNode", "SVModeling", projectID)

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
        self._updateModelDisplayControls()
        segmentationNames = json.loads(modelNode.GetAttribute("SVModeling.Segmentations") or "[]") if modelNode else []
        self.ui.modelSegmentationsLabel.text = ", ".join(segmentationNames)
        self._populateFaceTable()
        self._updateFaceOpsButtons()
        self._updateGlobalOpsButtons()
        self._updateLocalOpsButtons()
        self._updateTrimControls()

    def onModelDisplayNodeModified(self, caller=None, event=None) -> None:
        self._updateModelDisplayControls()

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
        for control, name, value in (
            (self.ui.modelVisibilityCheckBox, "checked", bool(displayNode.GetVisibility())),
            (self.ui.modelOpacitySliderWidget, "value", displayNode.GetOpacity()),
            (self.ui.modelRepresentationComboBox, "currentIndex", representation),
        ):
            wasBlocked = control.blockSignals(True)
            setattr(control, name, value)
            control.blockSignals(wasBlocked)

    def onModelVisibilityToggled(self, visible: bool) -> None:
        self.ui.inputModelSelector.currentNode().GetDisplayNode().SetVisibility(visible)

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
        faceTable = self.ui.faceListTableWidget
        # Highlighted faces get their own colors back before the faces are redefined.
        faceTable.clearSelection()
        check = None
        with slicer.util.tryWithErrorDisplay(_("Failed to create model."), waitCursor=True):
            check = self.logic.generatePolydataModel(modelNode, usedGroupItemIDs, numSamplingPts, uniformParameters)
        self._updateModelDetails()
        if check is None or not (check["pieces"] or check["capFaceIDs"]):
            return

        # Populate warning message if the unioned model is in separate pieces or has more caps than expected.
        # Select the faces to check in the face list.
        faceIDsToCheck = check["separateFaceIDs"] + check["capFaceIDs"]
        for row in range(faceTable.rowCount):
            if faceTable.item(row, 0).data(qt.Qt.UserRole) in faceIDsToCheck:
                faceTable.selectionModel().select(
                    faceTable.model().index(row, 0), qt.QItemSelectionModel.Select | qt.QItemSelectionModel.Rows
                )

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

    def _selectedFaceIDs(self) -> list[int]:
        """Returns the face IDs of the rows selected in the face list, in row order."""
        faceTable = self.ui.faceListTableWidget
        rows = sorted({item.row() for item in faceTable.selectedItems()})
        return [faceTable.item(row, 0).data(qt.Qt.UserRole) for row in rows]

    def _applyModelOperation(self, operation, **parameters) -> None:
        """Applies a model operation (see SVModelingLib/model_operations.py) to the selected model
        and shows the resulting faces."""
        # Highlighted faces get their own colors back before the operation reads the faces.
        self.ui.faceListTableWidget.clearSelection()
        with slicer.util.tryWithErrorDisplay(_("Failed to apply the operation to the model."), waitCursor=True):
            self.logic.applyModelOperation(self.ui.inputModelSelector.currentNode(), operation, **parameters)
        self._updateModelDetails()

    def _applyLocalOperation(self, operation, **parameters) -> None:
        """Applies a Local Ops operation to its region: the faces selected in the face list, or the
        blend regions of the blend table's usable pairs if Blend Regions is ticked, and the box if
        Box is ticked. Warns instead if Blend Regions is ticked with no usable pair."""
        blendRadii = None
        if self.ui.blendRegionsCheckBox.checked:
            blendRadii = self._usableBlendRadii()
            if not blendRadii:
                slicer.util.warningDisplay(
                    _("Blend Regions is checked, but no face pair in the Blend table is checked with a radius.")
                )
                return
        self._applyModelOperation(
            operation,
            faceIDs=self._selectedFaceIDs(),
            roiNode=self.logic.getLocalRegionBox() if self.ui.regionBoxCheckBox.checked else None,
            blendRadii=blendRadii,
            **parameters,
        )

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
        """Rebuilds the blend table from the selected model's faces: a row for every pair of faces
        that are not caps. A pair blended before starts unchecked with its radius, as in SimVascular.
        Also shows the model's blend parameters."""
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
        faceIDs = [faceID for faceID, face in faces.items() if face["type"] != "cap"]
        for i, faceID1 in enumerate(faceIDs):
            for faceID2 in faceIDs[i + 1 :]:
                row = blendTable.rowCount
                blendTable.insertRow(row)
                useItem = qt.QTableWidgetItem()
                useItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsUserCheckable)
                useItem.setCheckState(qt.Qt.Unchecked if (faceID1, faceID2) in radii else qt.Qt.Checked)
                blendTable.setItem(row, 0, useItem)
                for column, faceID in ((1, faceID1), (2, faceID2)):
                    faceItem = qt.QTableWidgetItem(faces[faceID]["name"])
                    faceItem.setFlags(qt.Qt.ItemIsEnabled)
                    faceItem.setData(qt.Qt.UserRole, faceID)
                    blendTable.setItem(row, column, faceItem)
                radius = radii.get((faceID1, faceID2))
                blendTable.setItem(row, 3, qt.QTableWidgetItem("" if radius is None else str(radius)))
        spinBoxes = self._blendParameterSpinBoxes()
        for name, value in get_blend_parameters(modelNode).items():
            spinBoxes[name].value = float(value) if name == "decimation" else int(float(value))

    def _usableBlendRadii(self) -> list:
        """Returns [face ID 1, face ID 2, radius] for each blend table row that is checked and has a
        radius greater than 0."""
        blendTable = self.ui.blendTableWidget
        blendRadii = []
        for row in range(blendTable.rowCount):
            if blendTable.item(row, 0).checkState() != qt.Qt.Checked:
                continue
            try:
                radius = float(blendTable.item(row, 3).text())
            except ValueError:
                continue
            if radius > 0:
                faceIDs = [blendTable.item(row, column).data(qt.Qt.UserRole) for column in (1, 2)]
                blendRadii.append([*faceIDs, radius])
        return blendRadii

    def onBlendFacesButtonClicked(self) -> None:
        """Blends the blend table's usable pairs with the parameters shown, or warns if there are none."""
        blendRadii = self._usableBlendRadii()
        if not blendRadii:
            slicer.util.warningDisplay(_("Check a face pair in the Blend table and give it a radius."))
            return
        blendParameters = {name: spinBox.value for name, spinBox in self._blendParameterSpinBoxes().items()}
        # Highlighted faces get their own colors back before the blend reads the faces.
        self.ui.faceListTableWidget.clearSelection()
        with slicer.util.tryWithErrorDisplay(_("Failed to blend the model."), waitCursor=True):
            self.logic.blendModel(self.ui.inputModelSelector.currentNode(), blendRadii, blendParameters)
        self._updateModelDetails()

    def onEstimateSizeButtonClicked(self, lineEdit) -> None:
        """Shows in lineEdit the edge size estimated for remeshing the selected model."""
        with slicer.util.tryWithErrorDisplay(_("Failed to estimate the edge size.")):
            lineEdit.text = str(self.logic.estimateEdgeSize(self.ui.inputModelSelector.currentNode()))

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
        if edgeSize := self._readEdgeSize(self.ui.edgeSizeLineEdit):
            self._applyModelOperation(remesh_faces, faceIDs=self._selectedFaceIDs(), edgeSize=edgeSize)

    def onRemeshGlobalButtonClicked(self) -> None:
        """Remeshes the whole model to the edge size entered in Global Ops."""
        if edgeSize := self._readEdgeSize(self.ui.targetEdgeSizeLineEdit):
            self._applyModelOperation(remesh, edgeSize=edgeSize)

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
            self.logic.showLocalRegionBox(self.ui.inputModelSelector.currentNode())
        else:
            self.logic.hideLocalRegionBox()
        self._updateLocalOpsButtons()

    def onShowPlaneToggled(self, checked: bool) -> None:
        """Shows or hides the trim plane."""
        if checked:
            self.logic.showTrimPlane(
                self.ui.inputModelSelector.currentNode(),
                self._trimPathNode(self.ui.selectPathByPlaneComboBox),
                int(self.ui.pathByPlaneSliderWidget.value),
            )
        else:
            self.logic.hideTrimPlane()
        self._updateTrimControls()

    def onShowBoxToggled(self, checked: bool) -> None:
        """Shows or hides the trim box."""
        if checked:
            self.logic.showTrimBox(
                self.ui.inputModelSelector.currentNode(),
                self._trimPathNode(self.ui.selectPathByBoxComboBox),
                int(self.ui.pathByBoxSliderWidget.value),
            )
        else:
            self.logic.hideTrimBox()
        self._updateTrimControls()

    def _placeTrimPlane(self, *args) -> None:
        """Places the trim plane, while shown, on the path point at the slider."""
        if self.ui.showPlaneCheckBox.checked:
            self.logic.placeTrimPlane(
                self.ui.inputModelSelector.currentNode(),
                self._trimPathNode(self.ui.selectPathByPlaneComboBox),
                int(self.ui.pathByPlaneSliderWidget.value),
            )

    def _placeTrimBox(self, *args) -> None:
        """Places the trim box, while shown, on the path point at the slider."""
        if self.ui.showBoxCheckBox.checked:
            self.logic.placeTrimBox(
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
        self.ui.cutAbovePushButton.enabled = self.ui.showPlaneCheckBox.checked
        self.ui.cutBelowPushButton.enabled = self.ui.showPlaneCheckBox.checked
        self.ui.cutBoxPushButton.enabled = self.ui.showBoxCheckBox.checked

    def _updateFaceHighlight(self) -> None:
        """Shows the faces selected in the face list yellow on the model.

        A highlighted face is yellow in the face color table, so its own color is kept in
        _highlightedFaceColors and put back once it is no longer selected."""

        # Reset the colors of previously highlighted faces
        rgba = [0.0] * 4
        for faceID, color in self._highlightedFaceColors.items():
            self._highlightedColorTableNode.GetColor(faceID, rgba)
            self._highlightedColorTableNode.SetColor(faceID, *color, rgba[3])
        self._highlightedFaceColors = {}

        modelNode = self.ui.inputModelSelector.currentNode()
        self._highlightedColorTableNode = faceColorTable(modelNode) if modelNode else None

        # Highlight the newly selected faces. Their own colors are kept in _highlightedFaceColors
        for faceID in self._selectedFaceIDs():
            self._highlightedColorTableNode.GetColor(faceID, rgba)
            self._highlightedFaceColors[faceID] = tuple(rgba[:3])
            self._highlightedColorTableNode.SetColor(faceID, 1.0, 1.0, 0.0, rgba[3])

    def _populateFaceTable(self, *args) -> None:
        """Rebuilds the face list from the selected model's faces: name, type, a visibility checkbox
        and a color swatch per face. Empty if no model is selected or the model has no faces."""
        faceTable = self.ui.faceListTableWidget
        # Highlighted faces get their own colors back, which the swatches show.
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
        stays yellow on the model and takes the new color once it is no longer selected."""
        if column != 3:
            return
        colorTableNode = faceColorTable(self.ui.inputModelSelector.currentNode())
        faceID = self.ui.faceListTableWidget.item(row, 0).data(qt.Qt.UserRole)
        rgba = [0.0] * 4
        colorTableNode.GetColor(faceID, rgba)
        rgb = self._highlightedFaceColors.get(faceID, rgba[:3])
        color = qt.QColorDialog.getColor(qt.QColor.fromRgbF(*rgb), slicer.util.mainWindow())
        if not color.isValid():
            return
        if faceID in self._highlightedFaceColors:
            self._highlightedFaceColors[faceID] = (color.redF(), color.greenF(), color.blueF())
        else:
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

    def getParameterNode(self):
        return SVModelingParameterNode(super().getParameterNode())

    def readLegacyModel(self, vtpPath, projectItemID: int):
        """Load a SimVascular PolyData model's .vtp surface, with the .mdl file next to it, as a model
        node of the project at projectItemID, returning the node. SVHome calls this while loading a
        legacy project."""
        return read_legacy_model_file(vtpPath, projectItemID)

    def writeLegacyModel(self, modelNode, vtpPath) -> None:
        """Write a model node out as a SimVascular .vtp surface with the .mdl file next to it. SVHome
        calls this while saving a legacy project."""
        write_legacy_model_file(modelNode, vtpPath)

    def generatePolydataModel(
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
          one extra expected when every branch has an end inside another vessel. As in SimVascular,
          this marks a vessel end that may not be fully enclosed.
        """
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        numGroups = len(groupItemIDs)
        # Face numbering follows SimVascular: every vessel's wall, then every vessel's first cap,
        # then every vessel's second cap. Each group's (wall, cap, second cap) face IDs.
        groupFaceIDs = [(i, numGroups + i, 2 * numGroups + i) for i in range(1, numGroups + 1)]
        surfaces = []
        faces = {}
        for groupItemID, (wallID, capID, cap2ID) in zip(groupItemIDs, groupFaceIDs):
            groupName = shNode.GetItemName(groupItemID)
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
            surface = clean.GetOutput()

            # CapID is 0 on the wall, 1 on the first cap and 2 on the second.
            capIDs = vtk_to_numpy(surface.GetCellData().GetArray("CapID"))
            faceIDs = numpy_to_vtk(
                (capIDs * numGroups + wallID).astype(np.int32), deep=True, array_type=vtk.VTK_INT
            )
            faceIDs.SetName("ModelFaceID")
            surface.GetCellData().AddArray(faceIDs)
            surface.GetCellData().RemoveArray("CapID")
            faces[wallID] = {"name": f"wall_{groupName}", "type": "wall"}
            faces[capID] = {"name": f"cap_{groupName}", "type": "cap"}
            faces[cap2ID] = {"name": f"cap_{groupName}_2", "type": "cap"}
            surfaces.append(surface)

        unioned, pieces = self.unionLoftedSurfaces(surfaces)

        # The union does not carry cell data over.
        lofted = vtk.vtkAppendPolyData()
        for surface in surfaces:
            lofted.AddInputData(surface)
        lofted.Update()
        transferFaceLabels(lofted.GetOutput(), unioned, "ModelFaceID")

        modelNode.SetAndObservePolyData(unioned)
        modelNode.CreateDefaultDisplayNodes()
        # The faces that still have cells in the model. The union removes whatever lies inside
        # another vessel, so a cap buried in another vessel is no longer a face.
        faceIDsInModel = set(vtk_to_numpy(unioned.GetCellData().GetArray("ModelFaceID")).tolist())
        updateFaceColorTable(modelNode, {faceID: face for faceID, face in faces.items() if faceID in faceIDsInModel})
        groupNames = [shNode.GetItemName(groupItemID) for groupItemID in groupItemIDs]
        set_model_node_attributes(modelNode, groupNames, numSamplingPts, uniformParameters)

        separateFaceIDs = []
        capFaceIDs = []
        largestPiece = max(pieces, key=len)
        for piece in pieces:
            pieceFaceIDs = [
                faceID for index in piece for faceID in groupFaceIDs[index] if faceID in faceIDsInModel
            ]
            if piece is not largestPiece:
                separateFaceIDs += pieceFaceIDs
            elif len(pieceFaceIDs) > 2 * len(piece) + 1:
                for index in piece:
                    caps = groupFaceIDs[index][1:]
                    if faceIDsInModel.issuperset(caps):
                        capFaceIDs += caps
        return {
            "pieces": [[groupNames[index] for index in piece] for piece in pieces] if len(pieces) > 1 else [],
            "separateFaceIDs": separateFaceIDs,
            "capFaceIDs": capFaceIDs,
        }

    def applyModelOperation(self, modelNode, operation, **parameters) -> None:
        """Replaces modelNode's surface and faces with the result of operation, one of the functions
        of SVModelingLib/model_operations.py, called with parameters. The operation works on a copy
        of the surface, so the model is unchanged if it raises."""
        surface = vtk.vtkPolyData()
        surface.DeepCopy(modelNode.GetPolyData())
        surface, faces = operation(surface, getModelFaceSettings(modelNode), **parameters)
        # Faces whose cells the operation removed.
        if cellFaceIDs := surface.GetCellData().GetArray("ModelFaceID"):
            remainingFaceIDs = set(np.unique(vtk_to_numpy(cellFaceIDs)).tolist())
            faces = {faceID: face for faceID, face in faces.items() if faceID in remainingFaceIDs}
        modelNode.SetAndObservePolyData(surface)
        modelNode.CreateDefaultDisplayNodes()
        updateFaceColorTable(modelNode, faces)

    def blendModel(self, modelNode, blendRadii: list, blendParameters: dict) -> None:
        """Blends modelNode's faces with blend_faces and records what was used as SimVascular does:
        each [face ID 1, face ID 2, radius] of blendRadii is merged into SVModeling.BlendRadii,
        replacing the radius of a pair already there, and each of blendParameters is set as an
        SVModeling.Blend.<name> attribute."""
        self.applyModelOperation(modelNode, blend_faces, blendRadii=blendRadii, blendParameters=blendParameters)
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

    def getTrimNode(self, className: str):
        """Returns the Trim tab's plane (vtkMRMLMarkupsPlaneNode) or box (vtkMRMLMarkupsROINode), or
        None if it has not been added or was removed with the scene."""
        node = self.trimPlaneNode if className == "vtkMRMLMarkupsPlaneNode" else self.trimROINode
        return node if node is not None and slicer.mrmlScene.IsNodePresent(node) else None

    @staticmethod
    def _addHelperNode(className: str, name: str):
        """Adds a markups node the user can move, rotate and resize, which is not saved with the
        scene or listed in the data tree."""
        node = slicer.mrmlScene.AddNewNodeByClass(className, name)
        node.SetSaveWithScene(False)
        node.SetHideFromEditors(True)
        node.CreateDefaultDisplayNodes()
        node.GetDisplayNode().SetHandlesInteractive(True)
        return node

    def showTrimPlane(self, modelNode, pathNode, pointIndex: int) -> None:
        """Shows the trim plane, placed by placeTrimPlane, adding it the first time."""
        if self.getTrimNode("vtkMRMLMarkupsPlaneNode") is None:
            self.trimPlaneNode = self._addHelperNode("vtkMRMLMarkupsPlaneNode", "Trim plane")
            self.trimPlaneNode.SetSizeMode(slicer.vtkMRMLMarkupsPlaneNode.SizeModeAbsolute)
        # Placed before it is shown, so that it is not first drawn where it was.
        self.trimPlaneNode.GetDisplayNode().SetVisibility(False)
        self.placeTrimPlane(modelNode, pathNode, pointIndex)
        self.trimPlaneNode.GetDisplayNode().SetVisibility(True)

    def showTrimBox(self, modelNode, pathNode, pointIndex: int) -> None:
        """Shows the trim box, placed by placeTrimBox, adding it the first time."""
        if self.getTrimNode("vtkMRMLMarkupsROINode") is None:
            self.trimROINode = self._addHelperNode("vtkMRMLMarkupsROINode", "Trim box")
        # Placed before it is shown, so that it is not first drawn where it was.
        self.trimROINode.GetDisplayNode().SetVisibility(False)
        self.placeTrimBox(modelNode, pathNode, pointIndex)
        self.trimROINode.GetDisplayNode().SetVisibility(True)

    def hideTrimPlane(self) -> None:
        if node := self.getTrimNode("vtkMRMLMarkupsPlaneNode"):
            node.GetDisplayNode().SetVisibility(False)

    def hideTrimBox(self) -> None:
        if node := self.getTrimNode("vtkMRMLMarkupsROINode"):
            node.GetDisplayNode().SetVisibility(False)

    def placeTrimPlane(self, modelNode, pathNode, pointIndex: int) -> None:
        """Centers the trim plane on the path point at pointIndex with the path's tangent as its
        normal, or with no path at the center of modelNode's bounding box, facing +z. It is half as wide as the model's largest extent. Any
        change the user made to the plane is discarded."""
        planeNode = self.getTrimNode("vtkMRMLMarkupsPlaneNode")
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

    def placeTrimBox(self, modelNode, pathNode, pointIndex: int) -> None:
        """Places the trim box as a 3 x 3 x 3 cube aligned with the path's frame, spanning 0 to 3
        along the tangent from the path point at pointIndex, or with no path as a box aligned with
        the axes at the center of modelNode's bounding box, half its size. Any change the user made
        to the box is discarded."""
        roiNode = self.getTrimNode("vtkMRMLMarkupsROINode")
        if roiNode is None:
            return
        if pathNode is None:
            self._placeBoxOnBounds(roiNode, modelNode)
            return
        pathPoint = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pointIndex)
        xAxis, zAxis = pathPoint.rotation, pathPoint.tangent
        axes = np.column_stack([xAxis, np.cross(zAxis, xAxis), zAxis])
        self._placeBox(roiNode, axes, pathPoint.pos + 1.5 * zAxis, (3.0, 3.0, 3.0))

    @staticmethod
    def _placeBox(roiNode, axes, center, size) -> None:
        """Places roiNode with the columns of axes as its axes, centered on center, with size."""
        objectToNode = vtk.vtkMatrix4x4()
        for row in range(3):
            for column, value in enumerate((*axes[row], center[row])):
                objectToNode.SetElement(row, column, value)
        roiNode.GetObjectToNodeMatrix().DeepCopy(objectToNode)
        roiNode.SetSize(*size)

    @classmethod
    def _placeBoxOnBounds(cls, roiNode, modelNode) -> None:
        """Places roiNode as a box aligned with the axes at the center of modelNode's bounding box,
        half its size."""
        bounds = [0.0] * 6
        modelNode.GetRASBounds(bounds)
        bounds = np.reshape(bounds, (3, 2))
        cls._placeBox(roiNode, np.eye(3), bounds.mean(axis=1), 0.5 * (bounds[:, 1] - bounds[:, 0]))

    def getLocalRegionBox(self):
        """Returns the Local Ops region box (vtkMRMLMarkupsROINode), or None if it has not been added
        or was removed with the scene."""
        node = self.localRegionROINode
        return node if node is not None and slicer.mrmlScene.IsNodePresent(node) else None

    def showLocalRegionBox(self, modelNode) -> None:
        """Shows the Local Ops region box at the center of modelNode's bounding box, half its size,
        adding it the first time."""
        if self.getLocalRegionBox() is None:
            self.localRegionROINode = self._addHelperNode("vtkMRMLMarkupsROINode", "Local region box")
        # Placed before it is shown, so that it is not first drawn where it was.
        self.localRegionROINode.GetDisplayNode().SetVisibility(False)
        self._placeBoxOnBounds(self.localRegionROINode, modelNode)
        self.localRegionROINode.GetDisplayNode().SetVisibility(True)

    def hideLocalRegionBox(self) -> None:
        if node := self.getLocalRegionBox():
            node.GetDisplayNode().SetVisibility(False)

    def estimateEdgeSize(self, modelNode) -> float:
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

    def unionLoftedSurfaces(self, surfaces: list) -> tuple[vtk.vtkPolyData, list[list[int]]]:
        """Boolean union of closed triangulated surfaces into one polydata.

        Surfaces that intersect are merged into one solid; a surface that intersects no other is
        kept as a separate piece of the output. Raises RuntimeError if a boolean operation fails.

        Returns the polydata and its pieces, each the list of indices of the surfaces merged into it.
        """
        appender = vtk.vtkAppendPolyData()
        pieces = []
        remaining = list(range(len(surfaces)))
        while remaining:
            # Grow one solid from the first remaining surface. Sweeps repeat until one merges
            # nothing, since a surface may only intersect the solid once another has been merged.
            piece = [remaining.pop(0)]
            solid = surfaces[piece[0]]
            merged = True
            while merged:
                merged = False
                for index in list(remaining):
                    boolean = vtk.vtkLoopBooleanPolyDataFilter()
                    boolean.SetInputData(0, solid)
                    boolean.SetInputData(1, surfaces[index])
                    boolean.SetOperationToUnion()
                    boolean.Update()
                    if boolean.GetStatus() != 1:
                        raise RuntimeError("The Boolean union has failed.")
                    if boolean.GetNumberOfIntersectionPoints() == 0 or boolean.GetNumberOfIntersectionLines() == 0:
                        continue
                    # The boolean output does not share points between the parts it was cut into,
                    # which would leave the solid open along their edges.
                    clean = vtk.vtkCleanPolyData()
                    clean.SetInputConnection(boolean.GetOutputPort())
                    clean.ConvertLinesToPointsOff()
                    clean.ConvertPolysToLinesOff()
                    clean.Update()
                    solid = clean.GetOutput()
                    remaining.remove(index)
                    piece.append(index)
                    merged = True
            appender.AddInputData(solid)
            pieces.append(piece)
        appender.Update()
        return appender.GetOutput(), pieces


#
# SVModelingTest
#


class SVModelingTest(ScriptedLoadableModuleTest):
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
