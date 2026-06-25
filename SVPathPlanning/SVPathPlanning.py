from dataclasses import dataclass
import logging
import numpy as np
import qt

import vtk

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.parameterNodeWrapper import (
    parameterNodeWrapper,
)


#
# SVPathPlanning
#

class EnterPointCoordinatesDialog(qt.QDialog):
    """ Enter Point Coordinates dialog """

    def __init__(self, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)

        self.setWindowTitle("Enter Point Coordinates")
        self.setWindowModality(qt.Qt.WindowModal)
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
        # TODO: Add code for validating inputs
        self.accept()

    def customexec_(self) -> tuple[int, list[float]]:
        returncode: int = self.exec_()
        return (returncode, [self.spinBoxes[0].value, self.spinBoxes[1].value, self.spinBoxes[2].value])

class SVPathPlanning(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVPathPlanning")  # TODO: make this more human readable by adding spaces
        # TODO: set categories (folders where the module shows up in the module selector)
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        self.parent.dependencies = []  # TODO: add here list of module names that this module requires
        self.parent.contributors = ["John Doe (AnyWare Corp.)"]  # TODO: replace with "Firstname Lastname (Organization)"
        # TODO: update with short description of the module and a link to online module documentation
        # _() function marks text as translatable to other languages
        self.parent.helpText = _("""
        This is the path planning module of the SimVascular Slicer extension. More information at ..
        """)
        # TODO: replace with organization, grant and thanks
        self.parent.acknowledgementText = _("""
        This file was originally developed by Jean-Christophe Fillion-Robin, Kitware Inc., Andras Lasso, PerkLab,
        and Steve Pieper, Isomics, Inc. and was partially funded by NIH grant 3P41RR013218-12S1.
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
        self._pendingInsertIndex = None
        self._tempFiducialNode = None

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

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SVPathPlanningLogic()

        # Connections
        self.ui.currentPathNodeComboBox.currentNodeChanged.connect(self.onCurrentPathChanged)
        # The default node type is a vtkMRMLMarkupsFiducialNode
        self.ui.pathBrowserSimpleMarkupsWidget.markupsSelectorComboBox().nodeTypes = ["vtkMRMLMarkupsCurveNode"]
        
        # Initialize markups widget
        node = self.ui.currentPathNodeComboBox.currentNode()
        self.ui.pathBrowserSimpleMarkupsWidget.setCurrentNode(node)

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        # Buttons
        self.ui.addPushButton.clicked.connect(self.onAddButtonClicked)
        self.ui.addManuallyPushButton.clicked.connect(self.onAddManuallyButtonClicked)
        self.ui.deletePushButton.clicked.connect(self.onDeleteButtonClicked)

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
        """Ensure parameter node exists and observed."""
        # Parameter node stores all user choices in parameter values, node selections, etc.
        # so that when the scene is saved and reloaded, these settings are restored.

        self.setParameterNode(self.logic.getParameterNode())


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
    
    def onParameterNodeModified(self, caller, event) -> None:
        pass

    def onCurrentPathChanged(self, node: slicer.vtkMRMLMarkupsCurveNode):
        if node is None:
            return
        self.ui.pathBrowserSimpleMarkupsWidget.setCurrentNode(node)

        # NOTE: This will not match the point number reported in legacy simvascular 
        # because I am not loading the path points - only the control points and creating a markup curve.
        self.ui.pathPointNumberLabel.text = node.GetCurve().GetNumberOfPoints()

    def _getCurrentAddingMode(self) -> str:
        return self.ui.addModeComboBox.currentText

    def _getSelectedControlPointIndex(self) -> int:
        return self.ui.pathBrowserSimpleMarkupsWidget.tableWidget().currentRow()

    def _relabelControlPoints(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> None:
        """ Re-numbers the control point label based on the updated control point indices
        affter adding/deleting points."""
        wasModifying = curveNode.StartModify()
        for i in range(curveNode.GetNumberOfControlPoints()):
            curveNode.SetNthControlPointLabel(i, f"{curveNode.GetName()}-{(i + 1)}")
        curveNode.EndModify(wasModifying)

    def _updatePathPointCount(self, curveNode: slicer.vtkMRMLMarkupsCurveNode) -> None:
        if curveNode:
            self.ui.pathPointNumberLabel.text = str(curveNode.GetCurve().GetNumberOfPoints())
        else:
            self.ui.pathPointNumberLabel.text = ""

    def _onPlacementEnded(self, caller, event) -> None:
        self.removeObserver(caller, caller.EndPlacementEvent, self._onPlacementEnded)

        pendingIndex = self._pendingInsertIndex
        self._pendingInsertIndex = None

        tempFiducial = self._tempFiducialNode
        self._tempFiducialNode = None
        if tempFiducial is None:
            return

        pointWasPlaced = tempFiducial.GetNumberOfControlPoints() > 0
        if pointWasPlaced:
            pos = [0]*3
            tempFiducial.GetNthControlPointPosition(0, pos)

        slicer.mrmlScene.RemoveNode(tempFiducial)

        if not pointWasPlaced:
            return

        curveNode = self.ui.currentPathNodeComboBox.currentNode()
        if curveNode is None:
            return

        if pendingIndex == "smart":
            targetIndex = self.logic.compute_smart_insertion_index(curveNode, pos)
        elif pendingIndex is None: # Adds to the end
            targetIndex = curveNode.GetNumberOfControlPoints()
        else:
            targetIndex = pendingIndex

        wasModifying = curveNode.StartModify()
        if targetIndex >= curveNode.GetNumberOfControlPoints():
            curveNode.AddControlPoint(*pos)
        else:
            curveNode.InsertControlPoint(targetIndex, pos)
        logging.info(f"Control point added to path {curveNode.GetName()} at index {targetIndex}")
        curveNode.EndModify(wasModifying)

        self._relabelControlPoints(curveNode)
        self._updatePathPointCount(curveNode)

    def onAddButtonClicked(self) -> None:
        curveNode = self.ui.currentPathNodeComboBox.currentNode()
        if curveNode is None:
            return

        addingMode = self._getCurrentAddingMode()

        if addingMode in ("Before", "After"):
            idx = self._getSelectedControlPointIndex()
            if idx < 0:
                slicer.util.warningDisplay(
                    f"'{addingMode}' mode requires a selected control point."
                )
                return

        if addingMode == "Smart":
            self._pendingInsertIndex = "smart"
        elif addingMode == "End":
            self._pendingInsertIndex = None
        else:
            selectedIdx = self._getSelectedControlPointIndex()
            self._pendingInsertIndex = self.logic.compute_insertion_index(
                curveNode, addingMode, selectedIdx
            )

        tempFiducial = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsFiducialNode")
        tempFiducial.GetDisplayNode().SetTextScale(0)
        self._tempFiducialNode = tempFiducial

        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        selectionNode.SetReferenceActivePlaceNodeID(tempFiducial.GetID())
        interactionNode.SetPlaceModePersistence(0)
        interactionNode.SetCurrentInteractionMode(interactionNode.Place)

        self.addObserver(interactionNode, interactionNode.EndPlacementEvent, self._onPlacementEnded)

    def onAddManuallyButtonClicked(self) -> None:
        curveNode = self.ui.currentPathNodeComboBox.currentNode()
        if curveNode is None:
            return

        mode = self._getCurrentAddingMode()

        if mode in ("Before", "After"):
            idx = self._getSelectedControlPointIndex()
            if idx < 0:
                slicer.util.warningDisplay(
                    f"'{mode}' mode requires a selected control point."
                )
                return

        enter_coords_dlg = EnterPointCoordinatesDialog()
        returncode, coords = enter_coords_dlg.customexec_()

        if not returncode:
            return
        
        point = np.array(coords)

        if mode == "Smart":
            targetIndex = self.logic.compute_smart_insertion_index(curveNode, point)
        elif mode == "End":
            targetIndex = curveNode.GetNumberOfControlPoints()
        else:
            selectedIdx = self._getSelectedControlPointIndex()
            targetIndex = self.logic.compute_insertion_index(curveNode, mode, selectedIdx)

        wasModifying = curveNode.StartModify()
        if targetIndex >= curveNode.GetNumberOfControlPoints():
            curveNode.AddControlPoint(*coords)
        else:
            curveNode.InsertControlPoint(targetIndex, coords)
        curveNode.EndModify(wasModifying)

        self._relabelControlPoints(curveNode)
        self._updatePathPointCount(curveNode)

    def onDeleteButtonClicked(self) -> None:
        curveNode = self.ui.currentPathNodeComboBox.currentNode()
        if curveNode is None:
            return

        idx = self._getSelectedControlPointIndex()
        if idx < 0:
            slicer.util.warningDisplay("Please select a control point to delete.")
            return

        curveNode.RemoveNthControlPoint(idx)
        self._relabelControlPoints(curveNode)
        self._updatePathPointCount(curveNode)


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

    def getParameterNode(self):
        return SVPathPlanningParameterNode(super().getParameterNode())
    
    def get_path_points(self, path: slicer.vtkMRMLMarkupsCurveNode) -> list[pathPoint] | None:
        """ Returns the curve Points along with their tangent/rotation
        using GetCurvePointToWorldTransformAtPointIndex() """
        pass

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
        excludeIndex: int = -1,
    ) -> int:
        n = curveNode.GetNumberOfControlPoints()
        indices = [i for i in range(n) if i != excludeIndex]
        if len(indices) < 2:
            return len(indices)

        best_dist = float("inf")
        best_insert = len(indices)

        for k in range(len(indices) - 1):
            i, j = indices[k], indices[k + 1]
            a = np.zeros(3)
            b = np.zeros(3)
            curveNode.GetNthControlPointPosition(i, a)
            curveNode.GetNthControlPointPosition(j, b)
            dist = self._point_to_segment_distance(point, a, b)
            if dist < best_dist:
                best_dist = dist
                best_insert = k + 1

        return best_insert

    @staticmethod
    def _point_to_segment_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
        ab = b - a
        ap = p - a
        ab_len_sq = np.dot(ab, ab)
        if ab_len_sq < 1e-12:
            return float(np.linalg.norm(ap))
        t = np.clip(np.dot(ap, ab) / ab_len_sq, 0.0, 1.0)
        projection = a + t * ab
        return float(np.linalg.norm(p - projection))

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

#
# SVPathPlanningTest
#


class SVPathPlanningTest(ScriptedLoadableModuleTest):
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
