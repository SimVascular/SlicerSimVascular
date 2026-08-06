import logging
from enum import Enum
from typing import Annotated

import numpy as np
import vtk
import qt
import SimpleITK as sitk
import sitkUtils

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.parameterNodeWrapper import (
    parameterNodeWrapper,
    WithinRange,
)

from slicer import vtkMRMLScalarVolumeNode
from SVPathPlanning import SVPathPlanningLogic


#
# ContourType
#


class ContourType(Enum):
    POLYGON = "Polygon"
    SPLINE_POLYGON = "SplinePolygon"
    CIRCLE = "Circle"
    ELLIPSE = "Ellipse"


_CONTOUR_CURVE_TYPE = {
    ContourType.POLYGON: 0, # Linear
    ContourType.SPLINE_POLYGON: 1, # Cardinal Spline
}

_CONTOUR_NODE_CLASS = {
    ContourType.POLYGON: "vtkMRMLMarkupsClosedCurveNode",
    ContourType.SPLINE_POLYGON: "vtkMRMLMarkupsClosedCurveNode",
    ContourType.CIRCLE: "vtkMRMLMarkupsCircleNode",
    ContourType.ELLIPSE: "vtkMRMLMarkupsEllipseNode",
}


#
# CreateContourGroupDialog
#


class CreateContourGroupDialog(qt.QDialog):
    """Dialog for creating a new contour group (segmentation node) and choosing its path."""

    def __init__(self, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.setWindowTitle("Create New Contour Group")
        self.setWindowModality(qt.Qt.WindowModal)
        self._nameEdited = False
        self.setup()

    def setup(self) -> None:
        formLayout = qt.QFormLayout()

        self.pathNodeCombo = slicer.qMRMLNodeComboBox()
        self.pathNodeCombo.nodeTypes = ["vtkMRMLMarkupsCurveNode"]
        self.pathNodeCombo.addAttribute("vtkMRMLMarkupsCurveNode", "SVPath", "1")
        self.pathNodeCombo.noneEnabled = False
        self.pathNodeCombo.addEnabled = False
        self.pathNodeCombo.removeEnabled = False
        self.pathNodeCombo.setMRMLScene(slicer.mrmlScene)
        formLayout.addRow("Path:", self.pathNodeCombo)

        self.nameLineEdit = qt.QLineEdit()
        formLayout.addRow("Group Name:", self.nameLineEdit)

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)
        buttonBox.accepted.connect(self.accept)
        buttonBox.rejected.connect(self.reject)

        self.pathNodeCombo.currentNodeChanged.connect(self._onPathChanged)
        self.nameLineEdit.textEdited.connect(self._onNameEdited)
        self._onPathChanged(self.pathNodeCombo.currentNode())

    def _onPathChanged(self, pathNode) -> None:
        if pathNode is not None and not self._nameEdited:
            self.nameLineEdit.text = pathNode.GetName()

    def _onNameEdited(self, _text) -> None:
        self._nameEdited = True

    def customexec_(self) -> tuple:
        """Returns (returncode, name, pathNode)."""
        returncode = self.exec_()
        name = self.nameLineEdit.text.strip()
        pathNode = self.pathNodeCombo.currentNode()
        return (returncode, name, pathNode)


#
# SVSegmentation
#


class SVSegmentation(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVSegmentation")  # TODO: make this more human readable by adding spaces
        # TODO: set categories (folders where the module shows up in the module selector)
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        self.parent.dependencies = ["SVPathPlanning"]
        self.parent.contributors = ["John Doe (AnyWare Corp.)"]  # TODO: replace with "Firstname Lastname (Organization)"
        # TODO: update with short description of the module and a link to online module documentation
        # _() function marks text as translatable to other languages
        self.parent.helpText = _("""
This is an example of scripted loadable module bundled in an extension.
See more information in <a href="https://github.com/organization/projectname#SVSegmentation">module documentation</a>.
""")
        # TODO: replace with organization, grant and thanks
        self.parent.acknowledgementText = _("""
This file was originally developed by Jean-Christophe Fillion-Robin, Kitware Inc., Andras Lasso, PerkLab,
and Steve Pieper, Isomics, Inc. and was partially funded by NIH grant 3P41RR013218-12S1.
""")


#
# SVSegmentationParameterNode
#


@parameterNodeWrapper
class SVSegmentationParameterNode:
    """
    inputPath - the path (markups curve) to reslice along.
    inputVolume - the volume to reformat.
    resliceSize - in-plane field of view (mm) of the reformatted cross-section square.
    """
    inputPath: slicer.vtkMRMLMarkupsCurveNode
    inputVolume: vtkMRMLScalarVolumeNode
    resliceSize: Annotated[float, WithinRange(0.1, 500)] = 5.0


#
# SVSegmentationWidget
#


class SVSegmentationWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    """Uses ScriptedLoadableModuleWidget base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    # Custom layout - Red and Yellow slice views stacked on the left, 3D view on the right.
    _LAYOUT_ID = 503  # arbitrary id >= 100
    _LAYOUT_XML = """
    <layout type="horizontal">
     <item>
      <layout type="vertical">
       <item>
        <view class="vtkMRMLSliceNode" singletontag="Red">
        </view>
       </item>
       <item>
        <view class="vtkMRMLSliceNode" singletontag="Yellow">
        </view>
       </item>
      </layout>
     </item>
     <item>
      <view class="vtkMRMLViewNode" singletontag="1">
      </view>
     </item>
    </layout>
    """

    def __init__(self, parent=None) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)  # needed for parameter node observation
        self.logic = None
        self._parameterNode = None
        self._parameterNodeGuiTag = None
        self._previousLayout = None
        self._previousSliceVisibility = None
        self._currentPathNode = None

    def setup(self) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.setup(self)

        # Load widget from .ui file (created by Qt Designer).
        # Additional widgets can be instantiated manually and added to self.layout.
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SVSegmentation.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)

        # Set scene in MRML widgets. Make sure that in Qt designer the top-level qMRMLWidget's
        # "mrmlSceneChanged(vtkMRMLScene*)" signal in is connected to each MRML widget's.
        # "setMRMLScene(vtkMRMLScene*)" slot.
        uiWidget.setMRMLScene(slicer.mrmlScene)

        # Register custom layout: Red and Yellow slice views stacked on the left, 3D view on the right.
        layoutNode = slicer.app.layoutManager().layoutLogic().GetLayoutNode()
        if not layoutNode.IsLayoutDescription(self._LAYOUT_ID):
            layoutNode.AddLayoutDescription(self._LAYOUT_ID, self._LAYOUT_XML)

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SVSegmentationLogic()

        # Connections

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        # Filter the contour group selector to only show SimVascular contour-group segmentation nodes
        self.ui.contourGroupMRMLNodeComboBox.addAttribute("vtkMRMLSegmentationNode", "SVContourGroup", "1")

        self.ui.contourGroupMRMLNodeComboBox.currentNodeChanged.connect(self.onContourGroupChanged)
        self.ui.newGroupPushButton.clicked.connect(self.onNewGroupButtonClicked)
        self.ui.inputVolumeSelector.currentNodeChanged.connect(self.onInputVolumeChanged)
        self.ui.resliceDoubleSlider.valueChanged.connect(self.onResliceSliderValueChanged)
        self.ui.sliceSizeDoubleSpinBox.valueChanged.connect(self.onResliceSizeChanged)

        self.ui.splinePolyRadioButton.checked = True
        self.ui.placeContourPushButton.clicked.connect(self.onPlaceContourButtonClicked)

        # Keep the (checkable) Place Contour button pressed only while actually in
        # place mode, so it un-presses itself when Circle/Ellipse self-terminate
        # placement, or when Polygon/SplinePolygon placement is finished/cancelled.
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        self.addObserver(interactionNode, interactionNode.InteractionModeChangedEvent, self._onInteractionModeChanged)

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()

        # Initialize slice nodes
        self.onContourGroupChanged(self.ui.contourGroupMRMLNodeComboBox.currentNode())
        self.onInputVolumeChanged(self.ui.inputVolumeSelector.currentNode())

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self.removeObservers()

    def enter(self) -> None:
        """Called each time the user opens this module."""
        # Make sure parameter node exists and observed
        self.initializeParameterNode()

        # Switch to the custom layout, remembering the previous one so it can be restored on exit
        layoutManager = slicer.app.layoutManager()
        self._previousLayout = layoutManager.layout
        layoutManager.setLayout(self._LAYOUT_ID)

        # Save current slice visibility so it can be restored on exit
        # show only the Red slice plane in the 3D view while segmenting
        red = slicer.util.getNode('vtkMRMLSliceNodeRed')
        yellow = slicer.util.getNode('vtkMRMLSliceNodeYellow')
        green = slicer.util.getNode('vtkMRMLSliceNodeGreen')
        self._previousSliceVisibility = {
            'Red': red.GetSliceVisible(),
            'Yellow': yellow.GetSliceVisible(),
            'Green': green.GetSliceVisible(),
        }
        red.SetSliceVisible(True)
        yellow.SetSliceVisible(False)
        green.SetSliceVisible(False)

        # Hide the built-in slice-offset slider on Red/Yellow: this module's own reslice slider
        # drives those slice planes along the path, and the native offset slider would conflict
        # with it.
        for sliceViewName in ('Red', 'Yellow'):
            sliceWidget = layoutManager.sliceWidget(sliceViewName)
            sliceWidget.sliceController().sliceOffsetSlider().visible = False

        # Re-apply the reformat from current UI state (path/volume/slider/size)
        self._updateReslice()

    def exit(self) -> None:
        """Called each time the user opens a different module."""
        # Do not react to parameter node changes (GUI will be updated when the user enters into the module)
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None

        # Restore the layout that was active before this module was entered
        if self._previousLayout is not None:
            slicer.app.layoutManager().setLayout(self._previousLayout)
            self._previousLayout = None

        # Restore the built-in slice-offset slider on Red/Yellow, hidden on entry
        layoutManager = slicer.app.layoutManager()
        for sliceViewName in ('Red', 'Yellow'):
            sliceWidget = layoutManager.sliceWidget(sliceViewName)
            if sliceWidget:
                sliceWidget.sliceController().sliceOffsetSlider().visible = True

        # Restore slice plane visibility that was active before this module was entered
        if self._previousSliceVisibility is not None:
            slicer.util.getNode('vtkMRMLSliceNodeRed').SetSliceVisible(self._previousSliceVisibility['Red'])
            slicer.util.getNode('vtkMRMLSliceNodeYellow').SetSliceVisible(self._previousSliceVisibility['Yellow'])
            slicer.util.getNode('vtkMRMLSliceNodeGreen').SetSliceVisible(self._previousSliceVisibility['Green'])
            self._previousSliceVisibility = None

            # Reset Red and Yellow, which this module reformats to oblique cross-sections along
            # the path, back to their standard axial view fit to their background volume.
            for sliceViewName in ('Red', 'Yellow'):
                sliceNode = slicer.util.getNode(f'vtkMRMLSliceNode{sliceViewName}')
                sliceNode.SetOrientationToAxial()
                sliceLogic = slicer.app.applicationLogic().GetSliceLogic(sliceNode)
                if sliceLogic:
                    sliceLogic.FitSliceToBackground()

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
        """Ensure parameter node exists and observed."""
        # Parameter node stores all user choices in parameter values, node selections, etc.
        # so that when the scene is saved and reloaded, these settings are restored.

        self.setParameterNode(self.logic.getParameterNode())

    def setParameterNode(self, inputParameterNode: SVSegmentationParameterNode | None) -> None:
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

    def onContourGroupChanged(self, segNode) -> None:
        pathNode = None
        if segNode is not None:
            pathNodeID = segNode.GetAttribute("SVSegmentation.PathNodeID")
            pathNode = slicer.mrmlScene.GetNodeByID(pathNodeID) if pathNodeID else None
            if pathNode is None:
                raise RuntimeError(
                    f"Contour group '{segNode.GetName()}' has no associated path "
                    "Every contour group must be linked to a path."
                )
        self._currentPathNode = pathNode
        self.ui.pathNameLabel.text = pathNode.GetName() if pathNode else ""
        if pathNode is not None:
            resliceSizeAttr = pathNode.GetAttribute("reslice_size")
            if resliceSizeAttr:
                self._parameterNode.resliceSize = float(resliceSizeAttr)
        self._updateResliceSliderRange()
        self._checkCanReslice()
        self._checkCanPlaceContour()
        self._updateReslice()

    def onNewGroupButtonClicked(self) -> None:
        dlg = CreateContourGroupDialog()
        returncode, name, pathNode = dlg.customexec_()
        if not returncode or pathNode is None:
            return
        groupName = name or f"{pathNode.GetName()} segmentation"
        segNode = self.logic.createContourGroup(groupName, pathNode, self.ui.inputVolumeSelector.currentNode())
        self._addNodeToSegmentationsFolder(segNode)
        self.ui.contourGroupMRMLNodeComboBox.setCurrentNode(segNode)

    def _checkCanPlaceContour(self) -> None:
        curveNode = self._currentPathNode
        numPoints = curveNode.GetCurve().GetNumberOfPoints() if curveNode else 0
        self.ui.placeContourPushButton.enabled = numPoints > 1

    def onPlaceContourButtonClicked(self) -> None:
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()

        if not self.ui.placeContourPushButton.checked:
            # User pressed the button again to cancel an in-progress placement.
            if interactionNode.GetCurrentInteractionMode() == interactionNode.Place:
                interactionNode.SetCurrentInteractionMode(interactionNode.ViewTransform)
            return

        groupNode = self.ui.contourGroupMRMLNodeComboBox.currentNode()
        if self.ui.polygonRadioButton.checked:
            contourType = ContourType.POLYGON
        elif self.ui.splinePolyRadioButton.checked:
            contourType = ContourType.SPLINE_POLYGON
        elif self.ui.circleRadioButton.checked:
            contourType = ContourType.CIRCLE
        elif self.ui.ellipseRadioButton.checked:
            contourType = ContourType.ELLIPSE
        else:
            contourType = None

        if groupNode is None or self._currentPathNode is None or contourType is None:
            self.ui.placeContourPushButton.checked = False
            return

        pathPointIndex = int(round(self.ui.resliceDoubleSlider.value))
        contourNode = self.logic.createContourNode(groupNode, contourType, pathPointIndex)

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        shNode.SetItemParent(shNode.GetItemByDataNode(contourNode), shNode.GetItemByDataNode(groupNode))

        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        selectionNode.SetReferenceActivePlaceNodeID(contourNode.GetID())
        # Polygon/SplinePolygon are open-ended (user manually finishes placing points);
        # Circle/Ellipse have a fixed control-point count and exit place mode on their
        # own after the last point is placed
        interactionNode.SetPlaceModePersistence(contourType in (ContourType.POLYGON, ContourType.SPLINE_POLYGON))
        interactionNode.SetCurrentInteractionMode(interactionNode.Place)

    def _onInteractionModeChanged(self, caller, event) -> None:
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        self.ui.placeContourPushButton.checked = interactionNode.GetCurrentInteractionMode() == interactionNode.Place

    def _addNodeToSegmentationsFolder(self, node: slicer.vtkMRMLNode) -> None:
        """Places `node` under a "Segmentations" subject hierarchy folder. If the scene has a
        SimVascular project loaded, reuses that project's existing "Segmentations" folder.
        Otherwise creates/reuses a top-level one."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        sceneItemID = shNode.GetSceneItemID()

        parentItemID = sceneItemID
        childItemIDs = vtk.vtkIdList()
        shNode.GetItemChildren(sceneItemID, childItemIDs)
        for i in range(childItemIDs.GetNumberOfIds()):
            itemID = childItemIDs.GetId(i)
            if shNode.GetItemAttribute(itemID, "SimVascularProject"):
                parentItemID = itemID
                break

        segmentationsFolderItemID = shNode.GetItemChildWithName(parentItemID, "Segmentations")
        if not segmentationsFolderItemID:
            segmentationsFolderItemID = shNode.CreateFolderItem(parentItemID, "Segmentations")
        shNode.CreateItem(segmentationsFolderItemID, node)

    def onInputVolumeChanged(self, volumeNode) -> None:
        if volumeNode is not None:
            gradientVolumeNode = self.logic.computeGradientVolume(volumeNode)
            slicer.util.getNode('vtkMRMLSliceCompositeNodeRed').SetBackgroundVolumeID(volumeNode.GetID())
            slicer.util.getNode('vtkMRMLSliceCompositeNodeYellow').SetBackgroundVolumeID(gradientVolumeNode.GetID())
            slicer.util.getNode('vtkMRMLSliceCompositeNodeGreen').SetBackgroundVolumeID(volumeNode.GetID())
        self._checkCanReslice()
        self._updateReslice()

    def onResliceSliderValueChanged(self, value: float) -> None:
        self._updateReslice(value)

    def onResliceSizeChanged(self, value: float) -> None:
        self._updateReslice()

    def _updateResliceSliderRange(self) -> None:
        curveNode = self._currentPathNode
        numPoints = curveNode.GetCurve().GetNumberOfPoints() if curveNode else 0
        slider = self.ui.resliceDoubleSlider
        wasBlocked = slider.blockSignals(True)
        if numPoints <= 1:
            slider.minimum = 0
            slider.maximum = 0
        else:
            slider.minimum = 0
            slider.maximum = numPoints - 1
            slider.singleStep = 1
        slider.value = 0
        slider.blockSignals(wasBlocked)

    def _checkCanReslice(self, caller=None, event=None) -> None:
        curveNode = self._currentPathNode
        volumeNode = self.ui.inputVolumeSelector.currentNode()
        canReslice = bool(curveNode and volumeNode)
        numPoints = curveNode.GetCurve().GetNumberOfPoints() if canReslice else 0
        self.ui.resliceDoubleSlider.enabled = canReslice and numPoints > 1
        self.ui.sliceSizeDoubleSpinBox.enabled = canReslice

    def _updateReslice(self, sliderValue: float | None = None) -> None:
        curveNode = self._currentPathNode
        volumeNode = self.ui.inputVolumeSelector.currentNode()
        if not curveNode or not volumeNode:
            return
        if sliderValue is None:
            sliderValue = self.ui.resliceDoubleSlider.value
        resliceSize = self.ui.sliceSizeDoubleSpinBox.value
        redSliceNode = slicer.mrmlScene.GetNodeByID("vtkMRMLSliceNodeRed")
        yellowSliceNode = slicer.mrmlScene.GetNodeByID("vtkMRMLSliceNodeYellow")
        self.logic.updateReslice(curveNode, volumeNode, resliceSize, redSliceNode, sliderValue)
        self.logic.updateReslice(curveNode, volumeNode, resliceSize, yellowSliceNode, sliderValue)


#
# SVSegmentationLogic
#


class SVSegmentationLogic(ScriptedLoadableModuleLogic):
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
        return SVSegmentationParameterNode(super().getParameterNode())

    def createContourGroup(self, name: str, pathNode, volumeNode) -> "slicer.vtkMRMLSegmentationNode":
        """Create a new contour-group segmentation node associated with path curve node."""
        segNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", name)
        segNode.CreateDefaultDisplayNodes()
        segNode.SetAttribute("SVContourGroup", "1")
        segNode.SetAttribute("SVSegmentation.PathNodeID", pathNode.GetID())
        if volumeNode is not None:
            segNode.SetReferenceImageGeometryParameterFromVolumeNode(volumeNode)
        return segNode

    def createContourNode(
        self, groupNode, contourType: ContourType, pathPointIndex: int
    ) -> "slicer.vtkMRMLMarkupsNode":
        """Create a new contour markups node of the given style, belonging to groupNode,
        at the given dense path-point index."""
        name = f"{groupNode.GetName()}_contour_{pathPointIndex}"
        contourNode = slicer.mrmlScene.AddNewNodeByClass(_CONTOUR_NODE_CLASS[contourType], name)
        if contourType in _CONTOUR_CURVE_TYPE:
            contourNode.SetCurveType(_CONTOUR_CURVE_TYPE[contourType])
        contourNode.SetAttribute("SVContour", "1")
        contourNode.SetAttribute("SVSegmentation.ContourGroupID", groupNode.GetID())
        contourNode.SetAttribute("SVSegmentation.ContourType", contourType.value)
        contourNode.SetAttribute("SVSegmentation.PathPointIndex", str(pathPointIndex))
        return contourNode

    def updateSliceToPathPoint(self, sliceNode, curveNode, pointIndex: int, fovMm: float) -> None:
        """Reformat sliceNode to the cross-section perpendicular to curveNode's
        tangent at the given dense curve-point index."""
        if not sliceNode or not curveNode:
            return
        path_logic = slicer.util.getModuleLogic("SVPathPlanning")
        pathPoint = path_logic.get_path_point(curveNode, pointIndex)
        with slicer.util.RenderBlocker():
            # N must be the slice's normal (perpendicular to the vessel), which is the
            # tangent direction; T is an in-plane axis, which is the curve's own normal.
            sliceNode.SetSliceToRASByNTP(
                *pathPoint.tangent,
                *pathPoint.rotation,
                *pathPoint.pos,
                0,
            )
            sliceNode.JumpSliceByCentering(*pathPoint.pos)
            currentFov = sliceNode.GetFieldOfView()
            dims = sliceNode.GetDimensions()
            aspectRatio = (dims[1] / dims[0]) if dims[0] else 1.0
            # Maintain the view's aspect ratio when setting the fov
            sliceNode.SetFieldOfView(fovMm, fovMm * aspectRatio, currentFov[2]) #fovMm, fovMm * aspectRatio, currentFov[2]

    def updateReslice(
        self, curveNode, volumeNode, resliceSize: float, sliceNode, sliderValue: float
    ) -> None:
        if not curveNode or not volumeNode or not sliceNode:
            return
        numPoints = curveNode.GetCurve().GetNumberOfPoints()
        if numPoints == 0:
            return
        pointIndex = int(max(0, min(numPoints - 1, round(sliderValue))))
        self.updateSliceToPathPoint(sliceNode, curveNode, pointIndex, resliceSize)

    def computeGradientVolume(self, volumeNode) -> "slicer.vtkMRMLScalarVolumeNode":
        """Return the cached gradient-magnitude volume derived from volumeNode, computing it the
        first time it's needed."""
        existing = self._findGradientVolumeNode(volumeNode)
        if existing is not None:
            return existing

        sigma = 0.2  # matches SimVascular's LS_GradMag_DoubleSpinBox default
        sitkImage = sitk.Cast(sitkUtils.PullVolumeFromSlicer(volumeNode), sitk.sitkFloat32)
        gradientFilter = sitk.GradientMagnitudeRecursiveGaussianImageFilter()
        gradientFilter.SetSigma(sigma)
        gradientImage = gradientFilter.Execute(sitkImage)
        rescaleFilter = sitk.RescaleIntensityImageFilter()
        rescaleFilter.SetOutputMinimum(0.0)
        rescaleFilter.SetOutputMaximum(1.0)
        gradientImage = rescaleFilter.Execute(gradientImage)

        gradientVolumeNode = sitkUtils.PushVolumeToSlicer(gradientImage, name=f"{volumeNode.GetName()}_gradient")
        gradientVolumeNode.SetHideFromEditors(True)
        gradientVolumeNode.SetAttribute("SVSegmentation.GradientVolume", "1")
        gradientVolumeNode.SetAttribute("SVSegmentation.SourceVolumeID", volumeNode.GetID())
        return gradientVolumeNode

    def _findGradientVolumeNode(self, volumeNode):
        nodes = slicer.util.getNodesByClass("vtkMRMLScalarVolumeNode")
        for node in nodes:
            if node.GetAttribute("SVSegmentation.SourceVolumeID") == volumeNode.GetID():
                return node
        return None


#
# SVSegmentationTest
#


class SVSegmentationTest(ScriptedLoadableModuleTest):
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
        