import logging
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import numpy as np
import vtk
from vtk.util.numpy_support import vtk_to_numpy
import qt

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
from SVHomeLib.custom_layouts import RESLICE_LAYOUT_ID, RESLICE_LAYOUT_XML
from SVHomeLib.undo_history import UndoHistory, set_slicer_undo_shortcut_enabled
from SVPathPlanningLib.reslice import get_curve_points, reslice_image
from SVSegmentationLib.contours import (
    LOFTING_PARAMETER_DEFAULTS,
    ContourType,
    contour_boundary_points,
    create_closed_polyline,
    create_contour_group,
    create_contour_node,
    find_group_contour_nodes,
    fit_contour_points,
    resample_closed_boundary,
    find_group_loft_node,
    get_lofting_parameters,
    get_or_create_segmentations_folder,
    list_contour_group_items,
    set_contour_method,
)
from SVSegmentationLib.contour_io import read_legacy_ctgr_file, write_legacy_ctgr_file
from SVSegmentationLib.lofting import loft_contour_group
from SVSegmentationLib.lofting_parameters_dialog import LoftingParametersDialog


# Undo/redo contour group history
# Maximum number of undoable contour edits kept per contour group.
SV_SEGMENTATION_UNDO_HISTORY_DEPTH = 6
@dataclass(frozen=True)
class ContourSnapshot:
    """A contour's type, world point positions (a markups contour's control points, or a polydata
    contour's polyline points) and method. A contour group's state is a dict of these keyed by path
    point index, which is unique within a group."""
    contourType: str
    positions: tuple[tuple[float, float, float], ...]
    method: str


#
# CreateContourGroupDialog
#


class CreateContourGroupDialog(qt.QDialog):
    """Dialog for creating a new contour group in a project (the active one by default) and choosing
    its path. Names already used by the project's contour groups are refused, since contours find their
    group by name (see find_group_contour_nodes)."""

    def __init__(self, projectItemID: int | None = None, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.setWindowTitle("Create New Contour Group")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        self._nameEdited = False
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        self._projectItemID = projectItemID or svHomeLogic.get_active_project_item_id()
        self.setup()

    def setup(self) -> None:
        formLayout = qt.QFormLayout()

        self.pathNodeCombo = qt.QComboBox()
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        for pathNode in (svHomeLogic.list_project_paths(self._projectItemID) if self._projectItemID else []):
            self.pathNodeCombo.addItem(pathNode.GetName(), pathNode.GetID())
        formLayout.addRow("Path:", self.pathNodeCombo)

        self.nameLineEdit = qt.QLineEdit()
        formLayout.addRow("Group Name:", self.nameLineEdit)

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)
        buttonBox.accepted.connect(self.validateInputs)
        buttonBox.rejected.connect(self.reject)

        self.pathNodeCombo.currentIndexChanged.connect(self._onPathIndexChanged)
        self.nameLineEdit.textEdited.connect(self._onNameEdited)
        self._onPathIndexChanged(self.pathNodeCombo.currentIndex)

    def _onPathIndexChanged(self, index: int) -> None:
        nodeID = self.pathNodeCombo.itemData(index) if index >= 0 else None
        self._onPathChanged(slicer.mrmlScene.GetNodeByID(nodeID) if nodeID else None)

    def _onPathChanged(self, pathNode) -> None:
        if pathNode is not None and not self._nameEdited:
            self.nameLineEdit.text = pathNode.GetName()

    def _onNameEdited(self, _text) -> None:
        self._nameEdited = True

    def _currentPathNode(self):
        nodeID = self.pathNodeCombo.itemData(self.pathNodeCombo.currentIndex)
        return slicer.mrmlScene.GetNodeByID(nodeID) if nodeID else None

    def validateInputs(self) -> None:
        pathNode = self._currentPathNode()
        if pathNode is None:
            slicer.util.warningDisplay("Please select a path.", windowTitle="No Path Selected")
            return
        # An empty name falls back to one made from the path's name.
        if not self.nameLineEdit.text.strip():
            self.nameLineEdit.text = f"{pathNode.GetName()} segmentation"
        name = self.nameLineEdit.text.strip()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = shNode.GetItemChildWithName(self._projectItemID, "Segmentations") if self._projectItemID else 0
        if folderItemID and any(shNode.GetItemName(itemID) == name for itemID in list_contour_group_items(folderItemID)):
            slicer.util.warningDisplay(
                f"A contour group named '{name}' already exists. Please use a different name.",
                windowTitle="Invalid Name",
            )
            return
        self.accept()

    def customexec_(self) -> tuple:
        """Returns (returncode, name, pathNode)."""
        returncode = self.exec_()
        return (returncode, self.nameLineEdit.text.strip(), self._currentPathNode())


#
# SVSegmentation
#


class SVSegmentation(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVSegmentation")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        self.parent.dependencies = ["SVPathPlanning", "SVHome"]
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Segments a project's vessels as contour groups: cross section contours along a path.
<ul>
<li><b>Manual</b> contours are drawn on the path's reslice as a circle, ellipse, polygon or spline polygon.</li>
<li><b>Threshold</b> and <b>Level Set</b> contours are found in the image at one path point or a batch of
them, and can be smoothed and converted to a spline polygon.</li>
<li>Contours can be copied, pasted, smoothed and converted between types, with undo and redo.</li>
</ul>
A contour group is lofted into a surface to preview it, and SVModeling builds models from contour groups.
""")
        self.parent.acknowledgementText = _("""
Level set segmentation and lofting are provided by SimVascular (https://simvascular.github.io).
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
    smoothContour, fourierNumber - Fourier smoothing of automatic contours, and the modes kept.
    convertToSpline, controlPointNumber - conversion of automatic contours to SplinePolygons, and their control points.
    batchMode, batchList - automatic contouring at each path point of the list (e.g. "0:10:end").
    levelSet* - level set parameters, with SimVascular's defaults.
    """
    inputPath: slicer.vtkMRMLMarkupsCurveNode
    inputVolume: vtkMRMLScalarVolumeNode
    resliceSize: Annotated[float, WithinRange(0.1, 500)] = 5.0
    smoothContour: bool = False
    fourierNumber: Annotated[int, WithinRange(1, 12)] = 4
    convertToSpline: bool = False
    controlPointNumber: Annotated[int, WithinRange(5, 40)] = 10
    batchMode: bool = False
    batchList: str = ""
    levelSetSeedRadius: float = 0.3
    levelSetStageOneBlurFeature: float = 2.5
    levelSetStageOneBlurAdvection: float = 0.0
    levelSetKthr: float = 0.6
    levelSetExpRise: float = 0.25
    levelSetExpFall: float = 0.5
    levelSetStageOneMaxIterations: int = 2000
    levelSetStageOneMaxError: float = 0.001
    levelSetStageTwoBlurFeature: float = 1.5
    levelSetStageTwoBlurAdvection: float = 0.0
    levelSetKupp: float = 0.8
    levelSetKlow: float = 0.09
    levelSetStageTwoMaxIterations: int = 1000
    levelSetStageTwoMaxError: float = 0.0005


#
# SVSegmentationWidget
#


class SVSegmentationWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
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
        self._previousLayout = None
        self._previousSliceVisibility = None
        self._currentPathNode = None
        # Subject hierarchy folder item of the contour group being edited, or 0.
        self._currentContourGroupItemID = 0
        # Copy/paste clipboard: the selected contour's shape as in-plane coordinates of its reslice
        # plane, so Paste can re-place it on another path point's plane. See onCopyContourButtonClicked.
        self._contourClipboard = None
        # Set while undo/redo rewrites the group's contours, so the point events that fires are not
        # recorded as new edits.
        self._restoringContours = False
        # The contour being drawn by Place Contour, checked for completeness when placement ends.
        self._placingContourNode = None
        # Interactive threshold drag: (path point frame, reslice image, seed (u, v), press y), or None.
        self._thresholdDrag = None
        self._shortcuts = []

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

        # Each shortcut's keys, the action they run and the button whose tooltip lists them, shown as the
        # platform writes them (Cmd on macOS). _registerShortcuts binds the keys.
        self._shortcutBindings = [
            (("Ctrl+C",), self.onCopyContourButtonClicked, self.ui.copyPushButton),
            (("Ctrl+V",), self.onPasteContourButtonClicked, self.ui.pastePushButton),
            (("Del", "Ctrl+D"), self.onDeleteContourButtonClicked, self.ui.deletePushButton),
            (("Esc",), self._stopContourPlacement, None),
            (("Ctrl+Z",), self.ui.undoToolButton.click, self.ui.undoToolButton),
        ]
        for keys, _, button in self._shortcutBindings:
            if button is None:
                continue
            keyText = " or ".join(qt.QKeySequence(key).toString(qt.QKeySequence.NativeText) for key in keys)
            button.toolTip = f"{button.toolTip} (Shortcut: {keyText})"

        # Register custom layout: Red and Yellow slice views stacked on the left, 3D view on the right.
        if slicer.app.layoutManager() is not None:
            layoutNode = slicer.app.layoutManager().layoutLogic().GetLayoutNode()
            if not layoutNode.IsLayoutDescription(RESLICE_LAYOUT_ID):
                layoutNode.AddLayoutDescription(RESLICE_LAYOUT_ID, RESLICE_LAYOUT_XML)

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SVSegmentationLogic()

        # Connections

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        # Same filter as SVPathPlanning's path tree: only path curves are listed, so the Segmentations
        # folder shows its contour group folders but not the contours inside them.
        segmentationTree = self.ui.segmentationSHTreeViewSelector
        segmentationTree.nodeTypes = ["vtkMRMLMarkupsCurveNode"]
        segmentationTree.addNodeAttributeFilter("SVPath", "1", True, "vtkMRMLMarkupsCurveNode")
        segmentationTree.currentItemChanged.connect(self._onSegmentationTreeSelectionChanged)
        self.ui.newGroupPushButton.clicked.connect(self.onNewGroupButtonClicked)
        self.ui.inputVolumeSelector.currentIndexChanged.connect(self._onInputVolumeSelectorChanged)

        self.ui.contourGroupSHTreeView.currentItemChanged.connect(self.onContourItemChanged)
        self.ui.contourGroupSHTreeView.currentItemChanged.connect(self._checkCanSmooth)

        self.ui.resliceDoubleSlider.valueChanged.connect(self.onResliceSliderValueChanged)
        self.ui.sliceSizeDoubleSpinBox.valueChanged.connect(self.onResliceSizeChanged)
        self.ui.visibilityPathCheckBox.toggled.connect(self.onVisibilityPathCheckBoxToggled)
        self.ui.loftingPreviewCheckBox.toggled.connect(self.onLoftingPreviewToggled)
        self.ui.loftingParametersPushButton.clicked.connect(self.onLoftingParametersButtonClicked)

        self.ui.polygonRadioButton.clicked.connect(lambda: self.onContourTypeRadioButtonClicked(ContourType.POLYGON))
        self.ui.splinePolyRadioButton.clicked.connect(
            lambda: self.onContourTypeRadioButtonClicked(ContourType.SPLINE_POLYGON)
        )
        self.ui.circleRadioButton.clicked.connect(lambda: self.onContourTypeRadioButtonClicked(ContourType.CIRCLE))
        self.ui.ellipseRadioButton.clicked.connect(lambda: self.onContourTypeRadioButtonClicked(ContourType.ELLIPSE))
        self.ui.placeContourPushButton.clicked.connect(self.onPlaceContourButtonClicked)
        self.ui.smoothPushButton.clicked.connect(self.onSmoothContourButtonClicked)
        self.ui.deletePushButton.clicked.connect(self.onDeleteContourButtonClicked)
        self.ui.copyPushButton.clicked.connect(self.onCopyContourButtonClicked)
        self.ui.pastePushButton.clicked.connect(self.onPasteContourButtonClicked)
        self.ui.undoToolButton.setIcon(qt.QIcon(self.resourcePath("Icons/SlicerUndo.png")))
        self.ui.redoToolButton.setIcon(qt.QIcon(self.resourcePath("Icons/SlicerRedo.png")))
        self.ui.undoToolButton.clicked.connect(self.onUndoButtonClicked)
        self.ui.redoToolButton.clicked.connect(self.onRedoButtonClicked)

        self.ui.thresholdRadioButton.toggled.connect(self._updateAutomaticOptions)
        self.ui.levelSetRadioButton.toggled.connect(self._updateAutomaticOptions)
        self.ui.interactiveCheckBox.toggled.connect(self._updateAutomaticOptions)
        self._updateAutomaticOptions()
        self.ui.createContourPushButton.clicked.connect(self.onCreateAutomatedContourButtonClicked)

        # Keep the (checkable) Place Contour button pressed only while actually in
        # place mode, so it un-presses itself when Circle/Ellipse self-terminate
        # placement, or when Polygon/SplinePolygon placement is finished/cancelled.
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        self.addObserver(interactionNode, interactionNode.InteractionModeChangedEvent, self._onInteractionModeChanged)

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()

        # Initialize slice nodes
        self.onContourGroupChanged(self._currentContourGroup())

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self._unregisterShortcuts()
        self.removeObservers()

    def enter(self) -> None:
        """Called each time the user opens this module."""
        # Make sure parameter node exists and observed
        self.initializeParameterNode()
        self._registerShortcuts()
        # The project's image may have been replaced in another module, e.g. by a drop in the data tree
        currentVolume = self._currentInputVolume()
        self._populateInputVolumeSelector(selectNodeID=currentVolume.GetID() if currentVolume else None)

        # The reslice layout only makes sense once a contour group (and its path) is selected;
        # otherwise leave the layout as-is.
        self._setResliceLayoutActive(self._currentContourGroup() is not None)

    def exit(self) -> None:
        """Called each time the user opens a different module."""
        self._unregisterShortcuts()
        self._setInteractiveThreshold(False)
        # Do not react to parameter node changes (GUI will be updated when the user enters into the module)
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None

        self._setResliceLayoutActive(False)

    def _registerShortcuts(self) -> None:
        """Registers keyboard shortcuts for contour copy/paste/delete and for stopping contour
        placement, scoped to this module."""
        self._unregisterShortcuts()
        set_slicer_undo_shortcut_enabled(False)
        for keys, callback, _ in self._shortcutBindings:
            for keySequence in keys:
                shortcut = qt.QShortcut(slicer.util.mainWindow())
                shortcut.setKey(qt.QKeySequence(keySequence))
                shortcut.connect("activated()", callback)
                self._shortcuts.append(shortcut)

    def _unregisterShortcuts(self) -> None:
        """Tears down shortcuts created by _registerShortcuts()."""
        if self._shortcuts:
            set_slicer_undo_shortcut_enabled(True)
        for shortcut in self._shortcuts:
            shortcut.disconnect("activated()")
            shortcut.setParent(None)
            shortcut.deleteLater()
        self._shortcuts = []

    def _setResliceLayoutActive(self, active: bool) -> None:
        """Switches into/out of the custom reslice layout (Red+Yellow slice views stacked, 3D
        view on the right) and the slice-visibility/offset-slider state that goes with it."""
        alreadyActive = self._previousLayout is not None
        if active == alreadyActive:
            return
        if active and slicer.util.selectedModule() != "SVSegmentation":
            # Don't switch the layout out from under a different, currently-displayed module.
            return

        layoutManager = slicer.app.layoutManager()
        if active:
            # Switch to the custom layout, remembering the previous one so it can be restored later
            self._previousLayout = layoutManager.layout
            layoutManager.setLayout(RESLICE_LAYOUT_ID)
            volumeNode = self._currentInputVolume()
            if volumeNode is not None:
                slicer.util.getNode('vtkMRMLSliceCompositeNodeYellow').SetBackgroundVolumeID(volumeNode.GetID())

            # Save current slice visibility so it can be restored later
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
            self._setResliceWheelNavigation(True)

            # Re-apply the reformat from current UI state (path/volume/slider/size)
            self._updateReslice()
        else:
            self._setResliceWheelNavigation(False)
            # Restore the layout that was active before reslice mode was entered
            layoutManager.setLayout(self._previousLayout)
            self._previousLayout = None

            # Restore Yellow's background to the plain input volume.
            volumeNode = self._currentInputVolume()
            if volumeNode is not None:
                slicer.util.getNode('vtkMRMLSliceCompositeNodeYellow').SetBackgroundVolumeID(volumeNode.GetID())

            # Restore the built-in slice-offset slider on Red/Yellow, hidden on entry, and reset
            # them (this module reformats them to oblique cross-sections along the path) back to
            # their standard default view fit to their background volume.
            for sliceViewName in ('Red', 'Yellow'):
                sliceWidget = layoutManager.sliceWidget(sliceViewName)
                if sliceWidget:
                    sliceWidget.sliceController().sliceOffsetSlider().visible = True
                sliceNode = slicer.util.getNode(f'vtkMRMLSliceNode{sliceViewName}')
                sliceNode.SetOrientationToDefault()
                sliceLogic = slicer.app.applicationLogic().GetSliceLogic(sliceNode)
                if sliceLogic:
                    sliceLogic.FitSliceToBackground()

            # Restore slice plane visibility that was active before reslice mode was entered
            slicer.util.getNode('vtkMRMLSliceNodeRed').SetSliceVisible(self._previousSliceVisibility['Red'])
            slicer.util.getNode('vtkMRMLSliceNodeYellow').SetSliceVisible(self._previousSliceVisibility['Yellow'])
            slicer.util.getNode('vtkMRMLSliceNodeGreen').SetSliceVisible(self._previousSliceVisibility['Green'])
            self._previousSliceVisibility = None

    def _setResliceWheelNavigation(self, enabled: bool) -> None:
        """While the reslice layout is active, makes the mouse wheel in the Red/Yellow views step the
        reslice slider one path point per notch, in place of Slicer's default slice browsing
        (mirrors SVPathPlanning's reslice-mode wheel navigation)."""
        layoutManager = slicer.app.layoutManager()
        for sliceViewName in ('Red', 'Yellow'):
            sliceWidget = layoutManager.sliceWidget(sliceViewName)
            if sliceWidget is None:
                continue
            sliceView = sliceWidget.sliceView()
            interactorObserver = sliceView.interactorObserver()
            interactorObserver.SetActionEnabled(interactorObserver.BrowseSlice, not enabled)
            if enabled:
                self.addObserver(sliceView.interactor(), vtk.vtkCommand.MouseWheelForwardEvent, self.onResliceWheelForward)
                self.addObserver(sliceView.interactor(), vtk.vtkCommand.MouseWheelBackwardEvent, self.onResliceWheelBackward)
        if not enabled:
            self.removeObservers(self.onResliceWheelForward)
            self.removeObservers(self.onResliceWheelBackward)

    def onResliceWheelForward(self, caller, event) -> None:
        self._stepReslicePoint(caller, 1)

    def onResliceWheelBackward(self, caller, event) -> None:
        self._stepReslicePoint(caller, -1)

    def _stepReslicePoint(self, interactor, step: int) -> None:
        # Leave modified wheel events (e.g. Ctrl+wheel zoom) to Slicer
        if interactor.GetControlKey() or interactor.GetShiftKey() or interactor.GetAltKey():
            return
        slider = self.ui.resliceDoubleSlider
        if slider.enabled:
            slider.value = slider.value + step

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
        # Parameter node will be reset, do not use it anymore
        self.setParameterNode(None)
        self._setInteractiveThreshold(False)
        self.logic.clear_undo_history()
        # Item IDs do not survive a scene close.
        self._currentContourGroupItemID = 0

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
        """Called when the active SimVascular project changes. Rebuilds the project-scoped selectors,
        keeping the current selections if they still belong to the active project."""
        # Closing the scene changes the active project while its nodes are being removed. The
        # selectors are rebuilt after the close instead (see onSceneEndClose and enter), as
        # changing folder visibility now crashes Slicer.
        if slicer.mrmlScene.IsClosing():
            return
        currentVolume = self._currentInputVolume()
        currentGroup = self._currentContourGroup()
        self._populateInputVolumeSelector(selectNodeID=currentVolume.GetID() if currentVolume else None)
        self._updateSegmentationTree(selectItemID=currentGroup)

    def _populateInputVolumeSelector(self, selectNodeID: str | None = None) -> None:
        """Repopulates inputVolumeSelector with the active project's volumes, found by walking its
        Images subject-hierarchy folder. Selects the first volume unless selectNodeID names one of
        the listed volumes."""
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        volumes = svHomeLogic.list_project_volumes(projectItemID) if projectItemID else []
        combo = self.ui.inputVolumeSelector
        wasBlocked = combo.blockSignals(True)
        combo.clear()
        selectIndex = 0 if volumes else -1
        for i, volumeNode in enumerate(volumes):
            combo.addItem(volumeNode.GetName(), volumeNode.GetID())
            if volumeNode.GetID() == selectNodeID:
                selectIndex = i
        combo.blockSignals(wasBlocked)
        combo.setCurrentIndex(selectIndex)
        self._onInputVolumeSelectorChanged(combo.currentIndex)

    def _onInputVolumeSelectorChanged(self, index: int) -> None:
        volumeNode = self._currentInputVolume()
        if self._parameterNode:
            self._parameterNode.inputVolume = volumeNode
        self.onInputVolumeChanged(volumeNode)

    def _currentInputVolume(self):
        combo = self.ui.inputVolumeSelector
        nodeID = combo.itemData(combo.currentIndex)
        return slicer.mrmlScene.GetNodeByID(nodeID) if nodeID else None

    def _updateSegmentationTree(self, selectItemID: int = 0) -> None:
        """Roots segmentationSHTreeViewSelector at the active project (or the whole scene if none is
        active), with Paths collapsed and Segmentations expanded. Makes selectItemID the edited contour
        group if it is one of the project's groups, otherwise clears the group."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        tree = self.ui.segmentationSHTreeViewSelector
        tree.setRootItem(projectItemID or shNode.GetSceneItemID())
        folderItemID = 0
        if projectItemID:
            pathsFolderItemID = shNode.GetItemChildWithName(projectItemID, "Paths")
            if pathsFolderItemID:
                tree.collapseItem(pathsFolderItemID)
            folderItemID = shNode.GetItemChildWithName(projectItemID, "Segmentations")
            if folderItemID:
                tree.expandItem(folderItemID)
        groupItemID = selectItemID if selectItemID in list_contour_group_items(folderItemID) else 0
        if groupItemID:
            wasBlocked = tree.blockSignals(True)
            tree.setCurrentItem(groupItemID)
            tree.blockSignals(wasBlocked)
        self._setContourGroup(groupItemID)

    def _onSegmentationTreeSelectionChanged(self, itemID: int) -> None:
        """Makes a contour group selected in segmentationSHTreeViewSelector the edited group. Selecting
        anything else (e.g. a path, to toggle its visibility) keeps the current group."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        if shNode.GetItemAttribute(itemID, "SVContourGroup") != "1" or itemID == self._currentContourGroupItemID:
            return
        self._setContourGroup(itemID)

    def _setContourGroup(self, groupItemID: int) -> None:
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        self._currentContourGroupItemID = groupItemID
        self.ui.selectedContourGroupNameLabel.text = shNode.GetItemName(groupItemID) if groupItemID else ""
        self.onContourGroupChanged(groupItemID)

    def _currentContourGroup(self) -> int:
        """The subject hierarchy folder item of the contour group being edited, or 0."""
        return self._currentContourGroupItemID

    def _currentContourNode(self) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode | None":
        """The contour node (markups, or model for a polydata contour) currently selected in
        contourGroupSHTreeView, or None if the current tree item isn't a contour (e.g. nothing selected,
        or the group itself is current)."""
        node = self.ui.contourGroupSHTreeView.currentNode()
        return node if node is not None and node.GetAttribute("SVContour") == "1" else None

    def onContourItemChanged(self, itemID: int) -> None:
        """Called when the current item in contourGroupSHTreeView changes. Jumps
        the reslice slider to the path point the selected contour was placed on, which reslices the
        views onto that contour."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        node = shNode.GetItemDataNode(itemID)
        if self._restoringContours or node is None or node.GetAttribute("SVContour") != "1":
            return
        pathPointIndex = node.GetAttribute("SVSegmentation.PathPointIndex")
        if not pathPointIndex:
            raise RuntimeError(
                f"Contour '{node.GetName()}' has no SVSegmentation.PathPointIndex attribute. "
                "Every contour must record the path point it was placed on."
            )
        slider = self.ui.resliceDoubleSlider
        value = float(pathPointIndex)
        if not slider.minimum <= value <= slider.maximum:
            raise RuntimeError(
                f"Contour '{node.GetName()}' is at path point {value}, outside its path's reslice "
                f"range [{slider.minimum}, {slider.maximum}]."
            )
        self._showPathPoint(int(value), node)

    def _showPathPoint(self, pathPointIndex: int, contourNode=None) -> None:
        """Reslices the views onto the given path point and makes contourNode the selected contour,
        or clears the selection if there is no contour to select."""
        slider = self.ui.resliceDoubleSlider
        if slider.value != pathPointIndex:
            # Set the slider without emitting valueChanged, which would look the contour up again,
            # then reslice by hand.
            wasBlocked = slider.blockSignals(True)
            slider.value = pathPointIndex
            slider.blockSignals(wasBlocked)
            self._updateReslice(pathPointIndex)
        if contourNode is None:
            self._clearContourSelection()
        else:
            self.ui.contourGroupSHTreeView.setCurrentNode(contourNode)

    def _showEditedContour(self, caller, event) -> None:
        """Brings the slice views to a contour whose control points are being edited in any view,
        e.g. in the 3D view while the slices show a different path point."""
        if self._restoringContours:
            return
        self._showPathPoint(int(caller.GetAttribute("SVSegmentation.PathPointIndex")), caller)

    def onSmoothContourButtonClicked(self) -> None:
        contourNode = self._currentContourNode()
        # Matches the default of SimVascular's Fourier Number spin box.
        numModes = 4
        self.logic.smooth_contour(contourNode, numModes=numModes)
        self._recordContourEdit() # To support undo/redo of the smoothing operation.
        logging.info(f"Smoothed contour '{contourNode.GetName()}' with {numModes} Fourier mode(s).")

    def onCopyContourButtonClicked(self) -> None:
        """Snapshots the selected contour's shape as in-plane coordinates of the reslice plane it was
        placed on, so Paste can re-place it on another path point's plane."""
        contourNode = self._currentContourNode()
        if contourNode is None:
            logging.info("Copy contour: no contour is selected.")
            return
        self._contourClipboard = {
            "contourGroupName": contourNode.GetAttribute("SVSegmentation.ContourGroupName"),
            "contourType": ContourType(contourNode.GetAttribute("SVSegmentation.ContourType")),
            "points": self.logic.get_contour_points_in_path_frame(contourNode, self._currentPathNode),
        }

    def onPasteContourButtonClicked(self) -> None:
        """Re-places the copied contour on the plane at the current reslice slider position. The in-plane
        coordinates are kept, so the shape and its orientation relative to the vessel are unchanged."""
        if self._contourClipboard is None:
            logging.info("Paste contour: nothing has been copied.")
            return
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        groupItemID = self._currentContourGroup()
        if not groupItemID or shNode.GetItemName(groupItemID) != self._contourClipboard["contourGroupName"]:
            logging.info("Paste contour: the copied contour belongs to a different contour group.")
            return
        pathPointIndex = int(self.ui.resliceDoubleSlider.value)
        if self.logic.find_contour_at_path_point(groupItemID, pathPointIndex) is not None:
            logging.info(f"Paste contour: a contour already exists at path point {pathPointIndex}.")
            return
        contourNode = self.logic.paste_contour_points_in_path_frame(
            groupItemID,
            self._currentPathNode,
            self._contourClipboard["contourType"],
            self._contourClipboard["points"],
            pathPointIndex,
        )
        self.ui.contourGroupSHTreeView.setCurrentNode(contourNode)
        self._recordContourEdit() # To support undo/redo of the paste operation.

    def onDeleteContourButtonClicked(self) -> None:
        contourNode = self._currentContourNode()
        if contourNode is None:
            slicer.util.warningDisplay("Please select a contour to delete.")
            return
        # Deselect first, so the tree doesn't move the selection to a neighbouring contour and
        # reslice onto it.
        self._clearContourSelection()
        slicer.mrmlScene.RemoveNode(contourNode)
        self._recordContourEdit()

    def _recordContourEdit(self, caller=None, event=None) -> None:
        """Records the selected group's current contours as a new undo step, if they changed, and
        re-lofts the lofting preview. Also observes the point events of any newly created contours. A
        contour still being placed is recorded once placement ends."""
        groupItemID = self._currentContourGroup()
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        if (
            not groupItemID
            or self._restoringContours
            or interactionNode.GetCurrentInteractionMode() == interactionNode.Place
        ):
            return
        self.logic.undo_history(groupItemID).record()
        self._setUndoObservers()
        self._updateUndoRedoButtonStates()
        self._updateLoftPreview()

    def _setUndoObservers(self) -> None:
        """Observes the selected group's contours for edits made in the views: dragging a control
        point, and inserting or deleting one. Each edit is recorded for undo, and brings the slice
        views to the edited contour."""
        self.removeObservers(self._recordContourEdit)
        self.removeObservers(self._showEditedContour)
        groupItemID = self._currentContourGroup()
        if not groupItemID:
            return
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        for contourNode in find_group_contour_nodes(shNode.GetItemName(groupItemID)):
            for event in (
                slicer.vtkMRMLMarkupsNode.PointEndInteractionEvent,
                slicer.vtkMRMLMarkupsNode.PointAddedEvent,
                slicer.vtkMRMLMarkupsNode.PointRemovedEvent,
            ):
                self.addObserver(contourNode, event, self._recordContourEdit)
            for event in (
                slicer.vtkMRMLMarkupsNode.PointStartInteractionEvent,
                slicer.vtkMRMLMarkupsNode.PointAddedEvent,
                slicer.vtkMRMLMarkupsNode.PointRemovedEvent,
            ):
                self.addObserver(contourNode, event, self._showEditedContour)

    def _updateUndoRedoButtonStates(self) -> None:
        groupItemID = self._currentContourGroup()
        history = self.logic.undo_history(groupItemID) if groupItemID else None
        self.ui.undoToolButton.enabled = history is not None and history.canUndo()
        self.ui.redoToolButton.enabled = history is not None and history.canRedo()

    def onUndoButtonClicked(self) -> None:
        self._restoreContours(self.logic.undo_history(self._currentContourGroup()).undo)

    def onRedoButtonClicked(self) -> None:
        self._restoreContours(self.logic.undo_history(self._currentContourGroup()).redo)

    def _restoreContours(self, restore) -> None:
        """Runs the selected group's undo or redo, then brings the slice views to the contour it
        changed."""
        groupItemID = self._currentContourGroup()
        self._restoringContours = True
        try:
            pathPointIndex = restore()
        finally:
            self._restoringContours = False
        self._setUndoObservers()
        if pathPointIndex is not None:
            self._showPathPoint(pathPointIndex, self.logic.find_contour_at_path_point(groupItemID, pathPointIndex))
        self._checkCanSmooth()
        self._updateUndoRedoButtonStates()
        self._updateLoftPreview()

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

    def onContourGroupChanged(self, groupItemID: int) -> None:
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        pathNode = None
        if groupItemID:
            pathNodeID = shNode.GetItemAttribute(groupItemID, "SVSegmentation.PathNodeID")
            pathNode = slicer.mrmlScene.GetNodeByID(pathNodeID) if pathNodeID else None
            if pathNode is None:
                raise RuntimeError(
                    f"Contour group '{shNode.GetItemName(groupItemID)}' has no associated path "
                    "Every contour group must be linked to a path."
                )
        self._currentPathNode = pathNode
        self.ui.pathNameLabel.text = pathNode.GetName() if pathNode else ""
        # Keep Show Path in sync when the path's visibility is toggled elsewhere, e.g. its eye icon in
        # segmentationSHTreeViewSelector.
        self.removeObservers(self._syncVisibilityPathCheckBox)
        pathDisplayNode = pathNode.GetDisplayNode() if pathNode else None
        if pathDisplayNode is not None:
            self.addObserver(pathDisplayNode, vtk.vtkCommand.ModifiedEvent, self._syncVisibilityPathCheckBox)
        self._syncVisibilityPathCheckBox()
        if pathNode is not None:
            resliceSizeAttr = pathNode.GetAttribute("reslice_size")
            if resliceSizeAttr:
                self._parameterNode.resliceSize = float(resliceSizeAttr)
        self._updateResliceSliderRange()
        self._checkCanReslice()
        self._checkCanPlaceContour()
        self._checkCanSmooth()
        self._updateContourGroupTreeRoot(groupItemID)
        self._updateContourVisibility(groupItemID)
        # Update view layout
        self._setResliceLayoutActive(bool(groupItemID))
        self._updateReslice()
        self.ui.loftingParametersPushButton.enabled = bool(groupItemID)
        self._observeLoftPreview()
        self._updateLoftPreview()
        if groupItemID:
            self.logic.undo_history(groupItemID).reset()
        self._setUndoObservers()
        self._updateUndoRedoButtonStates()

    def _updateContourVisibility(self, groupItemID: int) -> None:
        """Shows the selected contour group's folder and contour nodes, and leaves every other group
        as it is.

        Other groups are deliberately not hidden: segmenting a branch at a junction means checking
        its first contours against the parent vessel's contours and lofted surface, and the lofts
        live under their group's folder, so hiding a folder hides its preview with it. Hiding each
        other group's contour nodes instead was rejected, since getting them back would then mean
        toggling every node. A whole group is hidden with its folder's eye icon in
        segmentationSHTreeViewSelector, which the next selection of another group leaves alone."""
        if not groupItemID:
            return
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        for contourNode in find_group_contour_nodes(shNode.GetItemName(groupItemID)):
            displayNode = contourNode.GetDisplayNode()
            if displayNode is not None:
                displayNode.SetVisibility(True)
        folderPlugin = slicer.qSlicerSubjectHierarchyPluginHandler.instance().pluginByName("Folder")
        folderPlugin.setDisplayVisibility(groupItemID, True)

    def _updateContourGroupTreeRoot(self, groupItemID: int) -> None:
        """Roots contourGroupSHTreeView at the selected contour group's folder so it shows only that
        group's contours. Empty if no group is selected."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        self.ui.contourGroupSHTreeView.setRootItem(groupItemID or shNode.GetInvalidItemID())

    def _hideContourTreeColumns(self) -> None:
        """Hides the contour list's visibility, ID, color, transform and description columns, which the
        tree shows again when contours are added to an empty group."""
        tree = self.ui.contourGroupSHTreeView
        tree.visibilityColumnVisible = False
        tree.idColumnVisible = False
        tree.colorColumnVisible = False
        tree.transformColumnVisible = False
        tree.descriptionColumnVisible = False

    def _syncVisibilityPathCheckBox(self, caller=None, event=None) -> None:
        """Reflects the current path node's display visibility in visibilityPathCheckBox,
        without re-triggering onVisibilityPathCheckBoxToggled."""
        checkBox = self.ui.visibilityPathCheckBox
        displayNode = self._currentPathNode.GetDisplayNode() if self._currentPathNode else None
        wasBlocked = checkBox.blockSignals(True)
        checkBox.enabled = displayNode is not None
        checkBox.checked = displayNode.GetVisibility() if displayNode is not None else False
        checkBox.blockSignals(wasBlocked)

    def onVisibilityPathCheckBoxToggled(self, checked: bool) -> None:
        displayNode = self._currentPathNode.GetDisplayNode() if self._currentPathNode else None
        if displayNode is not None:
            displayNode.SetVisibility(checked)
        if not checked or self._currentPathNode is None:
            return
        # A hidden parent folder (e.g. Paths) keeps the path hidden whatever its own visibility, so
        # tell the user which folder to show again.
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        itemID = shNode.GetItemParent(shNode.GetItemByDataNode(self._currentPathNode))
        while itemID and itemID != shNode.GetSceneItemID():
            folderDisplayNode = shNode.GetItemDataNode(itemID)
            if isinstance(folderDisplayNode, slicer.vtkMRMLFolderDisplayNode) and not folderDisplayNode.GetVisibility():
                slicer.util.warningDisplay(
                    f"The '{shNode.GetItemName(itemID)}' folder is hidden, so the path won't be shown. "
                    "Turn the folder's visibility back on in the tree above."
                )
                return
            itemID = shNode.GetItemParent(itemID)

    def onLoftingPreviewToggled(self, checked: bool) -> None:
        """Shows or hides the selected group's lofted preview, and only that group's: the other
        groups' previews stay as they were (see _updateLoftPreview)."""
        if checked:
            self._updateLoftPreview()
            return
        groupItemID = self._currentContourGroup()
        loftNode = self._groupLoftNode(groupItemID)
        displayNode = loftNode.GetDisplayNode() if loftNode is not None else None
        if displayNode is not None:
            displayNode.SetVisibility(False)
            displayNode.SetVisibility2D(False)

    def onLoftingParametersButtonClicked(self) -> None:
        """Edits the selected contour group's lofting parameters, then re-lofts the preview with them."""
        groupItemID = self._currentContourGroup()
        dlg = LoftingParametersDialog(self.logic.get_lofting_parameters(groupItemID))
        returncode, parameters = dlg.customexec_()
        if not returncode:
            return
        self.logic.set_lofting_parameters(groupItemID, parameters)
        self._updateLoftPreview()

    @staticmethod
    def _groupLoftNode(groupItemID: int) -> "slicer.vtkMRMLModelNode | None":
        """The contour group's lofted preview, or None if no group is given or it was never lofted."""
        if not groupItemID:
            return None
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        return find_group_loft_node(shNode.GetItemName(groupItemID))

    def _observeLoftPreview(self) -> None:
        """Keeps Lofting preview in step with the selected group's lofted preview, so hiding it with
        its eye icon unchecks the box. Without that, the box would stay checked and the next contour
        edit would re-loft the surface and show it again."""
        self.removeObservers(self._syncLoftingPreviewCheckBox)
        loftNode = self._groupLoftNode(self._currentContourGroup())
        displayNode = loftNode.GetDisplayNode() if loftNode is not None else None
        if displayNode is not None:
            self.addObserver(displayNode, vtk.vtkCommand.ModifiedEvent, self._syncLoftingPreviewCheckBox)
        self._syncLoftingPreviewCheckBox()

    def _syncLoftingPreviewCheckBox(self, caller=None, event=None) -> None:
        """Reflects whether the selected group's lofted preview is shown in loftingPreviewCheckBox,
        without re-triggering onLoftingPreviewToggled. A group never lofted starts unchecked; other
        groups' previews have no bearing on it."""
        loftNode = self._groupLoftNode(self._currentContourGroup())
        displayNode = loftNode.GetDisplayNode() if loftNode is not None else None
        checkBox = self.ui.loftingPreviewCheckBox
        wasBlocked = checkBox.blockSignals(True)
        checkBox.checked = displayNode is not None and bool(displayNode.GetVisibility())
        checkBox.blockSignals(wasBlocked)

    def _updateLoftPreview(self) -> None:
        """Re-lofts the selected contour group's surface while Lofting preview is checked, and shows
        in loftModelStatusLabel whether the group has a lofted model.

        Only the selected group's preview is touched. The others are left showing, so the first
        contours of a branch can be checked against its parent vessel's surface at the junction;
        each group's preview is hidden with Lofting preview while it is selected, or with its eye
        icon.

        Contour edits re-loft through _recordContourEdit and _restoreContours, so a drag re-lofts
        once on release."""
        groupItemID = self._currentContourGroup()
        lofting = groupItemID and self.ui.loftingPreviewCheckBox.checked
        if lofting:
            self.logic.loft_contour_group(groupItemID)
        loftNode = self._groupLoftNode(groupItemID)
        if lofting and loftNode is not None:
            # The first loft of a group creates its node, which had nothing to observe until now. Not
            # re-synced while there is no node: a group with fewer than two contours lofts nothing,
            # and the box must stay checked so its preview appears once the second contour is placed.
            self._observeLoftPreview()
        if not groupItemID:
            self.ui.loftModelStatusLabel.text = ""
        elif loftNode is None:
            self.ui.loftModelStatusLabel.text = "No lofted model"
        else:
            self.ui.loftModelStatusLabel.text = loftNode.GetName()

    def onNewGroupButtonClicked(self) -> None:
        dlg = CreateContourGroupDialog()
        returncode, name, pathNode = dlg.customexec_()
        if not returncode:
            return
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id() or shNode.GetSceneItemID()
        folderItemID = get_or_create_segmentations_folder(projectItemID)
        groupItemID = self.logic.create_contour_group(name, pathNode, folderItemID)
        self._updateSegmentationTree(selectItemID=groupItemID)

    def _checkCanPlaceContour(self) -> None:
        curveNode = self._currentPathNode
        numPoints = curveNode.GetCurve().GetNumberOfPoints() if curveNode else 0
        self.ui.placeContourPushButton.enabled = numPoints > 1
        self.ui.createContourPushButton.enabled = numPoints > 1

    def _updateAutomaticOptions(self, *_) -> None:
        """Show the checked method's options, and make Create Contour the interactive threshold toggle
        while Interactive is checked."""
        threshold = self.ui.thresholdRadioButton.checked
        self.ui.thresholdGroupBox.visible = threshold
        self.ui.levelSetGroupBox.visible = self.ui.levelSetRadioButton.checked
        interactive = threshold and self.ui.interactiveCheckBox.checked
        if not interactive:
            self._setInteractiveThreshold(False)
        self.ui.createContourPushButton.checkable = interactive

    def _checkCanSmooth(self, itemID=None) -> None:
        """Smoothing applies to the contour types drawn from a boundary. Circle/Ellipse are already
        smooth."""
        contourNode = self._currentContourNode()
        contourType = contourNode.GetAttribute("SVSegmentation.ContourType") if contourNode else None
        self.ui.smoothPushButton.enabled = contourType in (
            ContourType.POLYGON.value,
            ContourType.SPLINE_POLYGON.value,
            ContourType.POLYDATA.value,
        )

    def onContourTypeRadioButtonClicked(self, contourType: ContourType) -> None:
        """Converts the selected contour to the clicked type, fitted to its current shape. With no
        contour selected, the radio button only chooses the type of the next placed contour."""
        contourNode = self._currentContourNode()
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        if (
            contourNode is None
            or contourNode.GetAttribute("SVSegmentation.ContourType") == contourType.value
            or interactionNode.GetCurrentInteractionMode() == interactionNode.Place
        ):
            return
        newContourNode = self.logic.convert_contour(
            self._currentContourGroup(), contourNode, self._currentPathNode, contourType
        )
        self.ui.contourGroupSHTreeView.setCurrentNode(newContourNode)
        self._recordContourEdit()  # To support undo/redo of the conversion.
        self._checkCanSmooth()

    def onPlaceContourButtonClicked(self) -> None:
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        groupItemID = self._currentContourGroup()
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

        if not groupItemID or self._currentPathNode is None or contourType is None:
            return

        pathPointIndex = int(self.ui.resliceDoubleSlider.value)
        if self.logic.find_contour_at_path_point(groupItemID, pathPointIndex) is not None:
            logging.info(f"Place contour: a contour already exists at path point {pathPointIndex}.")
            return

        contourNode = self.logic.create_contour_node(groupItemID, contourType, pathPointIndex)
        self._placingContourNode = contourNode

        self.ui.contourGroupSHTreeView.setCurrentNode(contourNode)
        if slicer.mrmlScene.GetSubjectHierarchyNode().GetNumberOfItemChildren(groupItemID) == 1:
            self._hideContourTreeColumns()

        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        selectionNode.SetReferenceActivePlaceNodeID(contourNode.GetID())
        # Polygon/SplinePolygon are open-ended (user manually finishes placing points);
        # Circle/Ellipse have a fixed control-point count and exit place mode on their
        # own after the last point is placed
        interactionNode.SetPlaceModePersistence(contourType in (ContourType.POLYGON, ContourType.SPLINE_POLYGON))
        interactionNode.SetCurrentInteractionMode(interactionNode.Place)

    def onCreateAutomatedContourButtonClicked(self) -> None:
        """Creates threshold or level set contours at the current path point, or at the batch list's
        path points in batch mode, or toggles interactive threshold mode."""
        if self.ui.createContourPushButton.checkable:
            self._setInteractiveThreshold(self.ui.createContourPushButton.checked)
            return
        if self.ui.levelSetRadioButton.checked:
            createContour = self._createLevelSetContour
        elif self.ui.thresholdRadioButton.checked:
            createContour = lambda pathPointIndex: self._createThresholdContour(pathPointIndex, (0.0, 0.0))
        else:
            return
        if self._parameterNode.batchMode:
            maximum = int(self.ui.resliceDoubleSlider.maximum)
            pathPointIndices = self.logic.parse_batch_list(self._parameterNode.batchList, maximum)
            if not pathPointIndices or not all(0 <= i <= maximum for i in pathPointIndices):
                slicer.util.warningDisplay(f"The batch list must list path points between 0 and {maximum}.")
                return
            # A long batch is confirmed first.
            if len(pathPointIndices) > 50 and not slicer.util.confirmYesNoDisplay(
                f"There will be {len(pathPointIndices)} contours to create. Are you sure?"
            ):
                return
        else:
            pathPointIndices = [int(self.ui.resliceDoubleSlider.value)]
        self._createAutomaticContours(pathPointIndices, createContour)

    def _createAutomaticContours(self, pathPointIndices: list[int], createContour) -> None:
        """Creates a contour at each path point with createContour, records them as one undo step and
        selects the last one. A missing contour is reported only for a single path point."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        groupWasEmpty = shNode.GetNumberOfItemChildren(self._currentContourGroup()) == 0
        contourNode = None
        with slicer.util.tryWithErrorDisplay(_("Failed to create the contour."), waitCursor=True):
            for pathPointIndex in pathPointIndices:
                contourNode = createContour(pathPointIndex) or contourNode
        if contourNode is None:
            if len(pathPointIndices) == 1:
                slicer.util.warningDisplay(f"No contour found at path point {pathPointIndices[0]}.")
            return
        self._recordContourEdit()
        # New contours are shown in 2D; this hides those at other path points.
        self._updateReslice()
        self.ui.contourGroupSHTreeView.setCurrentNode(contourNode)
        if groupWasEmpty:
            self._hideContourTreeColumns()

    def _createThresholdContour(self, pathPointIndex: int, seed):
        """Creates the threshold contour at pathPointIndex closest to seed (u, v), at the slider's value."""
        return self.logic.create_threshold_contour(
            self._currentContourGroup(),
            self._currentPathNode,
            self._currentInputVolume(),
            pathPointIndex,
            self.ui.presetSliderWidget.value,
            self._parameterNode.resliceSize,
            numModes=self._parameterNode.fourierNumber if self._parameterNode.smoothContour else 0,
            numControlPoints=self._parameterNode.controlPointNumber if self._parameterNode.convertToSpline else 0,
            seed=seed,
        )

    def _createLevelSetContour(self, pathPointIndex: int):
        """Creates the level set contour at pathPointIndex."""
        levelSetParameters = {
            "radius": self._parameterNode.levelSetSeedRadius,
            "sigma_feature1": self._parameterNode.levelSetStageOneBlurFeature,
            "sigma_advection1": self._parameterNode.levelSetStageOneBlurAdvection,
            "kc": self._parameterNode.levelSetKthr,
            "exp_rising": self._parameterNode.levelSetExpRise,
            "exp_falling": self._parameterNode.levelSetExpFall,
            "max_iterations1": self._parameterNode.levelSetStageOneMaxIterations,
            "max_error1": self._parameterNode.levelSetStageOneMaxError,
            "sigma_feature2": self._parameterNode.levelSetStageTwoBlurFeature,
            "sigma_advection2": self._parameterNode.levelSetStageTwoBlurAdvection,
            "kupp": self._parameterNode.levelSetKupp,
            "klow": self._parameterNode.levelSetKlow,
            "max_iterations2": self._parameterNode.levelSetStageTwoMaxIterations,
            "max_error2": self._parameterNode.levelSetStageTwoMaxError,
        }
        return self.logic.create_level_set_contour(
            self._currentContourGroup(),
            self._currentPathNode,
            self._currentInputVolume(),
            pathPointIndex,
            self._parameterNode.resliceSize,
            levelSetParameters,
            numModes=self._parameterNode.fourierNumber if self._parameterNode.smoothContour else 0,
            numControlPoints=self._parameterNode.controlPointNumber if self._parameterNode.convertToSpline else 0,
        )

    def _setInteractiveThreshold(self, active: bool) -> None:
        """Starts or ends interactive threshold mode, in which a left drag in Red or Yellow sets the
        threshold (_onThresholdMouseEvent). Window/level dragging is off while it is active."""
        self.ui.createContourPushButton.checked = active
        self.removeObservers(self._onThresholdMouseEvent)
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            return
        for sliceViewName in ('Red', 'Yellow'):
            sliceWidget = layoutManager.sliceWidget(sliceViewName)
            if sliceWidget is None:
                continue
            sliceView = sliceWidget.sliceView()
            interactorObserver = sliceView.interactorObserver()
            interactorObserver.SetActionEnabled(interactorObserver.AdjustWindowLevelBackground, not active)
            if active:
                # Priority, so the press is seen before Slicer's own interaction.
                for event in (
                    vtk.vtkCommand.LeftButtonPressEvent,
                    vtk.vtkCommand.MouseMoveEvent,
                    vtk.vtkCommand.LeftButtonReleaseEvent,
                ):
                    self.addObserver(sliceView.interactor(), event, self._onThresholdMouseEvent, priority=1.0)
        if not active:
            self._thresholdDrag = None
            self.logic.show_threshold_preview(None)

    def _onThresholdMouseEvent(self, caller, event) -> None:
        """Interactive threshold: the press sets the seed, and dragging up raises the value and down
        lowers it; the release creates the contour."""
        x, y = caller.GetEventPosition()
        if event == "LeftButtonPressEvent":
            groupItemID = self._currentContourGroup()
            volumeNode = self._currentInputVolume()
            if not groupItemID or self._currentPathNode is None or volumeNode is None:
                return
            pathPointIndex = int(self.ui.resliceDoubleSlider.value)
            frame = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(self._currentPathNode, pathPointIndex)
            image = reslice_image(volumeNode, frame, self._parameterNode.resliceSize)
            # The seed is the clicked point's (u, v) on the path point's plane.
            layoutManager = slicer.app.layoutManager()
            for sliceViewName in ('Red', 'Yellow'):
                sliceWidget = layoutManager.sliceWidget(sliceViewName)
                if sliceWidget is not None and sliceWidget.sliceView().interactor() == caller:
                    xyToRAS = sliceWidget.mrmlSliceNode().GetXYToRAS()
            offset = np.array(xyToRAS.MultiplyPoint((x, y, 0.0, 1.0))[:3]) - frame.pos
            seed = (float(offset @ frame.rotation), float(offset @ frame.binormal))
            low, high = image.GetScalarRange()
            self.ui.presetSliderWidget.value = 0.5 * (low + high)
            self.logic.show_threshold_preview(image, frame, 0.5 * (low + high), seed)
            self._thresholdDrag = (frame, image, seed, y)
        elif self._thresholdDrag is not None:
            frame, image, seed, pressY = self._thresholdDrag
            if event == "MouseMoveEvent":
                low, high = image.GetScalarRange()
                value = 0.5 * (low + high) + 0.5 * (y - pressY) / 100.0 * (high - low)
                value = min(max(value, low), high)
                self.ui.presetSliderWidget.value = value
                self.logic.show_threshold_preview(image, frame, value, seed)
            else:
                self._thresholdDrag = None
                self.logic.show_threshold_preview(None)
                self._createAutomaticContours(
                    [int(self.ui.resliceDoubleSlider.value)],
                    lambda pathPointIndex: self._createThresholdContour(pathPointIndex, seed),
                )

    def _stopContourPlacement(self) -> None:
        """Leaves place mode; _onInteractionModeChanged then keeps or removes the contour."""
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        if interactionNode.GetCurrentInteractionMode() == interactionNode.Place:
            interactionNode.SwitchToViewTransformMode()

    def _onInteractionModeChanged(self, caller, event) -> None:
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        placing = interactionNode.GetCurrentInteractionMode() == interactionNode.Place
        if not placing:
            # Placement can be left early (e.g. Escape), so remove a contour that was not finished:
            # a Circle needs its 2 points, and every other type 3 (an Ellipse's fixed count, or enough
            # for a Polygon/SplinePoly to enclose an area).
            contourNode, self._placingContourNode = self._placingContourNode, None
            if contourNode is not None and contourNode.GetNumberOfDefinedControlPoints() < (
                2 if contourNode.GetAttribute("SVSegmentation.ContourType") == ContourType.CIRCLE.value else 3
            ):
                self._clearContourSelection()  # So the tree doesn't reslice onto a neighbouring contour.
                slicer.mrmlScene.RemoveNode(contourNode)
            self._recordContourEdit()

    def onInputVolumeChanged(self, volumeNode) -> None:
        if volumeNode is not None:
            # The threshold value ranges over the volume's intensities, starting at the middle.
            low, high = volumeNode.GetImageData().GetScalarRange()
            slider = self.ui.presetSliderWidget
            slider.decimals = 1
            slider.minimum = low
            slider.maximum = high
            slider.value = 0.5 * (low + high)
            # Yellow starts on the plain volume like the others: the gradient magnitude it shows while
            # reslicing is computed per cross-section, and _updateReslice below puts it in place.
            for sliceViewName in ('Red', 'Yellow', 'Green'):
                slicer.util.getNode(f'vtkMRMLSliceCompositeNode{sliceViewName}').SetBackgroundVolumeID(volumeNode.GetID())
        self._checkCanReslice()
        self._updateReslice()

    def onResliceSliderValueChanged(self, value: float) -> None:
        """Reslices onto the new path point and selects the contour placed there, or clears the
        selection if there is none."""
        groupItemID = self._currentContourGroup()
        contourNode = self.logic.find_contour_at_path_point(groupItemID, int(value)) if groupItemID else None
        if contourNode is None:
            self._clearContourSelection()
        else:
            self.ui.contourGroupSHTreeView.setCurrentNode(contourNode)
        self._updateReslice(value)

    def _clearContourSelection(self) -> None:
        """Deselects whatever is current in contourGroupSHTreeView."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        self.ui.contourGroupSHTreeView.setCurrentItem(shNode.GetInvalidItemID())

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
        volumeNode = self._currentInputVolume()
        canReslice = bool(curveNode and volumeNode)
        numPoints = curveNode.GetCurve().GetNumberOfPoints() if canReslice else 0
        self.ui.resliceDoubleSlider.enabled = canReslice and numPoints > 1
        self.ui.sliceSizeDoubleSpinBox.enabled = canReslice

    def _updateReslice(self, sliderValue: float | None = None) -> None:
        curveNode = self._currentPathNode
        volumeNode = self._currentInputVolume()
        if not curveNode or not volumeNode:
            return
        if sliderValue is None:
            sliderValue = self.ui.resliceDoubleSlider.value
        resliceSize = self.ui.sliceSizeDoubleSpinBox.value
        path_logic = slicer.util.getModuleLogic("SVPathPlanning")
        redSliceNode = slicer.mrmlScene.GetNodeByID("vtkMRMLSliceNodeRed")
        yellowSliceNode = slicer.mrmlScene.GetNodeByID("vtkMRMLSliceNodeYellow")
        path_logic.updateReslice(curveNode, resliceSize, redSliceNode, sliderValue)
        path_logic.updateReslice(curveNode, resliceSize, yellowSliceNode, sliderValue)
        # Polydata contours are projected onto the slice views, so only the one at this path point is shown.
        groupItemID = self._currentContourGroup()
        if groupItemID:
            shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
            for contourNode in find_group_contour_nodes(shNode.GetItemName(groupItemID)):
                if contourNode.GetAttribute("SVSegmentation.ContourType") == ContourType.POLYDATA.value:
                    contourNode.GetDisplayNode().SetVisibility2D(
                        int(contourNode.GetAttribute("SVSegmentation.PathPointIndex")) == int(sliderValue)
                    )
        # Show this cross-section's gradient magnitude in Yellow's background, to help place contours, only
        # while the reslice layout is active, since leaving it restores Yellow's plain volume.
        if self._previousLayout is not None:
            gradientVolumeNode = path_logic.updateResliceGradientVolume(volumeNode, yellowSliceNode)
            if gradientVolumeNode is not None:
                slicer.util.getNode('vtkMRMLSliceCompositeNodeYellow').SetBackgroundVolumeID(gradientVolumeNode.GetID())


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
        # Per-group undo/redo history, keyed by contour group item ID.
        self._undoHistories: dict[int, UndoHistory] = {}
        # Helper model node showing the interactive threshold's isoline (see show_threshold_preview).
        self._thresholdPreviewNode = None

    def getParameterNode(self):
        return SVSegmentationParameterNode(super().getParameterNode())

    def create_contour_group(self, name: str, pathNode, segmentationsFolderItemID: int) -> int:
        """Create a new contour-group folder associated with a path curve node, and return its item
        id. The caller is responsible for `name` being unique among the folder's contour groups."""
        return create_contour_group(name, pathNode, segmentationsFolderItemID)

    def create_contour_node(
        self, groupItemID: int, contourType: ContourType, pathPointIndex: int
    ) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode":
        """Create a new contour node of the given style (markups, or a model for a polydata contour),
        belonging to the contour group folder groupItemID, at the given dense path-point index."""
        return create_contour_node(groupItemID, contourType, pathPointIndex)

    def list_contour_group_items(self, segmentationsFolderItemID: int) -> list[int]:
        """The contour group folder items under a project's "Segmentations" folder. Exposed on the
        logic so SVHome can reach it without importing this module's package."""
        return list_contour_group_items(segmentationsFolderItemID)

    def read_legacy_contour_group(
        self, filePath, segmentationsFolderItemID: int, pathNodes: list | None = None, name: str | None = None
    ) -> int:
        """Load a SimVascular .ctgr file as a contour group named name (the file stem by default),
        returning its folder item id (0 on failure). SVHome calls this to load or import a legacy file."""
        return read_legacy_ctgr_file(filePath, segmentationsFolderItemID, pathNodes, name)

    def write_legacy_contour_group(self, groupItemID: int, filePath) -> None:
        """Write a contour group out as a SimVascular .ctgr file. SVHome calls this while saving a
        legacy project."""
        write_legacy_ctgr_file(groupItemID, filePath)

    def get_lofting_parameters(self, groupItemID: int) -> dict[str, str]:
        """A contour group's lofting parameters, with defaults for any it does not set."""
        return get_lofting_parameters(groupItemID)

    def set_lofting_parameters(self, groupItemID: int, parameters: dict[str, str]) -> None:
        """Store lofting parameters on a contour group as its SVSegmentation.Lofting.<name> item
        attributes."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        for name, value in parameters.items():
            shNode.SetItemAttribute(groupItemID, f"SVSegmentation.Lofting.{name}", value)

    def find_contour_at_path_point(
        self, groupItemID: int, pathPointIndex: int
    ) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode | None":
        """The contour node (markups, or model for a polydata contour) in a contour group placed at the
        given dense path-point index, or None."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        for node in find_group_contour_nodes(shNode.GetItemName(groupItemID)):
            if int(node.GetAttribute("SVSegmentation.PathPointIndex")) == pathPointIndex:
                return node
        return None

    def get_contour_points_in_path_frame(self, contourNode, pathNode) -> list[tuple[float, float]]:
        """The contour's control points, or a polydata contour's polyline points, as (u, v) coordinates
        in the reslice plane it was placed on: u along the path frame's rotation axis, v along its
        binormal. Frame-relative coordinates let the same shape be re-placed on another path point's
        plane (see paste_contour_points_in_path_frame)."""
        pathPointIndex = int(contourNode.GetAttribute("SVSegmentation.PathPointIndex"))
        frame = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pathPointIndex)
        points = []
        for position in self._contour_points(contourNode):
            offset = np.array(position) - frame.pos
            points.append((float(np.dot(offset, frame.rotation)), float(np.dot(offset, frame.binormal))))
        return points

    @staticmethod
    def _contour_points(contourNode) -> list:
        """A markups contour's control points, or a polydata contour's polyline points (world)."""
        if contourNode.GetAttribute("SVSegmentation.ContourType") == ContourType.POLYDATA.value:
            return [tuple(point) for point in vtk_to_numpy(contourNode.GetPolyData().GetPoints().GetData())]
        return [
            tuple(contourNode.GetNthControlPointPositionWorld(i))
            for i in range(contourNode.GetNumberOfControlPoints())
        ]

    def paste_contour_points_in_path_frame(
        self, groupItemID: int, pathNode, contourType: ContourType, points, pathPointIndex: int
    ) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode":
        """Create a contour of the given style at pathPointIndex, with its control points (or a polydata
        contour's polyline points) at the given in-plane (u, v) coordinates of that path point's reslice
        plane (see get_contour_points_in_path_frame)."""
        frame = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pathPointIndex)
        worldPoints = [frame.pos + u * frame.rotation + v * frame.binormal for u, v in points]
        return self._create_contour_with_points(groupItemID, pathNode, contourType, worldPoints, pathPointIndex)

    def convert_contour(
        self, groupItemID: int, contourNode, pathNode, contourType: ContourType, splineControlPointCount: int = 10
    ) -> "slicer.vtkMRMLMarkupsNode":
        """Replaces a contour with a markups contour of another type fitted to its shape on the same
        reslice plane (see fit_contour_points), and returns the new contour node. Between Polygon and
        SplinePolygon the control points are kept, as the two differ only in interpolation."""
        boundarySampleCount = 100
        pathPointIndex = int(contourNode.GetAttribute("SVSegmentation.PathPointIndex"))
        curveTypes = (ContourType.POLYGON.value, ContourType.SPLINE_POLYGON.value)
        if contourNode.GetAttribute("SVSegmentation.ContourType") in curveTypes and contourType.value in curveTypes:
            newContourNode = self._create_contour_with_points(
                groupItemID, pathNode, contourType, self._contour_points(contourNode), pathPointIndex
            )
            slicer.mrmlScene.RemoveNode(contourNode)
            return newContourNode
        frame = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pathPointIndex)
        offsets = np.asarray(contour_boundary_points(contourNode, boundarySampleCount), dtype=float) - frame.pos
        boundaryUV = np.column_stack([offsets @ frame.rotation, offsets @ frame.binormal])
        newContourNode = self.paste_contour_points_in_path_frame(
            groupItemID,
            pathNode,
            contourType,
            fit_contour_points(boundaryUV, contourType, splineControlPointCount),
            pathPointIndex,
        )
        slicer.mrmlScene.RemoveNode(contourNode)
        return newContourNode

    def _create_contour_with_points(
        self, groupItemID: int, pathNode, contourType: ContourType, worldPoints, pathPointIndex: int
    ) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode":
        """Create a contour of the given style at pathPointIndex with control points at worldPoints, or
        a polydata contour whose polyline runs through them, for contours that are not drawn with the
        placement widget (pasted, thresholded or restored by undo/redo)."""
        contourNode = self.create_contour_node(groupItemID, contourType, pathPointIndex)
        if contourType == ContourType.POLYDATA:
            contourNode.SetAndObservePolyData(create_closed_polyline(worldPoints))
            return contourNode
        # SetControlPointPositionsWorld replaces the whole point list; SetNthControlPointPositionWorld
        # can't be used here because create_contour_node returns a node with no control points yet.
        vtkPoints = vtk.vtkPoints()
        for position in worldPoints:
            vtkPoints.InsertNextPoint(*position)
        contourNode.SetControlPointPositionsWorld(vtkPoints)
        # A circle's 2 control points don't determine a plane on their own, and an ellipse stores its
        # orientation explicitly. contour_io._loadContour applies the same fix-up when reading a .ctgr.
        if contourType in (ContourType.CIRCLE, ContourType.ELLIPSE):
            frame = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pathPointIndex)
            contourNode.SetNormalWorld(list(frame.tangent))
        # create_contour_node leaves display nodes to the placement widget, which these contours never
        # go through.
        contourNode.CreateDefaultDisplayNodes()
        contourNode.GetDisplayNode().SetPropertiesLabelVisibility(False)
        return contourNode

    def snapshot_contour_group(self, groupItemID: int) -> dict[int, ContourSnapshot]:
        """The group's contours as ContourSnapshots keyed by path point index."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        return {
            int(node.GetAttribute("SVSegmentation.PathPointIndex")): ContourSnapshot(
                contourType=node.GetAttribute("SVSegmentation.ContourType"),
                positions=tuple(self._contour_points(node)),
                method=node.GetAttribute("SVSegmentation.ContourMethod"),
            )
            for node in find_group_contour_nodes(shNode.GetItemName(groupItemID))
        }

    def restore_contour_group(self, groupItemID: int, snapshot: dict[int, ContourSnapshot]) -> int | None:
        """Makes the group's contours match snapshot, touching only the contours that differ.
        Returns the lowest path point index whose contour changed, or None if none did."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        pathNode = slicer.mrmlScene.GetNodeByID(shNode.GetItemAttribute(groupItemID, "SVSegmentation.PathNodeID"))
        current = self.snapshot_contour_group(groupItemID)
        changed = [i for i in sorted(current.keys() | snapshot.keys()) if current.get(i) != snapshot.get(i)]
        # A contour whose type changed is a different node class, so it is recreated rather than having
        # its points overwritten.
        for node in find_group_contour_nodes(shNode.GetItemName(groupItemID)):
            pathPointIndex = int(node.GetAttribute("SVSegmentation.PathPointIndex"))
            target = snapshot.get(pathPointIndex)
            if target is None or target.contourType != current[pathPointIndex].contourType:
                slicer.mrmlScene.RemoveNode(node)
                continue
            if target.positions != current[pathPointIndex].positions:
                if target.contourType == ContourType.POLYDATA.value:
                    node.SetAndObservePolyData(create_closed_polyline(target.positions))
                else:
                    vtkPoints = vtk.vtkPoints()
                    for position in target.positions:
                        vtkPoints.InsertNextPoint(*position)
                    node.SetControlPointPositionsWorld(vtkPoints)
            set_contour_method(node, target.method)
        for pathPointIndex, contour in snapshot.items():
            if pathPointIndex in current and current[pathPointIndex].contourType == contour.contourType:
                continue
            contourNode = self._create_contour_with_points(
                groupItemID, pathNode, ContourType(contour.contourType), contour.positions, pathPointIndex
            )
            set_contour_method(contourNode, contour.method)
        return changed[0] if changed else None

    def undo_history(self, groupItemID: int) -> UndoHistory:
        """The group's undo/redo history, created on first use. Its undo/redo return the lowest path
        point index whose contour changed (see restore_contour_group)."""
        if groupItemID not in self._undoHistories:
            self._undoHistories[groupItemID] = UndoHistory(
                lambda: self.snapshot_contour_group(groupItemID),
                lambda snapshot: self.restore_contour_group(groupItemID, snapshot),
                depth=SV_SEGMENTATION_UNDO_HISTORY_DEPTH,
            )
        return self._undoHistories[groupItemID]

    def clear_undo_history(self) -> None:
        self._undoHistories.clear()

    def smooth_contour(
        self, contourNode: "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode", numModes: int = 4
    ) -> None:
        """Low-pass filters a contour by keeping only the first `numModes` Fourier modes of its
        boundary, then moving its control points, or a polydata contour's polyline points, onto the
        filtered curve.

        The contour's method gets " + Smoothed" appended to it.
        """
        fftSampleCount = 2048  # cvMath::smoothCurve's numInterpPts

        # The rendered curve or polyline. The sample count only applies to a Circle/Ellipse, which are not smoothed.
        points = np.array(contour_boundary_points(contourNode, fftSampleCount), dtype=float)
        if len(points) < 3:
            return

        # Uniform arc length resample. It must be periodic with phase 0 sampled once, or the closing
        # step rings the entire contour and every harmonic comes out shifted.
        samples = resample_closed_boundary(points, fftSampleCount)

        # Keep the first numModes terms, drop the rest.
        # Scaled to SimVascular's convention: a0 = X0/N, and aj = 2*Re(Xj)/N, bj = -2*Im(Xj)/N.
        coefficients = np.fft.rfft(samples, axis=0)[:numModes].copy()
        coefficients[1:] *= 2.0
        coefficients /= fftSampleCount

        # Re-place the same number of control points or polyline points, evenly spaced around the smoothed curve
        isPolyDataContour = contourNode.GetAttribute("SVSegmentation.ContourType") == ContourType.POLYDATA.value
        numPoints = len(points) if isPolyDataContour else contourNode.GetNumberOfControlPoints()
        phase = np.outer(np.arange(numPoints) / numPoints, np.arange(len(coefficients)))
        smoothed = np.real(np.exp(2j * np.pi * phase) @ coefficients)

        wasModifying = contourNode.StartModify()
        if isPolyDataContour:
            contourNode.SetAndObservePolyData(create_closed_polyline(smoothed))
        else:
            for i, position in enumerate(smoothed):
                contourNode.SetNthControlPointPositionWorld(i, *position)
        method = contourNode.GetAttribute("SVSegmentation.ContourMethod")
        if "Smoothed" not in method:
            contourNode.SetAttribute("SVSegmentation.ContourMethod", f"{method} + Smoothed")
        contourNode.EndModify(wasModifying)

    @staticmethod
    def parse_batch_list(batchList: str, maxPathPointIndex: int) -> list[int]:
        """Path point indices of a batch list of indices and first:last or first:step:last ranges,
        separated by spaces or commas, where "begin" and "end" are the first and last path points. A
        range always includes its last index."""
        batchList = batchList.replace("begin", "0").replace("end", str(maxPathPointIndex))
        pathPointIndices = []
        for entry in batchList.replace(",", " ").split():
            numbers = [int(number) for number in entry.split(":")]
            step = numbers[1] if len(numbers) == 3 else 1
            pathPointIndices.extend(range(numbers[0], numbers[-1] + 1, step))
            if not pathPointIndices or pathPointIndices[-1] != numbers[-1]:
                pathPointIndices.append(numbers[-1])
        return pathPointIndices

    def create_threshold_contour(
        self,
        groupItemID: int,
        pathNode,
        volumeNode,
        pathPointIndex: int,
        thresholdValue: float,
        resliceSize: float,
        numModes: int = 0,
        numControlPoints: int = 0,
        seed=(0.0, 0.0),
    ) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode | None":
        """Contours volumeNode at thresholdValue on the reslice plane of the path point at pathPointIndex,
        taking the isoline closest to seed (u, v), by default the path point, and replacing the group's
        contour there. The result is a polydata contour, smoothed with numModes Fourier modes
        if given, and converted to a SplinePolygon with numControlPoints control points if given.
        Returns the contour node, or None if no contour is found."""
        frame = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pathPointIndex)
        pointsUV = self._threshold_contour_points(reslice_image(volumeNode, frame, resliceSize), thresholdValue, seed)
        return self._add_automatic_contour(
            groupItemID, pathNode, pathPointIndex, pointsUV, "Threshold", numModes, numControlPoints
        )

    def create_level_set_contour(
        self,
        groupItemID: int,
        pathNode,
        volumeNode,
        pathPointIndex: int,
        resliceSize: float,
        levelSetParameters: dict,
        numModes: int = 0,
        numControlPoints: int = 0,
    ) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode | None":
        """Contours volumeNode with SimVascular's two stage level set, seeded at the path point at
        pathPointIndex on its reslice plane, replacing the group's contour there. levelSetParameters are
        the keyword arguments of sv.segmentation.level_set.
        Returns the contour node, or None if no contour is found."""
        import sv

        frame = slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, pathPointIndex)
        image = reslice_image(volumeNode, frame, resliceSize)
        pointsUV = np.array(sv.segmentation.level_set(image, **levelSetParameters), dtype=float).reshape(-1, 2)
        return self._add_automatic_contour(
            groupItemID, pathNode, pathPointIndex, pointsUV, "LevelSet", numModes, numControlPoints
        )

    def _add_automatic_contour(
        self, groupItemID: int, pathNode, pathPointIndex: int, pointsUV, method: str, numModes: int, numControlPoints: int
    ) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode | None":
        """Replaces the group's contour at pathPointIndex with a polydata contour through pointsUV, with
        the given method, then smooths and converts it to a SplinePolygon if asked. Returns None for
        fewer than 3 points."""
        # A curve with fewer than 3 points cannot enclose an area, so it is not a valid contour.
        if len(pointsUV) < 3:
            return None
        
        # Remove any existing contour at that path point
        existingContourNode = self.find_contour_at_path_point(groupItemID, pathPointIndex)
        if existingContourNode is not None:
            slicer.mrmlScene.RemoveNode(existingContourNode)
        # Places the (u, v) points on the path point's plane in world coordinates.
        polyDataContourNode = self.paste_contour_points_in_path_frame(
            groupItemID, pathNode, ContourType.POLYDATA, pointsUV, pathPointIndex
        )
        set_contour_method(polyDataContourNode, method)
        # Smoothing appends " + Smoothed" to the method.
        if numModes:
            self.smooth_contour(polyDataContourNode, numModes)
        if not numControlPoints:
            return polyDataContourNode
        # The conversion makes a new node, so the method is carried over to it.
        method = polyDataContourNode.GetAttribute("SVSegmentation.ContourMethod")
        splineContourNode = self.convert_contour(
            groupItemID, polyDataContourNode, pathNode, ContourType.SPLINE_POLYGON, numControlPoints
        )
        set_contour_method(splineContourNode, method)
        return splineContourNode

    def show_threshold_preview(self, image, frame=None, thresholdValue: float = 0.0, seed=(0.0, 0.0)) -> None:
        """Shows the isoline of image (a reslice_image at frame) at thresholdValue closest to seed in a
        helper model node, drawn in 2D like a polydata contour. It has no contour attributes, so it is
        not part of any group. With image None, the node is removed."""
        if image is None:
            if self._thresholdPreviewNode is not None:
                slicer.mrmlScene.RemoveNode(self._thresholdPreviewNode)
                self._thresholdPreviewNode = None
            return
        if self._thresholdPreviewNode is None:
            self._thresholdPreviewNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "ThresholdPreview")
            self._thresholdPreviewNode.SetHideFromEditors(True)
            self._thresholdPreviewNode.SetSaveWithScene(False)
            self._thresholdPreviewNode.CreateDefaultDisplayNodes()
            displayNode = self._thresholdPreviewNode.GetDisplayNode()
            displayNode.SetSliceDisplayModeToProjection()
            displayNode.SetVisibility2D(True)
            displayNode.SetVisibility3D(False)
            displayNode.SetColor(1.0, 1.0, 0.0)
            displayNode.SetLineWidth(2)
        pointsUV = self._threshold_contour_points(image, thresholdValue, seed)
        if len(pointsUV) < 3:
            self._thresholdPreviewNode.SetAndObservePolyData(vtk.vtkPolyData())
            return
        worldPoints = [frame.pos + u * frame.rotation + v * frame.binormal for u, v in pointsUV]
        self._thresholdPreviewNode.SetAndObservePolyData(create_closed_polyline(worldPoints))

    @staticmethod
    def _threshold_contour_points(image: vtk.vtkImageData, thresholdValue: float, seed=(0.0, 0.0)) -> np.ndarray:
        """The isoline of image at thresholdValue closest to seed (u, v), as ordered (u, v) points."""
        contourFilter = vtk.vtkContourFilter()
        contourFilter.SetInputData(image)
        contourFilter.SetValue(0, thresholdValue)
        connectivityFilter = vtk.vtkPolyDataConnectivityFilter()
        connectivityFilter.SetInputConnection(contourFilter.GetOutputPort())
        connectivityFilter.SetExtractionModeToClosestPointRegion()
        connectivityFilter.SetClosestPoint(seed[0], seed[1], 0.0)
        # Joins the region's line segments into a polyline, in order.
        stripper = vtk.vtkStripper()
        stripper.SetInputConnection(connectivityFilter.GetOutputPort())
        stripper.JoinContiguousSegmentsOn()
        stripper.Update()
        polyline = stripper.GetOutput()
        if polyline.GetNumberOfCells() == 0:
            return np.zeros((0, 2))
        cellPointIDs = polyline.GetCell(0).GetPointIds()
        pointIDs = [cellPointIDs.GetId(i) for i in range(cellPointIDs.GetNumberOfIds())]
        # A closed polyline repeats its first point at the end.
        if pointIDs[0] == pointIDs[-1]:
            pointIDs = pointIDs[:-1]
        return vtk_to_numpy(polyline.GetPoints().GetData())[pointIDs, :2]

    def loft_contour_group(self, groupItemID: int) -> "slicer.vtkMRMLModelNode | None":
        """Loft a contour group's contours into its preview surface model node, creating that node on
        first use, and return it. Returns None, leaving any existing surface untouched, if the group
        has fewer than two usable contours.
        """
        surface = loft_contour_group(groupItemID, get_lofting_parameters(groupItemID))
        if surface is None:
            return None

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        groupName = shNode.GetItemName(groupItemID)
        loftNode = find_group_loft_node(groupName)
        if loftNode is None:
            loftNode = slicer.mrmlScene.AddNewNodeByClass(
                "vtkMRMLModelNode", f"{groupName}_lofted"
            )
            loftNode.SetAttribute("SVLoftPreview", "1")
            loftNode.SetAttribute("SVSegmentation.ContourGroupName", groupName)
            shNode.SetItemParent(shNode.GetItemByDataNode(loftNode), groupItemID)
            loftNode.CreateDefaultDisplayNodes()

        loftNode.SetAndObservePolyData(surface)
        loftNode.GetDisplayNode().SetVisibility(True)
        loftNode.GetDisplayNode().SetVisibility2D(True)
        return loftNode


#
# SVSegmentationTest
#


class SVSegmentationTest(ScriptedLoadableModuleTest):
    """
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        slicer.mrmlScene.Clear()

    def runTest(self):
        for test in (
            self.test_contour_group,
            self.test_contour_points_in_path_frame,
            self.test_smooth_contour,
            self.test_parse_batch_list,
            self.test_threshold_contour,
            self.test_undo,
            self.test_loft_and_legacy_io,
        ):
            self.setUp()
            test()

    @staticmethod
    def _straightPath():
        """A Kochanek path along A from y = 0 to 20, with 101 path points."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = shNode.CreateFolderItem(shNode.GetSceneItemID(), "Paths")
        pathLogic = slicer.util.getModuleLogic("SVPathPlanning")
        pathNode = pathLogic.create_path("path", 2, "Total Number", 101, folderItemID)
        for y in (0.0, 10.0, 20.0):
            pathNode.AddControlPoint(0.0, y, 0.0)
        pathLogic.recompute_path_if_needed(pathNode)
        return pathNode

    @staticmethod
    def _newGroup(pathNode, name: str = "group") -> int:
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        segmentationsFolderItemID = get_or_create_segmentations_folder(shNode.GetSceneItemID())
        return SVSegmentationLogic().create_contour_group(name, pathNode, segmentationsFolderItemID)

    @staticmethod
    def _pasteCircle(groupItemID, pathNode, pathPointIndex, radii, contourType=ContourType.POLYGON):
        """A contour through len(radii) points at those radii, evenly around the path point."""
        angles = np.linspace(0.0, 2.0 * np.pi, len(radii), endpoint=False)
        points = [(r * np.cos(a), r * np.sin(a)) for r, a in zip(radii, angles)]
        return SVSegmentationLogic().paste_contour_points_in_path_frame(
            groupItemID, pathNode, contourType, points, pathPointIndex
        )

    @staticmethod
    def _radii(contourNode, pathNode) -> np.ndarray:
        uv = SVSegmentationLogic().get_contour_points_in_path_frame(contourNode, pathNode)
        return np.linalg.norm(uv, axis=1)

    def test_contour_group(self):
        """Contour group and contour node attributes, contour order and lofting parameters."""
        logic = SVSegmentationLogic()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        pathNode = self._straightPath()
        groupItemID = self._newGroup(pathNode)
        self.assertEqual(shNode.GetItemAttribute(groupItemID, "SVContourGroup"), "1")
        self.assertEqual(shNode.GetItemAttribute(groupItemID, "SVSegmentation.PathNodeID"), pathNode.GetID())
        self.assertEqual(logic.list_contour_group_items(shNode.GetItemParent(groupItemID)), [groupItemID])

        later = logic.create_contour_node(groupItemID, ContourType.SPLINE_POLYGON, 60)
        earlier = logic.create_contour_node(groupItemID, ContourType.POLYGON, 20)
        self.assertTrue(earlier.IsA("vtkMRMLMarkupsClosedCurveNode"))
        self.assertEqual(earlier.GetAttribute("SVContour"), "1")
        self.assertEqual(earlier.GetAttribute("SVSegmentation.ContourGroupName"), "group")
        self.assertEqual(earlier.GetAttribute("SVSegmentation.ContourType"), "Polygon")
        self.assertEqual(earlier.GetAttribute("SVSegmentation.PathPointIndex"), "20")
        self.assertEqual(earlier.GetAttribute("SVSegmentation.ContourMethod"), "Manual")
        childItemIDs = vtk.vtkIdList()
        shNode.GetItemChildren(groupItemID, childItemIDs)
        children = [shNode.GetItemDataNode(childItemIDs.GetId(i)) for i in range(childItemIDs.GetNumberOfIds())]
        self.assertEqual(children, [earlier, later])
        self.assertIs(logic.find_contour_at_path_point(groupItemID, 60), later)
        self.assertIsNone(logic.find_contour_at_path_point(groupItemID, 40))

        self.assertEqual(logic.get_lofting_parameters(groupItemID), LOFTING_PARAMETER_DEFAULTS)
        logic.set_lofting_parameters(groupItemID, {"sampling": "30"})
        parameters = logic.get_lofting_parameters(groupItemID)
        self.assertEqual(parameters["sampling"], "30")
        self.assertEqual(parameters["method"], LOFTING_PARAMETER_DEFAULTS["method"])
        self.delayDisplay("Test passed")

    def test_contour_points_in_path_frame(self):
        """A contour's in-plane points paste onto another path point's plane, and converting a contour
        keeps its shape."""
        logic = SVSegmentationLogic()
        pathNode = self._straightPath()
        groupItemID = self._newGroup(pathNode)
        contourNode = self._pasteCircle(groupItemID, pathNode, 20, [2.0] * 16)
        np.testing.assert_allclose(self._radii(contourNode, pathNode), 2.0, atol=1e-6)

        uv = logic.get_contour_points_in_path_frame(contourNode, pathNode)
        pasted = logic.paste_contour_points_in_path_frame(groupItemID, pathNode, ContourType.POLYGON, uv, 80)
        np.testing.assert_allclose(logic.get_contour_points_in_path_frame(pasted, pathNode), uv, atol=1e-6)
        center = slicer.util.arrayFromMarkupsControlPoints(pasted, world=True).mean(axis=0)
        np.testing.assert_allclose(center, slicer.util.getModuleLogic("SVPathPlanning").get_path_point(pathNode, 80).pos, atol=1e-6)

        contourID = contourNode.GetID()
        uv = logic.get_contour_points_in_path_frame(contourNode, pathNode)
        polygonSpline = logic.convert_contour(groupItemID, contourNode, pathNode, ContourType.SPLINE_POLYGON)
        self.assertIsNone(slicer.mrmlScene.GetNodeByID(contourID))
        self.assertEqual(polygonSpline.GetAttribute("SVSegmentation.ContourType"), "SplinePolygon")
        # Between Polygon and SplinePolygon the control points are kept.
        np.testing.assert_allclose(logic.get_contour_points_in_path_frame(polygonSpline, pathNode), uv, atol=1e-6)

        polyData = self._pasteCircle(groupItemID, pathNode, 50, [2.0] * 64, ContourType.POLYDATA)
        spline = logic.convert_contour(groupItemID, polyData, pathNode, ContourType.SPLINE_POLYGON, 8)
        self.assertEqual(spline.GetAttribute("SVSegmentation.ContourType"), "SplinePolygon")
        self.assertEqual(spline.GetNumberOfControlPoints(), 8)
        np.testing.assert_allclose(self._radii(spline, pathNode), 2.0, atol=0.05)
        self.delayDisplay("Test passed")

    def test_smooth_contour(self):
        """Smoothing removes a contour's zigzag and marks its method as smoothed."""
        logic = SVSegmentationLogic()
        pathNode = self._straightPath()
        groupItemID = self._newGroup(pathNode)
        contourNode = self._pasteCircle(groupItemID, pathNode, 50, [2.0 + 0.2 * (-1) ** i for i in range(32)])
        logic.smooth_contour(contourNode, 4)
        self.assertEqual(contourNode.GetNumberOfControlPoints(), 32)
        self.assertLess(self._radii(contourNode, pathNode).std(), 0.05)
        self.assertEqual(contourNode.GetAttribute("SVSegmentation.ContourMethod"), "Manual + Smoothed")
        self.delayDisplay("Test passed")

    def test_parse_batch_list(self):
        """Batch lists of indices and ranges, with begin and end."""
        self.assertEqual(SVSegmentationLogic.parse_batch_list("0 5:8, 10:5:20 end", 30), [0, 5, 6, 7, 8, 10, 15, 20, 30])
        self.assertEqual(SVSegmentationLogic.parse_batch_list("begin:10:end", 25), [0, 10, 20, 25])
        self.delayDisplay("Test passed")

    def test_threshold_contour(self):
        """Thresholding a bright cylinder around the path gives a contour of its radius, which replaces
        the contour at that path point."""
        logic = SVSegmentationLogic()
        pathNode = self._straightPath()
        groupItemID = self._newGroup(pathNode)
        # A cylinder of radius 3 along A, in 0.5 mm voxels from -5 to 5 in R and S and -5 to 25 in A.
        k, j, i = np.mgrid[0:21, 0:61, 0:21]
        image = np.where((0.5 * i - 5.0) ** 2 + (0.5 * k - 5.0) ** 2 < 9.0, 100.0, 0.0)
        ijkToRAS = np.diag([0.5, 0.5, 0.5, 1.0])
        ijkToRAS[:3, 3] = -5.0
        volumeNode = slicer.util.addVolumeFromArray(image, ijkToRAS)
        self._pasteCircle(groupItemID, pathNode, 50, [1.0] * 8)

        contourNode = logic.create_threshold_contour(groupItemID, pathNode, volumeNode, 50, 50.0, 8.0)
        self.assertEqual(find_group_contour_nodes("group"), [contourNode])
        self.assertEqual(contourNode.GetAttribute("SVSegmentation.ContourType"), "Contour")
        self.assertEqual(contourNode.GetAttribute("SVSegmentation.ContourMethod"), "Threshold")
        self.assertEqual(contourNode.GetName(), "group_50_Threshold")
        # The isoline runs between voxel centers, so it is within about half a voxel diagonal of the radius.
        np.testing.assert_allclose(self._radii(contourNode, pathNode), 3.0, atol=0.4)

        spline = logic.create_threshold_contour(groupItemID, pathNode, volumeNode, 50, 50.0, 8.0, numControlPoints=8)
        self.assertEqual(find_group_contour_nodes("group"), [spline])
        self.assertEqual(spline.GetAttribute("SVSegmentation.ContourType"), "SplinePolygon")
        self.assertEqual(spline.GetNumberOfControlPoints(), 8)
        self.assertEqual(spline.GetAttribute("SVSegmentation.ContourMethod"), "Threshold")
        self.delayDisplay("Test passed")

    def test_undo(self):
        """Undo restores a removed contour and returns its path point index, and redo removes it again."""
        logic = SVSegmentationLogic()
        pathNode = self._straightPath()
        groupItemID = self._newGroup(pathNode)
        self._pasteCircle(groupItemID, pathNode, 20, [2.0] * 16)
        self._pasteCircle(groupItemID, pathNode, 60, [2.0] * 16)
        history = logic.undo_history(groupItemID)
        history.reset()
        slicer.mrmlScene.RemoveNode(logic.find_contour_at_path_point(groupItemID, 60))
        history.record()

        self.assertEqual(history.undo(), 60)
        restored = logic.find_contour_at_path_point(groupItemID, 60)
        self.assertEqual(restored.GetAttribute("SVSegmentation.ContourType"), "Polygon")
        np.testing.assert_allclose(self._radii(restored, pathNode), 2.0, atol=1e-6)
        self.assertEqual(history.redo(), 60)
        self.assertIsNone(logic.find_contour_at_path_point(groupItemID, 60))
        self.delayDisplay("Test passed")

    def test_loft_and_legacy_io(self):
        """Lofting needs two contours, and a group written as a .ctgr file reads back with the same
        contours."""
        logic = SVSegmentationLogic()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        pathNode = self._straightPath()
        groupItemID = self._newGroup(pathNode)
        self._pasteCircle(groupItemID, pathNode, 20, [2.0] * 16)
        self.assertIsNone(logic.loft_contour_group(groupItemID))
        self._pasteCircle(groupItemID, pathNode, 80, [2.0] * 16, ContourType.SPLINE_POLYGON)
        self.delayDisplay("Lofting a contour group")
        loftNode = logic.loft_contour_group(groupItemID)
        self.assertEqual(loftNode.GetAttribute("SVLoftPreview"), "1")
        self.assertEqual(shNode.GetItemParent(shNode.GetItemByDataNode(loftNode)), groupItemID)
        self.assertGreater(loftNode.GetPolyData().GetNumberOfCells(), 100)

        with tempfile.TemporaryDirectory() as directory:
            filePath = Path(directory) / "group.ctgr"
            logic.write_legacy_contour_group(groupItemID, filePath)
            loadedItemID = logic.read_legacy_contour_group(
                filePath, shNode.GetItemParent(groupItemID), [pathNode], "loaded"
            )
        self.assertNotEqual(loadedItemID, 0)
        contourNodes, loadedNodes = find_group_contour_nodes("group"), find_group_contour_nodes("loaded")
        self.assertEqual(len(loadedNodes), len(contourNodes))
        for contourNode, loadedNode in zip(contourNodes, loadedNodes):
            for name in ("SVSegmentation.ContourType", "SVSegmentation.PathPointIndex"):
                self.assertEqual(loadedNode.GetAttribute(name), contourNode.GetAttribute(name))
            np.testing.assert_allclose(
                slicer.util.arrayFromMarkupsControlPoints(loadedNode, world=True),
                slicer.util.arrayFromMarkupsControlPoints(contourNode, world=True),
                atol=1e-4,
            )
        self.delayDisplay("Test passed")
