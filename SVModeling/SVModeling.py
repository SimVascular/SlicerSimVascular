import colorsys
import json
import logging
import os
from typing import Annotated

import numpy as np
import qt
import vtk
from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy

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
from SVSegmentationLib.contours import LOFTING_PARAMETER_DEFAULTS, get_lofting_parameters
from SVSegmentationLib.lofting import loft_contour_group
from SVSegmentationLib.lofting_parameters_dialog import LoftingParametersDialog


def _faceColor(faceId, isWall):
    """Color for a face id: neutral grey for a wall, otherwise a hue spaced by the golden angle so
    that any number of faces stay far apart. From SlicerExtension-VMTK's ClipVessel module."""
    if isWall:
        return (0.78, 0.78, 0.81)
    return colorsys.hsv_to_rgb((faceId * 0.6180339887498949) % 1.0, 0.62, 0.95)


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
        self.parent.dependencies = ["SVHome", "SVSegmentation"]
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
        # Lofting parameters applied to every contour group when "Use uniform lofting parameters" is checked.
        self._uniformLoftingParameters = dict(LOFTING_PARAMETER_DEFAULTS)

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
        # List only contour group folders, not the contours inside them.
        self.ui.selectSegmentationsSHTreeView.addItemAttributeFilter("SVContourGroup", "1")
        self.ui.selectSegmentationsSHTreeView.currentItemsChanged.connect(self._updateCreateModelButtonState)
        self.ui.inputModelSelector.currentNodeChanged.connect(self._updateCreateModelButtonState)
        self.ui.inputModelSelector.nodeAddedByUser.connect(self.onModelNodeAddedByUser)

        # Face list. Each row's face ID is kept as the name item's user data.
        faceTable = self.ui.faceListTableWidget
        faceTable.setColumnCount(4)
        faceTable.setHorizontalHeaderLabels(["Name", "Type", "V", "C"])
        faceTable.horizontalHeader().setSectionResizeMode(0, qt.QHeaderView.Stretch)
        for column in (1, 2, 3):
            faceTable.horizontalHeader().setSectionResizeMode(column, qt.QHeaderView.ResizeToContents)
        faceTable.itemChanged.connect(self.onFaceItemChanged)
        faceTable.cellDoubleClicked.connect(self.onFaceCellDoubleClicked)
        self.ui.inputModelSelector.currentNodeChanged.connect(self._populateFaceTable)

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        # Buttons
        self.ui.setUniformLoftingParametersPushButton.clicked.connect(self.onSetUniformLoftingParametersButtonClicked)
        self.ui.createModelPushButton.clicked.connect(self.onCreateModelButtonClicked)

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
        whose SVModeling attribute is the active project's SVProjectID (see
        SVModelingLogic.tagProjectModel). Models created from the selector get the same attribute.
        Roots selectSegmentationsSHTreeView at the active project's Segmentations folder; empty if
        there is none."""
        svHomeLogic = slicer.util.getModuleLogic("SVHome")
        projectItemID = svHomeLogic.get_active_project_item_id()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectID = shNode.GetItemAttribute(projectItemID, "SVProjectID") if projectItemID else ""
        self.ui.inputModelSelector.addAttribute("vtkMRMLModelNode", "SVModeling", projectID)

        segmentationsFolderItemID = shNode.GetItemChildWithName(projectItemID, "Segmentations") if projectItemID else 0
        self.ui.selectSegmentationsSHTreeView.setRootItem(segmentationsFolderItemID or shNode.GetInvalidItemID())
        self._updateCreateModelButtonState()

    def onModelNodeAddedByUser(self, modelNode) -> None:
        """Places a model created from inputModelSelector directly under the active project's Models
        folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        if not projectItemID:
            return
        modelsFolderItemID = shNode.GetItemChildWithName(projectItemID, "Models")
        shNode.SetItemParent(shNode.GetItemByDataNode(modelNode), modelsFolderItemID)

    def _updateCreateModelButtonState(self, *args) -> None:
        """Enables createModelPushButton only while a model and at least one contour group are selected."""
        itemIDs = vtk.vtkIdList()
        self.ui.selectSegmentationsSHTreeView.currentItems(itemIDs)
        self.ui.createModelPushButton.enabled = (
            self.ui.inputModelSelector.currentNode() is not None and itemIDs.GetNumberOfIds() > 0
        )

    def onSetUniformLoftingParametersButtonClicked(self) -> None:
        """Edits the uniform lofting parameters applied to every contour group when
        "Use uniform lofting parameters" is checked."""
        dlg = LoftingParametersDialog(self._uniformLoftingParameters)
        returncode, parameters = dlg.customexec_()
        if not returncode:
            return
        self._uniformLoftingParameters = parameters

    def onCreateModelButtonClicked(self) -> None:
        """Generates the selected model from the selected contour groups."""
        itemIDs = vtk.vtkIdList()
        self.ui.selectSegmentationsSHTreeView.currentItems(itemIDs)
        groupItemIDs = [itemIDs.GetId(i) for i in range(itemIDs.GetNumberOfIds())]
        uniformParameters = (
            self._uniformLoftingParameters if self.ui.useUniformLoftingParamCheckBox.checked else None
        )
        with slicer.util.tryWithErrorDisplay(_("Failed to create model."), waitCursor=True):
            self.logic.generatePolydataModel(
                self.ui.inputModelSelector.currentNode(),
                groupItemIDs,
                self.ui.numSamplingPointsSpinBox.value,
                uniformParameters,
            )
        self._populateFaceTable()

    def _populateFaceTable(self, *args) -> None:
        """Rebuilds the face list from the selected model's faces: name, type, a visibility checkbox
        and a color swatch per face. Empty if no model is selected or the model has no faces."""
        faceTable = self.ui.faceListTableWidget
        modelNode = self.ui.inputModelSelector.currentNode()
        colorTableNode = self.logic.faceColorTable(modelNode) if modelNode else None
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

                typeItem = qt.QTableWidgetItem(faceType)
                typeItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsSelectable)
                faceTable.setItem(row, 1, typeItem)

                visibleItem = qt.QTableWidgetItem()
                visibleItem.setFlags(qt.Qt.ItemIsEnabled | qt.Qt.ItemIsUserCheckable)
                visibleItem.setCheckState(qt.Qt.Checked if rgba[3] > 0 else qt.Qt.Unchecked)
                faceTable.setItem(row, 2, visibleItem)

                colorItem = qt.QTableWidgetItem()
                colorItem.setFlags(qt.Qt.ItemIsEnabled)
                colorItem.setBackground(qt.QBrush(qt.QColor.fromRgbF(rgba[0], rgba[1], rgba[2])))
                faceTable.setItem(row, 3, colorItem)
        faceTable.blockSignals(wasBlocked)

    def onFaceItemChanged(self, item) -> None:
        """Applies an edited face name or a toggled visibility checkbox to the selected model's
        face color table. A hidden face has zero alpha."""
        colorTableNode = self.logic.faceColorTable(self.ui.inputModelSelector.currentNode())
        faceID = self.ui.faceListTableWidget.item(item.row(), 0).data(qt.Qt.UserRole)
        if item.column() == 0:
            colorTableNode.SetColorName(faceID, item.text())
        elif item.column() == 2:
            rgba = [0.0] * 4
            colorTableNode.GetColor(faceID, rgba)
            alpha = 1.0 if item.checkState() == qt.Qt.Checked else 0.0
            colorTableNode.SetColor(faceID, rgba[0], rgba[1], rgba[2], alpha)

    def onFaceCellDoubleClicked(self, row: int, column: int) -> None:
        """Picks a new color for a face when its color swatch is double-clicked."""
        if column != 3:
            return
        colorTableNode = self.logic.faceColorTable(self.ui.inputModelSelector.currentNode())
        faceID = self.ui.faceListTableWidget.item(row, 0).data(qt.Qt.UserRole)
        rgba = [0.0] * 4
        colorTableNode.GetColor(faceID, rgba)
        color = qt.QColorDialog.getColor(qt.QColor.fromRgbF(rgba[0], rgba[1], rgba[2]), slicer.util.mainWindow())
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

    def getParameterNode(self):
        return SVModelingParameterNode(super().getParameterNode())

    def tagProjectModel(self, modelNode, projectItemID: int) -> None:
        """Marks modelNode as a Models-folder model of the project at projectItemID. The SVModeling
        attribute holds the project folder's SVProjectID, which stays valid across project renames."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        modelNode.SetAttribute("SVModeling", shNode.GetItemAttribute(projectItemID, "SVProjectID"))

    def generatePolydataModel(
        self, modelNode, groupItemIDs: list[int], numSamplingPts: int, uniformParameters: dict[str, str] | None = None
    ) -> None:
        """Lofts each contour group into a capped vessel surface, unions them, and sets the result as
        modelNode's surface.

        Each group is lofted with uniformParameters if given, otherwise with its own lofting parameters.
        Raises ValueError if a group cannot be lofted.
        """
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        numGroups = len(groupItemIDs)
        surfaces = []
        faces = {}
        for i, groupItemID in enumerate(groupItemIDs, start=1):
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

            # Face numbering follows SimVascular: every vessel's wall, then every vessel's first cap,
            # then every vessel's second cap.
            capIDs = vtk_to_numpy(surface.GetCellData().GetArray("CapID"))
            faceIDs = numpy_to_vtk(
                (capIDs * numGroups + i).astype(np.int32), deep=True, array_type=vtk.VTK_INT
            )
            faceIDs.SetName("ModelFaceID")
            surface.GetCellData().AddArray(faceIDs)
            surface.GetCellData().RemoveArray("CapID")
            faces[i] = (f"wall_{groupName}", "wall")
            faces[numGroups + i] = (f"cap_{groupName}", "cap")
            faces[2 * numGroups + i] = (f"cap_{groupName}_2", "cap")
            surfaces.append(surface)

        unioned = self.unionLoftedSurfaces(surfaces)

        # The union does not carry cell data over.
        lofted = vtk.vtkAppendPolyData()
        for surface in surfaces:
            lofted.AddInputData(surface)
        lofted.Update()
        self.transferFaceLabels(lofted.GetOutput(), unioned, "ModelFaceID")

        modelNode.SetAndObservePolyData(unioned)
        modelNode.CreateDefaultDisplayNodes()
        # The union removes whatever lies inside another vessel, which can be a whole cap.
        remainingFaceIDs = set(vtk_to_numpy(unioned.GetCellData().GetArray("ModelFaceID")).tolist())
        self.updateFaceColorTable(modelNode, {faceID: face for faceID, face in faces.items() if faceID in remainingFaceIDs})

    def transferFaceLabels(self, sourcePolyData, targetPolyData, faceIdArrayName: str) -> None:
        """Give every cell of targetPolyData the face ID of the nearest cell of sourcePolyData, as a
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

    def faceColorTable(self, modelNode) -> "slicer.vtkMRMLColorTableNode | None":
        """Returns the color table holding the name and color of each of a model's faces, or None if the
        model has no faces defined. It is the color node of the model's display node, told apart
        from Slicer's default color nodes by its SVModelFaces attribute."""
        displayNode = modelNode.GetDisplayNode()
        colorNode = displayNode.GetColorNode() if displayNode else None
        if colorNode is None or colorNode.GetAttribute("SVModelFaces") != "1":
            return None
        return colorNode

    def updateFaceColorTable(self, modelNode, faces: dict[int, tuple[str, str]]) -> None:
        """Define a model's faces and color the model by them.

        faces maps each ModelFaceID value in the model's surface to the face's (name, type), where
        type is "wall" or "cap". Names and colors go in the model's face color table, indexed by
        face ID, which the model is then displayed with. A face is hidden by a zero alpha in that
        table. Types are stored on the model node as its SVModeling.FaceTypes attribute, since a
        face's name can be edited.
        """
        colorTableNode = self.faceColorTable(modelNode)
        if colorTableNode is None:
            colorTableNode = slicer.mrmlScene.AddNewNodeByClass(
                "vtkMRMLColorTableNode", f"{modelNode.GetName()} faces"
            )
            colorTableNode.SetTypeToUser()
            colorTableNode.SetAttribute("SVModelFaces", "1")

        numberOfColors = max(faces) + 1
        wasModifying = colorTableNode.StartModify()
        colorTableNode.SetNumberOfColors(numberOfColors)
        for faceID in range(numberOfColors):
            if faceID in faces:
                name, faceType = faces[faceID]
                colorTableNode.SetColor(faceID, name, *_faceColor(faceID, faceType == "wall"), 1.0)
            else:
                colorTableNode.SetColor(faceID, "", 0.35, 0.35, 0.35, 1.0)
                colorTableNode.SetColorDefined(faceID, False)
        colorTableNode.GetLookupTable().SetTableRange(0, numberOfColors)
        colorTableNode.EndModify(wasModifying)

        displayNode = modelNode.GetDisplayNode()
        displayNode.SetActiveScalarName("ModelFaceID")
        displayNode.SetActiveAttributeLocation(vtk.vtkAssignAttribute.CELL_DATA)
        displayNode.SetAndObserveColorNodeID(colorTableNode.GetID())
        displayNode.SetScalarRangeFlag(slicer.vtkMRMLDisplayNode.UseColorNodeScalarRange)
        displayNode.SetScalarVisibility(True)
        modelNode.SetAttribute(
            "SVModeling.FaceTypes", json.dumps({faceID: faceType for faceID, (_name, faceType) in faces.items()})
        )

    def unionLoftedSurfaces(self, surfaces: list) -> vtk.vtkPolyData:
        """Boolean union of closed triangulated surfaces into one polydata.

        Surfaces that intersect are merged into one solid; a surface that intersects no other is
        kept as a separate piece of the output. Raises RuntimeError if a boolean operation fails.
        """
        appender = vtk.vtkAppendPolyData()
        remaining = list(surfaces)
        while remaining:
            # Grow one solid from the first remaining surface. Sweeps repeat until one merges
            # nothing, since a surface may only intersect the solid once another has been merged.
            solid = remaining.pop(0)
            merged = True
            while merged:
                merged = False
                for surface in list(remaining):
                    boolean = vtk.vtkLoopBooleanPolyDataFilter()
                    boolean.SetInputData(0, solid)
                    boolean.SetInputData(1, surface)
                    boolean.SetOperationToUnion()
                    boolean.Update()
                    if boolean.GetStatus() != 1:
                        raise RuntimeError("The Boolean union has failed.")
                    if boolean.GetNumberOfIntersectionPoints() == 0 or boolean.GetNumberOfIntersectionLines() == 0:
                        continue
                    solid = boolean.GetOutput()
                    remaining.remove(surface)
                    merged = True
            appender.AddInputData(solid)
        appender.Update()
        return appender.GetOutput()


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
