from dataclasses import dataclass
import logging
import tempfile
from pathlib import Path
import numpy as np
import qt

import vtk
from vtk.util.numpy_support import vtk_to_numpy

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.parameterNodeWrapper import (
    parameterNodeWrapper,
)
from SVHomeLib.custom_layouts import RESLICE_LAYOUT_ID, RESLICE_LAYOUT_XML
from SVHomeLib.undo_history import UndoHistory, set_slicer_undo_shortcut_enabled
from SVPathPlanningLib.reslice import (
    CurveFramePoint,
    closest_curve_point_index,
    compute_points_per_segment,
    get_curve_point,
    get_curve_points,
)
from SVPathPlanningLib.path_io import read_legacy_pth_file, write_legacy_pth_file


#
# SVPathPlanning
#

@dataclass
class PathPoint(CurveFramePoint):
    """A point along the dense, interpolated path curve, with the local
    tangent/rotation frame needed to serialize the legacy .pth 'path_points' format."""
    id: int


# Marks the single hidden helper volume holding the gradient-magnitude image of the current reslice plane.
_RESLICE_GRADIENT_ATTRIBUTE = "SVPathPlanning.ResliceGradientVolume"
# Background value for reslice samples outside the volume, far below any real intensity.
_OUTSIDE_VOLUME = -1.0e30


# Undo/redo control point history
# Maximum number of undoable control point edits kept per path.
SV_PATH_PLANNING_UNDO_HISTORY_DEPTH = 6
@dataclass(frozen=True)
class ControlPointSnapshot:
    """A lightweight snapshot of a curve node's control points (position + label),
    used to restore prior states for undo/redo without storing full node copies."""
    positions: tuple[tuple[float, float, float], ...]
    labels: tuple[str, ...]


class EnterPointCoordinatesDialog(qt.QDialog):
    """ Enter Point Coordinates dialog """

    def __init__(self, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)

        self.setWindowTitle("Enter Point Coordinates")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        self.setup()

    def setup(self) -> None:
        formLayout = qt.QFormLayout()
        self.spinBoxes = []
        for label in ("X:", "Y:", "Z:"):
            spin = qt.QDoubleSpinBox()
            spin.setRange(-1e6, 1e6)
            spin.setDecimals(4)
            spin.setValue(0.0)
            formLayout.addRow(label, spin)
            self.spinBoxes.append(spin)

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok |
                                          qt.QDialogButtonBox.Cancel)
        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)
        
        buttonBox.accepted.connect(self.validateInputs)
        buttonBox.rejected.connect(self.reject)

    def validateInputs(self) -> None:
        self.accept()

    def customexec_(self) -> tuple[int, list[float]]:
        returncode: int = self.exec_()
        return (returncode, [self.spinBoxes[0].value, self.spinBoxes[1].value, self.spinBoxes[2].value])


class CreatePathDialog(qt.QDialog):
    """Dialog for creating a path: its name, curve type and subdivision settings. Given a curveNode,
    it changes that path's curve type and subdivision settings instead."""

    CURVE_TYPES = {
        "Linear": 0,
        "Spline": 1,
        "Kochanek Spline": 2,
        "Polynomial": 3,
    }

    def __init__(self, curveNode: slicer.vtkMRMLMarkupsCurveNode = None, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self._curveNode = curveNode
        self.setWindowTitle("Create New Path" if curveNode is None else "Change Path Type")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        self.setup()

    def setup(self) -> None:
        formLayout = qt.QFormLayout()

        if self._curveNode is None:
            self.nameLineEdit = qt.QLineEdit()
            formLayout.addRow("Path Name:", self.nameLineEdit)
        else:
            formLayout.addRow("Path:", qt.QLabel(self._curveNode.GetName()))

        self.curveTypeCombo = qt.QComboBox()
        for name in self.CURVE_TYPES:
            self.curveTypeCombo.addItem(name)
        if self._curveNode is not None:
            currentType = self._curveNode.GetCurveType()
            currentName = "Kochanek Spline"
            for k, v in self.CURVE_TYPES.items():
                if v == currentType:
                    currentName = k
            self.curveTypeCombo.setCurrentText(currentName)
        formLayout.addRow("Curve Type:", self.curveTypeCombo)

        # SV option - Subdivision Type options
        self.subdivTypeCombo = qt.QComboBox()
        self.subdivTypeCombo.addItem("Subdivision Number")
        self.subdivTypeCombo.addItem("Total Number")
        self.subdivTypeCombo.addItem("Spacing Based")
        formLayout.addRow("Subdivision Type:", self.subdivTypeCombo)

        self.valueSpinBox = qt.QDoubleSpinBox()
        self.valueSpinBox.setRange(0.001, 10000)
        self.valueSpinBox.setDecimals(3)

        savedType = "Total Number"
        self.subdivTypeCombo.setCurrentText(savedType) # Default options
        self.valueSpinBox.setValue(100.0)

        if self._curveNode is not None:
            savedType = self._curveNode.GetAttribute("SVPathPlanning.SubdivisionType") or "Subdivision Number"
            self.subdivTypeCombo.setCurrentText(savedType)
            savedValueStr = self._curveNode.GetAttribute("SVPathPlanning.SubdivisionValue")
            self.valueSpinBox.setValue(
                float(savedValueStr) if savedValueStr is not None
                else float(self._curveNode.GetNumberOfPointsPerInterpolatingSegment())
            )
            
        self._numberSpacingLabel = qt.QLabel("Number:")
        formLayout.addRow(self._numberSpacingLabel, self.valueSpinBox)
        if savedType == "Spacing Based":
            self._numberSpacingLabel.setText("Spacing (mm):")

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        buttonBox.accepted.connect(self.validateInputs)
        buttonBox.rejected.connect(self.reject)

        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)

        self.subdivTypeCombo.currentIndexChanged.connect(self._onSubdivTypeChanged)

    def validateInputs(self) -> None:
        if self._curveNode is None:
            name = self.nameLineEdit.text.strip()
            if not name:
                qt.QMessageBox.warning(self, "Path Name Empty", "Please give a path name.")
                return
            if not all(c.isalnum() or c in '_-' for c in name):
                qt.QMessageBox.warning(self, "Path Name Not Valid",
                    "Path names can only contain letters, numbers, hyphens, and underscores.")
                return
            if slicer.mrmlScene.GetFirstNodeByName(name):
                qt.QMessageBox.warning(self, "Path Already Exists",
                    f"A node named '{name}' already exists. Please use a different name.")
                return
        subdivType = self.subdivTypeCombo.currentText
        value = self.valueSpinBox.value
        if subdivType == "Total Number":
            if int(value) < 2:
                qt.QMessageBox.warning(self, "Total Number Not Valid", "Please give a valid number >= 2.")
                return
            if self._curveNode is not None:
                nControlPoints = self._curveNode.GetNumberOfControlPoints()
                if int(value) <= nControlPoints:
                    qt.QMessageBox.warning(self, "Total Number Not Valid",
                                           f"Please give a valid number greater than the number of control points ({nControlPoints}).")
                    return
        elif subdivType == "Subdivision Number":
            if int(value) < 1:
                qt.QMessageBox.warning(self, "Subdivision Number Not Valid", "Please give a valid number >= 1.")
                return
        elif subdivType == "Spacing Based":
            if value <= 0:
                qt.QMessageBox.warning(self, "Spacing Not Valid", "Please give a valid value > 0.")
                return
        self.accept()

    def customexec_(self) -> tuple[int, str | None, int, str, float]:
        """Returns (returncode, name, curveType, subdivType, value). name is None in edit mode."""
        returncode = self.exec_()
        name = self.nameLineEdit.text.strip() if self._curveNode is None else None
        curveType = self.CURVE_TYPES[self.curveTypeCombo.currentText]
        subdivType = self.subdivTypeCombo.currentText
        value = self.valueSpinBox.value
        return (returncode, name, curveType, subdivType, value)

    def _onSubdivTypeChanged(self, index: int) -> None:
        if index == 2:
            self._numberSpacingLabel.setText("Spacing:")
            spacing = self._get_min_volume_spacing()
            if spacing != -1.0:
                self.valueSpinBox.setValue(spacing)
                self.valueSpinBox.setToolTip("Value based on minimum image spacing.")
            else:
                self.valueSpinBox.setToolTip("No image found. Please enter a spacing value manually.")
        else:
            self._numberSpacingLabel.setText("Number:")
            self.valueSpinBox.setValue(10.0 if index == 0 else 100.0)
            self.valueSpinBox.setToolTip("")

    def _get_min_volume_spacing(self) -> float:
        volumeNode = slicer.mrmlScene.GetFirstNodeByClass("vtkMRMLScalarVolumeNode")
        if volumeNode is None:
            return -1.0
        return min(volumeNode.GetSpacing())


class SVPathPlanning(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVPathPlanning")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular-Kitware")]
        self.parent.dependencies = ["SVHome"]
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Creates and edits the paths along a project's vessels.
<ul>
<li>A path is a curve through control points, placed in the slice and 3D views or entered by coordinates,
then moved, deleted, smoothed or resampled, with undo and redo.</li>
<li>Its number of path points is set by a total number, a number per segment, or a spacing.</li>
<li>Reslicing shows the cross section perpendicular to the path at any path point, or beyond its ends.</li>
</ul>
Paths are the input of SVSegmentation's contour groups.
""")
        self.parent.acknowledgementText = _("""
This module is based on SimVascular (https://simvascular.github.io).
""")


#
# SVPathPlanningParameterNode
#


@parameterNodeWrapper
class SVPathPlanningParameterNode:
    """
    The parameters needed by module.
    """
    currentPath: slicer.vtkMRMLMarkupsCurveNode


#
# SVPathPlanningWidget
#


class SVPathPlanningWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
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
        self._shortcuts = []
        self._previousLayout = None
        self._supress_jump_to_controlpoint = False
        # Selected-path observation state (see _observePath)
        self._refreshingPath = False
        self._pathInteractionInProgress = False
        self._lastPathGeometry = None
        self._lastReslicePos = None

    def setup(self) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.setup(self)

        # Load widget from .ui file (created by Qt Designer).
        # Additional widgets can be instantiated manually and added to self.layout.
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SVPathPlanning.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)

        # Set scene in MRML widgets. Make sure that in Qt designer the top-level qMRMLWidget's
        # "mrmlSceneChanged(vtkMRMLScene*)" signal in is connected to each MRML widget's.
        # "setMRMLScene(vtkMRMLScene*)" slot.
        uiWidget.setMRMLScene(slicer.mrmlScene)

        # Each shortcut's keys, the action they run and the button whose tooltip lists them, shown as the
        # platform writes them (Cmd on macOS). _registerShortcuts binds the keys.
        self._shortcutBindings = [
            (("Del", "Ctrl+D"), self.onDeleteButtonClicked, self.ui.deletePushButton),
            (("Ctrl+A",), self.onAddButtonClicked, self.ui.addPushButton),
            (("Ctrl+Z",), self.ui.undoToolButton.click, self.ui.undoToolButton),
        ]
        for keys, _, button in self._shortcutBindings:
            keyText = " or ".join(qt.QKeySequence(key).toString(qt.QKeySequence.NativeText) for key in keys)
            button.toolTip = f"{button.toolTip} (Shortcut: {keyText})"

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SVPathPlanningLogic()

        # Register custom layout for reslicing: Red and Yellow slice views stacked on the left, 3D view on the right.
        if slicer.app.layoutManager() is not None:
            layoutNode = slicer.app.layoutManager().layoutLogic().GetLayoutNode()
            if not layoutNode.IsLayoutDescription(RESLICE_LAYOUT_ID):
                layoutNode.AddLayoutDescription(RESLICE_LAYOUT_ID, RESLICE_LAYOUT_XML)

        # Connections
        # Filter the tree view to only show path curve nodes
        self.ui.pathSelectorSHTreeView.nodeTypes = ["vtkMRMLMarkupsCurveNode"]
        self.ui.pathSelectorSHTreeView.addNodeAttributeFilter(
            "SVPath", "1", True, "vtkMRMLMarkupsCurveNode"
        )
        self.ui.pathSelectorSHTreeView.currentNodeChanged.connect(self.onPathSelectionChanged)

        # Reslicing
        self.ui.reslicingCheckBox.toggled.connect(self.onReslicingToggled)
        self.ui.reslicePointSlider.valueChanged.connect(self.onReslicePointChanged)
        self.ui.sliceSizeDoubleSpinBox.valueChanged.connect(self.onResliceSizeChanged)
        self.ui.resliceOptionsWidget.visible = self.ui.reslicingCheckBox.isChecked()

        # The default node type is a vtkMRMLMarkupsFiducialNode
        self.ui.pathBrowserSimpleMarkupsWidget.markupsSelectorComboBox().nodeTypes = ["vtkMRMLMarkupsCurveNode"]

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        # Buttons
        self.ui.addPushButton.clicked.connect(self.onAddButtonClicked)
        self.ui.addManuallyPushButton.clicked.connect(self.onAddManuallyButtonClicked)
        self.ui.deletePushButton.clicked.connect(self.onDeleteButtonClicked)
        self.ui.newPathPushButton.clicked.connect(self.onNewPathButtonClicked)
        self.ui.changeTypePushButton.clicked.connect(self.onChangeTypeButtonClicked)
        self.ui.smoothPushButton.clicked.connect(self.onSmoothButtonClicked)
        self.ui.resamplePushButton.clicked.connect(self.onResampleButtonClicked)
        self.ui.undoToolButton.setIcon(qt.QIcon(self.resourcePath("Icons/SlicerUndo.png")))
        self.ui.redoToolButton.setIcon(qt.QIcon(self.resourcePath("Icons/SlicerRedo.png")))
        self.ui.undoToolButton.clicked.connect(self.onUndoButtonClicked)
        self.ui.redoToolButton.clicked.connect(self.onRedoButtonClicked)
        self.ui.pathBrowserSimpleMarkupsWidget.tableWidget().currentCellChanged.connect(
            self.onControlPointSelectionChanged
        )

        # Slice intersections
        self.ui.enableSlicerIntersectionsCheckBox.toggled.connect(self.onEnableSliceIntersectionsToggled)

        # Set intersection styles
        slicer.app.applicationLogic().SetIntersectingSlicesIntersectionMode(slicer.vtkMRMLSliceDisplayNode.FullLines)
        slicer.app.applicationLogic().SetIntersectingSlicesLineThicknessMode(slicer.vtkMRMLSliceDisplayNode.MediumLines)
        slicer.app.applicationLogic().SetIntersectingSlicesEnabled(slicer.vtkMRMLApplicationLogic.IntersectingSlicesRotation, False)
        self.onEnableSliceIntersectionsToggled(self.ui.enableSlicerIntersectionsCheckBox.checked)
        self._syncSliceIntersectionsCheckBox()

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
        self._setPathOpacities(None)
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None
        # restore slice before leaving the module.
        self.ui.reslicingCheckBox.checked = False

    def _registerShortcuts(self) -> None:
        """Registers keyboard shortcuts for control point add/delete, scoped to
        this module."""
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

    def _setPathOpacities(self, selectedNode: slicer.vtkMRMLMarkupsCurveNode | None) -> None:
        """Dims every other SVPath-tagged curve to 50% opacity when `selectedNode` is set;
        restores full opacity for all when `selectedNode` is None (e.g. on module exit)."""
        for pathNode in slicer.util.getNodesByClass("vtkMRMLMarkupsCurveNode"):
            if pathNode.GetAttribute("SVPath") != "1":
                continue
            displayNode = pathNode.GetDisplayNode()
            if displayNode is not None:
                displayNode.SetOpacity(0.4 if selectedNode is not None and pathNode is not selectedNode else 1.0)

    def onEnableSliceIntersectionsToggled(self, checked: bool) -> None:
        # NOTE: the 3D slicer toolbar button does not observe these settings, so it can
        # get out of sync with the checkbox. We should make it observe these settings.
        appLogic = slicer.app.applicationLogic()
        appLogic.SetIntersectingSlicesEnabled(slicer.vtkMRMLApplicationLogic.IntersectingSlicesVisibility, checked)
        appLogic.SetIntersectingSlicesEnabled(slicer.vtkMRMLApplicationLogic.IntersectingSlicesInteractive, checked)
        appLogic.SetIntersectingSlicesEnabled(slicer.vtkMRMLApplicationLogic.IntersectingSlicesTranslation, checked)

    def _syncSliceIntersectionsCheckBox(self) -> None:
        """(Re)attaches the observer that keeps enableSlicerIntersectionsCheckBox in sync
        with Slicer's own "Slice intersections" toolbar toggle, and syncs the checkbox to
        the current state immediately."""
        sliceDisplayNode = slicer.mrmlScene.GetFirstNodeByClass("vtkMRMLSliceDisplayNode")
        if sliceDisplayNode is None or not self.hasObserver(sliceDisplayNode, vtk.vtkCommand.ModifiedEvent, self.onSliceDisplayNodeModified):
            self.removeObservers(self.onSliceDisplayNodeModified)
            if sliceDisplayNode is not None:
                self.addObserver(sliceDisplayNode, vtk.vtkCommand.ModifiedEvent, self.onSliceDisplayNodeModified)
        self.onSliceDisplayNodeModified()

    def onSliceDisplayNodeModified(self, caller=None, event=None) -> None:
        """Keeps enableSlicerIntersectionsCheckBox in sync when slice intersection visibility
        is changed from outside this module (e.g. Slicer's own "Slice intersections" toolbar toggle)."""

        # This does not detect if only the intersection option is checked off
        checked = bool(slicer.app.applicationLogic().GetIntersectingSlicesEnabled(
            slicer.vtkMRMLApplicationLogic.IntersectingSlicesVisibility
        ))
        checkBox = self.ui.enableSlicerIntersectionsCheckBox
        if checkBox.checked != checked:
            wasBlocked = checkBox.blockSignals(True)
            checkBox.checked = checked
            checkBox.blockSignals(wasBlocked)

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
        # Parameter node will be reset, do not use it anymore
        self.setParameterNode(None)
        # Node IDs are reused by the next scene.
        self.logic.clear_undo_history()

    def onSceneEndClose(self, caller, event) -> None:
        """Called just after the scene is closed."""
        # If this module is shown while the scene is closed then recreate a new parameter node immediately
        if self.parent.isEntered:
            self.initializeParameterNode()
            self._syncSliceIntersectionsCheckBox()

    def onSVHomeParameterNodeModified(self, caller=None, event=None) -> None:
        """Called when the active SimVascular project is changed."""
        # Closing the scene changes the active project while its nodes are being removed. The
        # selector is updated after the close instead (see onSceneEndClose and enter).
        if slicer.mrmlScene.IsClosing():
            return
        self._updatePathsSelectorRoot()
        # Keep the current path only if it still belongs to the active project; otherwise clear it.
        # Clearing triggers onParameterNodeModified, which resets the path browser and labels.
        if self._parameterNode and self._parameterNode.currentPath is not None:
            svHomeLogic = slicer.util.getModuleLogic("SVHome")
            projectItemID = svHomeLogic.get_active_project_item_id()
            projectPaths = svHomeLogic.list_project_paths(projectItemID) if projectItemID else []
            if self._parameterNode.currentPath not in projectPaths:
                self._parameterNode.currentPath = None
        if self.ui.reslicingCheckBox.checked:
            self._updateResliceGradientVolume()

    def _updatePathsSelectorRoot(self) -> None:
        """Roots pathSelectorSHTreeView at the active project, with its Paths folder expanded.
        Falls back to the whole scene if no project
        is active."""
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = svHomeLogic.get_active_project_item_id()
        self.ui.pathSelectorSHTreeView.setRootItem(projectItemID or shNode.GetSceneItemID())
        # SVSegmentation collapses the Paths folder, and the expanded state is kept on the folder's item.
        pathsFolderItemID = shNode.GetItemChildWithName(projectItemID, "Paths") if projectItemID else 0
        if pathsFolderItemID:
            self.ui.pathSelectorSHTreeView.expandItem(pathsFolderItemID)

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

    def setParameterNode(self, inputParameterNode: SVPathPlanningParameterNode | None) -> None:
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
            self.addObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self.onParameterNodeModified)
            self.onParameterNodeModified()

    def onPathSelectionChanged(self, node: slicer.vtkMRMLMarkupsCurveNode | None) -> None:
        """Called when the tree view's selected item changes."""
        if self._parameterNode:
            self._parameterNode.currentPath = node if node is not None and node.IsA("vtkMRMLMarkupsCurveNode") else None

    def onParameterNodeModified(self, caller=None, event=None) -> None:
        node = self._parameterNode.currentPath if self._parameterNode else None

        # Add an observer to the display node of the selected path
        # so that we can respond to clicks in the slice views
        displayNode = node.GetDisplayNode() if node is not None else None
        if displayNode is None or not self.hasObserver(displayNode, slicer.vtkMRMLMarkupsDisplayNode.JumpToPointEvent, self.onViewPointClicked):
            self.removeObservers(self.onViewPointClicked)
            if displayNode is not None:
                self.addObserver(displayNode, slicer.vtkMRMLMarkupsDisplayNode.JumpToPointEvent, self.onViewPointClicked)

        # Observe the selected path's points so everything derived from its geometry (point
        # count, reslice slider range) refreshes after any edit
        self._observePath(node)

        self._setPathOpacities(node)
        self.ui.changeTypePushButton.enabled = node is not None
        self.ui.pathBrowserSimpleMarkupsWidget.setCurrentNode(node)
        self._updateUndoRedoButtonStates()
        self._updateResliceSliderRange()
        # While reslicing, show the newly selected path's first cross-section. No-op when reslicing
        # is off, or when the new path has too few points for _updateResliceSliderRange to keep it on.
        self._updateReslice()
        if node is None:
            self.ui.currentPathLabel.text = ""
            self.ui.pathPointNumberLabel.text = ""
            return
        self.ui.currentPathLabel.text = node.GetName()
        self.ui.pathPointNumberLabel.text = node.GetCurve().GetNumberOfPoints()

    def _currentPathNode(self) -> slicer.vtkMRMLMarkupsCurveNode | None:
        return self._parameterNode.currentPath if self._parameterNode else None

    def onReslicingToggled(self, checked: bool) -> None:
        self.ui.resliceOptionsWidget.visible = checked
        layoutManager = slicer.app.layoutManager()
        if checked:
            self._previousLayout = layoutManager.layout
            layoutManager.setLayout(RESLICE_LAYOUT_ID)
            # Show only the Red (reslice) plane in the 3D view while reslicing
            slicer.util.getNode('vtkMRMLSliceNodeRed').SetSliceVisible(True)
            slicer.util.getNode('vtkMRMLSliceNodeYellow').SetSliceVisible(False)
            slicer.util.getNode('vtkMRMLSliceNodeGreen').SetSliceVisible(False)
            for sliceViewName in ('Red', 'Yellow'):
                layoutManager.sliceWidget(sliceViewName).sliceController().sliceOffsetSlider().visible = False
            self._setResliceWheelNavigation(True)
            self._updateResliceSliderRange()
            self._updateReslice()
        else:
            if self._previousLayout is not None:
                layoutManager.setLayout(self._previousLayout)
                self._previousLayout = None
            # Restore Yellow's background to the plain (active project's) volume. This must happen
            # before the fit below, which would otherwise fit Yellow to the single-slice gradient volume.
            volumeNode = self._activeProjectVolume()
            if volumeNode is not None:
                slicer.util.getNode('vtkMRMLSliceCompositeNodeYellow').SetBackgroundVolumeID(volumeNode.GetID())
            for sliceViewName in ('Red', 'Yellow'):
                sliceWidget = layoutManager.sliceWidget(sliceViewName)
                if sliceWidget:
                    sliceWidget.sliceController().sliceOffsetSlider().visible = True
                # Reset slice node orientations
                sliceNode = slicer.util.getNode(f'vtkMRMLSliceNode{sliceViewName}')
                sliceNode.SetOrientationToDefault()
                sliceLogic = slicer.app.applicationLogic().GetSliceLogic(sliceNode)
                if sliceLogic:
                    sliceLogic.FitSliceToBackground()
            self._setResliceWheelNavigation(False)
            # Show all slice planes in the 3D view again
            for sliceViewName in ('Red', 'Yellow', 'Green'):
                slicer.util.getNode(f'vtkMRMLSliceNode{sliceViewName}').SetSliceVisible(True)

    def _setResliceWheelNavigation(self, enabled: bool) -> None:
        """While reslicing, makes the mouse wheel in the Red/Yellow views step the reslice slider
        one curve point per notch, in place of Slicer's default slice browsing."""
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
        slider = self.ui.reslicePointSlider
        if slider.enabled:
            slider.value = slider.value + step

    def _activeProjectVolume(self):
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        return svHomeLogic.get_project_volume(projectItemID) if projectItemID else None

    def _currentStepSpacing(self) -> float:
        """Spacing (mm) between reslice-slider steps beyond the path's existing points, taken
        from the active project's volume spacing. Returns 0.1 if no volume is found."""
        volumeNode = self._activeProjectVolume()
        return min(volumeNode.GetSpacing()) if volumeNode is not None else 0.1

    def _updateResliceGradientVolume(self) -> None:
        """Shows the gradient magnitude of the active project's volume over Yellow's current reslice plane
        (see SVPathPlanningLogic.updateResliceGradientVolume), matching SVSegmentation's reslice display."""
        yellowSliceNode = slicer.mrmlScene.GetNodeByID("vtkMRMLSliceNodeYellow")
        gradientVolumeNode = self.logic.updateResliceGradientVolume(self._activeProjectVolume(), yellowSliceNode)
        if gradientVolumeNode is not None:
            slicer.util.getNode('vtkMRMLSliceCompositeNodeYellow').SetBackgroundVolumeID(gradientVolumeNode.GetID())

    def onReslicePointChanged(self, value: float) -> None:
        self._updateReslice(value)

    def onResliceSizeChanged(self, value: float) -> None:
        self._updateReslice()

    def _updateResliceSliderRange(self) -> None:
        curveNode = self._currentPathNode()
        hasControlPoints = curveNode is not None and curveNode.GetNumberOfControlPoints() > 0
        self.ui.reslicingCheckBox.enabled = hasControlPoints
        if not hasControlPoints:
            self.ui.reslicingCheckBox.checked = False
        numPoints = curveNode.GetCurve().GetNumberOfPoints() if curveNode else 0
        slider = self.ui.reslicePointSlider

        wasBlocked = slider.blockSignals(True)
        # Let the slider scroll past the path's current ends, up to the active project's volume's
        # bounds (based on SV GetExtendedPathPoints())
        extraBefore, extraAfter = 0, 0
        volumeNode = self._activeProjectVolume() if numPoints > 0 else None
        if volumeNode is not None:
            rasBounds = [0.0] * 6
            volumeNode.GetRASBounds(rasBounds)
            stepSpacing = self._currentStepSpacing()
            firstPoint = self.logic.get_path_point(curveNode, 0)
            lastPoint = self.logic.get_path_point(curveNode, numPoints - 1)
            extraBefore = self.logic.compute_max_extension_steps(firstPoint.pos, -firstPoint.tangent, rasBounds, stepSpacing)
            extraAfter = self.logic.compute_max_extension_steps(lastPoint.pos, lastPoint.tangent, rasBounds, stepSpacing)
        slider.minimum = -extraBefore
        slider.maximum = max(numPoints - 1 + extraAfter, 0)
        slider.value = 0
        slider.enabled = numPoints > 1
        slider.blockSignals(wasBlocked)

    def _closestReslicePointIndex(self, curveNode: slicer.vtkMRMLMarkupsCurveNode, posWorld: np.ndarray) -> int:
        """Returns the index of curveNode's dense curve point closest to `posWorld` (world/RAS
        coordinates). Used to keep the reslice slider on the same physical location after the
        curve is recomputed."""
        return closest_curve_point_index(get_curve_points(curveNode), posWorld)

    def _updateReslice(self, sliderValue: float | None = None) -> None:
        if not self.ui.reslicingCheckBox.checked:
            return
        curveNode = self._currentPathNode()
        if curveNode is None:
            return
        if sliderValue is None:
            sliderValue = self.ui.reslicePointSlider.value
        resliceSize = self.ui.sliceSizeDoubleSpinBox.value
        stepSpacing = self._currentStepSpacing()
        redSliceNode = slicer.mrmlScene.GetNodeByID("vtkMRMLSliceNodeRed")
        yellowSliceNode = slicer.mrmlScene.GetNodeByID("vtkMRMLSliceNodeYellow")
        if curveNode.GetCurve().GetNumberOfPoints() > 0:
            # Remembered so the slider can stay on this location after the path is edited
            self._lastReslicePos = self.logic.get_reslice_path_point(curveNode, int(round(sliderValue)), stepSpacing).pos
        self.logic.updateReslice(curveNode, resliceSize, redSliceNode, sliderValue, stepSpacing)
        self.logic.updateReslice(curveNode, resliceSize, yellowSliceNode, sliderValue, stepSpacing)
        self._updateResliceGradientVolume()

    def onNewPathButtonClicked(self) -> None:
        dlg = CreatePathDialog()
        returncode, name, curveType, subdivType, value = dlg.customexec_()
        if not returncode:
            return
        # The path goes under the active project's Paths folder.
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id() or shNode.GetSceneItemID()
        pathsFolderItemID = shNode.GetItemChildWithName(projectItemID, "Paths")
        curveNode = self.logic.create_path(name, curveType, subdivType, value, pathsFolderItemID)
        self.ui.pathSelectorSHTreeView.setCurrentNode(curveNode)

    def onChangeTypeButtonClicked(self) -> None:
        curveNode = self._currentPathNode()
        if curveNode is None:
            return
        dlg = CreatePathDialog(curveNode)
        returncode, _, curveType, subdivType, value = dlg.customexec_()
        if not returncode:
            return
        # Save selections as node attributes
        curveNode.SetAttribute("SVPathPlanning.SubdivisionType", subdivType)
        curveNode.SetAttribute("SVPathPlanning.SubdivisionValue", str(value))
        pointsPerSegment = self.logic.compute_points_per_segment(curveNode, subdivType, value)
        curveNode.SetCurveType(curveType)
        curveNode.SetNumberOfPointsPerInterpolatingSegment(pointsPerSegment)

    def _getCurrentAddingMode(self) -> str:
        return self.ui.addModeComboBox.currentText

    def _getSelectedControlPointIndices(self) -> list[int]:
        """Returns the sorted, de-duplicated list of selected control point row indices."""
        rows = {idx.row() for idx in self.ui.pathBrowserSimpleMarkupsWidget.tableWidget().selectionModel().selectedRows()}
        return sorted(rows)

    def _relabelControlPoints(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> None:
        """ Re-numbers the control point label based on the updated control point indices
        after adding/deleting points."""
        wasModifying = curveNode.StartModify()
        for i in range(curveNode.GetNumberOfControlPoints()):
            curveNode.SetNthControlPointLabel(i, f"{curveNode.GetName()}-{(i + 1)}")
        curveNode.EndModify(wasModifying)

    def _updatePathPointCount(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> None:
        if curveNode:
            self.ui.pathPointNumberLabel.text = str(curveNode.GetCurve().GetNumberOfPoints())
        else:
            self.ui.pathPointNumberLabel.text = ""

    def _observePath(self, node: slicer.vtkMRMLMarkupsCurveNode | None) -> None:
        """Moves the point observers to `node` (the selected path), off the previously selected one."""
        if node is not None and self.hasObserver(node, slicer.vtkMRMLMarkupsNode.PointModifiedEvent, self.onPathPointsModified):
            return
        self.removeObservers(self.onPathPointsModified)
        self.removeObservers(self.onPathInteractionStarted)
        self.removeObservers(self.onPathInteractionEnded)
        self._pathInteractionInProgress = False
        self._lastReslicePos = None
        self._lastPathGeometry = self._pathGeometry(node) if node is not None else None
        if node is None:
            return
        # Custom markups events all reach Python callbacks as "NoEvent", so interaction start/end
        # need their own callbacks to be told apart.
        for event in (slicer.vtkMRMLMarkupsNode.PointAddedEvent,
                      slicer.vtkMRMLMarkupsNode.PointRemovedEvent,
                      slicer.vtkMRMLMarkupsNode.PointModifiedEvent):
            self.addObserver(node, event, self.onPathPointsModified)
        self.addObserver(node, slicer.vtkMRMLMarkupsNode.PointStartInteractionEvent, self.onPathInteractionStarted)
        self.addObserver(node, slicer.vtkMRMLMarkupsNode.PointEndInteractionEvent, self.onPathInteractionEnded)

    def onPathPointsModified(self, caller=None, event=None) -> None:
        """Called when a control point of the selected path is added/removed/modified, including
        curve type / points-per-segment changes. Edits that change several points should be wrapped
        in StartModify/EndModify so the events fire once the edit is complete. Ignored while a point
        is being dragged in a view, since PointModifiedEvent fires on every mouse move."""
        if not self._pathInteractionInProgress:
            self._updateAfterPathPointsChanged()

    def onPathInteractionStarted(self, caller=None, event=None) -> None:
        self._pathInteractionInProgress = True

    def onPathInteractionEnded(self, caller=None, event=None) -> None:
        self._pathInteractionInProgress = False
        self._updateAfterPathPointsChanged()

    @staticmethod
    def _pathGeometry(curveNode: slicer.vtkMRMLMarkupsCurveNode) -> tuple[np.ndarray, np.ndarray]:
        """Copies of the control point and curve point positions, used to tell geometry edits
        apart from selection/label changes (which also fire PointModifiedEvent). Both come back
        empty for a path that has no points yet."""
        controlPoints = slicer.util.arrayFromMarkupsControlPoints(curveNode, world=True)
        curvePoints = get_curve_points(curveNode)
        return tuple(np.zeros((0, 3)) if points is None else np.array(points, copy=True)
                     for points in (controlPoints, curvePoints))

    def _updateAfterPathPointsChanged(self) -> None:
        """Refreshes everything derived from the selected path's points: the "Total Number"
        subdivision, the path point count and the reslice slider range. While reslicing, the
        slider is moved to the curve point closest to the location it was showing, since slider
        indices shift when the number of curve points changes."""
        # recompute_path_if_needed below fires PointModifiedEvent, which calls back into this method
        if self._refreshingPath:
            return
        self._updateUndoRedoButtonStates()
        curveNode = self._currentPathNode()
        if curveNode is None:
            return
        geometry = self._pathGeometry(curveNode)
        if self._lastPathGeometry is not None and all(
            np.array_equal(new, old) for new, old in zip(geometry, self._lastPathGeometry)
        ):
            return
        self._refreshingPath = True
        try:
            self.logic.recompute_path_if_needed(curveNode)
        finally:
            self._refreshingPath = False
        self._lastPathGeometry = self._pathGeometry(curveNode)
        self._updatePathPointCount(curveNode)
        reslicePos = self._lastReslicePos if self.ui.reslicingCheckBox.checked else None
        self._updateResliceSliderRange()
        if reslicePos is not None:
            slider = self.ui.reslicePointSlider
            wasBlocked = slider.blockSignals(True)
            slider.value = self._closestReslicePointIndex(curveNode, reslicePos)
            slider.blockSignals(wasBlocked)
        self._updateReslice()

    def _selectControlPointRow(self, index: int, jumpSlices: bool = True) -> None:
        """Selects the given row in the control point table (e.g. after adding a new point).
        jumpSlices=False skips the slice-jump (or, while reslicing, the reslice slider move) this
        triggers in onControlPointSelectionChanged."""
        tableWidget = self.ui.pathBrowserSimpleMarkupsWidget.tableWidget()
        if 0 <= index < tableWidget.rowCount:
            self._supress_jump_to_controlpoint = not jumpSlices
            tableWidget.selectRow(index)

    def _startPathEdit(self, curveNode) -> None:
        """Takes curveNode's control points as the state the edit about to be made undoes back to.
        Taken right before each edit, since point drags in the views are not recorded as undo steps."""
        self.logic.undo_history(curveNode).reset()

    def _recordPathEdit(self, curveNode) -> None:
        """Records the edit just made to curveNode as an undo step."""
        self.logic.undo_history(curveNode).record()
        self._updateUndoRedoButtonStates()

    def _updateUndoRedoButtonStates(self) -> None:
        curveNode = self._currentPathNode()
        history = self.logic.undo_history(curveNode) if curveNode is not None else None
        self.ui.undoToolButton.enabled = history is not None and history.canUndo()
        self.ui.redoToolButton.enabled = history is not None and history.canRedo()

    def onUndoButtonClicked(self) -> None:
        self.logic.undo_history(self._currentPathNode()).undo()

    def onRedoButtonClicked(self) -> None:
        self.logic.undo_history(self._currentPathNode()).redo()

    def _insertControlPointAtPosition(self, curveNode, mode: str, indices: list[int], pos,
                                       supressControlPointJump: bool = False) -> int:
        """Inserts a control point at `pos` per `mode`/`indices`, returns the inserted index.
        supressControlPointJump should be True when `pos` is already where the slice views
        are centered (e.g. the "Add" button), to skip the redundant slice-jump that
        selecting the new row would otherwise trigger."""
        if mode == "Smart":
            targetIndex = self.logic.compute_smart_insertion_index(curveNode, pos)
        elif mode == "End":
            targetIndex = curveNode.GetNumberOfControlPoints()
        else:
            targetIndex = self.logic.compute_insertion_index(curveNode, mode, indices[0])

        self._startPathEdit(curveNode)
        wasModifying = curveNode.StartModify()
        if targetIndex >= curveNode.GetNumberOfControlPoints():
            curveNode.AddControlPoint(*pos)
        else:
            curveNode.InsertControlPoint(targetIndex, pos)
        logging.info(f"Control point added to path {curveNode.GetName()} at index {targetIndex}")
        curveNode.EndModify(wasModifying)

        self._relabelControlPoints(curveNode)
        self._recordPathEdit(curveNode)
        self._selectControlPointRow(targetIndex, jumpSlices=not supressControlPointJump)
        return targetIndex

    def onAddButtonClicked(self) -> None:
        curveNode = self._currentPathNode()
        if curveNode is None:
            return

        mode = self._getCurrentAddingMode()
        indices = self._getSelectedControlPointIndices() if mode in ("Before", "After") else []
        if mode in ("Before", "After"):
            if len(indices) == 0:
                slicer.util.warningDisplay(
                    f"'{mode}' mode requires a selected control point."
                )
                return
            if len(indices) > 1:
                slicer.util.warningDisplay(
                    f"'{mode}' mode requires exactly one selected control point."
                )
                return

        if self.ui.reslicingCheckBox.checked:
            # Read the point straight off the reslice slider instead of using the slice intersection
            stepSpacing = self._currentStepSpacing()
            pointIndex = int(round(self.ui.reslicePointSlider.value))
            pos = self.logic.get_reslice_path_point(curveNode, pointIndex, stepSpacing).pos
        else:
            sliceNodes = [slicer.mrmlScene.GetNodeByID(f"vtkMRMLSliceNode{color}") for color in ("Red", "Yellow", "Green")]
            if not all(sliceNodes):
                slicer.util.warningDisplay("Could not find the Red/Yellow/Green slice views.")
                return
            pos = self.logic.compute_slice_intersection_point(sliceNodes)

        # When reslicing, `pos` is the location the slider is showing, so the path refresh keeps
        # the reslice view on the point just added.
        self._insertControlPointAtPosition(curveNode, mode, indices, pos, supressControlPointJump=True)

    def onAddManuallyButtonClicked(self) -> None:
        curveNode = self._currentPathNode()
        if curveNode is None:
            return

        mode = self._getCurrentAddingMode()
        indices = self._getSelectedControlPointIndices() if mode in ("Before", "After") else []
        if mode in ("Before", "After"):
            if len(indices) == 0:
                slicer.util.warningDisplay(
                    f"'{mode}' mode requires a selected control point."
                )
                return
            if len(indices) > 1:
                slicer.util.warningDisplay(
                    f"'{mode}' mode requires one selected control point."
                )
                return

        enter_coords_dlg = EnterPointCoordinatesDialog()
        returncode, coords = enter_coords_dlg.customexec_()

        if not returncode:
            return

        self._insertControlPointAtPosition(curveNode, mode, indices, np.array(coords))

    def onDeleteButtonClicked(self) -> None:
        curveNode = self._currentPathNode()
        if curveNode is None:
            return

        indices = self._getSelectedControlPointIndices()
        if not indices:
            slicer.util.warningDisplay("Please select a control point to delete.")
            return

        self._startPathEdit(curveNode)
        wasModifying = curveNode.StartModify()
        for idx in reversed(indices):
            curveNode.RemoveNthControlPoint(idx)
        curveNode.EndModify(wasModifying)

        self._relabelControlPoints(curveNode)
        self._recordPathEdit(curveNode)

    def onControlPointSelectionChanged(self, currentRow: int, currentColumn: int, previousRow: int, previousColumn: int) -> None:
        if currentRow < 0:
            return
        row = currentRow
        curveNode = self._currentPathNode()
        if curveNode is None:
            return
        if self._supress_jump_to_controlpoint:
            self._supress_jump_to_controlpoint = False
        elif self.ui.reslicingCheckBox.checked:
            # Keep the slice views on the reslice plane: move the reslice slider to the curve point
            # at this control point instead of jumping the slices to it. The reslice is applied
            # explicitly since setting the slider to its current value emits no valueChanged.
            slider = self.ui.reslicePointSlider
            wasBlocked = slider.blockSignals(True)
            slider.value = curveNode.GetCurvePointIndexFromControlPointIndex(row)
            slider.blockSignals(wasBlocked)
            self._updateReslice()
        else:
            slicer.modules.markups.logic().JumpSlicesToNthPointInMarkup(
                curveNode.GetID(), row, True
            )

            # Force update the rendering of the intersection lines
            # This is to fix a bug where the intersection lines appear bent
            for sliceNode in slicer.util.getNodesByClass("vtkMRMLSliceNode"):
                sliceNode.Modified()
        wasModifying = curveNode.StartModify()
        for i in range(curveNode.GetNumberOfControlPoints()):
            curveNode.SetNthControlPointSelected(i, i == row)
        curveNode.EndModify(wasModifying)

    @vtk.calldata_type(vtk.VTK_OBJECT)
    def onViewPointClicked(self, caller, event, callData) -> None:
        """Selects the corresponding table row when a control point is clicked in a view
        (the same click that triggers Slicer core's slice-jump-to-point behavior)."""
        if callData is None or callData.GetComponentType() != slicer.vtkMRMLMarkupsDisplayNode.ComponentControlPoint:
            return
        self._selectControlPointRow(callData.GetComponentIndex())

    def onSmoothButtonClicked(self) -> None:
        curveNode = self._currentPathNode()
        if curveNode is None:
            slicer.util.warningDisplay("Please select a path first.")
            return
        if curveNode.GetNumberOfControlPoints() < 3:
            slicer.util.warningDisplay("At least 3 control points are needed to smooth.")
            return
        numModes = self.ui.numModesSpinBox.value
        self._startPathEdit(curveNode)
        self.logic.smooth_control_points(curveNode, numModes=numModes)
        self._relabelControlPoints(curveNode)
        self._recordPathEdit(curveNode)
        logging.info(
            f"Smoothed control points of '{curveNode.GetName()}' with {numModes} Fourier mode(s). "
            f"{curveNode.GetNumberOfControlPoints()} control points."
        )

    def onResampleButtonClicked(self) -> None:
        curveNode = self._currentPathNode()
        if curveNode is None:
            slicer.util.warningDisplay("Please select a path first.")
            return
        if curveNode.GetNumberOfControlPoints() < 2:
            slicer.util.warningDisplay("At least 2 control points are needed to resample.")
            return
        nBefore = curveNode.GetNumberOfControlPoints()
        factor = self.ui.resampleFactorSpinBox.value
        self._startPathEdit(curveNode)
        self.logic.resample_control_points(curveNode, factor)
        self._relabelControlPoints(curveNode)
        self._recordPathEdit(curveNode)
        logging.info(
            f"Resampled control points of '{curveNode.GetName()}' with factor {factor}x: "
            f"{nBefore} → {curveNode.GetNumberOfControlPoints()} control points."
        )


#
# SVPathPlanningLogic
#


class SVPathPlanningLogic(ScriptedLoadableModuleLogic):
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
        # Per-path undo/redo history, keyed by curve node ID.
        self._undoHistories: dict[str, UndoHistory] = {}

    def getParameterNode(self):
        return SVPathPlanningParameterNode(super().getParameterNode())

    def snapshot_control_points(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> ControlPointSnapshot:
        """Captures the current control point positions/labels of curveNode."""
        positions = []
        labels = []
        for i in range(curveNode.GetNumberOfControlPoints()):
            pos = [0.0, 0.0, 0.0]
            curveNode.GetNthControlPointPosition(i, pos)
            positions.append(tuple(pos))
            labels.append(curveNode.GetNthControlPointLabel(i))
        return ControlPointSnapshot(positions=tuple(positions), labels=tuple(labels))

    def restore_control_points(self, curveNode: slicer.vtkMRMLMarkupsCurveNode, snapshot: ControlPointSnapshot) -> None:
        """Replaces curveNode's control points with the points defined in the snapshot."""
        wasModifying = curveNode.StartModify()
        curveNode.RemoveAllControlPoints()
        for pos, label in zip(snapshot.positions, snapshot.labels):
            idx = curveNode.AddControlPoint(*pos)
            curveNode.SetNthControlPointLabel(idx, label)
        # Paths load with no control points selected by default.
        for i in range(curveNode.GetNumberOfControlPoints()):
            curveNode.SetNthControlPointSelected(i, False)
        curveNode.EndModify(wasModifying)

    def undo_history(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> UndoHistory:
        """curveNode's control point undo/redo history, created on first use."""
        key = curveNode.GetID()
        if key not in self._undoHistories:
            self._undoHistories[key] = UndoHistory(
                lambda: self.snapshot_control_points(curveNode),
                lambda snapshot: self.restore_control_points(curveNode, snapshot),
                depth=SV_PATH_PLANNING_UNDO_HISTORY_DEPTH,
            )
        return self._undoHistories[key]

    def clear_undo_history(self) -> None:
        self._undoHistories.clear()

    def compute_insertion_index(
        self,
        curveNode: slicer.vtkMRMLMarkupsCurveNode,
        mode: str,
        selectedIndex: int,
    ) -> int:
        n = curveNode.GetNumberOfControlPoints()
        if mode == "End":
            return n
        elif mode == "Beginning":
            return 0
        elif mode == "Before":
            if selectedIndex < 0:
                raise ValueError("No control point is selected.")
            return selectedIndex
        elif mode == "After":
            if selectedIndex < 0:
                raise ValueError("No control point is selected.")
            return selectedIndex + 1
        else:
            raise ValueError(f"Unknown mode: {mode}")

    def compute_smart_insertion_index(
        self,
        curveNode: slicer.vtkMRMLMarkupsCurveNode,
        point: np.ndarray,
    ) -> int:
        """Finds the index at which `point` should be inserted among curveNode's existing
        control points: picks the segment whose two endpoints' summed distance to `point`
        is smallest, then inserts before/after/between that segment's endpoints depending
        on where `point` projects onto it. (Based on SimVascular's
        cvMath::GetInsertintIndexByDistanceSum function)."""
        n = curveNode.GetNumberOfControlPoints()
        if n < 2:
            return n

        positions = np.zeros((n, 3))
        for i in range(n):
            curveNode.GetNthControlPointPosition(i, positions[i])

        bestSegment = 0
        bestDistSum = float("inf")
        for k in range(n - 1):
            distSum = np.linalg.norm(positions[k] - point) + np.linalg.norm(positions[k + 1] - point)
            if distSum < bestDistSum:
                bestDistSum = distSum
                bestSegment = k

        start, end = positions[bestSegment], positions[bestSegment + 1]
        direction = (end - start) / np.linalg.norm(end - start)
        l1 = np.dot(direction, point - start)
        l2 = np.dot(direction, end - point)

        if l1 <= 0.0:
            return bestSegment
        elif l2 <= 0.0:
            return bestSegment + 2
        else:
            return bestSegment + 1

    def compute_slice_intersection_point(self, sliceNodes) -> np.ndarray:
        """Computes the common intersection point of three slice planes. Port of
        SlicerHeart's ValveView.getPlaneIntersectionPoint
        (https://github.com/SlicerHeart/SlicerHeart/blob/master/ValveView/ValveView.py)."""
        normals = np.zeros((3, 3))
        origins = np.zeros((3, 3))
        for i, sliceNode in enumerate(sliceNodes):
            sliceToRAS = sliceNode.GetSliceToRAS()
            normals[i] = [sliceToRAS.GetElement(r, 2) for r in range(3)]
            origins[i] = [sliceToRAS.GetElement(r, 3) for r in range(3)]

        if abs(np.linalg.det(normals)) < 0.01:
            return origins[0]

        return np.linalg.solve(normals, np.sum(normals * origins, axis=1))

    def compute_points_per_segment(
        self,
        curveNode: slicer.vtkMRMLMarkupsCurveNode,
        subdivType: str,
        value: float,
    ) -> int:
        # Shared with path_io.read_legacy_pth_file (see SVPathPlanningLib.reslice.compute_points_per_segment).
        return compute_points_per_segment(curveNode, subdivType, value)

    def create_path(
        self, name: str, curveType: int, subdivType: str, value: float, pathsFolderItemID: int
    ) -> slicer.vtkMRMLMarkupsCurveNode:
        """Creates an empty path curve node named name under pathsFolderItemID, with the given curve
        type and subdivision settings."""
        curveNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsCurveNode", name)
        curveNode.SetAttribute("SVPath", "1")
        curveNode.SetAttribute("SVPathPlanning.SubdivisionType", subdivType)
        curveNode.SetAttribute("SVPathPlanning.SubdivisionValue", str(value))
        curveNode.SetCurveType(curveType)
        curveNode.SetNumberOfPointsPerInterpolatingSegment(self.compute_points_per_segment(curveNode, subdivType, value))
        slicer.mrmlScene.GetSubjectHierarchyNode().CreateItem(pathsFolderItemID, curveNode)
        return curveNode

    def smooth_control_points(
        self,
        curveNode: slicer.vtkMRMLMarkupsCurveNode,
        numModes: int = 2,
    ) -> None:
        n = curveNode.GetNumberOfControlPoints()
        if n < 3:
            return

        pts = np.zeros((n, 3))
        for i in range(n):
            curveNode.GetNthControlPointPosition(i, pts[i])

        # Mirror points to create a closed curve, preventing
        # FFT boundary artifacts on the open curve (matches SV smoothCurve approach)
        mirrored = np.concatenate([pts, pts[::-1]], axis=0)
        N = len(mirrored)

        smoothed_mirrored = np.zeros((N, 3))
        for dim in range(3):
            spectrum = np.fft.rfft(mirrored[:, dim])
            spectrum[numModes:] = 0.0
            smoothed_mirrored[:, dim] = np.fft.irfft(spectrum, n=N)

        smoothed = smoothed_mirrored[:n]

        wasModifying = curveNode.StartModify()
        for i in range(n):
            curveNode.SetNthControlPointPosition(i, *smoothed[i])
        curveNode.EndModify(wasModifying)

    def resample_control_points(
        self,
        curveNode: slicer.vtkMRMLMarkupsCurveNode,
        resampleFactor: float = 2.0,
    ) -> None:
        n = curveNode.GetNumberOfControlPoints()
        if n < 2:
            return
        newN = max(2, round(n * resampleFactor))
        totalLength = curveNode.GetCurveLengthWorld()
        sampleDist = totalLength / newN
        # Batch the point events so observers only see the finished resample
        wasModifying = curveNode.StartModify()
        curveNode.ResampleCurveWorld(sampleDist)
        # Resampled points inherit the selected state of the original points, which no longer
        # matches the (now unselected) control point table.
        for i in range(curveNode.GetNumberOfControlPoints()):
            curveNode.SetNthControlPointSelected(i, False)
        curveNode.EndModify(wasModifying)

    def recompute_path_if_needed(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> None:
        """ If the path's subdivision type is "Total Number", update the number of 
        points per interpolating segment as control points are added/deleted to maintain the
        specified total number of points."""
        subdivType = curveNode.GetAttribute("SVPathPlanning.SubdivisionType")
        if subdivType != "Total Number":
            return
        savedValueStr = curveNode.GetAttribute("SVPathPlanning.SubdivisionValue")
        if savedValueStr is None:
            return
        pointsPerSegment = self.compute_points_per_segment(curveNode, subdivType, float(savedValueStr))
        curveNode.SetNumberOfPointsPerInterpolatingSegment(pointsPerSegment)

    def move_control_point_to_index(
        self,
        curveNode: slicer.vtkMRMLMarkupsCurveNode,
        fromIndex: int,
        toIndex: int,
    ) -> None:
        if fromIndex == toIndex:
            return

        pos = [0.0, 0.0, 0.0]
        curveNode.GetNthControlPointPosition(fromIndex, pos)
        label = curveNode.GetNthControlPointLabel(fromIndex)

        wasModifying = curveNode.StartModify()
        curveNode.RemoveNthControlPoint(fromIndex)
        if fromIndex < toIndex:
            toIndex -= 1
        curveNode.InsertControlPoint(toIndex, pos, label)
        curveNode.EndModify(wasModifying)

    def read_legacy_path(self, file_path) -> "slicer.vtkMRMLMarkupsCurveNode":
        """Load a SimVascular .pth file as a path curve node. SVHome calls this while loading a
        legacy project."""
        return read_legacy_pth_file(file_path)

    def write_legacy_path(self, curveNode, file_path) -> None:
        """Write a path curve node out as a SimVascular .pth file. SVHome calls this while saving a
        legacy project."""
        write_legacy_pth_file(curveNode, file_path)

    def get_path_point(
        self,
        curveNode: slicer.vtkMRMLMarkupsCurveNode,
        index: int,
    ) -> PathPoint:
        """Get the position, tangent, and rotation of the dense curve point at `index`
        (see SVPathPlanningLib.reslice.get_curve_point)."""
        frame = get_curve_point(curveNode, index)
        return PathPoint(pos=frame.pos, tangent=frame.tangent, rotation=frame.rotation, binormal=frame.binormal, id=index)

    def get_path_points(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> list[PathPoint]:
        numPoints = curveNode.GetCurve().GetNumberOfPoints()
        return [self.get_path_point(curveNode, i) for i in range(numPoints)]

    def get_reslice_path_point(self, curveNode, pointIndex: int, stepSpacing: float) -> PathPoint:
        """Get the position/tangent/rotation for the dense curve point at 'pointIndex'. If
        `pointIndex` falls before the first or after the last existing dense point, extrapolates
        a straight-line continuation spaced 'stepSpacing' apart, reusing the nearest endpoint's
        own tangent and in-plane axes unchanged. """
        numPoints = curveNode.GetCurve().GetNumberOfPoints()
        if 0 <= pointIndex < numPoints:
            return self.get_path_point(curveNode, pointIndex)
        if pointIndex >= numPoints:
            endPoint = self.get_path_point(curveNode, numPoints - 1)
            steps = pointIndex - (numPoints - 1)
        else:
            endPoint = self.get_path_point(curveNode, 0)
            steps = pointIndex  # negative
        return PathPoint(
            pos=endPoint.pos + steps * stepSpacing * endPoint.tangent,
            tangent=endPoint.tangent,
            rotation=endPoint.rotation,
            binormal=endPoint.binormal,
            id=pointIndex,
        )

    def compute_max_extension_steps(self, pos: np.ndarray, direction: np.ndarray, rasBounds, stepSpacing: float) -> int:
        """Returns how many `stepSpacing`-sized steps can be taken from 'pos' along 'direction'
        before leaving the axis-aligned RAS box (rasBounds : xmin, xmax, ymin, ymax, zmin, zmax)"""
        if stepSpacing <= 0:
            return 0
        tExit = float("inf")
        for axis in range(3):
            min_b, max_b = rasBounds[2 * axis], rasBounds[2 * axis + 1]
            d = direction[axis]
            if abs(d) < 1e-8:
                if not (min_b <= pos[axis] <= max_b):
                    return 0
                continue
            tExit = min(tExit, max((min_b - pos[axis]) / d, (max_b - pos[axis]) / d))
        if tExit <= 0 or not np.isfinite(tExit):
            return 0
        return int(tExit // stepSpacing)

    def updateSliceToPathPoint(self, sliceNode, curveNode, pointIndex: int, fovMm: float, stepSpacing: float | None = None) -> None:
        """Reformat sliceNode to the cross-section perpendicular to curveNode's
        tangent at the given dense curve-point index."""
        if not sliceNode or not curveNode:
            return
        pathPoint = (
            self.get_path_point(curveNode, pointIndex) if stepSpacing is None
            else self.get_reslice_path_point(curveNode, pointIndex, stepSpacing)
        )
        with slicer.util.RenderBlocker():
            # N is the cross-section's viewer-facing normal (the tangent, or its negation to keep Slicer's
            # standard viewing side) and T its screen-right axis. Orientation 0 builds SliceToRAS as
            # [T, N x T, N], so screen-up comes out as the frame's binormal.
            sliceNode.SetSliceToRASByNTP(
                *pathPoint.normal,
                *pathPoint.rotation,
                *pathPoint.pos,
                0,
            )
            sliceNode.JumpSliceByCentering(*pathPoint.pos)
            currentFov = sliceNode.GetFieldOfView()
            dims = sliceNode.GetDimensions()
            aspectRatio = (dims[1] / dims[0]) if dims[0] else 1.0
            # Maintain the view's aspect ratio when setting the fov
            sliceNode.SetFieldOfView(fovMm, fovMm * aspectRatio, currentFov[2])

    def updateReslice(self, curveNode, resliceSize: float, sliceNode, sliderValue: float, stepSpacing: float | None = None) -> None:
        if not curveNode or not sliceNode:
            return
        numPoints = curveNode.GetCurve().GetNumberOfPoints()
        if numPoints == 0:
            return
        pointIndex = (
            int(max(0, min(numPoints - 1, round(sliderValue)))) if stepSpacing is None
            else int(round(sliderValue))
        )
        self.updateSliceToPathPoint(sliceNode, curveNode, pointIndex, resliceSize, stepSpacing)

    def updateResliceGradientVolume(self, volumeNode, sliceNode) -> "slicer.vtkMRMLScalarVolumeNode | None":
        """Gradient magnitude of volumeNode over sliceNode's current plane and field of view, computed the way
        SimVascular's reslice view displays it: an unsmoothed
        central-difference vtkImageGradientMagnitude of the 2D resliced image, with pixels on or next to the
        volume's edge zeroed and the window/level fit to this slice alone. Written into a single hidden helper
        volume that is created on first use and reused for every later slice."""
        imageData = volumeNode.GetImageData() if volumeNode else None
        if imageData is None or sliceNode is None:
            return None
        spacing = min(volumeNode.GetSpacing())
        fov = sliceNode.GetFieldOfView()
        dims = (max(2, int(round(fov[0] / spacing))), max(2, int(round(fov[1] / spacing))))

        # The slice view's screen-right/screen-up/normal axes, centred on the middle of the view.
        sliceToRAS = sliceNode.GetSliceToRAS()
        axes = [np.array([sliceToRAS.GetElement(row, col) for row in range(3)]) for col in range(3)]
        axes = [axis / np.linalg.norm(axis) for axis in axes]
        viewDims = sliceNode.GetDimensions()
        center = np.array(sliceNode.GetXYToRAS().MultiplyPoint((viewDims[0] / 2.0, viewDims[1] / 2.0, 0.0, 1.0))[:3])
        origin = (-0.5 * (dims[0] - 1) * spacing, -0.5 * (dims[1] - 1) * spacing)

        # vtkImageReslice samples the volume's image data, whose coordinates are IJK in Slicer.
        planeToRAS = vtk.vtkMatrix4x4()
        for row in range(3):
            for col in range(3):
                planeToRAS.SetElement(row, col, axes[col][row])
            planeToRAS.SetElement(row, 3, center[row])
        rasToIJK = vtk.vtkMatrix4x4()
        volumeNode.GetRASToIJKMatrix(rasToIJK)
        planeToIJK = vtk.vtkMatrix4x4()
        vtk.vtkMatrix4x4.Multiply4x4(rasToIJK, planeToRAS, planeToIJK)

        reslice = vtk.vtkImageReslice()
        reslice.SetInputData(imageData)
        reslice.SetResliceAxes(planeToIJK)
        reslice.SetOutputDimensionality(2)
        reslice.SetOutputSpacing(spacing, spacing, spacing)
        reslice.SetOutputOrigin(origin[0], origin[1], 0.0)
        reslice.SetOutputExtent(0, dims[0] - 1, 0, dims[1] - 1, 0, 0)
        reslice.SetInterpolationModeToLinear()
        reslice.SetOutputScalarType(vtk.VTK_FLOAT)
        reslice.SetBackgroundLevel(_OUTSIDE_VOLUME)

        gradient = vtk.vtkImageGradientMagnitude()
        gradient.SetDimensionality(2)
        gradient.HandleBoundariesOn()
        gradient.SetInputConnection(reslice.GetOutputPort())
        gradient.Update()

        shape = (dims[1], dims[0])
        resliced = vtk_to_numpy(reslice.GetOutput().GetPointData().GetScalars()).reshape(shape)
        magnitude = vtk_to_numpy(gradient.GetOutput().GetPointData().GetScalars()).reshape(shape).astype(np.float32)
        # A difference against an out-of-volume sample isn't an image edge: zero every pixel outside the
        # volume or 4-adjacent to it, as SimVascular does.
        outside = resliced <= 0.5 * _OUTSIDE_VOLUME
        nearOutside = outside.copy()
        nearOutside[1:, :] |= outside[:-1, :]
        nearOutside[:-1, :] |= outside[1:, :]
        nearOutside[:, 1:] |= outside[:, :-1]
        nearOutside[:, :-1] |= outside[:, 1:]
        magnitude[nearOutside] = 0.0
        # Window this slice on its own 1st-99th percentile range, like SimVascular's per-slice auto range.
        low, high = (float(value) for value in np.percentile(magnitude, (1, 99)))
        if high <= low:
            high = low + 1.0

        gradientVolumeNode = self._findResliceGradientVolumeNode()
        if gradientVolumeNode is None:
            gradientVolumeNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode", "ResliceGradient")
            gradientVolumeNode.SetHideFromEditors(True)
            gradientVolumeNode.SetAttribute(_RESLICE_GRADIENT_ATTRIBUTE, "1")
            gradientVolumeNode.CreateDefaultDisplayNodes()
            gradientVolumeNode.GetDisplayNode().AutoWindowLevelOff()
        ijkToRAS = vtk.vtkMatrix4x4()
        for row in range(3):
            for col in range(3):
                ijkToRAS.SetElement(row, col, axes[col][row] * spacing)
            ijkToRAS.SetElement(row, 3, center[row] + origin[0] * axes[0][row] + origin[1] * axes[1][row])
        wasModifying = gradientVolumeNode.StartModify()
        slicer.util.updateVolumeFromArray(gradientVolumeNode, magnitude[np.newaxis])
        gradientVolumeNode.SetIJKToRASMatrix(ijkToRAS)
        gradientVolumeNode.GetDisplayNode().SetWindowLevelMinMax(low, high)
        gradientVolumeNode.EndModify(wasModifying)
        return gradientVolumeNode

    def _findResliceGradientVolumeNode(self):
        for node in slicer.util.getNodesByClass("vtkMRMLScalarVolumeNode"):
            if node.GetAttribute(_RESLICE_GRADIENT_ATTRIBUTE) == "1":
                return node
        return None

#
# SVPathPlanningTest
#


class SVPathPlanningTest(ScriptedLoadableModuleTest):
    """
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        slicer.mrmlScene.Clear()

    def runTest(self):
        for test in (
            self.test_create_path,
            self.test_insertion_index,
            self.test_edit_control_points,
            self.test_path_points,
            self.test_legacy_path_io,
        ):
            self.setUp()
            test()

    @staticmethod
    def _straightPath(numControlPoints: int = 3, length: float = 20.0):
        """A Kochanek path along A from the origin, with 101 path points, in a "Paths" folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = shNode.CreateFolderItem(shNode.GetSceneItemID(), "Paths")
        logic = SVPathPlanningLogic()
        pathNode = logic.create_path("path", 2, "Total Number", 101, folderItemID)
        for y in np.linspace(0.0, length, numControlPoints):
            pathNode.AddControlPoint(0.0, y, 0.0)
        logic.recompute_path_if_needed(pathNode)
        return pathNode

    @staticmethod
    def _controlPoints(pathNode) -> np.ndarray:
        return slicer.util.arrayFromMarkupsControlPoints(pathNode)

    def test_create_path(self):
        """create_path sets the path's attributes, and a Total Number path keeps its point count as
        control points are added."""
        logic = SVPathPlanningLogic()
        pathNode = self._straightPath()
        self.assertEqual(pathNode.GetAttribute("SVPath"), "1")
        self.assertEqual(pathNode.GetAttribute("SVPathPlanning.SubdivisionType"), "Total Number")
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        self.assertEqual(shNode.GetItemName(shNode.GetItemParent(shNode.GetItemByDataNode(pathNode))), "Paths")
        self.assertEqual(pathNode.GetCurve().GetNumberOfPoints(), 101)

        pathNode.AddControlPoint(0.0, 30.0, 0.0)
        logic.recompute_path_if_needed(pathNode)
        # 3 segments of round(100 / 3) points.
        self.assertEqual(pathNode.GetCurve().GetNumberOfPoints(), 100)

        self.assertEqual(logic.compute_points_per_segment(pathNode, "Spacing Based", 0.5), 20)
        self.assertEqual(logic.compute_points_per_segment(pathNode, "Subdivision Number", 7), 7)
        self.delayDisplay("Test passed")

    def test_insertion_index(self):
        """Insertion by mode, and smart insertion before, between and after the control points."""
        logic = SVPathPlanningLogic()
        pathNode = self._straightPath()
        self.assertEqual(logic.compute_insertion_index(pathNode, "End", -1), 3)
        self.assertEqual(logic.compute_insertion_index(pathNode, "Beginning", -1), 0)
        self.assertEqual(logic.compute_insertion_index(pathNode, "Before", 1), 1)
        self.assertEqual(logic.compute_insertion_index(pathNode, "After", 1), 2)
        with self.assertRaises(ValueError):
            logic.compute_insertion_index(pathNode, "After", -1)

        self.assertEqual(logic.compute_smart_insertion_index(pathNode, np.array([0.0, -5.0, 0.0])), 0)
        self.assertEqual(logic.compute_smart_insertion_index(pathNode, np.array([0.0, 5.0, 0.0])), 1)
        self.assertEqual(logic.compute_smart_insertion_index(pathNode, np.array([0.0, 15.0, 1.0])), 2)
        self.assertEqual(logic.compute_smart_insertion_index(pathNode, np.array([0.0, 25.0, 0.0])), 3)
        self.delayDisplay("Test passed")

    def test_edit_control_points(self):
        """Moving, smoothing and resampling control points, and undoing an edit."""
        logic = SVPathPlanningLogic()
        pathNode = self._straightPath()
        label = pathNode.GetNthControlPointLabel(0)
        history = logic.undo_history(pathNode)
        history.reset()
        logic.move_control_point_to_index(pathNode, 0, 3)
        history.record()
        np.testing.assert_allclose(self._controlPoints(pathNode)[:, 1], [10.0, 20.0, 0.0])
        self.assertEqual(pathNode.GetNthControlPointLabel(2), label)
        history.undo()
        np.testing.assert_allclose(self._controlPoints(pathNode)[:, 1], [0.0, 10.0, 20.0])
        history.redo()
        np.testing.assert_allclose(self._controlPoints(pathNode)[:, 1], [10.0, 20.0, 0.0])

        self.setUp()
        pathNode = self._straightPath(numControlPoints=9, length=40.0)
        for i in range(9):
            pathNode.SetNthControlPointPosition(i, (-1.0) ** i, 5.0 * i, 0.0)
        logic.smooth_control_points(pathNode)
        self.assertEqual(pathNode.GetNumberOfControlPoints(), 9)
        self.assertLess(np.abs(self._controlPoints(pathNode)[:, 0]).max(), 0.5)

        self.setUp()
        pathNode = self._straightPath()
        logic.resample_control_points(pathNode, 2.0)
        self.assertGreaterEqual(pathNode.GetNumberOfControlPoints(), 6)
        self.delayDisplay("Test passed")

    def test_path_points(self):
        """Path point frames on a straight path, extrapolation past its ends, and the steps that fit
        in a box."""
        logic = SVPathPlanningLogic()
        pathNode = self._straightPath()
        point = logic.get_path_point(pathNode, 50)
        np.testing.assert_allclose(point.pos, [0.0, 10.0, 0.0], atol=0.5)
        np.testing.assert_allclose(point.tangent, [0.0, 1.0, 0.0], atol=1e-6)
        frame = np.array([point.rotation, point.binormal, point.tangent])
        np.testing.assert_allclose(frame @ frame.T, np.eye(3), atol=1e-6)

        first, last = logic.get_path_point(pathNode, 0), logic.get_path_point(pathNode, 100)
        np.testing.assert_allclose(logic.get_reslice_path_point(pathNode, 102, 0.5).pos, last.pos + last.tangent)
        np.testing.assert_allclose(logic.get_reslice_path_point(pathNode, -2, 0.5).pos, first.pos - first.tangent)

        bounds = (-5.0, 5.0, -5.0, 30.0, -5.0, 5.0)
        self.assertEqual(logic.compute_max_extension_steps(np.array([0.0, 20.0, 0.0]), np.array([0.0, 1.0, 0.0]), bounds, 0.5), 20)
        self.delayDisplay("Test passed")

    def test_legacy_path_io(self):
        """A path written as a .pth file reads back with the same control points and subdivision."""
        logic = SVPathPlanningLogic()
        pathNode = self._straightPath()
        with tempfile.TemporaryDirectory() as directory:
            filePath = Path(directory) / "loaded.pth"
            logic.write_legacy_path(pathNode, filePath)
            loadedNode = logic.read_legacy_path(filePath)
        self.assertEqual(loadedNode.GetName(), "loaded")
        self.assertEqual(loadedNode.GetAttribute("SVPath"), "1")
        np.testing.assert_allclose(self._controlPoints(loadedNode), self._controlPoints(pathNode), atol=1e-6)
        self.assertEqual(loadedNode.GetAttribute("SVPathPlanning.SubdivisionType"), "Total Number")
        self.assertEqual(float(loadedNode.GetAttribute("SVPathPlanning.SubdivisionValue")), 101.0)
        self.assertEqual(loadedNode.GetCurve().GetNumberOfPoints(), 101)
        self.delayDisplay("Test passed")
