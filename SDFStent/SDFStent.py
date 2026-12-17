import importlib.util
import logging
import os
import pathlib
import shutil
import tempfile
import time
from typing import Annotated, Optional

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

from slicer import vtkMRMLMarkupsCurveNode, vtkMRMLMarkupsFiducialNode, vtkMRMLMarkupsNode, vtkMRMLModelNode, vtkMRMLNode, vtkMRMLSegmentationNode, vtkMRMLTransformNode

# svmorph that can be told what to compute with (svmorph.core.backend), and has NVIDIA Warp among
# the answers, which it has since version 0.2.0. It also has what this module needed of 0.1.3: a
# radius profile along the stent axis, and the two stent end caps flattened into half ellipsoids.
# The version is all that needs asking: the branches these were proposed from, which earlier
# versions of this module installed, are 0.1.2 by their metadata.
SVMORPH_PIP_SPEC = "svmorph>=0.2.0"

# What the panel calls each way svmorph can compute, and what the worker script calls it: a
# library and where it runs, in one name (BACKEND_CHOICES in the worker script says what each asks
# of svmorph, and why there is no separate setting for the device). "Automatic" leaves the choice
# to svmorph: Warp where it is installed and finds a CUDA GPU, and its reference implementation
# everywhere else - JAX, or NumPy where there is no JAX. "Warp" is Warp where Warp would run, a
# GPU if it finds one; "Warp (CPU)" is its CPU kernels on a computer that has a GPU too.
#
# NumPy is here although svmorph.core.backend.BACKENDS of 0.2.0 is jax and warp alone: it is the
# one a browser (SlicerWeb) can always load, and the one to compare the others against. The
# panel lists it only where the installed svmorph has it (see
# SDFStentWidget._updateBackendChoices), so it appears with the first svmorph that does. Selected
# all the same - by a script, or by a scene saved where it could be - it is not an error: the
# deployment is computed with svmorph's own choice, and the log says so (see choose_backend in
# the worker script).
SVMORPH_BACKENDS = {"Automatic": "auto", "Warp": "warp", "Warp (CPU)": "warp-cpu", "JAX": "jax", "NumPy": "numpy"}

# The backends of the svmorph that SVMORPH_PIP_SPEC installs. The panel lists these whatever is
# installed, and before anything is: the first deployment installs an svmorph that has them.
SVMORPH_PIP_SPEC_BACKENDS = ("jax", "warp")

# What is installed when Warp is selected and missing: the floor is that of svmorph's "warp"
# extra. Warp is asked for by its own name and not as svmorph[warp], so that installing it
# leaves the svmorph that is there alone - one put there by hand, from a branch, stays that one.
# Warp needs nothing but NumPy, so installing it cannot replace anything Slicer came with. JAX is
# never missing, since svmorph depends on it.
SVMORPH_WARP_PIP_SPEC = "warp-lang>=1.5"

# Which ends of the stent are flared, as the panel lists them. An end is named by the end of the
# input centerline it is closer to.
FLARED_END_CHOICES = ["None", "Symmetric", "Centerline start", "Centerline end", "Centerline start and end"]


class SDFStent(ScriptedLoadableModule):
    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("Virtual Stent (SDFStent)")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        self.parent.dependencies = []
        self.parent.contributors = [
            "Andras Lasso (PerkLab, Queen's University)",
            "Jeff Bohan Li (Cardiovascular Biomechanics Computation Lab, Stanford)",
            "Matthew A. Jolley (CHOP)",
            "Alison Marsden (Cardiovascular Biomechanics Computation Lab, Stanford)" ]
        self.parent.helpText = _("""
Expand vessel to simulate stent deployment.
Centerline is required as input, which can be generated using SlicerVMTK extension's Extract Centerline module.
See full documentation at {link}.
""".format(link="<a href=\"https://github.com/SimVascular/SlicerSimVascular\">https://github.com/SimVascular/SlicerSimVascular</a>"))
        self.parent.acknowledgementText = _("""
Developed in collaboration with the SlicerHeart project.
""")
        
        # Additional initialization step after application startup is complete
        slicer.app.connect("startupCompleted()", registerSampleData)

#
# Register sample data sets in Sample Data module
#

def registerSampleData():
    """Add data sets to Sample Data module."""
    # It is always recommended to provide sample data for users to make it easy to try the module,
    # but if no sample data is available then this method (and associated startupCompeted signal connection) can be removed.

    import SampleData

    iconsPath = os.path.join(os.path.dirname(__file__), "Resources/Icons")

    # To ensure that the source code repository remains small (can be downloaded and installed quickly)
    # it is recommended to store data sets that are larger than a few MB in a Github release.

    # TemplateKey1
    SampleData.SampleDataLogic.registerCustomSampleDataSource(
        # Category and sample name displayed in Sample Data module
        category="SimVascular",
        sampleName="Vessel01",
        thumbnailFileName=os.path.join(iconsPath, "Vessel01.jpg"),
        uris=["https://github.com/SimVascular/SlicerSimVascular/releases/download/testing-data/Vessel01_Segmentation.seg.nrrd",
              "https://github.com/SimVascular/SlicerSimVascular/releases/download/testing-data/Vessel01_Centerline2.mrk.json"],
        checksums=["SHA256:a9071c6e5e37267720c9c6c3963d3a2b12a3ae1f017eebc3354c4f669629cf00",
                   "SHA256:0ba09b93cb50942677d68084c3f823667fb541bc334b767586023c4e417070e8"],
        fileNames=["Vessel01.seg.nrrd", "Vessel01.mrk.json"],
        nodeNames=["Vessel01 Segmentation", "Vessel01 Centerline"],
    )

    # Stent mesh derived from Open Stent Design, Craig Bonsignore, Nitinol Devices & Components (NDC),
    # http://nitinol.com (https://github.com/cbonsig/open-stent), CC BY-SA 3.0.
    # Constrained configuration, outer radius 3.0 mm, length 47.6 mm, centered at the origin, long axis along Z.
    SampleData.SampleDataLogic.registerCustomSampleDataSource(
        category="SimVascular",
        sampleName="Stent_30x476",
        thumbnailFileName=os.path.join(iconsPath, "Stent_30x476.jpg"),
        uris=["https://github.com/SimVascular/SlicerSimVascular/releases/download/testing-data/Stent_30x476.ply"],
        checksums=["SHA256:660960d1a3d95dade0000fb595098f4e71c7fb9bfa0f33380a66719a311936d6"],
        fileNames=["Stent_30x476.ply"],
        nodeNames=["Stent_30x476"],
    )


def _isCenterlineNode(node) -> bool:
    """True for a markups curve, or a model whose mesh is lines only.

    The centerline selector lists every model node and has no "None" entry, so Qt selects the
    first node to arrive in its empty list: open the panel before loading data and it selects the
    vessel surface itself, and the centerline model Extract Centerline adds later never replaces
    it. svmorph rejects a surface only deep in the deployment, with "No polyline cell found in
    centerline polydata", which does not say which input is wrong.
    """
    if not node or node.GetHideFromEditors():
        return False
    if node.IsA("vtkMRMLMarkupsCurveNode"):
        return True
    if node.IsA("vtkMRMLModelNode"):
        polyData = node.GetPolyData()
        return bool(polyData and polyData.GetNumberOfLines() > 0 and polyData.GetNumberOfPolys() == 0)
    return False


def _firstCenterlineNode():
    """The first markups curve in the scene, else the first model that is a centerline. Hidden
    nodes are skipped: the slice views' plane models are model nodes too, and the second model
    node in a scene (what this panel used to default to) is the green slice's."""
    for className in ("vtkMRMLMarkupsCurveNode", "vtkMRMLModelNode"):
        for index in range(slicer.mrmlScene.GetNumberOfNodesByClass(className)):
            node = slicer.mrmlScene.GetNthNodeByClass(index, className)
            if _isCenterlineNode(node):
                return node
    return None


@parameterNodeWrapper
class SDFStentParameterNode:
    inputVesselSegmentation: Optional[vtkMRMLSegmentationNode] = None
    inputVesselSegmentId: str = ""
    inputCenterlineCurve: Optional[vtkMRMLNode] = None
    centerPointMarkup: Optional[vtkMRMLMarkupsFiducialNode] = None
    targetRadius: Annotated[float, WithinRange(0.0001, 30.0)] = 10.0
    startRadius: Annotated[float, WithinRange(0.0001, 30.0)] = 5.0
    stentLength: Annotated[float, WithinRange(0.0001, 100.0)] = 30.0
    # Optional flared (funnel/trumpet) ends: the stent radius transitions from targetRadius to a
    # flare radius over a flare length at the stent ends that flaredEnd names (relative to the
    # direction of the input centerline). flareRadius and flareLength are the flare of the one
    # flared end, or of both ends alike ("Symmetric"). With "Centerline start and end" each end
    # has its own: these two at the centerline start, endFlareRadius and endFlareLength at its end.
    flaredEnd: Annotated[str, Choice(FLARED_END_CHOICES)] = "None"
    flareRadius: Annotated[float, WithinRange(0.0001, 60.0)] = 15.0
    flareLength: Annotated[float, WithinRange(0.0001, 100.0)] = 10.0
    endFlareRadius: Annotated[float, WithinRange(0.0001, 60.0)] = 15.0
    endFlareLength: Annotated[float, WithinRange(0.0001, 100.0)] = 10.0
    # Axial semi-axis of the flattened half-ellipsoid capsule end caps, as a fraction of the
    # local stent radius (1.0 = spherical caps, svMorph's original pill shape)
    flattenedCapHeightFraction: Annotated[float, WithinRange(0.05, 1.0)] = 0.35
    # What svmorph computes with, one of SVMORPH_BACKENDS: the library, and for Warp whether it is
    # kept off the GPU. The deployed shape is the same with all of them to about single precision;
    # what differs is how long it takes.
    computeBackend: Annotated[str, Choice(list(SVMORPH_BACKENDS))] = "Automatic"
    enableSnapshots: bool = False
    verboseLogging: bool = False
    computeOutputModelArrays: bool = False
    saveStep: Annotated[float, WithinRange(0.0001, 100.0)] = 1.0
    preserveTemporaryFiles: bool = False
    # Deploy again whenever an input changes: the check box in the Update button. Kept here, and
    # not only in the button, so that it is saved with the scene: a scene saved with it on opens
    # ready to be tried, and the stent follows the center point as soon as it is dragged.
    autoUpdate: bool = False
    outputMeshFileName: str = "deployed_surface.vtp"
    outputCenterlineFileName: str = "deployed_centerline.vtp"
    outputSurfaceModel: Optional[vtkMRMLModelNode] = None
    outputCenterlineModel: Optional[vtkMRMLModelNode] = None
    outputStentTransform: Optional[vtkMRMLTransformNode] = None
    outputStraightStentModel: Optional[vtkMRMLModelNode] = None
    actualRadius: Annotated[float, WithinRange(0.0, 30.0)] = 0.0


class SDFStentWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    def __init__(self, parent=None) -> None:
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)

        self.logic = None
        self._parameterNode = None
        self._parameterNodeGuiTag = None
        self._centerPointMarkupNode = None
        self._isProcessing = False
        self._svmorphEnsured = False
        # While a scene is being loaded the selectors do not write into the parameter node, see
        # onSceneStartImport
        self._sceneImportInProgress = False
        # The center point node this panel made because there was none, see _onSceneImportSettled
        self._createdCenterPointMarkupNode = None
        # While the panel is set from the parameter node nothing is deployed, see _autoUpdateIfEnabled
        self._settingUpPanel = False

    def setup(self) -> None:
        ScriptedLoadableModuleWidget.setup(self)
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SDFStent.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)
        uiWidget.setMRMLScene(slicer.mrmlScene)

        self.logic = SDFStentLogic()

        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartImportEvent, self.onSceneStartImport)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndImportEvent, self.onSceneEndImport)

        self.ui.updateButton.clicked.connect(self.onApplyButton)
        self.ui.updateButton.checkBoxToggled.connect(self._onUpdateButtonToggled)
        self.ui.inputSurfaceSelector.currentNodeChanged.connect(self._onInputSurfaceChanged)
        self.ui.inputSurfaceSelector.currentNodeChanged.connect(self._checkCanApply)
        self.ui.inputSurfaceSelector.currentSegmentChanged.connect(self._onInputSurfaceChanged)
        self.ui.inputSurfaceSelector.currentSegmentChanged.connect(self._checkCanApply)
        self.ui.inputCenterlineSelector.currentNodeChanged.connect(self._onInputCenterlineNodeChanged)
        self.ui.inputCenterlineSelector.currentNodeChanged.connect(self._checkCanApply)
        self.ui.centerPointMarkupSelector.currentNodeChanged.connect(self._onCenterPointMarkupSelectorChanged)
        self.ui.centerPointMarkupSelector.currentNodeChanged.connect(self._checkCanApply)
        self.ui.enableSnapshotsCheckBox.connect("toggled(bool)", self.onSnapshotToggleChanged)
        self.ui.startPointPlaceWidget.setMRMLScene(slicer.mrmlScene)
        self.ui.startPointPlaceWidget.placeMultipleMarkups = slicer.qSlicerMarkupsPlaceWidget.ForcePlaceSingleMarkup
        self.ui.startPointPlaceWidget.deleteAllControlPointsOptionVisible = False
        self.ui.startPointPlaceWidget.placeButton().show()
        self.ui.startPointPlaceWidget.deleteButton().show()
        self.ui.startPointPlaceWidget.connect("activeMarkupsFiducialPlaceModeChanged(bool)", self._checkCanApply)
        self.ui.logPlainTextEdit.setMaximumBlockCount(2000)
        self.ui.statusLabel.text = _("Idle")

        self.initializeParameterNode()

    def cleanup(self) -> None:
        self.removeObservers()
        # Disconnect the parameter node GUI connection, otherwise a reloaded module would leave
        # this widget instance behind, still reacting to parameter node changes
        self.setParameterNode(None)

    def enter(self) -> None:
        self.initializeParameterNode()

    def exit(self) -> None:
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
            self._setCenterPointMarkupNode(None)

    def onSceneStartClose(self, caller, event) -> None:
        self.setParameterNode(None)

    def onSceneEndClose(self, caller, event) -> None:
        if self.parent.isEntered:
            self.initializeParameterNode()

    def onSceneStartImport(self, caller, event) -> None:
        """A scene that is loaded brings this module's parameter node with it, naming the vessel,
        the centerline and the center point it was saved with. The selectors of the panel that
        are not bound to the parameter node in the .ui file write what they show into it, and
        while the nodes arrive they show whatever came first: a selector without a "None" entry
        makes the first node it can list its current one. That went into the parameter node over
        what the scene had saved - the straight stent model in the place of the centerline, with
        Update then disabled, since that model is no centerline. So until the scene is in, the
        selectors are not listened to, and afterwards they are set from the parameter node
        (_onSceneImportSettled)."""
        self._sceneImportInProgress = True

    def onSceneEndImport(self, caller, event) -> None:
        # Not yet: the selectors list the new nodes when the scene ends its batch processing, which
        # is after this event, and what they select then must not be listened to either
        qt.QTimer.singleShot(0, self._onSceneImportSettled)

    def _onSceneImportSettled(self) -> None:
        if not self._sceneImportInProgress:
            return
        # Nothing here is a change of the inputs, so nothing is deployed for it (_autoUpdateIfEnabled)
        self._settingUpPanel = True
        try:
            # This panel, while it is open, makes itself a center point node in a scene that has
            # none - an empty scene at startup, or one just closed to load a scene file. The scene
            # that followed brought its own, and the empty one would be left beside it under the
            # same name. It goes while the selectors are still not listened to, since a selector
            # reports a change of its current node also when another node leaves its list. The one
            # selector that is bound in the .ui file is listened to regardless, hence the check
            # that the parameter node still names what the scene saved.
            parameterNode = self.logic.getParameterNode()
            centerPointMarkupNode = parameterNode.centerPointMarkup
            createdNode = self._createdCenterPointMarkupNode
            self._createdCenterPointMarkupNode = None
            if (createdNode and createdNode.GetScene() and createdNode.GetNumberOfControlPoints() == 0
                    and createdNode != centerPointMarkupNode):
                slicer.mrmlScene.RemoveNode(createdNode)
                if parameterNode.centerPointMarkup != centerPointMarkupNode:
                    parameterNode.centerPointMarkup = centerPointMarkupNode
            self._sceneImportInProgress = False
            if self.parent.isEntered:
                self._setPanelFromParameterNode()
        finally:
            self._sceneImportInProgress = False
            self._settingUpPanel = False

    def initializeParameterNode(self) -> None:
        self._settingUpPanel = True
        try:
            self._setPanelFromParameterNode()
        finally:
            self._settingUpPanel = False

    def _setPanelFromParameterNode(self) -> None:
        self.setParameterNode(self.logic.getParameterNode())

        if not self._parameterNode.inputVesselSegmentation:
            firstSegmentationNode = slicer.mrmlScene.GetFirstNodeByClass("vtkMRMLSegmentationNode")
            if firstSegmentationNode:
                self._parameterNode.inputVesselSegmentation = firstSegmentationNode

        # The parameter node is what a scene saves, so the selector follows it wherever the two
        # differ, not only while it shows nothing: after a scene is loaded it shows the first node
        # that arrived. The segment is read before the node is set, because setting the node
        # writes the selector's segment - none yet, or the first one - into the parameter node.
        inputVesselSegmentation = self._parameterNode.inputVesselSegmentation
        inputVesselSegmentId = self._parameterNode.inputVesselSegmentId
        if inputVesselSegmentation and self.ui.inputSurfaceSelector.currentNode() != inputVesselSegmentation:
            self.ui.inputSurfaceSelector.setCurrentNode(inputVesselSegmentation)
        if (inputVesselSegmentation and inputVesselSegmentId
                and inputVesselSegmentation.GetSegmentation()
                and inputVesselSegmentation.GetSegmentation().GetSegment(inputVesselSegmentId)
                and self.ui.inputSurfaceSelector.currentSegmentID() != inputVesselSegmentId):
            self.ui.inputSurfaceSelector.setCurrentSegmentID(inputVesselSegmentId)

        if self.ui.inputSurfaceSelector.currentNode() and not self.ui.inputSurfaceSelector.currentSegmentID():
            segmentation = self.ui.inputSurfaceSelector.currentNode().GetSegmentation()
            if segmentation and segmentation.GetNumberOfSegments() > 0:
                self.ui.inputSurfaceSelector.setCurrentSegmentID(segmentation.GetNthSegmentID(0))

        # Replace a missing or wrong centerline (usually the vessel surface, see _isCenterlineNode)
        # on every enter, so a centerline made in Extract Centerline in the meantime is picked up
        if not _isCenterlineNode(self._parameterNode.inputCenterlineCurve):
            centerlineNode = _firstCenterlineNode()
            if centerlineNode:
                self._parameterNode.inputCenterlineCurve = centerlineNode
        if self._parameterNode.inputCenterlineCurve and self.ui.inputCenterlineSelector.currentNode() != self._parameterNode.inputCenterlineCurve:
            self.ui.inputCenterlineSelector.setCurrentNode(self._parameterNode.inputCenterlineCurve)

        self._ensureCenterPointMarkupNode()

        self.onSnapshotToggleChanged(self.ui.enableSnapshotsCheckBox.checked)

    def _onInputSurfaceChanged(self, *unused) -> None:
        if self._parameterNode and not self._sceneImportInProgress:
            self._parameterNode.inputVesselSegmentation = self.ui.inputSurfaceSelector.currentNode()
            self._parameterNode.inputVesselSegmentId = self.ui.inputSurfaceSelector.currentSegmentID() or ""

    def _onInputCenterlineNodeChanged(self, node: vtkMRMLNode | None) -> None:
        if self._parameterNode and not self._sceneImportInProgress:
            self._parameterNode.inputCenterlineCurve = node

    def _onCenterPointMarkupSelectorChanged(self, node: vtkMRMLNode | None) -> None:
        if not self._parameterNode or self._sceneImportInProgress:
            return
        centerPointMarkupNode = node if (node and node.IsA("vtkMRMLMarkupsFiducialNode")) else None
        self._parameterNode.centerPointMarkup = centerPointMarkupNode
        if centerPointMarkupNode:
            self._configureCenterPointMarkupNode(centerPointMarkupNode)
            if self.ui.startPointPlaceWidget.currentNode() != centerPointMarkupNode:
                self.ui.startPointPlaceWidget.setCurrentNode(centerPointMarkupNode)
            self._setCenterPointMarkupNode(centerPointMarkupNode)
        else:
            self._setCenterPointMarkupNode(None)

    def _ensureCenterPointMarkupNode(self) -> vtkMRMLMarkupsFiducialNode | None:
        if not self._parameterNode or slicer.mrmlScene.IsClosing() or self._sceneImportInProgress:
            return None

        centerPointMarkupNode = self._parameterNode.centerPointMarkup

        if (not centerPointMarkupNode) or (centerPointMarkupNode.GetScene() is None):
            centerPointMarkupNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode", "CenterPoint")
            self._parameterNode.centerPointMarkup = centerPointMarkupNode
            self._createdCenterPointMarkupNode = centerPointMarkupNode

        self._configureCenterPointMarkupNode(centerPointMarkupNode)
        if self.ui.startPointPlaceWidget.currentNode() != centerPointMarkupNode:
            self.ui.startPointPlaceWidget.setCurrentNode(centerPointMarkupNode)
        self._setCenterPointMarkupNode(centerPointMarkupNode)
        return centerPointMarkupNode

    def _configureCenterPointMarkupNode(self, centerPointMarkupNode: vtkMRMLMarkupsFiducialNode | None) -> None:
        if not centerPointMarkupNode:
            return
        centerPointMarkupNode.SetMaximumNumberOfControlPoints(1)
        if not centerPointMarkupNode.GetDisplayNode():
            centerPointMarkupNode.CreateDefaultDisplayNodes()
        while centerPointMarkupNode.GetNumberOfControlPoints() > 1:
            centerPointMarkupNode.RemoveNthControlPoint(centerPointMarkupNode.GetNumberOfControlPoints() - 1)

    def _setCenterPointMarkupNode(self, centerPointMarkupNode: vtkMRMLMarkupsFiducialNode | None) -> None:
        if self._centerPointMarkupNode:
            if self.hasObserver(self._centerPointMarkupNode, vtk.vtkCommand.ModifiedEvent, self._onCenterPointMarkupModified):
                self.removeObserver(self._centerPointMarkupNode, vtk.vtkCommand.ModifiedEvent, self._onCenterPointMarkupModified)
            if self.hasObserver(self._centerPointMarkupNode, vtkMRMLMarkupsNode.PointModifiedEvent, self._onCenterPointMarkupModified):
                self.removeObserver(self._centerPointMarkupNode, vtkMRMLMarkupsNode.PointModifiedEvent, self._onCenterPointMarkupModified)
        self._centerPointMarkupNode = centerPointMarkupNode
        if self._centerPointMarkupNode:
            self.addObserver(self._centerPointMarkupNode, vtk.vtkCommand.ModifiedEvent, self._onCenterPointMarkupModified)
            self.addObserver(self._centerPointMarkupNode, vtkMRMLMarkupsNode.PointModifiedEvent, self._onCenterPointMarkupModified)

    def _onCenterPointMarkupModified(self, caller=None, event=None) -> None:
        self._configureCenterPointMarkupNode(self._centerPointMarkupNode)
        self._checkCanApply()
        self._autoUpdateIfEnabled()

    def _onParameterNodeModified(self, caller=None, event=None) -> None:
        self._updateAutoUpdateCheckBox()
        self._checkCanApply()
        self._autoUpdateIfEnabled()

    def _onUpdateButtonToggled(self, checked: bool) -> None:
        if self._parameterNode and self._parameterNode.autoUpdate != bool(checked):
            # Deploys through _onParameterNodeModified, as a change of any other parameter does.
            # Deploying here as well would deploy twice where the deployment blocks.
            self._parameterNode.autoUpdate = bool(checked)
        elif checked:
            self._autoUpdateIfEnabled()

    def _updateAutoUpdateCheckBox(self) -> None:
        """The check box of the Update button shows the autoUpdate parameter. It is set here and
        not through the binding of the .ui file, which knows check boxes and checkable buttons
        but not the check box that this button carries beside its own action."""
        if not self._parameterNode:
            return
        checkState = qt.Qt.Checked if self._parameterNode.autoUpdate else qt.Qt.Unchecked
        if self.ui.updateButton.checkState != checkState:
            # The button reports this as it reports a press of its check box, which deploys
            # (_onUpdateButtonToggled). Whoever changed the parameter decides that instead.
            wasSettingUpPanel = self._settingUpPanel
            self._settingUpPanel = True
            try:
                self.ui.updateButton.checkState = checkState
            finally:
                self._settingUpPanel = wasSettingUpPanel

    def _autoUpdateIfEnabled(self) -> None:
        # Not while a scene is being loaded or the panel is set up from the parameter node: both
        # change the parameter node and the selectors without anything having been asked for. A
        # scene saved with auto-update on holds the stent that was deployed for it, and deploying
        # it again on opening would only make its reader wait for what is already there.
        if self._sceneImportInProgress or self._settingUpPanel:
            return
        if self.ui.updateButton.checkState == qt.Qt.Checked and not self._isProcessing and self.ui.updateButton.enabled:
            self.onApplyButton()

    def setParameterNode(self, inputParameterNode: SDFStentParameterNode | None) -> None:
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self._parameterNode = inputParameterNode
        if self._parameterNode:
            self._parameterNodeGuiTag = self._parameterNode.connectGui(self.ui)
            # After every connection, which fills the list anew
            self._updateBackendChoices()
            self._updateAutoUpdateCheckBox()
            self.addObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
            if self.ui.inputCenterlineSelector.currentNode() != self._parameterNode.inputCenterlineCurve:
                self.ui.inputCenterlineSelector.setCurrentNode(self._parameterNode.inputCenterlineCurve)
            self._ensureCenterPointMarkupNode()
            self._checkCanApply()
        else:
            self._setCenterPointMarkupNode(None)

    def _updateBackendChoices(self) -> None:
        """Leave out of the backend list what the installed svmorph cannot compute with.

        A backend that svmorph does not have would be accepted and then not used (see
        choose_backend in the worker script), and a list that offers it promises otherwise. That
        is NumPy, with every svmorph released so far.

        The entry is hidden and disabled, not removed: the binding to the parameter node goes by
        the position in the list, so the list must stay as long as SVMORPH_BACKENDS. Hidden takes
        it out of the popup and disabled out of reach of the arrow keys, while a parameter node
        that holds it already - from a scene saved where the backend was there - still shows it
        as the selection, which is what the deployment will report it ignored.

        In a browser (SlicerWeb) the combo box is a web element behind Qt's names, with neither a
        view nor a model to ask this of, and the whole list stays as it is. Nothing is lost by
        that: a backend selected there and not to be had is computed with what there is."""
        comboBox = self.ui.computeBackendComboBox
        if not (hasattr(comboBox, "view") and hasattr(comboBox, "model")):
            return
        offeredBackends = self.logic.svmorphBackendNames() if self.logic else ()
        for row, backendChoice in enumerate(SVMORPH_BACKENDS.values()):
            svmorphBackend = SDFStentLogic.svmorphBackendOf(backendChoice)
            offered = (svmorphBackend == "auto" or svmorphBackend in SVMORPH_PIP_SPEC_BACKENDS
                       or svmorphBackend in offeredBackends)
            comboBox.view().setRowHidden(row, not offered)
            comboBox.model().item(row).setEnabled(offered)

    def onSnapshotToggleChanged(self, enabled: bool) -> None:
        self.ui.saveStepSpinBox.enabled = enabled
        self.ui.labelSaveStep.enabled = enabled
        self._checkCanApply()

    def _updateFlareInputs(self) -> None:
        """Show the flare inputs that the selected flared end uses, and no other.

        One radius and one length serve a single flared end and two ends that are flared alike.
        Only "Centerline start and end" has a second pair, and there the first is labelled as
        the one at the centerline start, which is what it then is."""
        flaredEnd = self._parameterNode.flaredEnd
        twoFlares = flaredEnd == "Centerline start and end"
        for widget in (self.ui.labelFlareRadius, self.ui.flareRadiusSpinBox,
                       self.ui.labelFlareLength, self.ui.flareLengthSpinBox):
            widget.visible = flaredEnd != "None"
        for widget in (self.ui.labelEndFlareRadius, self.ui.endFlareRadiusSpinBox,
                       self.ui.labelEndFlareLength, self.ui.endFlareLengthSpinBox):
            widget.visible = twoFlares
        self.ui.labelFlareRadius.text = _("Start flare radius:") if twoFlares else _("Flare radius:")
        self.ui.labelFlareLength.text = _("Start flare length:") if twoFlares else _("Flare length:")

    def _checkCanApply(self, caller=None, event=None) -> None:
        if self._parameterNode:
            # Before anything else: the flared end can be changed while a deployment runs
            self._updateFlareInputs()

        if self._isProcessing:
            self.ui.updateButton.enabled = True
            self.ui.updateButton.text = _("Cancel")
            self.ui.updateButton.toolTip = _("Cancel running stent deployment.")
            return

        self.ui.updateButton.text = _("Update")
        if not self._parameterNode:
            self.ui.updateButton.enabled = False
            self.ui.updateButton.toolTip = _("Parameter node is not available.")
            return

        inputVesselSegmentation = self.ui.inputSurfaceSelector.currentNode()
        inputVesselSegmentId = self.ui.inputSurfaceSelector.currentSegmentID()
        inputCenterlineCurve = self.ui.inputCenterlineSelector.currentNode()
        # Only check the center point here; this method runs on every GUI/parameter node change
        # (including during scene close), so it must not create any nodes.
        centerPointMarkupNode = self._parameterNode.centerPointMarkup
        hasCenterPoint = bool(centerPointMarkupNode and centerPointMarkupNode.GetScene()
                              and centerPointMarkupNode.GetNumberOfControlPoints() > 0)

        disabledReason = None
        if not inputVesselSegmentation:
            disabledReason = _("Select an input surface segmentation.")
        elif not inputVesselSegmentId:
            disabledReason = _("Select an input surface segment.")
        elif not inputCenterlineCurve:
            disabledReason = _("Select an input centerline model/curve.")
        elif not _isCenterlineNode(inputCenterlineCurve):
            disabledReason = _("\"{name}\" is not a centerline: a centerline model has line cells only. "
                               "Select the centerline made by Extract Centerline.").format(name=inputCenterlineCurve.GetName())
        elif not hasCenterPoint:
            disabledReason = _("Place one center point.")
        elif self._parameterNode.targetRadius <= 0.0:
            disabledReason = _("Target radius must be > 0.")
        elif self._parameterNode.startRadius <= 0.0:
            disabledReason = _("Start radius must be > 0.")
        elif self._parameterNode.stentLength <= 0.0:
            disabledReason = _("Stent length must be > 0.")
        elif self._parameterNode.startRadius >= self._parameterNode.targetRadius:
            disabledReason = _("Start radius must be smaller than target radius.")
        elif self._parameterNode.enableSnapshots and self._parameterNode.saveStep <= 0.0:
            disabledReason = _("Save step must be > 0 when snapshots are enabled.")

        canApply = disabledReason is None
        self.ui.updateButton.enabled = canApply
        self.ui.updateButton.toolTip = disabledReason if disabledReason else _("Run stent deployment and load output models.")

    def _currentRestartParameters(self) -> tuple | None:
        """What a deployment is compared against, besides the radii, the length and the center
        point, to tell whether it was overtaken by a change made while it ran: the flare, the cap
        height, and the backend - a run that finishes on the library or the device that was chosen
        before is not the run that was asked for, even though its shape is the same."""
        if not self._parameterNode:
            return None
        return (self.logic._flareParametersFromNode(self._parameterNode),
                float(self._parameterNode.flattenedCapHeightFraction),
                self._parameterNode.computeBackend)

    def _setStatus(self, text: str) -> None:
        self.ui.statusLabel.text = text
        slicer.app.processEvents()

    def _appendLog(self, text: str) -> None:
        if not text:
            return
        self.ui.logPlainTextEdit.appendPlainText(text)
        scrollbar = self.ui.logPlainTextEdit.verticalScrollBar()
        maximumValue = scrollbar.maximum() if callable(getattr(scrollbar, "maximum", None)) else scrollbar.maximum
        scrollbar.setValue(maximumValue)
        slicer.app.processEvents()

    def _handleProcessMessage(self, text: str, isError: bool = False) -> None:
        lines = [line for line in text.replace("\r", "\n").split("\n") if line.strip()]
        if not lines:
            return
        # Appended in one go: _appendLog lets the application process its events, and a deployment
        # that reports several steps at once (see the display interval in SDFStentLogic.process)
        # would otherwise pay for that once per step, which is what it reports them together to avoid.
        self._appendLog("\n".join(f"[stderr] {line}" if isError else line for line in lines))
        for line in lines:
            if "->  R =" in line:
                self._setStatus(_("Running: {line}").format(line=line[:120]))

    def _ensureSvmorphInstalled(self) -> None:
        if self.logic._useExternalPythonEnv():
            # Using external Python environment; svmorph is installed there on demand
            return

        if self._svmorphEnsured:
            return

        def logAndShowStatus(message):
            self._appendLog(message)
            self._setStatus(message)

        self.logic.ensureSvmorph(logCallback=logAndShowStatus)
        self._svmorphEnsured = True
        # Another svmorph may be there now, with other backends
        self._updateBackendChoices()

    def onApplyButton(self) -> None:
        if self._isProcessing:
            self.logic.requestCancel()
            self.ui.updateButton.enabled = False
            self.ui.updateButton.toolTip = _("Cancelling deployment...")
            self._setStatus(_("Cancelling..."))
            return

        with slicer.util.tryWithErrorDisplay(_("Failed to deploy stent."), waitCursor=True):
            self._isProcessing = True
            self._checkCanApply()
            self.ui.logPlainTextEdit.clear()
            self._setStatus(_("Starting deployment..."))
            targetRadiusAtStart = float(self.ui.targetRadiusSpinBox.value)
            startRadiusAtStart = float(self.ui.startRadiusSpinBox.value)
            stentLengthAtStart = float(self.ui.stentLengthSpinBox.value)
            restartParametersAtStart = self._currentRestartParameters()
            cancelledByUser = False
            # Set where the deployment goes on in a worker of the page after this method returns:
            # it is then _onDeploymentFinished that ends it, and not the finally below, which
            # would turn Cancel back into Update while the worker is still running.
            continuesInWorker = False
            try:
                self._ensureSvmorphInstalled()
                centerPointMarkupNode = self.ui.startPointPlaceWidget.currentNode()
                centerPointPositionAtStart = [0.0, 0.0, 0.0]
                if centerPointMarkupNode and centerPointMarkupNode.GetNumberOfControlPoints() > 0:
                    centerPointMarkupNode.GetNthControlPointPositionWorld(0, centerPointPositionAtStart)
                if self._parameterNode and centerPointMarkupNode:
                    referencedCenterPointMarkupNode = self._parameterNode.centerPointMarkup
                    if referencedCenterPointMarkupNode != centerPointMarkupNode:
                        self._parameterNode.centerPointMarkup = centerPointMarkupNode
                    self._configureCenterPointMarkupNode(centerPointMarkupNode)
                    self._setCenterPointMarkupNode(centerPointMarkupNode)

                # Input selectors that are not bound to the parameter node via the .ui file are synced here
                self._onInputSurfaceChanged()
                self._onInputCenterlineNodeChanged(self.ui.inputCenterlineSelector.currentNode())

                if self.logic.runsAsJob():
                    # In a browser the deployment runs in a worker of the page: it is started here
                    # and ends in _onDeploymentFinished, so that the views keep drawing meanwhile
                    # and Cancel can be pressed.
                    self.logic.process(
                        processMessageCallback=self._handleProcessMessage,
                        onFinished=lambda error: self._onDeploymentFinished(
                            error, targetRadiusAtStart, startRadiusAtStart, stentLengthAtStart,
                            restartParametersAtStart, centerPointPositionAtStart))
                    continuesInWorker = True
                    return

                self.logic.process(processMessageCallback=self._handleProcessMessage)

                actualRadius = self._parameterNode.actualRadius if self._parameterNode else 0.0
                self._setStatus(_("Completed (R={radius:.2f} mm)").format(radius=actualRadius))
            except SDFStentRestartError:
                self._appendLog(_("Parameters changed, restarting deployment..."))
                self._setStatus(_("Restarting..."))
            except SDFStentCancelledError:
                cancelledByUser = True
                self._appendLog(_("Deployment cancelled by user."))
                self._setStatus(_("Cancelled"))
            except Exception:
                self._setStatus(_("Failed"))
                raise
            finally:
                if not continuesInWorker:
                    self._isProcessing = False
                    self._checkCanApply()
                    if not cancelledByUser:
                        self._restartIfInputsChanged(targetRadiusAtStart, startRadiusAtStart, stentLengthAtStart,
                                                     restartParametersAtStart, centerPointPositionAtStart)


    def _onDeploymentFinished(self, error, targetRadiusAtStart, startRadiusAtStart, stentLengthAtStart,
                              restartParametersAtStart, centerPointPositionAtStart) -> None:
        """End of a deployment that ran in a worker of the page: what the blocking path does in its
        except and finally blocks (see onApplyButton)."""
        cancelledByUser = isinstance(error, SDFStentCancelledError)
        if error is None:
            actualRadius = self._parameterNode.actualRadius if self._parameterNode else 0.0
            self._setStatus(_("Completed (R={radius:.2f} mm)").format(radius=actualRadius))
        elif isinstance(error, SDFStentRestartError):
            self._appendLog(_("Parameters changed, restarting deployment..."))
            self._setStatus(_("Restarting..."))
        elif cancelledByUser:
            self._appendLog(_("Deployment cancelled by user."))
            self._setStatus(_("Cancelled"))
        else:
            self._setStatus(_("Failed"))
            slicer.util.errorDisplay(_("Failed to deploy stent: {error}").format(error=error),
                                     detailedText=str(error))

        self._isProcessing = False
        self._checkCanApply()
        if cancelledByUser:
            return
        self._restartIfInputsChanged(targetRadiusAtStart, startRadiusAtStart, stentLengthAtStart,
                                     restartParametersAtStart, centerPointPositionAtStart)

    def _restartIfInputsChanged(self, targetRadiusAtStart, startRadiusAtStart, stentLengthAtStart,
                                restartParametersAtStart, centerPointPositionAtStart) -> None:
        """Deploy again if something was changed while the last deployment was running."""
        currentCenterPointPosition = [0.0, 0.0, 0.0]
        currentCenterPointNode = self.ui.startPointPlaceWidget.currentNode()
        if currentCenterPointNode and currentCenterPointNode.GetNumberOfControlPoints() > 0:
            currentCenterPointNode.GetNthControlPointPositionWorld(0, currentCenterPointPosition)
        inputsChanged = (
            float(self.ui.targetRadiusSpinBox.value) != targetRadiusAtStart
            or float(self.ui.startRadiusSpinBox.value) != startRadiusAtStart
            or float(self.ui.stentLengthSpinBox.value) != stentLengthAtStart
            or self._currentRestartParameters() != restartParametersAtStart
            or currentCenterPointPosition != centerPointPositionAtStart
        )
        if not inputsChanged:
            return
        if self.ui.updateButton.enabled:
            self.onApplyButton()
        else:
            self._autoUpdateIfEnabled()


class SDFStentCancelledError(RuntimeError):
    pass


class SDFStentRestartError(RuntimeError):
    pass


class SDFStentLogic(ScriptedLoadableModuleLogic):
    def __init__(self) -> None:
        ScriptedLoadableModuleLogic.__init__(self)
        self._cancelRequested = False
        self._runningJob = False
        self._deploymentState = None
        self._temporaryCenterlineCurveNode = None
        self._temporaryCenterlineCurveSource = None
        self._mmToCm = 0.1
        self._cmToMm = 10.0

    def requestCancel(self) -> None:
        self._cancelRequested = True
        if self._runningJob:
            # Python in a worker cannot be interrupted between bytecodes, so the worker is ended
            # and the next run starts a new one.
            from slicerweb import jobs

            jobs.cancel()

    def getParameterNode(self):
        return SDFStentParameterNode(super().getParameterNode())

    def ensureSvmorph(self, logCallback=None) -> None:
        """Install or upgrade svmorph so that it provides what this module asks of it: a choice of
        what it computes with, and variable-radius stent support (a radius profile along the stent
        axis, and flattened stent end caps). That is SVMORPH_PIP_SPEC.
        Must not be called when computations run in an external Python environment
        (svmorph/jax may not be importable in Slicer's Python there).

        The installed version is read from the package's metadata, so svmorph is not imported to
        find out - which would load JAX, for a few seconds, only to answer that nothing is to be
        done."""
        import slicer.packaging

        def log(message):
            logging.info(message)
            if logCallback:
                logCallback(message)

        import sys
        if sys.platform == "emscripten" and importlib.util.find_spec("svmorph"):
            # In a browser (SlicerWeb) the svmorph that is there came inside the extension's
            # wheel, which carries the package and not what pip records of it. Its version cannot
            # be read, so the check below would call it missing, and the install that follows
            # cannot replace it: there, pip_install only asks the page for a package that is not
            # there at all. The svmorph the extension was built with is the one to use.
            return
        if slicer.packaging.pip_check(SVMORPH_PIP_SPEC):
            return
        if importlib.util.find_spec("svmorph"):
            log(_("Installed svmorph is older than this module needs. Upgrading svmorph..."))
        else:
            log(_("svmorph is not installed. Installing svmorph..."))

        try:
            # show_progress=False: plain blocking install without the modal progress dialog,
            # which can stall when this runs outside an interactive session (e.g. in tests or
            # scripts started with --python-script).
            slicer.util.pip_install(SVMORPH_PIP_SPEC, show_progress=False)
        except Exception as exc:
            raise RuntimeError(_("Failed to install required dependency 'svmorph'.")) from exc

        # Drop any previously imported (old) svmorph modules so that the upgraded package is used,
        # and what the import system remembers of the packages that were there before
        for moduleName in [name for name in sys.modules if name == "svmorph" or name.startswith("svmorph.")]:
            del sys.modules[moduleName]
        importlib.invalidate_caches()

        if not slicer.packaging.pip_check(SVMORPH_PIP_SPEC):
            raise RuntimeError(_("Failed to verify 'svmorph' installation."))
        log(_("svmorph installation completed."))

    # The worker script, loaded as a module (see _workerScript)
    _workerScriptModule = None

    @staticmethod
    def _workerScript():
        """The deployment script that runs outside this process, as a module of this one.

        It is where the backend is chosen (choose_backend), and a deployment computed here must
        choose it by the same rules as one computed in a process or a worker - what a selection
        means when the installed svmorph cannot honour it is decided there, once. The script is
        not on the Python path, so it is loaded by its file name."""
        if SDFStentLogic._workerScriptModule is None:
            spec = importlib.util.spec_from_file_location("SDFStent_worker", SDFStentLogic.workerScriptPath())
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            SDFStentLogic._workerScriptModule = module
        return SDFStentLogic._workerScriptModule

    @staticmethod
    def svmorphBackendNames() -> tuple:
        """svmorph's names for the backends that the svmorph in this Python has - BACKENDS of
        svmorph.core.backend - or nothing where there is no such svmorph.

        This is for the panel, which asks as it opens, so svmorph is not imported to find out:
        that loads JAX, for a few seconds, to decide what a list shows. Where a deployment has
        imported svmorph already the module answers; otherwise the source file does."""
        import sys
        backendModule = sys.modules.get("svmorph.core.backend")
        if backendModule is not None:
            return tuple(getattr(backendModule, "BACKENDS", ()))
        return SDFStentLogic._svmorphBackendNamesFromSource()

    @staticmethod
    def _svmorphBackendNamesFromSource() -> tuple:
        """BACKENDS as svmorph/core/backend.py assigns it, read and not run.

        A BACKENDS that is not written out as a literal reads as nothing, which errs on the side
        of not offering: the panel then lists a backend only after a deployment has imported
        svmorph. The self test compares this with what the imported module says, so that a
        change in how svmorph writes it does not pass unnoticed."""
        import ast
        try:
            spec = importlib.util.find_spec("svmorph")
            for location in (spec.submodule_search_locations or ()) if spec else ():
                sourcePath = os.path.join(location, "core", "backend.py")
                if not os.path.isfile(sourcePath):
                    continue
                with open(sourcePath, encoding="utf-8") as sourceFile:
                    tree = ast.parse(sourceFile.read())
                for statement in tree.body:
                    if isinstance(statement, ast.Assign):
                        targets = statement.targets
                    elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
                        targets = [statement.target]
                    else:
                        continue
                    if any(isinstance(target, ast.Name) and target.id == "BACKENDS" for target in targets):
                        return tuple(str(name) for name in ast.literal_eval(statement.value))
        except (ImportError, OSError, SyntaxError, ValueError, TypeError):
            pass
        return ()

    @staticmethod
    def svmorphBackendOf(backendChoice: str) -> str:
        """svmorph's name for the library that a backend choice computes with (a value of
        SVMORPH_BACKENDS): "warp" for "warp-cpu", and the choice itself where it names no device.

        Asked of the worker script, which is where a choice is taken apart: what the installed
        svmorph offers and what has to be installed go by the library, and a second table of
        which choice means which library would be one to keep in step with the first."""
        return SDFStentLogic._workerScript().BACKEND_CHOICES.get(backendChoice, (backendChoice, None))[0]

    def ensureSvmorphBackend(self, backendName: str, logCallback=None) -> tuple:
        """Have svmorph compute with *backendName* (a key of SVMORPH_BACKENDS) in this process,
        installing the library that takes, and return what svmorph now computes with: (svmorph's
        name for the library, the device it was put on). choose_backend in the worker script says
        what each of those is, and what happens to a backend the installed svmorph does not have -
        in short, the deployment is computed with svmorph's own choice and the log says so.

        What is added here is the installing. Warp is not something svmorph depends on, so nobody
        has it until they ask: it is installed when it is selected and the library is missing.
        "Automatic" never installs it, and uses it once it is there.

        Must not be called when computations run in an external Python environment, like
        ensureSvmorph.

        :raises RuntimeError: if svmorph has the backend, and the library cannot be installed or
          loaded, or has no such device.
        """
        requested = SVMORPH_BACKENDS[backendName]

        def log(message):
            logging.info(message)
            if logCallback:
                logCallback(message)

        if self.svmorphBackendOf(requested) == "warp" and not importlib.util.find_spec("warp"):
            log(_("{backend} is not installed. Installing {package}...").format(
                backend=backendName, package=SVMORPH_WARP_PIP_SPEC))
            try:
                slicer.util.pip_install([SVMORPH_WARP_PIP_SPEC], show_progress=False)
            except Exception as exc:
                raise RuntimeError(
                    _("Failed to install '{package}', which the {backend} backend needs.").format(
                        package=SVMORPH_WARP_PIP_SPEC, backend=backendName)) from exc
            importlib.invalidate_caches()

        try:
            return self._workerScript().choose_backend(requested, log)
        except (ImportError, ValueError) as exc:
            # Installed, and still not usable: a Warp older than svmorph takes, or one whose
            # native library does not load on this computer
            raise RuntimeError(str(exc)) from exc

    @staticmethod
    def _normalizedArcPositions(points):
        """Arc-length position of each stent axis vertex, normalized to [0, 1] from the first vertex."""
        import numpy as np
        points = np.asarray(points, dtype=float)
        if len(points) < 2:
            return np.zeros(len(points))
        arcPositions = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))))
        totalLength = arcPositions[-1]
        return arcPositions / totalLength if totalLength > 0.0 else arcPositions

    def _flareParametersFromNode(self, parameterNode: SDFStentParameterNode) -> dict | None:
        """The flare at each stent end as the parameter node has it, or None when no end is
        flared: {"start": flare, "end": flare}, by the end of the centerline that the stent end is
        closer to, where a flare is (flare radius, flare length) in mm, or None for an end that is
        left as it is.

        Inputs that the selected flared end does not use are not in it, and "Symmetric" reads the
        same as two flares that are alike - so neither changing a hidden input nor going from one
        of those to the other restarts a deployment or computes it again."""
        flare = (float(parameterNode.flareRadius), float(parameterNode.flareLength))
        endFlare = (float(parameterNode.endFlareRadius), float(parameterNode.endFlareLength))
        return {
            "Symmetric": {"start": flare, "end": flare},
            "Centerline start": {"start": flare, "end": None},
            "Centerline end": {"start": None, "end": flare},
            "Centerline start and end": {"start": flare, "end": endFlare},
        }.get(parameterNode.flaredEnd)

    def _radiusProfileFractions(self, axisPointsCm, flareParameters: dict | None, targetRadiusMm: float):
        """Per-axis-vertex stent radius profile as dimensionless fractions of the nominal target
        radius, or None for a uniform-radius (pill shaped) stent. The stent axis is resampled
        walking backward along the centerline (toward its first point), so the first axis vertex
        is on the centerline end side and the last axis vertex on the centerline start side.
        Pure numpy re-implementation of svmorph.core.geometry.flared_stent_radius_profile (as
        fractions): svmorph itself is not imported here because this also runs for display
        outputs on systems where the deployment uses an external Python environment and
        svmorph/jax are not importable in Slicer's Python.

        Each end has a flare of its own, and the two are added up as departures from the target
        radius, which is how the worker script puts them together out of svmorph's profiles. Two
        flares that do not reach each other - which is every stent with a body between them -
        are then simply both there, and two that are alike are svmorph's own "both"."""
        if not flareParameters:
            return None
        import numpy as np
        points = np.asarray(axisPointsCm, dtype=float)
        arcPositions = np.concatenate(([0.0], np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))))
        fractions = np.ones(len(points))
        for flare, distanceFromFlaredEnd in ((flareParameters["end"], arcPositions),
                                             (flareParameters["start"], arcPositions[-1] - arcPositions)):
            if flare is None:
                continue
            flareRadiusMm, flareLengthMm = flare
            t = np.clip(1.0 - distanceFromFlaredEnd / (flareLengthMm * self._mmToCm), 0.0, 1.0)
            t = t * t * (3.0 - 2.0 * t)  # smoothstep
            fractions += (flareRadiusMm / float(targetRadiusMm) - 1.0) * t
        return fractions

    def _scaledPolyData(self, polyData: vtk.vtkPolyData, scaleFactor: float) -> vtk.vtkPolyData:
        transform = vtk.vtkTransform()
        transform.Scale(float(scaleFactor), float(scaleFactor), float(scaleFactor))
        transformFilter = vtk.vtkTransformPolyDataFilter()
        transformFilter.SetTransform(transform)
        transformFilter.SetInputData(polyData)
        transformFilter.Update()
        scaledPolyData = vtk.vtkPolyData()
        scaledPolyData.DeepCopy(transformFilter.GetOutput())
        return scaledPolyData

    def _getSegmentClosedSurfacePolyData(self, segmentationNode: vtkMRMLSegmentationNode, segmentId: str) -> vtk.vtkPolyData:
        if not segmentationNode:
            raise ValueError("Input surface segmentation node is required")
        if not segmentId:
            raise ValueError("Input surface segment is required")

        segmentation = segmentationNode.GetSegmentation()
        if not segmentation:
            raise ValueError("Selected segmentation node has no segmentation data")
        if not segmentation.GetSegment(segmentId):
            raise ValueError("Selected segment was not found in input segmentation")

        if not segmentationNode.CreateClosedSurfaceRepresentation():
            raise RuntimeError("Failed to create closed surface representation for selected segment")

        polyData = vtk.vtkPolyData()
        success = segmentationNode.GetClosedSurfaceRepresentation(segmentId, polyData)
        if not success or not polyData or polyData.GetNumberOfPoints() == 0:
            raise RuntimeError("Selected segment has no closed surface representation")

        return polyData

    def _ensureOutputModelNode(self, node: vtkMRMLModelNode | None, name: str) -> vtkMRMLModelNode:
        if node:
            return node
        return slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", name)

    def _getCenterlinePolyData(self, centerlineNode: vtkMRMLNode) -> vtk.vtkPolyData:
        if not centerlineNode:
            raise ValueError("Input centerline node is required")

        centerlinePolyData = vtk.vtkPolyData()
        if centerlineNode.IsA("vtkMRMLModelNode"):
            modelNode = centerlineNode
            modelPolyData = modelNode.GetPolyData()
            if not modelPolyData or modelPolyData.GetNumberOfPoints() == 0:
                raise ValueError("Input centerline model has no polydata")
            if modelPolyData.GetNumberOfLines() == 0:
                raise ValueError(f"Input centerline model \"{modelNode.GetName()}\" has no line cells, so it is not a centerline"
                                 " (is the vessel surface selected as the centerline?)")
            centerlinePolyData.DeepCopy(modelPolyData)
        elif centerlineNode.IsA("vtkMRMLMarkupsCurveNode"):
            curveNode = centerlineNode
            curvePolyData = curveNode.GetCurveWorld()
            if not curvePolyData or curvePolyData.GetNumberOfPoints() == 0:
                raise ValueError("Input centerline curve has no curve points")
            centerlinePolyData.DeepCopy(curvePolyData)
        else:
            raise ValueError("Input centerline node must be a model or markups curve node")

        if centerlinePolyData.GetNumberOfPoints() == 0:
            raise ValueError("Input centerline has no polydata")
        return centerlinePolyData

    def _principalStrainArrays(self, polyData: vtk.vtkPolyData, currentPoints, initialPoints):
        """Per-triangle Green-Lagrange principal strains and area strain of the surface deformation
        from the initial to the current point positions. Returns (max, min, area) strain arrays,
        or None if the mesh is not a pure triangle mesh. Strains are dimensionless; rigid
        translation and rotation yield zero strain."""
        import numpy as np
        from vtk.util.numpy_support import vtk_to_numpy

        numberOfTriangles = polyData.GetNumberOfPolys()
        if numberOfTriangles == 0:
            return None
        connectivity = vtk_to_numpy(polyData.GetPolys().GetConnectivityArray())
        if len(connectivity) != 3 * numberOfTriangles:
            return None
        triangles = connectivity.reshape(-1, 3)

        initial = np.asarray(initialPoints, dtype=float)
        current = np.asarray(currentPoints, dtype=float)
        restEdge1 = initial[triangles[:, 1]] - initial[triangles[:, 0]]
        restEdge2 = initial[triangles[:, 2]] - initial[triangles[:, 0]]
        currentEdge1 = current[triangles[:, 1]] - current[triangles[:, 0]]
        currentEdge2 = current[triangles[:, 2]] - current[triangles[:, 0]]

        def tangentComponents(edge1, edge2):
            # 2D components [[a, b], [0, d]] of the two edge vectors in the triangle's tangent basis
            normal = np.cross(edge1, edge2)
            doubleArea = np.linalg.norm(normal, axis=1)
            u = edge1 / np.maximum(np.linalg.norm(edge1, axis=1), 1e-12)[:, None]
            v = np.cross(normal / np.maximum(doubleArea, 1e-12)[:, None], u)
            a = np.einsum("ij,ij->i", edge1, u)
            b = np.einsum("ij,ij->i", edge2, u)
            d = np.einsum("ij,ij->i", edge2, v)
            return a, b, d, doubleArea

        a, b, d, restDoubleArea = tangentComponents(restEdge1, restEdge2)
        p, q, r, unusedCurrentDoubleArea = tangentComponents(currentEdge1, currentEdge2)

        valid = (restDoubleArea > 1e-12) & (np.abs(a) > 1e-12) & (np.abs(d) > 1e-12)
        a = np.where(valid, a, 1.0)
        d = np.where(valid, d, 1.0)
        # Deformation gradient F = [[p, q], [0, r]] @ inv([[a, b], [0, d]]) (upper triangular)
        F11 = p / a
        F12 = (q * a - p * b) / (a * d)
        F22 = r / d
        # Green-Lagrange strain tensor E = (F^T F - I) / 2, principal strains from its eigenvalues
        E11 = 0.5 * (F11 * F11 - 1.0)
        E12 = 0.5 * (F11 * F12)
        E22 = 0.5 * (F12 * F12 + F22 * F22 - 1.0)
        strainMean = 0.5 * (E11 + E22)
        strainRadius = np.sqrt((0.5 * (E11 - E22)) ** 2 + E12 ** 2)
        principalStrainMax = np.where(valid, strainMean + strainRadius, 0.0)
        principalStrainMin = np.where(valid, strainMean - strainRadius, 0.0)
        areaStrain = np.where(valid, F11 * F22 - 1.0, 0.0)
        return principalStrainMax, principalStrainMin, areaStrain

    def _updateOrAddArray(self, attributeData, arrayName: str, valuesFloat32) -> None:
        """Overwrite the values of the existing array with this name if its type and shape match
        (avoids reallocating arrays on repeated updates); otherwise add a new array."""
        from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy
        numberOfComponents = valuesFloat32.shape[1] if valuesFloat32.ndim > 1 else 1
        existingArray = attributeData.GetArray(arrayName)
        if (existingArray is not None
                and existingArray.GetDataType() == vtk.VTK_FLOAT
                and existingArray.GetNumberOfComponents() == numberOfComponents
                and existingArray.GetNumberOfTuples() == valuesFloat32.shape[0]):
            vtk_to_numpy(existingArray)[:] = valuesFloat32
            existingArray.Modified()
        else:
            newArray = numpy_to_vtk(valuesFloat32, deep=True)
            newArray.SetName(arrayName)
            attributeData.AddArray(newArray)

    def _outputPolyData(self, polyDataCm: vtk.vtkPolyData, currentPointsCm, initialPointsCm, computeArrays: bool = False,
                        existingPolyDataMm: vtk.vtkPolyData | None = None) -> vtk.vtkPolyData:
        """Return polydata scaled to mm. If computeArrays is enabled, a "Displacement" point data
        array (in mm) is added that points from each deployed point position back to its initial
        (undeployed) position, and for triangle meshes "PrincipalStrainMax"/"PrincipalStrainMin"/
        "AreaStrain" cell data arrays are added that characterize how much the surface stretches
        (unlike displacement, strain is not affected by translation or rotation of the vessel wall).
        If existingPolyDataMm (typically the output model node's current mesh) is provided and its
        point and cell counts match, its points and data arrays are updated in place instead of
        allocating a new polydata; only pass a mesh whose topology is known to match polyDataCm."""
        import numpy as np
        from vtk.util.numpy_support import vtk_to_numpy

        updateInPlace = (existingPolyDataMm is not None
                         and existingPolyDataMm.GetNumberOfPoints() == polyDataCm.GetNumberOfPoints()
                         and existingPolyDataMm.GetNumberOfCells() == polyDataCm.GetNumberOfCells())
        if updateInPlace:
            outputPolyData = existingPolyDataMm
            vtk_to_numpy(outputPolyData.GetPoints().GetData())[:] = np.asarray(currentPointsCm) * self._cmToMm
            outputPolyData.GetPoints().GetData().Modified()
        else:
            outputPolyData = self._scaledPolyData(polyDataCm, self._cmToMm)

        if computeArrays:
            displacementsMm = np.ascontiguousarray(
                (np.asarray(initialPointsCm) - np.asarray(currentPointsCm)) * self._cmToMm, dtype=np.float32)
            self._updateOrAddArray(outputPolyData.GetPointData(), "Displacement", displacementsMm)
            outputPolyData.GetPointData().SetActiveVectors("Displacement")
            strainArrays = self._principalStrainArrays(outputPolyData, currentPointsCm, initialPointsCm)
        else:
            # Drop a stale displacement array that may remain on a reused polydata after arrays are disabled
            outputPolyData.GetPointData().RemoveArray("Displacement")
            strainArrays = None
        if strainArrays is not None:
            for arrayName, values in zip(("PrincipalStrainMax", "PrincipalStrainMin", "AreaStrain"), strainArrays):
                self._updateOrAddArray(outputPolyData.GetCellData(), arrayName, np.ascontiguousarray(values, dtype=np.float32))
            outputPolyData.GetCellData().SetActiveScalars("PrincipalStrainMax")
        else:
            # Drop stale strain arrays that may remain on a reused polydata after strain computation is disabled
            for arrayName in ("PrincipalStrainMax", "PrincipalStrainMin", "AreaStrain"):
                outputPolyData.GetCellData().RemoveArray(arrayName)
        if updateInPlace:
            outputPolyData.Modified()
        return outputPolyData

    def _straightStentPolyData(self, radiusMm: float, lengthMm: float) -> vtk.vtkPolyData:
        """Cylinder surface with the given radius and length, centered at the origin, long axis along Z."""
        line = vtk.vtkLineSource()
        line.SetPoint1(0.0, 0.0, -0.5 * lengthMm)
        line.SetPoint2(0.0, 0.0, 0.5 * lengthMm)
        line.SetResolution(50)
        tube = vtk.vtkTubeFilter()
        tube.SetInputConnection(line.GetOutputPort())
        tube.SetRadius(radiusMm)
        tube.SetNumberOfSides(36)
        tube.CappingOff()
        tube.Update()
        tubePolyData = vtk.vtkPolyData()
        tubePolyData.DeepCopy(tube.GetOutput())
        return tubePolyData

    def _centerlineCurveNodeFromInput(self, centerlineNode: vtkMRMLNode) -> vtkMRMLMarkupsCurveNode:
        """Return a markups curve node for the input centerline: the node itself if it is already a curve
        node, otherwise a hidden temporary linear curve node created from the model's polyline points
        (cached until the input model changes)."""
        if centerlineNode.IsA("vtkMRMLMarkupsCurveNode"):
            return centerlineNode
        cacheKey = (centerlineNode.GetID(), centerlineNode.GetMTime())
        if (self._temporaryCenterlineCurveNode is not None
                and self._temporaryCenterlineCurveNode.GetScene() is not None
                and self._temporaryCenterlineCurveSource == cacheKey):
            return self._temporaryCenterlineCurveNode
        if self._temporaryCenterlineCurveNode is not None and self._temporaryCenterlineCurveNode.GetScene() is not None:
            slicer.mrmlScene.RemoveNode(self._temporaryCenterlineCurveNode)
        curveNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsCurveNode", "SDFStent centerline")
        curveNode.SetCurveTypeToLinear()
        curveNode.SetHideFromEditors(True)
        curveNode.SetSaveWithScene(False)
        curveNode.CreateDefaultDisplayNodes()
        curveNode.GetDisplayNode().SetVisibility(False)
        _, centerlinePoints = self._polylinePointIdsAndPointsFromPolyData(self._getCenterlinePolyData(centerlineNode))
        controlPoints = vtk.vtkPoints()
        for point in centerlinePoints:
            controlPoints.InsertNextPoint(point)
        curveNode.SetControlPointPositionsWorld(controlPoints)
        self._temporaryCenterlineCurveNode = curveNode
        self._temporaryCenterlineCurveSource = cacheKey
        return curveNode

    def _updateStentTransformNode(self, transformNode: vtkMRMLTransformNode, centerlineCurveNode: vtkMRMLMarkupsCurveNode,
                                  stentAxisStartMm, stentAxisEndMm, capsuleRadiusMm: float, startRadiusMm: float, stentLengthMm: float,
                                  radiusProfile: tuple | None = None, capHeightFraction: float = 0.35) -> None:
        """Set transformNode to a rigid+bspline combination that moves and warps the straight stent model
        (cylinder of start radius/stent length, centered at the origin, long axis along Z) to the deployed
        stent. The rigid transform maps the model center to the stent center with the model Z axis along
        the centerline tangent; the bspline transform (applied before the rigid transform, in the model
        coordinate system) bends the tube along the centerline and expands it to the deployed radius
        (with axial foreshortening). Beyond the stent length the warp follows the centerline continuation
        without radial expansion or foreshortening, with a smooth transition near the stent ends that
        follows the flattened half-ellipsoid end cap profile of the deployed stent (matching the
        cap_height_fraction convention of svmorph's variable-radius stent SDF). Positions and
        parallel transport frames along the centerline are provided by the curve node.
        radiusProfile optionally describes a variable stent radius (e.g. a flared end) as a tuple of
        (normalized arc positions from the stent axis start, radius fractions of capsuleRadiusMm).
        capHeightFraction is the axial semi-axis of the flattened half-ellipsoid end caps as a
        fraction of the local radius, matching the value used by the deployment SDF."""
        import numpy as np
        from vtk.util.numpy_support import numpy_to_vtk

        curveLength = centerlineCurveNode.GetCurveLengthWorld()
        startIndex = centerlineCurveNode.GetClosestCurvePointIndexToPositionWorld(list(stentAxisStartMm))
        endIndex = centerlineCurveNode.GetClosestCurvePointIndexToPositionWorld(list(stentAxisEndMm))
        directionSign = 1.0 if endIndex >= startIndex else -1.0
        arcAtAxisStart = centerlineCurveNode.GetCurveLengthBetweenStartEndPointsWorld(0, startIndex)
        stentAxisLength = centerlineCurveNode.GetCurveLengthBetweenStartEndPointsWorld(min(startIndex, endIndex), max(startIndex, endIndex))

        def frameAt(stentArcPosition):
            # Position and parallel transport frame at an arc position measured along the stent axis
            # direction from the stent axis start. The returned frame is right-handed with the tangent
            # pointing along increasing arc position; positions beyond the curve ends are extended linearly.
            curveArcPosition = arcAtAxisStart + directionSign * stentArcPosition
            clampedArcPosition = min(max(curveArcPosition, 0.0), curveLength)
            pointIndex = centerlineCurveNode.GetCurvePointIndexAlongCurveWorld(0, clampedArcPosition)
            curvePointToWorld = vtk.vtkMatrix4x4()
            centerlineCurveNode.GetCurvePointToWorldTransformAtPointIndex(pointIndex, curvePointToWorld)
            position = np.array([curvePointToWorld.GetElement(row, 3) for row in range(3)])
            normal = np.array([curvePointToWorld.GetElement(row, 0) for row in range(3)])
            binormal = np.array([curvePointToWorld.GetElement(row, 1) for row in range(3)])
            tangent = np.array([curvePointToWorld.GetElement(row, 2) for row in range(3)])
            exactPosition = [0.0, 0.0, 0.0]
            if centerlineCurveNode.GetPositionAlongCurveWorld(exactPosition, 0, clampedArcPosition):
                position = np.array(exactPosition)
            position = position + (curveArcPosition - clampedArcPosition) * tangent
            return position, normal, binormal * directionSign, tangent * directionSign

        # Rigid transform: model center (origin) to stent center, model Z axis along the centerline tangent
        midPosition, midNormal, midBinormal, midTangent = frameAt(0.5 * stentAxisLength)
        rotation = np.column_stack((midNormal, midBinormal, midTangent))
        rigidMatrix = vtk.vtkMatrix4x4()
        for row in range(3):
            for col in range(3):
                rigidMatrix.SetElement(row, col, rotation[row, col])
            rigidMatrix.SetElement(row, 3, midPosition[row])
        rigidTransform = vtk.vtkTransform()
        rigidTransform.SetMatrix(rigidMatrix)

        # BSpline transform, defined in the model coordinate system: displacement at model point p is
        # chosen so that rigid(bspline(p)) lands on the corresponding point along the deployed stent
        maxCapsuleRadiusMm = capsuleRadiusMm * (float(np.max(radiusProfile[1])) if radiusProfile is not None else 1.0)
        radialExtent = 2.0 * max(startRadiusMm, 1.0)
        axialMargin = maxCapsuleRadiusMm + 0.2 * stentLengthMm
        axialExtent = 0.5 * stentLengthMm + axialMargin
        # The radial expansion falls off over the flattened end cap height, which can be much
        # shorter than the default grid spacing when the cap height fraction is low. B-spline
        # coefficients are set by direct sampling and the spline does not interpolate steep
        # coefficient changes exactly, so a falloff that the grid cannot resolve makes the
        # spline sag below full expansion just inside the stent tip. Refine the axial spacing
        # to resolve the cap height (with a floor to bound the grid size), and extend the
        # full-expansion plateau by a guard band beyond the stent ends so the spline smoothing
        # cannot pull the expansion below the deployed radius within the stent.
        minCapHeightMm = capHeightFraction * capsuleRadiusMm * (float(np.min(radiusProfile[1])) if radiusProfile is not None else 1.0)
        axialSpacing = min(stentLengthMm / 25.0, max(minCapHeightMm / 2.0, stentLengthMm / 200.0, 0.2))
        transitionGuardMm = 2.0 * axialSpacing
        axialNodeCount = int(np.ceil(2.0 * axialExtent / axialSpacing)) + 1
        gridX = np.linspace(-radialExtent, radialExtent, 13)
        gridY = np.linspace(-radialExtent, radialExtent, 13)
        gridZ = np.linspace(-axialExtent, axialExtent, axialNodeCount)

        # The frame and radial scale only depend on z, so compute them once per grid plane.
        # Axial mapping: foreshortened inside the stent, arc-length preserving beyond the stent ends.
        # Radial scale: deployed radius inside the stent, following the flattened half-ellipsoid end
        # cap profile near the stent ends, and no expansion (scale 1) beyond that; blended with a
        # smoothstep so the transition is smooth while staying exact inside and far outside the stent.
        halfLength = 0.5 * stentLengthMm
        transitionWidth = 0.5 * startRadiusMm
        positions = np.zeros((axialNodeCount, 3))
        normals = np.zeros((axialNodeCount, 3))
        binormals = np.zeros((axialNodeCount, 3))
        radialScales = np.zeros(axialNodeCount)
        for zIndex, z in enumerate(gridZ):
            if z < -halfLength:
                stentArcPosition = z + halfLength
            elif z > halfLength:
                stentArcPosition = stentAxisLength + (z - halfLength)
            else:
                stentArcPosition = (z + halfLength) / stentLengthMm * stentAxisLength
            positions[zIndex], normals[zIndex], binormals[zIndex], _ = frameAt(stentArcPosition)
            localCapsuleRadiusMm = capsuleRadiusMm
            if radiusProfile is not None and stentAxisLength > 0.0:
                normalizedArcPosition = min(max(stentArcPosition / stentAxisLength, 0.0), 1.0)
                localCapsuleRadiusMm = capsuleRadiusMm * float(np.interp(normalizedArcPosition, radiusProfile[0], radiusProfile[1]))
            # The end caps are flattened half ellipsoids (matching the deployment SDF), so
            # measure the overhang in units of the reduced axial semi-axis. The transition
            # guard keeps the expansion at its full value slightly beyond the stent ends.
            overhang = max(0.0, -stentArcPosition, stentArcPosition - stentAxisLength)
            overhang = max(0.0, overhang - transitionGuardMm)
            capHeightMm = capHeightFraction * localCapsuleRadiusMm
            capsuleProfileRadius = localCapsuleRadiusMm * (max(1.0 - (overhang / capHeightMm) ** 2, 0.0)) ** 0.5
            blend = min(max((capsuleProfileRadius - (startRadiusMm - transitionWidth)) / (2.0 * transitionWidth), 0.0), 1.0)
            blend = blend * blend * (3.0 - 2.0 * blend)  # smoothstep
            radialScales[zIndex] = (startRadiusMm + blend * max(capsuleProfileRadius - startRadiusMm, 0.0)) / startRadiusMm

        gx, gy, gz = np.meshgrid(gridX, gridY, gridZ, indexing="ij")
        gridPoints = np.stack((gx.ravel(order="F"), gy.ravel(order="F"), gz.ravel(order="F")), axis=1)
        zIndices = np.arange(len(gridPoints)) // (len(gridX) * len(gridY))
        warpedPoints = positions[zIndices] + (gridPoints[:, 0:1] * normals[zIndices]
                                              + gridPoints[:, 1:2] * binormals[zIndices]) * radialScales[zIndices][:, None]
        displacements = (warpedPoints - midPosition) @ rotation - gridPoints

        coefficientImage = vtk.vtkImageData()
        coefficientImage.SetDimensions(len(gridX), len(gridY), len(gridZ))
        coefficientImage.SetOrigin(gridX[0], gridY[0], gridZ[0])
        coefficientImage.SetSpacing(gridX[1] - gridX[0], gridY[1] - gridY[0], gridZ[1] - gridZ[0])
        coefficientArray = numpy_to_vtk(np.ascontiguousarray(displacements, dtype=np.float64), deep=True)
        coefficientArray.SetName("Displacement")
        coefficientImage.GetPointData().SetScalars(coefficientArray)
        # vtkOrientedBSplineTransform (not plain vtkBSplineTransform) is required for the transform
        # node to be convertible to an ITK transform when saving to file
        bsplineTransform = slicer.vtkOrientedBSplineTransform()
        bsplineTransform.SetCoefficientData(coefficientImage)
        bsplineTransform.SetBorderModeToEdge()

        combinedTransform = vtk.vtkGeneralTransform()
        combinedTransform.Concatenate(rigidTransform)
        combinedTransform.Concatenate(bsplineTransform)  # applied first (in model coordinate system)
        transformNode.SetAndObserveTransformToParent(combinedTransform)

    def _updateOptionalStentOutputs(self, parameterNode: SDFStentParameterNode, axisPointsCm, centerlineNode: vtkMRMLNode, capsuleRadiusCm: float, startRadiusMm: float, stentLengthMm: float) -> None:
        """Update the optional straight stent model and stent transform outputs (skipped when not selected)."""
        straightStentNode = parameterNode.outputStraightStentModel
        if straightStentNode:
            self._setDisplayedPolyData(straightStentNode, self._straightStentPolyData(startRadiusMm, stentLengthMm),
                                       defaultOpacity=0.8, defaultColor=(0.8, 0.8, 0.9))
        transformNode = parameterNode.outputStentTransform
        if not transformNode:
            return
        import numpy as np
        axisPointsMm = np.asarray(axisPointsCm, dtype=float) * self._cmToMm
        radiusProfile = None
        flareParameters = self._flareParametersFromNode(parameterNode)
        if flareParameters:
            fractions = self._radiusProfileFractions(axisPointsCm, flareParameters, parameterNode.targetRadius)
            radiusProfile = (self._normalizedArcPositions(axisPointsMm), fractions)
        capHeightFraction = float(parameterNode.flattenedCapHeightFraction)
        centerlineCurveNode = self._centerlineCurveNodeFromInput(centerlineNode)
        self._updateStentTransformNode(transformNode, centerlineCurveNode, axisPointsMm[0], axisPointsMm[-1],
                                       capsuleRadiusCm * self._cmToMm, startRadiusMm, stentLengthMm, radiusProfile, capHeightFraction)
        if straightStentNode and straightStentNode.GetParentTransformNode() != transformNode:
            straightStentNode.SetAndObserveTransformNodeID(transformNode.GetID())

    def _setModelNodePolyData(self, node: vtkMRMLModelNode, polyData: vtk.vtkPolyData) -> None:
        """Set the polydata on the model node, unless the node already holds this same object
        (mesh updated in place, with Modified() invoked on the changed arrays and the polydata).
        For in-place changes the display nodes' automatic ("data") scalar range is not recomputed
        by any observer, so refresh it here; everything else is updated by the displayable
        managers in response to the mesh modification event."""
        if node.GetPolyData() is not polyData:
            node.SetAndObservePolyData(polyData)
            return
        for displayNodeIndex in range(node.GetNumberOfDisplayNodes()):
            displayNode = node.GetNthDisplayNode(displayNodeIndex)
            if displayNode:
                displayNode.UpdateScalarRange()

    def _setDisplayedPolyData(self, node: vtkMRMLModelNode, polyData: vtk.vtkPolyData, defaultOpacity: float | None = None, defaultColor: tuple[float, float, float] | None = None) -> None:
        self._setModelNodePolyData(node, polyData)
        displayNode = node.GetDisplayNode()
        if not displayNode:
            node.CreateDefaultDisplayNodes()
            displayNode = node.GetDisplayNode()
            if defaultOpacity is not None:
                displayNode.SetOpacity(defaultOpacity)
            if defaultColor is not None:
                displayNode.SetColor(defaultColor[0], defaultColor[1], defaultColor[2])

    def _polylinePointIdsAndPointsFromPolyData(self, polyData: vtk.vtkPolyData) -> tuple[list[int], list[tuple[float, float, float]]]:
        if not polyData or polyData.GetNumberOfPoints() < 2:
            return [], []

        lines = polyData.GetLines()
        idList = vtk.vtkIdList()
        bestPointIds = None
        bestPointCount = 0
        if lines:
            lines.InitTraversal()
            while lines.GetNextCell(idList):
                pointCount = idList.GetNumberOfIds()
                if pointCount > bestPointCount:
                    bestPointCount = pointCount
                    bestPointIds = [idList.GetId(i) for i in range(pointCount)]

        points = polyData.GetPoints()
        if bestPointIds and len(bestPointIds) >= 2:
            return bestPointIds, [points.GetPoint(pointId) for pointId in bestPointIds]
        pointIds = list(range(polyData.GetNumberOfPoints()))
        return pointIds, [points.GetPoint(pointId) for pointId in pointIds]

    def _stentPolylinePolyData(self, polyData: vtk.vtkPolyData, centerWorldPosition) -> vtk.vtkPolyData:
        """The polyline of the centerline that passes closest to the center point, as a new polydata
        whose point ids run along the line (0 .. n-1), with the point data carried over.

        The start point is found by walking along the line cell (_startPointIdFromCenterAndLength),
        but svmorph samples the stent axis from it by point id, toward decreasing ids, and the two
        agree only when ids increase along the line. Extract Centerline's centerline model lists
        them the other way round (n-1 .. 0): the stent axis then ran away from the center point
        instead of back across it, and the stent landed about a stent length past where it was
        placed, while the panel still reported the target radius as reached. Taking the polyline
        nearest the center point, rather than the longest, also keeps the stent on the branch that
        was clicked; svmorph would otherwise use whichever polyline comes first."""
        lines = polyData.GetLines()
        idList = vtk.vtkIdList()
        best = None
        if lines:
            lines.InitTraversal()
            while lines.GetNextCell(idList):
                pointIds = [idList.GetId(i) for i in range(idList.GetNumberOfIds())]
                if len(pointIds) < 2:
                    continue
                distance2 = min(vtk.vtkMath.Distance2BetweenPoints(polyData.GetPoint(pointId), centerWorldPosition) for pointId in pointIds)
                # Polylines sharing a trunk tie there; the longest wins, as it did before
                if best is None or (distance2, -len(pointIds)) < (best[0], -len(best[1])):
                    best = (distance2, pointIds)
        if best is None:
            raise ValueError("Input centerline has no polyline with at least two points")

        pointIds = best[1]
        points = vtk.vtkPoints()
        points.SetNumberOfPoints(len(pointIds))
        polyLine = vtk.vtkCellArray()
        polyLine.InsertNextCell(len(pointIds))
        orderedPolyData = vtk.vtkPolyData()
        orderedPolyData.GetPointData().CopyAllocate(polyData.GetPointData(), len(pointIds))
        for newId, oldId in enumerate(pointIds):
            points.SetPoint(newId, polyData.GetPoint(oldId))
            orderedPolyData.GetPointData().CopyData(polyData.GetPointData(), oldId, newId)
            polyLine.InsertCellPoint(newId)
        orderedPolyData.SetPoints(points)
        orderedPolyData.SetLines(polyLine)
        return orderedPolyData

    def _startPointIdFromCenterAndLength(self, polyData: vtk.vtkPolyData, centerWorldPosition: list[float], stentLength: float) -> int:
        pointIds, points = self._polylinePointIdsAndPointsFromPolyData(polyData)
        if len(points) < 1:
            raise ValueError("Input centerline has no points")
        if len(points) == 1:
            return int(pointIds[0])

        cumulativeDistances = [0.0]
        for pointIndex in range(1, len(points)):
            cumulativeDistances.append(cumulativeDistances[-1] + vtk.vtkMath.Distance2BetweenPoints(points[pointIndex - 1], points[pointIndex]) ** 0.5)

        centerIndex = min(
            range(len(points)),
            key=lambda index: vtk.vtkMath.Distance2BetweenPoints(points[index], centerWorldPosition),
        )

        targetDistanceFromStart = cumulativeDistances[centerIndex] + max(float(stentLength) * 0.5, 0.0)
        if targetDistanceFromStart >= cumulativeDistances[-1]:
            return int(pointIds[-1])

        for pointIndex in range(centerIndex, len(cumulativeDistances) - 1):
            if cumulativeDistances[pointIndex] <= targetDistanceFromStart <= cumulativeDistances[pointIndex + 1]:
                segmentLength = cumulativeDistances[pointIndex + 1] - cumulativeDistances[pointIndex]
                if segmentLength <= 1e-12:
                    return int(pointIds[pointIndex])
                interpolation = (targetDistanceFromStart - cumulativeDistances[pointIndex]) / segmentLength
                targetLocalIndex = pointIndex + 1 if interpolation >= 0.5 else pointIndex
                return int(pointIds[targetLocalIndex])

        return int(pointIds[-1])

    def process(self, processMessageCallback=None, onFinished=None, background=None) -> tuple[vtkMRMLModelNode, vtkMRMLModelNode]:
        """Run stent deployment. All inputs and parameters are taken from the module's parameter node.

        Where the deployment runs in a worker of the page (see runsAsJob) this starts the run and
        returns the output nodes, which are filled when the run ends; *onFinished* is then called
        with None, or with the error the run ended in. Everywhere else the run is carried out here,
        so the method returns when it is done and raises what it ran into, and *onFinished* is not
        used.

        *background* overrides where the run is carried out: False deploys here and now, even in a
        browser, which is what a test does - a test has nothing else to do while it waits, and it
        cannot wait for a worker, since the answer would arrive through the loop it is blocking.
        """
        parameterNode = self.getParameterNode()
        inputVesselSegmentation = parameterNode.inputVesselSegmentation
        inputVesselSegmentId = parameterNode.inputVesselSegmentId
        inputCenterlineCurve = parameterNode.inputCenterlineCurve
        centerPointMarkup = parameterNode.centerPointMarkup
        targetRadius = float(parameterNode.targetRadius)
        startRadius = float(parameterNode.startRadius)
        stentLength = float(parameterNode.stentLength)
        enableSnapshots = bool(parameterNode.enableSnapshots)
        verboseLogging = bool(parameterNode.verboseLogging)
        computeArrays = bool(parameterNode.computeOutputModelArrays)
        saveStep = float(parameterNode.saveStep)
        preserveTemporaryFiles = bool(parameterNode.preserveTemporaryFiles)
        flareParameters = self._flareParametersFromNode(parameterNode)
        flattenedCapHeightFraction = float(parameterNode.flattenedCapHeightFraction)
        computeBackend = str(parameterNode.computeBackend)

        if not inputVesselSegmentation or not inputVesselSegmentId or not inputCenterlineCurve:
            raise ValueError("Input surface segmentation/segment and centerline node are required")
        if not centerPointMarkup or centerPointMarkup.GetNumberOfControlPoints() < 1:
            raise ValueError("One center point fiducial is required")
        startRadiusAtStart = startRadius
        if startRadius >= targetRadius:
            logging.warning("Start radius is greater than or equal to target radius. Deployment will start at target radius.")
            startRadius = targetRadius * 0.99
        if enableSnapshots and saveStep <= 0.0:
            raise ValueError("Save step must be > 0 when snapshots are enabled")

        self._cancelRequested = False

        targetRadiusCm = float(targetRadius) * self._mmToCm
        startRadiusCm = float(startRadius) * self._mmToCm
        stentLengthCm = float(stentLength) * self._mmToCm
        saveStepCm = float(saveStep) * self._mmToCm if enableSnapshots else None

        outputSurfaceNode = self._ensureOutputModelNode(parameterNode.outputSurfaceModel, "deployed_surface")
        outputCenterlineNode = self._ensureOutputModelNode(parameterNode.outputCenterlineModel, "deployed_centerline")
        parameterNode.outputSurfaceModel = outputSurfaceNode
        parameterNode.outputCenterlineModel = outputCenterlineNode

        centerPointPositionWorld = [0.0, 0.0, 0.0]
        centerPointMarkup.GetNthControlPointPositionWorld(0, centerPointPositionWorld)
        centerPointPositionWorldCm = [c * self._mmToCm for c in centerPointPositionWorld]

        inputSurfacePolyData = self._getSegmentClosedSurfacePolyData(inputVesselSegmentation, inputVesselSegmentId)
        inputCenterlinePolyData = self._stentPolylinePolyData(self._getCenterlinePolyData(inputCenterlineCurve), centerPointPositionWorld)
        inputSurfacePolyDataCm = self._scaledPolyData(inputSurfacePolyData, self._mmToCm)
        inputCenterlinePolyDataCm = self._scaledPolyData(inputCenterlinePolyData, self._mmToCm)

        if not inputSurfacePolyDataCm or inputSurfacePolyDataCm.GetNumberOfPoints() == 0:
            raise ValueError("Input surface model has no polydata")

        startPointId = self._startPointIdFromCenterAndLength(inputCenterlinePolyDataCm, centerPointPositionWorldCm, stentLengthCm)

        if self.runsAsJob() if background is None else background:
            # In a browser the deployment runs in a worker of the page (see _processAsJob): it is
            # started here and answered later, so that the views keep drawing while it runs.
            self._processAsJob(
                inputSurfacePolyDataMm=inputSurfacePolyData,
                inputCenterlinePolyDataMm=inputCenterlinePolyData,
                inputCenterlineCurveNode=inputCenterlineCurve,
                params=self._workerParameters(
                    targetRadius=targetRadius, startRadius=startRadius, stentLength=stentLength,
                    flareParameters=flareParameters,
                    flattenedCapHeightFraction=flattenedCapHeightFraction,
                    computeBackend=computeBackend,
                    startPointId=startPointId, verboseLogging=verboseLogging,
                    enableSnapshots=enableSnapshots, computeOutputModelArrays=computeArrays,
                    saveStep=saveStep),
                startRadius=startRadius, stentLength=stentLength,
                outputSurfaceModel=outputSurfaceNode, outputCenterlineModel=outputCenterlineNode,
                preserveTemporaryFiles=preserveTemporaryFiles,
                processMessageCallback=processMessageCallback,
                onFinished=onFinished if onFinished else (lambda error: None))
            return outputSurfaceNode, outputCenterlineNode

        if self._useExternalPythonEnv():
            pythonExePath = self._getMacOSExternalPythonPath(processMessageCallback)
            return self._processWithExternalPython(
                pythonCmd=["arch", "-arm64", pythonExePath],
                inputSurfacePolyDataMm=inputSurfacePolyData,
                inputCenterlinePolyDataMm=inputCenterlinePolyData,
                inputCenterlineCurveNode=inputCenterlineCurve,
                startPointId=startPointId,
                targetRadius=targetRadius,
                startRadius=startRadius,
                stentLength=stentLength,
                flareParameters=flareParameters,
                flattenedCapHeightFraction=flattenedCapHeightFraction,
                computeBackend=computeBackend,
                enableSnapshots=enableSnapshots,
                verboseLogging=verboseLogging,
                computeOutputModelArrays=computeArrays,
                saveStep=saveStep,
                preserveTemporaryFiles=preserveTemporaryFiles,
                outputSurfaceModel=outputSurfaceNode,
                outputCenterlineModel=outputCenterlineNode,
                processMessageCallback=processMessageCallback,
            )

        # --- In-process path: import svmorph and run ---
        import sys
        moduleDir = os.path.dirname(__file__)
        if moduleDir not in sys.path:
            sys.path.insert(0, moduleDir)

        # Says in the log what the deployment is computed with, or that the selection was not used
        svmorphBackend = self.ensureSvmorphBackend(
            computeBackend,
            logCallback=(lambda message: processMessageCallback(message, False)) if processMessageCallback else None)

        from svmorph.core import deformation, geometry, mesh_data
        from svmorph.core.defaults import FORESHORTENING_PERCENTAGE
        from svmorph.core.units import L, set_unit_scale
        from svmorph.logging import setup_logging as svmorph_setup_logging, TIMING
        from svmorph.scripts import common
        from svmorph.visualization import vtk_io

        set_unit_scale(1.0)  # working in cm
        svmorph_setup_logging(TIMING if verboseLogging else logging.INFO)

        # --- Determine whether we can reuse the cached deployment state ---

        # For a flared stent the intermediate deployment shapes depend on the flare/target radius
        # ratio, so the ratio (rather than the absolute flare radius) is part of the state key:
        # changing the target radius then invalidates the cache and restarts the deployment.
        # The backend and its device are part of it for another reason: the cached steps are the
        # same shape whichever library computed them, and wherever, but somebody who switches
        # either and presses Update is asking how the other one does, and serving the cache would
        # answer "instantly". It is what svmorph settled on that is compared, not what was
        # selected: "Automatic" and the backend it chose are one answer, and so are NumPy with
        # and without the CPU forced.
        stateKey = (
            inputVesselSegmentation.GetID(),
            inputVesselSegmentId,
            inputCenterlineCurve.GetID(),
            inputCenterlineCurve.GetMTime(),
            startPointId,
            round(startRadiusCm, 6),
            round(stentLengthCm, 6),
            tuple((round(flare[0] / targetRadius, 6), round(flare[1], 6)) if flare else None
                  for flare in ((flareParameters["start"], flareParameters["end"]) if flareParameters else ())),
            round(flattenedCapHeightFraction, 6),
            svmorphBackend,
        )

        state = self._deploymentState
        if state and state["key"] == stateKey:
            # Reuse existing simulation context
            ctx = state["ctx"]
            axis_pts = state["axis_pts"]
            smoothing_k = state["smoothing_k"]
            profileFractions = state.get("profileFractions")  # per-axis-vertex radius fractions, None for uniform radius
            ptCache = state["ptCache"]  # list of (displayed_R, surf_pts, cl_pts)

            lastCachedR = ptCache[-1][0]
            if targetRadiusCm <= lastCachedR:
                # Target is within cached range: serve the closest cached state.
                bestIdx = min(range(len(ptCache)), key=lambda i: abs(ptCache[i][0] - targetRadiusCm))
                bestR, surfPts, clPts = ptCache[bestIdx]
                ctx.data["points"]["surface"][:] = surfPts
                ctx.data["points"]["centerline"][:] = clPts
                vtk_io.sync_polydata(ctx.surface_pd, ctx.data, "surface")
                vtk_io.sync_polydata(ctx.centerline_pd, ctx.data, "centerline")
                with slicer.util.RenderBlocker():
                    outputSurfacePolyData = self._outputPolyData(ctx.surface_pd, surfPts, ptCache[0][1], computeArrays,
                                                                 existingPolyDataMm=outputSurfaceNode.GetPolyData())
                    outputCenterlinePolyData = self._outputPolyData(ctx.centerline_pd, clPts, ptCache[0][2], computeArrays,
                                                                    existingPolyDataMm=outputCenterlineNode.GetPolyData())
                    self._setDisplayedPolyData(outputSurfaceNode, outputSurfacePolyData, defaultOpacity=0.5, defaultColor=(1.0, 0.5, 0.0))
                    self._setDisplayedPolyData(outputCenterlineNode, outputCenterlinePolyData)
                    self._updateOptionalStentOutputs(parameterNode, axis_pts, inputCenterlineCurve, bestR, startRadius, stentLength)
                parameterNode.actualRadius = bestR * self._cmToMm
                logging.info(f"Served from cache at R={bestR:.4f} cm (target={targetRadiusCm:.4f} cm)")
                return outputSurfaceNode, outputCenterlineNode

            # Target exceeds cache: restore to last cached state and continue from there.
            lastR, lastSurfPts, lastClPts = ptCache[-1]
            ctx.data["points"]["surface"][:] = lastSurfPts
            ctx.data["points"]["centerline"][:] = lastClPts
            cur_R = lastR - smoothing_k
            logging.info(f"Continuing deployment from R={lastR:.4f} cm to target R={targetRadiusCm:.4f} cm")
        else:
            # Fresh start: build simulation context from input polydata
            data = vtk_io.extract_mesh_arrays(inputSurfacePolyDataCm, inputCenterlinePolyDataCm)
            parent_tip_map, segment_base_mask = vtk_io.build_parent_tip_map(inputCenterlinePolyDataCm)
            tangents = vtk_io.extract_centerline_tangents(inputCenterlinePolyDataCm)
            inscribed_sphere_radii = vtk_io.extract_inscribed_sphere_radii(inputCenterlinePolyDataCm)
            ctx = common.SimulationContext(
                data=data,
                parent_tip_map=parent_tip_map,
                segment_base_mask=segment_base_mask,
                tangents=tangents,
                inscribed_sphere_radii=inscribed_sphere_radii,
                surface_pd=inputSurfacePolyDataCm,
                centerline_pd=inputCenterlinePolyDataCm,
            )

            deformation.set_node_indices(ctx.data, [startPointId])
            deformation.set_force_center(ctx.data, startPointId)

            # Foreshortening convention from svmorph:
            # https://github.com/SimVascular/svMorph/blob/main/svmorph/core/defaults.py
            deployed_length = stentLengthCm * (1 - FORESHORTENING_PERCENTAGE)
            axis_pts = geometry.resample_stent_axis(
                ctx.data["points"]["centerline_points_view_np"],
                ctx.parent_tip_map,
                ctx.segment_base_mask,
                startPointId,
                deployed_length,
                0.1 * L(),
                sampling_direction=-1,
            )

            profileFractions = self._radiusProfileFractions(axis_pts, flareParameters, targetRadius)

            mesh_data.compute_material_constants(1.0, 0.2)
            smoothing_k = 0.01 * L()
            cur_R = startRadiusCm - smoothing_k

            # Save the initial (undeployed) state as the first cache entry
            ptCache = [(startRadiusCm, ctx.data["points"]["surface"].copy(), ctx.data["points"]["centerline"].copy())]
            state = {
                "key": stateKey,
                "ctx": ctx,
                "axis_pts": axis_pts,
                "smoothing_k": smoothing_k,
                "profileFractions": profileFractions,
                "ptCache": ptCache,
            }
            self._deploymentState = state

            # Show the initial (undeployed) surface immediately (with zero displacements)
            with slicer.util.RenderBlocker():
                outputSurfacePolyData = self._outputPolyData(ctx.surface_pd, ptCache[0][1], ptCache[0][1], computeArrays)
                outputCenterlinePolyData = self._outputPolyData(ctx.centerline_pd, ptCache[0][2], ptCache[0][2], computeArrays)
                self._setDisplayedPolyData(outputSurfaceNode, outputSurfacePolyData, defaultOpacity=0.5, defaultColor=(1.0, 0.5, 0.0))
                self._setDisplayedPolyData(outputCenterlineNode, outputCenterlinePolyData)
                self._updateOptionalStentOutputs(parameterNode, axis_pts, inputCenterlineCurve, startRadiusCm, startRadius, stentLength)
            ptCache = state["ptCache"]
            logging.info(f"Starting fresh deployment: start_R={startRadiusCm:.4f} cm, target_R={targetRadiusCm:.4f} cm")

        # --- Deployment loop ---
        if profileFractions is not None:
            import numpy as np
            maxProfileFraction = float(np.max(profileFractions))

        workDir = tempfile.mkdtemp(prefix="SDFStent_") if (enableSnapshots or preserveTemporaryFiles) else None
        # Snapshots are written into the temporary folder, so deleting it would discard them unseen
        shouldDeleteTemporaryFiles = not (preserveTemporaryFiles or enableSnapshots)
        try:
            snapshotMgr = None
            if workDir and enableSnapshots:
                workDirPath = pathlib.Path(workDir)
                snapshotMgr = common.SnapshotManager(
                    start_value=startRadiusCm,
                    target_value=targetRadiusCm,
                    save_step=saveStepCm,
                    out_mesh_path=str(workDirPath / "deployed_surface.vtp"),
                    out_cl_path=str(workDirPath / "deployed_centerline.vtp"),
                    surface_pd=ctx.surface_pd,
                    centerline_pd=ctx.centerline_pd,
                    data=ctx.data,
                )

            startTime = qt.QDateTime.currentDateTimeUtc()
            iteration = 0
            t0 = time.time()

            # The scene is brought up to date at this interval, not after every step. Updating the
            # output models and the stent transform and redrawing the views takes tens of
            # milliseconds, which next to a NumPy step is little and next to a step on a GPU - a few
            # milliseconds - is nearly everything: redrawn at every step, a deployment takes about
            # as long with the fastest backend as with the slowest. The interval is counted from the
            # end of one update to the start of the next, so that it is all time spent deploying; a
            # step that takes longer than it is still shown as it completes, as every step was
            # before. Cancel and the changes that restart a deployment are noticed when the events
            # are processed, so within the interval as well.
            #
            # The interval is a tenth of a second, or four times what the last update took if that
            # is longer: an update that is itself slow - a large mesh - then takes a fifth of the
            # deployment at most, instead of most of it.
            minimumDisplayIntervalSec = 0.1
            displayIntervalSec = minimumDisplayIntervalSec
            lastDisplayTime = t0
            pendingStepMessages = []

            def reportPendingSteps():
                if pendingStepMessages and processMessageCallback:
                    processMessageCallback("\n".join(pendingStepMessages), False)
                del pendingStepMessages[:]

            while True:
                if self._cancelRequested:
                    raise SDFStentCancelledError("Deployment cancelled by user")

                currentCenterPos = [0.0, 0.0, 0.0]
                if centerPointMarkup.GetNumberOfControlPoints() > 0:
                    centerPointMarkup.GetNthControlPointPositionWorld(0, currentCenterPos)
                if (
                    float(parameterNode.startRadius) != startRadiusAtStart
                    or float(parameterNode.stentLength) != stentLength
                    or currentCenterPos != centerPointPositionWorld
                    or self._flareParametersFromNode(parameterNode) != flareParameters
                    or (flareParameters is not None and float(parameterNode.targetRadius) != targetRadius)
                    or float(parameterNode.flattenedCapHeightFraction) != flattenedCapHeightFraction
                    or str(parameterNode.computeBackend) != computeBackend
                ):
                    raise SDFStentRestartError("Parameters changed during deployment")

                latestTargetCm = float(parameterNode.targetRadius) * self._mmToCm
                if latestTargetCm > targetRadiusCm:
                    targetRadiusCm = latestTargetCm

                if profileFractions is None:
                    currentStentRadius = cur_R
                    boundingBoxRadiusCm = targetRadiusCm
                else:
                    # Scale the whole radius profile proportionally with the nominal radius, keeping
                    # the smooth-min smoothing offset constant along the stent
                    currentStentRadius = profileFractions * (cur_R + smoothing_k) - smoothing_k
                    boundingBoxRadiusCm = maxProfileFraction * targetRadiusCm
                surf_disp, cl_disp, dR = deformation.compute_sdf_contact_displacements(
                    ctx.data,
                    axis_pts,
                    s=-1.0,
                    target_stent_radius=boundingBoxRadiusCm,
                    current_stent_radius=currentStentRadius,
                    cap_height_fraction=flattenedCapHeightFraction,
                )
                if cur_R + dR > targetRadiusCm:
                    logging.info("Next increment would overshoot target -- done.")
                    break

                mesh_data.apply_displacements(ctx.data, surf_disp, "surface")
                mesh_data.apply_displacements(ctx.data, cl_disp, "centerline")
                cur_R += dR
                iteration += 1
                displayed_R = cur_R + smoothing_k

                ptCache.append((displayed_R, ctx.data["points"]["surface"].copy(), ctx.data["points"]["centerline"].copy()))

                msg = f"Step {iteration:3d}: dR={dR:.5f}  R={displayed_R:.5f}"
                logging.info(msg)
                pendingStepMessages.append(msg)

                if snapshotMgr:
                    snapshotMgr.check_and_save(displayed_R)

                displayStartTime = time.time()
                if displayStartTime - lastDisplayTime < displayIntervalSec:
                    continue

                # Real-time update of output models
                reportPendingSteps()
                vtk_io.sync_polydata(ctx.surface_pd, ctx.data, "surface")
                vtk_io.sync_polydata(ctx.centerline_pd, ctx.data, "centerline")
                with slicer.util.RenderBlocker():
                    self._setModelNodePolyData(
                        outputSurfaceNode,
                        self._outputPolyData(ctx.surface_pd, ctx.data["points"]["surface"], ptCache[0][1], computeArrays,
                                             existingPolyDataMm=outputSurfaceNode.GetPolyData()))
                    self._setModelNodePolyData(
                        outputCenterlineNode,
                        self._outputPolyData(ctx.centerline_pd, ctx.data["points"]["centerline"], ptCache[0][2], computeArrays,
                                             existingPolyDataMm=outputCenterlineNode.GetPolyData()))
                    self._updateOptionalStentOutputs(parameterNode, axis_pts, inputCenterlineCurve, displayed_R, startRadius, stentLength)
                slicer.app.processEvents()
                lastDisplayTime = time.time()
                displayIntervalSec = max(minimumDisplayIntervalSec, 4.0 * (lastDisplayTime - displayStartTime))

            reportPendingSteps()
            elapsed = time.time() - t0
            logging.info(f"Deployment complete: {iteration} steps in {elapsed:.2f} s")

            # Final update (covers the case where the loop exited on the first check)
            vtk_io.sync_polydata(ctx.surface_pd, ctx.data, "surface")
            vtk_io.sync_polydata(ctx.centerline_pd, ctx.data, "centerline")
            with slicer.util.RenderBlocker():
                self._setModelNodePolyData(
                    outputSurfaceNode,
                    self._outputPolyData(ctx.surface_pd, ctx.data["points"]["surface"], ptCache[0][1], computeArrays,
                                         existingPolyDataMm=outputSurfaceNode.GetPolyData()))
                self._setModelNodePolyData(
                    outputCenterlineNode,
                    self._outputPolyData(ctx.centerline_pd, ctx.data["points"]["centerline"], ptCache[0][2], computeArrays,
                                         existingPolyDataMm=outputCenterlineNode.GetPolyData()))
                self._updateOptionalStentOutputs(parameterNode, axis_pts, inputCenterlineCurve, ptCache[-1][0], startRadius, stentLength)

            parameterNode.actualRadius = ptCache[-1][0] * self._cmToMm
            elapsedMs = startTime.msecsTo(qt.QDateTime.currentDateTimeUtc())
            logging.info(f"SDFStent completed in {elapsedMs / 1000.0:.2f} seconds")
            return outputSurfaceNode, outputCenterlineNode
        finally:
            if workDir:
                if shouldDeleteTemporaryFiles:
                    shutil.rmtree(workDir, ignore_errors=True)
                else:
                    logging.info(f"Preserved temporary files in: {workDir}")
                    if processMessageCallback:
                        processMessageCallback(f"Preserved temporary files in: {workDir}", False)


    @staticmethod
    def runsAsJob() -> bool:
        """Whether the deployment runs in a worker of the page, which is how a browser runs it.

        A web page (SlicerWeb, where Slicer runs through Pyodide) cannot start a process, but it can
        start a worker with a Python of its own and the same packages, so the same worker script
        runs there and the page keeps drawing while it does.
        """
        if SDFStentLogic._slicerwebMissing:
            return False
        try:
            from slicerweb import jobs
        except ImportError:
            # Remembered, because Python does not remember it: an import that fails searches
            # every folder on the path again the next time, about 5 ms on a desktop. That is asked
            # twice per deployment, and a deployment on a GPU takes about a hundred.
            SDFStentLogic._slicerwebMissing = True
            return False
        return jobs.available()

    # Whether "import slicerweb" has failed in this session, which it does everywhere but in a browser
    _slicerwebMissing = False

    def _processAsJob(self, *, inputSurfacePolyDataMm, inputCenterlinePolyDataMm, inputCenterlineCurveNode,
                      params, startRadius, stentLength, outputSurfaceModel, outputCenterlineModel,
                      preserveTemporaryFiles, processMessageCallback, onFinished) -> None:
        """Start the deployment in a worker of the page and return at once.

        Nothing waits for it: the page would stop drawing if it did. *onFinished* is called with
        None when the deployed models are in the scene, or with the error the run ended in.
        """
        from slicerweb import jobs

        workDir = tempfile.mkdtemp(prefix="SDFStent_")
        workDirPath = pathlib.Path(workDir)
        self._writeWorkerInputs(workDirPath, inputSurfacePolyDataMm, inputCenterlinePolyDataMm, params)
        inputNames = ("surface_input.vtp", "centerline_input.vtp", "params.json")
        outputNames = ("surface_output.vtp", "centerline_output.vtp", "stent_axis.json", "result.json")
        files = {str(workDirPath / name): (workDirPath / name).read_bytes() for name in inputNames}

        # The worker runs the script that a subprocess would run, with the same command line, and
        # what it prints arrives line by line as it does from a process.
        code = (
            "import runpy, sys\n"
            "import slicerweb_job as job\n"
            "class _Out:\n"
            "    def write(self, text):\n"
            "        for line in text.splitlines():\n"
            "            if line:\n"
            "                job.log('INFO', line)\n"
            "        return len(text)\n"
            "    def flush(self):\n"
            "        pass\n"
            "sys.argv = list(argv)\n"
            "sys.stdout = sys.stderr = _Out()\n"
            "try:\n"
            "    runpy.run_path(argv[0], run_name='__main__')\n"
            "except SystemExit as exit:\n"
            "    result = int(exit.code or 0)\n"
            "else:\n"
            "    result = 0\n"
        )

        def finished(error):
            self._runningJob = False
            if preserveTemporaryFiles:
                logging.info(f"Preserved temporary files in: {workDir}")
            else:
                shutil.rmtree(workDir, ignore_errors=True)
            onFinished(error)

        def done(result, returnedFiles):
            error = None
            try:
                # A run in a worker brings its files back rather than leaving them on a disk of its own
                for path, data in (returnedFiles or {}).items():
                    with open(path, "wb") as handle:
                        handle.write(data)
                if self._cancelRequested:
                    raise SDFStentCancelledError("Deployment cancelled by user")
                self._readWorkerOutputs(
                    workDirPath, inputCenterlineCurveNode=inputCenterlineCurveNode,
                    startRadius=startRadius, stentLength=stentLength,
                    outputSurfaceModel=outputSurfaceModel, outputCenterlineModel=outputCenterlineModel,
                    exitDescription=f"ended with code {result}")
            except Exception as raised:
                error = raised
            finished(error)

        def failed(message):
            if self._cancelRequested:
                finished(SDFStentCancelledError("Deployment cancelled by user"))
            else:
                finished(RuntimeError(str(message)))

        def log(level, message):
            if processMessageCallback:
                processMessageCallback(str(message), False)

        self._runningJob = True
        jobs.run(code,
                 globals={"argv": [self.workerScriptPath(), workDir]},
                 files=files,
                 outputs=[str(workDirPath / name) for name in outputNames],
                 onDone=done, onFailed=failed, onLog=log,
                 # svMorph finds the points in contact with a KD-tree, which is SciPy's
                 packages=["scipy"])

    @staticmethod
    def workerScriptPath() -> str:
        """The deployment script that runs outside this process: in a subprocess, or in a worker of the page."""
        return os.path.join(os.path.dirname(__file__), "Resources", "Scripts", "SDFStent_worker.py")

    @staticmethod
    def _workerParameters(*, targetRadius, startRadius, stentLength, flareParameters,
                          flattenedCapHeightFraction, computeBackend, startPointId,
                          verboseLogging, enableSnapshots, computeOutputModelArrays, saveStep) -> dict:
        """What the worker is asked to do, as it is written to params.json.

        The backend goes in under the worker's name for it, not the panel's: the worker knows
        nothing of this module."""
        return {
            "targetRadius": targetRadius,
            "startRadius": startRadius,
            "stentLength": stentLength,
            # [flare radius, flare length] in mm at each end of the centerline, None where there is none
            "flareAtCenterlineStart": list(flareParameters["start"]) if flareParameters and flareParameters["start"] else None,
            "flareAtCenterlineEnd": list(flareParameters["end"]) if flareParameters and flareParameters["end"] else None,
            "flattenedCapHeightFraction": flattenedCapHeightFraction,
            "backend": SVMORPH_BACKENDS[computeBackend],
            "startPointId": startPointId,
            "verboseLogging": verboseLogging,
            "enableSnapshots": enableSnapshots,
            "computeOutputModelArrays": computeOutputModelArrays,
            "saveStep": saveStep,
        }

    @staticmethod
    def _writeWorkerInputs(workDirPath, inputSurfacePolyDataMm, inputCenterlinePolyDataMm, params) -> None:
        """Write what the worker reads from its working directory: the two meshes and the parameters."""
        import json

        surfaceWriter = vtk.vtkXMLPolyDataWriter()
        surfaceWriter.SetFileName(str(workDirPath / "surface_input.vtp"))
        surfaceWriter.SetInputData(inputSurfacePolyDataMm)
        surfaceWriter.Write()

        centerlineWriter = vtk.vtkXMLPolyDataWriter()
        centerlineWriter.SetFileName(str(workDirPath / "centerline_input.vtp"))
        centerlineWriter.SetInputData(inputCenterlinePolyDataMm)
        centerlineWriter.Write()

        with open(workDirPath / "params.json", "w") as parametersFile:
            json.dump(params, parametersFile)

    def _readWorkerOutputs(self, workDirPath, *, inputCenterlineCurveNode, startRadius, stentLength,
                           outputSurfaceModel, outputCenterlineModel, exitDescription: str) -> None:
        """Put what the worker left in its working directory into the scene.

        :raises RuntimeError: if the worker reported a failure, or ended without a result at all -
          which is what a run that died on its input leaves behind.
        """
        import json

        resultPath = workDirPath / "result.json"
        if not resultPath.exists():
            raise RuntimeError(f"Worker {exitDescription} and produced no result file")
        with open(resultPath) as resultFile:
            result = json.load(resultFile)
        if not result.get("success"):
            raise RuntimeError(f"Worker failed: {result.get('error', 'unknown error')}")
        self.getParameterNode().actualRadius = float(result.get("actualRadius", 0.0))

        surfaceReader = vtk.vtkXMLPolyDataReader()
        surfaceReader.SetFileName(str(workDirPath / "surface_output.vtp"))
        surfaceReader.Update()

        centerlineReader = vtk.vtkXMLPolyDataReader()
        centerlineReader.SetFileName(str(workDirPath / "centerline_output.vtp"))
        centerlineReader.Update()

        self._setDisplayedPolyData(outputSurfaceModel, surfaceReader.GetOutput(), defaultOpacity=0.5, defaultColor=(1.0, 0.5, 0.0))
        self._setDisplayedPolyData(outputCenterlineModel, centerlineReader.GetOutput())

        stentAxisPath = workDirPath / "stent_axis.json"
        if stentAxisPath.exists():
            with open(stentAxisPath) as axisFile:
                axisPointsCm = json.load(axisFile)
            self._updateOptionalStentOutputs(self.getParameterNode(), axisPointsCm, inputCenterlineCurveNode,
                                             float(result.get("actualRadius", 0.0)) * self._mmToCm,
                                             startRadius, stentLength)

    def _useExternalPythonEnv(self) -> bool:
        # jax is not available in on Apple Silicon in x86_64 executables (using Rosetta2 translation).
        # Therefore, for these cases we need to use an external Python environment for the computations.
        import sys
        if sys.platform != "darwin":
            return False
        import subprocess
        result = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True)
        return result.stdout.strip() == "1"

    def _getMacOSExternalPythonPath(self, processMessageCallback=None) -> str:
        import subprocess
        envDir = pathlib.Path.home() / ".SlicerSimVascularPythonEnv"
        pythonExe = envDir / "bin" / "python3"

        if pythonExe.exists():
            test = subprocess.run(
                ["arch", "-arm64", str(pythonExe), "-c", "pass"],
                capture_output=True, env=slicer.util.startupEnvironment(),
            )
            if test.returncode != 0:
                msg = "Removing x86 Python environment and recreating with ARM Python..."
                logging.info(msg)
                if processMessageCallback:
                    processMessageCallback(msg, False)
                shutil.rmtree(str(envDir), ignore_errors=True)

        if not pythonExe.exists():
            msg = f"Creating ARM Python environment at {envDir}..."
            logging.info(msg)
            if processMessageCallback:
                processMessageCallback(msg, False)
            result = subprocess.run(
                ["arch", "-arm64", "/usr/bin/python3", "-m", "venv", str(envDir)],
                capture_output=True, text=True, env=slicer.util.startupEnvironment(),
            )
            if result.returncode != 0:
                raise RuntimeError(
                    f"Failed to create ARM Python virtual environment at {envDir}.\n{result.stderr}\n"
                    "Make sure /usr/bin/python3 supports ARM (install Xcode Command Line Tools)."
                )
            logging.info(f"ARM Python environment created at {envDir}")
        return str(pythonExe)

    def _ensureExternalDependencies(self, pythonCmd: list, env: dict, processMessageCallback,
                                    svmorphBackend: str = "auto") -> None:
        import subprocess
        # (feature check statement, pip requirement). Slicer's packaging helpers are not to be
        # had in that environment, so what svmorph 0.2.0 brought is looked for by name; pip then
        # replaces an older svmorph on its own.
        required = [
            ("from svmorph.core.backend import set_backend", SVMORPH_PIP_SPEC),
        ]
        if self.svmorphBackendOf(svmorphBackend) == "warp":
            # svmorph brings JAX along but not Warp, which is there only for those who ask for it
            required.append(("import warp", SVMORPH_WARP_PIP_SPEC))
        for checkStatement, pipRequirement in required:
            check = subprocess.run(
                pythonCmd + ["-c", checkStatement],
                capture_output=True, text=True, env=env,
            )
            if check.returncode == 0:
                continue
            msg = f"Installing {pipRequirement} in external Python environment..."
            logging.info(msg)
            if processMessageCallback:
                processMessageCallback(msg, False)
            proc = subprocess.Popen(
                pythonCmd + ["-m", "pip", "install", pipRequirement],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
            for line in proc.stdout:
                line = line.rstrip()
                if line and processMessageCallback:
                    processMessageCallback(line, False)
                slicer.app.processEvents()
            proc.wait()
            if proc.returncode != 0:
                raise RuntimeError(f"Failed to install '{pipRequirement}' in the external Python environment.")
            verify = subprocess.run(
                pythonCmd + ["-c", checkStatement],
                capture_output=True, text=True, env=env,
            )
            if verify.returncode != 0:
                raise RuntimeError(f"Failed to verify '{pipRequirement}' in the external Python environment.")
            logging.info(f"Successfully installed {pipRequirement}.")
            if processMessageCallback:
                processMessageCallback(f"Successfully installed {pipRequirement}.", False)

    def _processWithExternalPython(
        self,
        pythonCmd: list,
        inputSurfacePolyDataMm: vtk.vtkPolyData,
        inputCenterlinePolyDataMm: vtk.vtkPolyData,
        inputCenterlineCurveNode: vtkMRMLNode,
        startPointId: int,
        targetRadius: float,
        startRadius: float,
        stentLength: float,
        flareParameters: dict | None,
        flattenedCapHeightFraction: float,
        computeBackend: str,
        enableSnapshots: bool,
        verboseLogging: bool,
        computeOutputModelArrays: bool,
        saveStep: float,
        preserveTemporaryFiles: bool,
        outputSurfaceModel: vtkMRMLModelNode,
        outputCenterlineModel: vtkMRMLModelNode,
        processMessageCallback=None,
    ) -> tuple[vtkMRMLModelNode, vtkMRMLModelNode]:
        import json
        import subprocess

        workDir = tempfile.mkdtemp(prefix="SDFStent_")
        # Snapshots are written into the temporary folder, so deleting it would discard them unseen
        shouldDeleteTemporaryFiles = not (preserveTemporaryFiles or enableSnapshots)
        try:
            workDirPath = pathlib.Path(workDir)
            params = self._workerParameters(
                targetRadius=targetRadius, startRadius=startRadius, stentLength=stentLength,
                flareParameters=flareParameters, flattenedCapHeightFraction=flattenedCapHeightFraction,
                computeBackend=computeBackend,
                startPointId=startPointId, verboseLogging=verboseLogging, enableSnapshots=enableSnapshots,
                computeOutputModelArrays=computeOutputModelArrays, saveStep=saveStep)
            self._writeWorkerInputs(workDirPath, inputSurfacePolyDataMm, inputCenterlinePolyDataMm, params)

            env = slicer.util.startupEnvironment()
            self._ensureExternalDependencies(pythonCmd, env, processMessageCallback, params["backend"])

            if processMessageCallback:
                processMessageCallback("Launching ARM Python worker...", False)
            proc = subprocess.Popen(
                pythonCmd + [self.workerScriptPath(), workDir],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )

            for line in proc.stdout:
                line = line.rstrip()
                if self._cancelRequested:
                    proc.terminate()
                    proc.wait()
                    raise SDFStentCancelledError("Deployment cancelled by user")
                if line and processMessageCallback:
                    processMessageCallback(line, False)
                slicer.app.processEvents()

            proc.wait()

            if self._cancelRequested:
                raise SDFStentCancelledError("Deployment cancelled by user")

            self._readWorkerOutputs(
                workDirPath, inputCenterlineCurveNode=inputCenterlineCurveNode,
                startRadius=startRadius, stentLength=stentLength,
                outputSurfaceModel=outputSurfaceModel, outputCenterlineModel=outputCenterlineModel,
                exitDescription=f"exited with code {proc.returncode}")
            return outputSurfaceModel, outputCenterlineModel
        finally:
            if shouldDeleteTemporaryFiles:
                shutil.rmtree(workDir, ignore_errors=True)
            else:
                logging.info(f"Preserved temporary files in: {workDir}")
                if processMessageCallback:
                    processMessageCallback(f"Preserved temporary files in: {workDir}", False)


class SDFStentTest(ScriptedLoadableModuleTest):
    def setUp(self):
        slicer.mrmlScene.Clear()
        # Sample data is registered on startupCompleted, which is not emitted if the module is loaded after startup
        registerSampleData()

    def runTest(self):
        self.setUp()
        self.test_SDFStent_stentTransformFlattenedCaps()
        self.setUp()
        self.test_SDFStent_deployVessel01()
        self.setUp()
        self.test_SDFStent_centerlineModelWithReversedPointIds()
        self.setUp()
        self.test_SDFStent_flaredEnds()
        self.setUp()
        self.test_SDFStent_deployVessel01Flared()
        self.setUp()
        self.test_SDFStent_backends()

    def test_SDFStent_stentTransformFlattenedCaps(self):
        """The stent transform must expand the straight stent fully to the deployed radius all
        the way to the stent ends, even when a low end cap height fraction makes the radial
        falloff at the ends much shorter than the default B-spline grid spacing (the grid is
        refined and the falloff delayed by a guard band so the spline cannot sag below full
        expansion within the stent)."""
        import numpy as np

        logic = SDFStentLogic()
        centerlineNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsCurveNode", "TestCenterline")
        centerlineNode.SetCurveTypeToLinear()
        for z in np.linspace(-60.0, 60.0, 25):
            centerlineNode.AddControlPointWorld(0.0, 0.0, float(z))

        stentLengthMm = 45.0
        startRadiusMm = 3.0
        deployedRadiusMm = 9.0
        axisHalfLengthMm = 20.0  # deployed (foreshortened) stent axis half length
        transformNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTransformNode", "TestStentTransform")
        logic._updateStentTransformNode(transformNode, centerlineNode,
                                        [0.0, 0.0, -axisHalfLengthMm], [0.0, 0.0, axisHalfLengthMm],
                                        deployedRadiusMm, startRadiusMm, stentLengthMm,
                                        radiusProfile=None, capHeightFraction=0.1)
        stentTransform = transformNode.GetTransformToParent()

        def warpedRadius(zModel):
            # The centerline is a straight line along z through the origin, so the deployed
            # radius of a warped stent surface point is its distance from the z axis
            transformed = np.array(stentTransform.TransformPoint([startRadiusMm, 0.0, zModel]))
            return np.linalg.norm(transformed[:2])

        # Full expansion everywhere within the stent, including at the very ends
        for zModel in (-0.5 * stentLengthMm, -0.45 * stentLengthMm, 0.0, 0.45 * stentLengthMm, 0.5 * stentLengthMm):
            self.assertAlmostEqual(warpedRadius(zModel), deployedRadiusMm, delta=0.5)
        # No radial expansion well beyond the stent ends
        for zModel in (-0.5 * stentLengthMm - 12.0, 0.5 * stentLengthMm + 12.0):
            self.assertAlmostEqual(warpedRadius(zModel), startRadiusMm, delta=0.5)

        self.delayDisplay("SDFStent transform flattened caps test passed")

    def test_SDFStent_deployVessel01(self):
        import numpy as np
        from vtk.util.numpy_support import vtk_to_numpy

        SDFStentLogic().ensureSvmorph(logCallback=self.delayDisplay)

        self.delayDisplay("Loading Vessel01 sample data")
        import SampleData
        loadedNodes = SampleData.SampleDataLogic().downloadSamples("Vessel01")
        segmentationNode = next(node for node in loadedNodes if node.IsA("vtkMRMLSegmentationNode"))
        centerlineNode = next(node for node in loadedNodes if node.IsA("vtkMRMLMarkupsCurveNode"))
        self.assertGreater(segmentationNode.GetSegmentation().GetNumberOfSegments(), 0)
        segmentId = segmentationNode.GetSegmentation().GetNthSegmentID(0)
        segmentationNode.GetDisplayNode().SetOpacity3D(0.5)

        logic = SDFStentLogic()
        parameterNode = logic.getParameterNode()
        parameterNode.inputVesselSegmentation = segmentationNode
        parameterNode.inputVesselSegmentId = segmentId
        parameterNode.inputCenterlineCurve = centerlineNode

        # Use the current center point if one is already placed; otherwise place one in the
        # straight vessel section
        curvePoints = slicer.util.arrayFromMarkupsCurvePoints(centerlineNode, world=True)
        self.assertGreater(len(curvePoints), 2)
        centerPointNode = parameterNode.centerPointMarkup
        if (not centerPointNode) or (centerPointNode.GetScene() is None):
            centerPointNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode", "CenterPoint")
            parameterNode.centerPointMarkup = centerPointNode
        if centerPointNode.GetNumberOfControlPoints() == 0:
            centerPointNode.AddControlPointWorld(-32.3214, -54.5704, 113.5213)
        centerPosition = [0.0, 0.0, 0.0]
        centerPointNode.GetNthControlPointPositionWorld(0, centerPosition)
        centerPosition = np.array(centerPosition)

        inputSurfacePolyData = logic._getSegmentClosedSurfacePolyData(segmentationNode, segmentId)
        inputSurfacePoints = vtk_to_numpy(inputSurfacePolyData.GetPoints().GetData())
        inputRadiusAtCenter = np.min(np.linalg.norm(inputSurfacePoints - centerPosition, axis=1))

        parameterNode.outputStentTransform = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTransformNode", "StentTransform")
        parameterNode.outputStraightStentModel = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "StraightStent")

        # The target radius must exceed the local vessel radius so that the deployment visibly expands the vessel
        parameterNode.startRadius = 3.0
        parameterNode.targetRadius = 9.0
        parameterNode.stentLength = 45.0
        parameterNode.computeOutputModelArrays = True
        targetRadius = parameterNode.targetRadius
        self.assertLess(inputRadiusAtCenter, targetRadius)

        self.delayDisplay("Deploying stent")
        outputSurfaceNode, outputCenterlineNode = logic.process(background=False)

        # Output surface and centerline are valid meshes with the same topology as the input
        outputSurfacePolyData = outputSurfaceNode.GetPolyData()
        outputCenterlinePolyData = outputCenterlineNode.GetPolyData()
        self.assertEqual(outputSurfacePolyData.GetNumberOfPoints(), inputSurfacePolyData.GetNumberOfPoints())
        self.assertEqual(outputSurfacePolyData.GetNumberOfCells(), inputSurfacePolyData.GetNumberOfCells())
        self.assertGreater(outputCenterlinePolyData.GetNumberOfPoints(), 2)

        # Reported deployed radius reached the target
        self.assertAlmostEqual(logic.getParameterNode().actualRadius, targetRadius, delta=0.5)

        # The vessel wall around the center point expanded to the target radius
        outputSurfacePoints = vtk_to_numpy(outputSurfacePolyData.GetPoints().GetData())
        outputCenterlinePoints = vtk_to_numpy(outputCenterlinePolyData.GetPoints().GetData())
        deployedCenterPosition = outputCenterlinePoints[np.argmin(np.linalg.norm(outputCenterlinePoints - centerPosition, axis=1))]
        outputRadiusAtCenter = np.min(np.linalg.norm(outputSurfacePoints - deployedCenterPosition, axis=1))
        self.assertGreater(outputRadiusAtCenter, inputRadiusAtCenter + 1.0)
        self.assertAlmostEqual(outputRadiusAtCenter, targetRadius, delta=1.0)

        # Surface far away from the stented region (beyond the stent, its end caps, and the
        # deformation influence region) must remain unchanged
        surfaceDisplacements = np.linalg.norm(outputSurfacePoints - inputSurfacePoints, axis=1)
        farFromStentMask = np.linalg.norm(inputSurfacePoints - centerPosition, axis=1) > 0.5 * parameterNode.stentLength + 20.0
        self.assertLess(np.max(surfaceDisplacements[farFromStentMask]), 0.1)

        # Displacement point data arrays must point from the deployed positions back to the original positions
        surfaceDisplacementArray = outputSurfacePolyData.GetPointData().GetArray("Displacement")
        self.assertIsNotNone(surfaceDisplacementArray)
        self.assertEqual(surfaceDisplacementArray.GetNumberOfComponents(), 3)
        self.assertEqual(surfaceDisplacementArray.GetNumberOfTuples(), outputSurfacePolyData.GetNumberOfPoints())
        np.testing.assert_allclose(vtk_to_numpy(surfaceDisplacementArray), inputSurfacePoints - outputSurfacePoints, atol=0.01)
        centerlineDisplacementArray = outputCenterlinePolyData.GetPointData().GetArray("Displacement")
        self.assertIsNotNone(centerlineDisplacementArray)
        self.assertEqual(centerlineDisplacementArray.GetNumberOfComponents(), 3)
        self.assertEqual(centerlineDisplacementArray.GetNumberOfTuples(), outputCenterlinePolyData.GetNumberOfPoints())

        # Principal strain cell data: expansion inside the stented region, no strain far from it
        principalStrainMax = vtk_to_numpy(outputSurfacePolyData.GetCellData().GetArray("PrincipalStrainMax"))
        self.assertEqual(len(principalStrainMax), outputSurfacePolyData.GetNumberOfCells())
        self.assertIsNotNone(outputSurfacePolyData.GetCellData().GetArray("PrincipalStrainMin"))
        self.assertIsNotNone(outputSurfacePolyData.GetCellData().GetArray("AreaStrain"))
        surfaceTriangles = vtk_to_numpy(outputSurfacePolyData.GetPolys().GetConnectivityArray()).reshape(-1, 3)
        cellDistancesFromCenter = np.linalg.norm(inputSurfacePoints[surfaceTriangles].mean(axis=1) - centerPosition, axis=1)
        self.assertGreater(np.mean(principalStrainMax[cellDistancesFromCenter < 10.0]), 0.1)
        self.assertLess(np.max(np.abs(principalStrainMax[cellDistancesFromCenter > 0.5 * parameterNode.stentLength + 20.0])), 0.02)

        # Straight stent model: cylinder with start radius and stent length, centered at the origin, long axis along Z
        straightStentPolyData = parameterNode.outputStraightStentModel.GetPolyData()
        straightStentPoints = vtk_to_numpy(straightStentPolyData.GetPoints().GetData())
        np.testing.assert_allclose(np.linalg.norm(straightStentPoints[:, :2], axis=1), parameterNode.startRadius, atol=0.01)
        self.assertAlmostEqual(np.min(straightStentPoints[:, 2]), -0.5 * parameterNode.stentLength, delta=0.01)
        self.assertAlmostEqual(np.max(straightStentPoints[:, 2]), 0.5 * parameterNode.stentLength, delta=0.01)

        # Stent transform: must move the model center onto the centerline, close to where the center
        # point (which may have been placed off the centerline) is snapped to the centerline
        stentTransform = parameterNode.outputStentTransform.GetTransformToParent()
        transformedCenter = np.array(stentTransform.TransformPoint([0.0, 0.0, 0.0]))
        self.assertLess(np.min(np.linalg.norm(curvePoints - transformedCenter, axis=1)), 1.5)
        nearestCurvePointToCenter = curvePoints[np.argmin(np.linalg.norm(curvePoints - centerPosition, axis=1))]
        self.assertLess(np.linalg.norm(transformedCenter - nearestCurvePointToCenter), 0.1 * parameterNode.stentLength + 2.0)
        warpedRadii = [np.min(np.linalg.norm(curvePoints - np.array(stentTransform.TransformPoint(p)), axis=1))
                       for p in straightStentPoints[::20]]
        np.testing.assert_allclose(warpedRadii, targetRadius, atol=1.5)

        # Beyond the stent length the transform must follow the centerline without radial expansion
        for zBeyondStent in (-0.5 * parameterNode.stentLength - 12.0, 0.5 * parameterNode.stentLength + 12.0):
            transformedBeyond = np.array(stentTransform.TransformPoint([parameterNode.startRadius, 0.0, zBeyondStent]))
            distanceToCenterline = np.min(np.linalg.norm(curvePoints - transformedBeyond, axis=1))
            self.assertLess(abs(distanceToCenterline - parameterNode.startRadius), 1.5)

        # Apply the stent transform to a realistic stent mesh (derived from Open Stent Design)
        self.delayDisplay("Loading Stent_30x476 sample stent mesh")
        stentMeshNode = SampleData.SampleDataLogic().downloadSamples("Stent_30x476")[0]
        stentMeshNode.SetAndObserveTransformNodeID(parameterNode.outputStentTransform.GetID())
        stentMeshPoints = vtk_to_numpy(stentMeshNode.GetPolyData().GetPoints().GetData())
        self.assertGreater(len(stentMeshPoints), 1000)
        # points well inside the stented section must be expanded by the target/start radius ratio
        insideStentPoints = stentMeshPoints[np.abs(stentMeshPoints[:, 2]) < 0.5 * parameterNode.stentLength - 5.0][::200]
        expectedStentRadii = np.linalg.norm(insideStentPoints[:, :2], axis=1) * targetRadius / parameterNode.startRadius
        warpedStentRadii = np.array([np.min(np.linalg.norm(curvePoints - np.array(stentTransform.TransformPoint(p)), axis=1))
                                     for p in insideStentPoints])
        np.testing.assert_allclose(warpedStentRadii, expectedStentRadii, atol=1.5)

        # Show the realistic stent mesh instead of the straight stent template
        parameterNode.outputStraightStentModel.GetDisplayNode().SetVisibility(False)

        # The stent transform must be savable to file (requires ITK-convertible transform components)
        transformFilePath = os.path.join(slicer.app.temporaryPath, "SDFStentTest_StentTransform.h5")
        self.assertTrue(slicer.util.saveNode(parameterNode.outputStentTransform, transformFilePath))
        os.remove(transformFilePath)

        self.delayDisplay("SDFStent Vessel01 deployment test passed")

    def test_SDFStent_centerlineModelWithReversedPointIds(self):
        """Extract Centerline's centerline model lists its point ids from last to first. The stent
        must still be centred on the center point; it used to land a stent length away from it."""
        import numpy as np
        from vtk.util.numpy_support import vtk_to_numpy

        SDFStentLogic().ensureSvmorph(logCallback=self.delayDisplay)

        import SampleData
        loadedNodes = SampleData.SampleDataLogic().downloadSamples("Vessel01")
        segmentationNode = next(node for node in loadedNodes if node.IsA("vtkMRMLSegmentationNode"))
        curveNode = next(node for node in loadedNodes if node.IsA("vtkMRMLMarkupsCurveNode"))
        segmentId = segmentationNode.GetSegmentation().GetNthSegmentID(0)

        # Same line as the curve, with the points stored last to first and the cell reading n-1 .. 0
        curvePoints = slicer.util.arrayFromMarkupsCurvePoints(curveNode, world=True)
        reversedPoints = vtk.vtkPoints()
        for point in curvePoints[::-1]:
            reversedPoints.InsertNextPoint(*point)
        polyLine = vtk.vtkCellArray()
        polyLine.InsertNextCell(len(curvePoints))
        for index in range(len(curvePoints)):
            polyLine.InsertCellPoint(len(curvePoints) - 1 - index)
        centerlinePolyData = vtk.vtkPolyData()
        centerlinePolyData.SetPoints(reversedPoints)
        centerlinePolyData.SetLines(polyLine)
        centerlineModelNode = slicer.modules.models.logic().AddModel(centerlinePolyData)

        logic = SDFStentLogic()
        parameterNode = logic.getParameterNode()
        parameterNode.inputVesselSegmentation = segmentationNode
        parameterNode.inputVesselSegmentId = segmentId
        parameterNode.inputCenterlineCurve = centerlineModelNode
        centerPosition = np.array([-32.3214, -54.5704, 113.5213])
        centerPointNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode", "CenterPoint")
        centerPointNode.AddControlPointWorld(*centerPosition)
        parameterNode.centerPointMarkup = centerPointNode
        parameterNode.startRadius = 3.0
        parameterNode.targetRadius = 9.0
        parameterNode.stentLength = 45.0

        inputSurfacePolyData = logic._getSegmentClosedSurfacePolyData(segmentationNode, segmentId)
        inputSurfacePoints = vtk_to_numpy(inputSurfacePolyData.GetPoints().GetData()).copy()
        self.delayDisplay("Deploying stent on a centerline model with reversed point ids")
        outputSurfaceNode, unusedOutputCenterlineNode = logic.process(background=False)
        outputSurfacePoints = vtk_to_numpy(outputSurfaceNode.GetPolyData().GetPoints().GetData())
        displacements = np.linalg.norm(outputSurfacePoints - inputSurfacePoints, axis=1)
        nearCenter = np.linalg.norm(inputSurfacePoints - centerPosition, axis=1) < 10.0
        self.assertGreater(np.mean(displacements[nearCenter]), 1.0)
        movedCentroid = inputSurfacePoints[displacements > 0.5].mean(axis=0)
        self.assertLess(np.linalg.norm(movedCentroid - centerPosition), 0.25 * parameterNode.stentLength)

        self.delayDisplay("SDFStent reversed centerline model test passed")

    def test_SDFStent_flaredEnds(self):
        """Each choice of flared end must flare the stent ends it names and no other, each with
        the radius and the length that belong to it. The module computes this profile itself,
        for the stent transform and for a deployment in its own process, and the worker script
        computes it with svmorph: two flares that are alike must be svmorph's own "both"."""
        import numpy as np

        logic = SDFStentLogic()
        logic.ensureSvmorph(logCallback=self.delayDisplay)
        from svmorph.core import geometry

        parameterNode = logic.getParameterNode()
        parameterNode.targetRadius = 10.0
        parameterNode.flareRadius = 15.0
        parameterNode.flareLength = 8.0
        parameterNode.endFlareRadius = 12.0
        parameterNode.endFlareLength = 5.0
        # A stent axis as it is resampled: from the centerline end side toward its start (cm)
        axisPointsCm = np.zeros((31, 3))
        axisPointsCm[:, 2] = np.linspace(3.0, 0.0, 31)

        # (radius fraction at the centerline start, at the centerline end)
        expectedFractions = {
            "None": None,
            "Symmetric": (1.5, 1.5),
            "Centerline start": (1.5, 1.0),
            "Centerline end": (1.0, 1.5),
            "Centerline start and end": (1.5, 1.2),
        }
        self.assertEqual(list(expectedFractions), FLARED_END_CHOICES)
        for flaredEnd, expected in expectedFractions.items():
            parameterNode.flaredEnd = flaredEnd
            fractions = logic._radiusProfileFractions(
                axisPointsCm, logic._flareParametersFromNode(parameterNode), parameterNode.targetRadius)
            if expected is None:
                self.assertIsNone(fractions)
                continue
            self.assertAlmostEqual(fractions[-1], expected[0], msg=flaredEnd)
            self.assertAlmostEqual(fractions[0], expected[1], msg=flaredEnd)
            self.assertAlmostEqual(fractions[15], 1.0, msg=flaredEnd)  # the stent body is left as it is
            if flaredEnd == "Symmetric":
                np.testing.assert_allclose(
                    fractions, geometry.flared_stent_radius_profile(axisPointsCm, 1.0, 1.5, 0.8, flare_end="both"))

        self.delayDisplay("SDFStent flared ends test passed")

    def test_SDFStent_deployVessel01Flared(self):
        """Deploy a stent with a flared (trumpet shaped) end and verify that the vessel is
        expanded beyond the target radius at the flared end only."""
        import numpy as np
        from vtk.util.numpy_support import vtk_to_numpy

        SDFStentLogic().ensureSvmorph(logCallback=self.delayDisplay)

        self.delayDisplay("Loading Vessel01 sample data")
        import SampleData
        loadedNodes = SampleData.SampleDataLogic().downloadSamples("Vessel01")
        segmentationNode = next(node for node in loadedNodes if node.IsA("vtkMRMLSegmentationNode"))
        centerlineNode = next(node for node in loadedNodes if node.IsA("vtkMRMLMarkupsCurveNode"))
        segmentId = segmentationNode.GetSegmentation().GetNthSegmentID(0)
        segmentationNode.GetDisplayNode().SetOpacity3D(0.5)

        logic = SDFStentLogic()
        parameterNode = logic.getParameterNode()
        parameterNode.inputVesselSegmentation = segmentationNode
        parameterNode.inputVesselSegmentId = segmentId
        parameterNode.inputCenterlineCurve = centerlineNode
        centerPointNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode", "CenterPoint")
        centerPointNode.AddControlPointWorld(-32.3214, -54.5704, 113.5213)
        parameterNode.centerPointMarkup = centerPointNode

        parameterNode.startRadius = 3.0
        parameterNode.targetRadius = 8.0
        parameterNode.stentLength = 40.0
        parameterNode.flaredEnd = "Centerline start"
        parameterNode.flareRadius = 12.0
        parameterNode.flareLength = 12.0

        self.delayDisplay("Deploying flared stent")
        outputSurfaceNode, unusedOutputCenterlineNode = logic.process(background=False)
        self.assertAlmostEqual(logic.getParameterNode().actualRadius, parameterNode.targetRadius, delta=0.5)

        if logic._deploymentState is None:
            self.delayDisplay("Deployment ran in an external process; skipping axis-based radius checks")
            return

        # The stent axis is resampled walking backward along the centerline, so the last axis
        # vertex is on the flared ("Centerline start") end.
        axisPointsMm = np.asarray(logic._deploymentState["axis_pts"], dtype=float) * 10.0
        outputSurfacePoints = vtk_to_numpy(outputSurfaceNode.GetPolyData().GetPoints().GetData())

        def deployedRadiusAt(axisIndex):
            # Smallest radial distance from the axis point to surface points within a thin slab
            # around the axis point's cross-section plane (the local deployed vessel radius)
            axisPoint = axisPointsMm[axisIndex]
            neighborIndex = axisIndex + 1 if axisIndex < len(axisPointsMm) - 1 else axisIndex - 1
            axisDirection = axisPointsMm[neighborIndex] - axisPoint
            axisDirection = axisDirection / np.linalg.norm(axisDirection)
            offsets = outputSurfacePoints - axisPoint
            axialDistances = offsets @ axisDirection
            slab = np.abs(axialDistances) < 1.0
            radialOffsets = offsets[slab] - np.outer(axialDistances[slab], axisDirection)
            return np.min(np.linalg.norm(radialOffsets, axis=1))

        # Radius in the middle of the stent must reach the target radius
        radiusAtMiddle = deployedRadiusAt(len(axisPointsMm) // 2)
        self.assertAlmostEqual(radiusAtMiddle, parameterNode.targetRadius, delta=1.0)

        # A few mm inside from the flared end (where the flare profile is ~10.5-11 mm) the
        # vessel must be expanded well beyond the target radius reached in the stent middle
        axisSpacingMm = np.linalg.norm(axisPointsMm[1] - axisPointsMm[0])
        insideOffset = max(int(round(4.0 / axisSpacingMm)), 1)
        radiusNearFlaredEnd = deployedRadiusAt(len(axisPointsMm) - 1 - insideOffset)
        self.assertGreater(radiusNearFlaredEnd, radiusAtMiddle + 1.2)
        self.assertGreater(radiusNearFlaredEnd, parameterNode.targetRadius + 0.8)

        self.delayDisplay("SDFStent flared deployment test passed")

    def test_SDFStent_backends(self):
        """The vessel must deploy to the same shape whichever library svmorph computes it with and
        on whichever device, and what was selected must be what ran. All of them compute in single
        precision except NumPy, so the shapes agree closely rather than exactly.

        Selecting a backend installs what it needs, so on a desktop every backend the installed
        svmorph has is required to work. In a browser JAX cannot be loaded, and Warp only where
        SlicerWeb stands in for it and WebGPU reaches a GPU: there the two may be refused, and are
        required to say so rather than be computed with another.

        A backend the installed svmorph does not list, which NumPy is in svmorph 0.2.0, must
        deploy all the same, with svmorph's own choice, and say that the selection was not used.

        A choice that names a device, which "Warp (CPU)" does, must report that it ran there. That
        is all a computer with no GPU can be asked: there "Warp" and "Warp (CPU)" are the same
        computation."""
        import sys
        import numpy as np
        from vtk.util.numpy_support import vtk_to_numpy

        SDFStentLogic().ensureSvmorph(logCallback=self.delayDisplay)

        self.delayDisplay("Loading Vessel01 sample data")
        import SampleData
        loadedNodes = SampleData.SampleDataLogic().downloadSamples("Vessel01")
        segmentationNode = next(node for node in loadedNodes if node.IsA("vtkMRMLSegmentationNode"))
        centerlineNode = next(node for node in loadedNodes if node.IsA("vtkMRMLMarkupsCurveNode"))

        logic = SDFStentLogic()
        parameterNode = logic.getParameterNode()
        parameterNode.inputVesselSegmentation = segmentationNode
        parameterNode.inputVesselSegmentId = segmentationNode.GetSegmentation().GetNthSegmentID(0)
        parameterNode.inputCenterlineCurve = centerlineNode
        centerPointNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode", "CenterPoint")
        centerPointNode.AddControlPointWorld(-32.3214, -54.5704, 113.5213)
        parameterNode.centerPointMarkup = centerPointNode
        # The target radius must exceed the local vessel radius by enough that the wall is pushed
        # out through many steps: agreement after one step would say little about the last
        parameterNode.startRadius = 3.0
        parameterNode.targetRadius = 9.0
        parameterNode.stentLength = 30.0

        inBrowser = sys.platform == "emscripten"
        from svmorph.core import backend as backendModule
        offeredBackends = backendModule.BACKENDS
        # What the panel lists is read out of svmorph's source, so that opening it need not import
        # svmorph: that reading must agree with svmorph itself
        self.assertEqual(SDFStentLogic._svmorphBackendNamesFromSource(), tuple(offeredBackends))
        self.assertEqual(SDFStentLogic.svmorphBackendNames(), tuple(offeredBackends))
        # Every choice the panel offers is one the worker script knows how to take apart
        workerScript = SDFStentLogic._workerScript()
        self.assertEqual(set(SVMORPH_BACKENDS.values()), set(workerScript.BACKEND_CHOICES))
        deployedPoints = {}
        messages = []
        previousBackend = "none yet"
        for backendName, backendChoice in SVMORPH_BACKENDS.items():
            svmorphBackend, requestedDevice = workerScript.BACKEND_CHOICES[backendChoice]
            self.assertEqual(SDFStentLogic.svmorphBackendOf(backendChoice), svmorphBackend)
            self.delayDisplay(f"Deploying stent with backend: {backendName}")
            parameterNode.computeBackend = backendName
            del messages[:]
            isOffered = svmorphBackend == "auto" or svmorphBackend in offeredBackends
            # In a browser JAX cannot be loaded, and Warp only where SlicerWeb stands in for it,
            # on a GPU that WebGPU reaches and with no CPU kernels: there a named JAX or Warp may
            # be refused, and what is asked of it is that it says so. A deployment that does run
            # is held to everything below - computed with the library and on the device named.
            mayBeRefused = inBrowser and isOffered and svmorphBackend in ("jax", "warp")
            try:
                outputSurfaceNode, unusedCenterlineNode = logic.process(
                    processMessageCallback=lambda text, isError=False: messages.append(text), background=False)
            except RuntimeError:
                if not mayBeRefused:
                    raise
                # Named, not to be had here, and said so rather than computed with another
                continue

            usedBackend = logic._deploymentState["key"][-1]
            usedName, usedDevice = usedBackend
            if not isOffered:
                # Computed with svmorph's own choice, and told that this is not what was selected
                libraryName = workerScript.BACKEND_DISPLAY_NAMES[svmorphBackend]
                self.assertTrue(any(f"no {libraryName} backend" in message for message in messages), messages)
                self.assertIn(usedName, offeredBackends)
            elif svmorphBackend == "auto":
                self.assertIn(usedName, offeredBackends)
            else:
                # The run was computed with the library that was asked for, where it was asked to be
                self.assertEqual(usedName, svmorphBackend)
                if requestedDevice:
                    self.assertEqual(usedDevice, requestedDevice)
            if usedName == "warp":
                self.assertTrue(usedDevice, "Warp did not say which device it computes on")
            self.assertTrue(any(message.startswith("Computing with ") for message in messages), messages)
            # ... and not served from the steps another library or device left behind. Selecting
            # by name what "Automatic" had settled on is no change, and the cache answers that one.
            if usedBackend != previousBackend:
                self.assertTrue(any(message.startswith("Step ") for message in messages), messages)
            previousBackend = usedBackend

            self.assertAlmostEqual(parameterNode.actualRadius, parameterNode.targetRadius, delta=0.5)
            deployedPoints[backendName] = vtk_to_numpy(outputSurfaceNode.GetPolyData().GetPoints().GetData()).copy()

        referenceName, referencePoints = next(iter(deployedPoints.items()))
        inputPoints = vtk_to_numpy(
            logic._getSegmentClosedSurfacePolyData(segmentationNode, parameterNode.inputVesselSegmentId).GetPoints().GetData())
        self.assertGreater(np.max(np.linalg.norm(referencePoints - inputPoints, axis=1)), 1.0)
        for caseName, points in deployedPoints.items():
            maxDifferenceMm = float(np.max(np.linalg.norm(points - referencePoints, axis=1)))
            logging.info(f"SDFStent backend {caseName}: largest difference from {referenceName} {maxDifferenceMm:.5f} mm")
            self.assertLess(maxDifferenceMm, 0.05)

        self.delayDisplay("SDFStent backends test passed")
