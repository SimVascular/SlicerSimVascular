import json
import logging
import math
import os
import shutil
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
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
    Decimals,
    parameterNodeWrapper,
    WithinRange,
)

from slicer import vtkMRMLModelNode, vtkMRMLSegmentationNode

from SVModelingLib.models import getModelFaceSettings, set_model_project, updateFaceColorTable


#
# SVMeshing
#


class SVMeshing(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVMeshing")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        # SegmentMesher is optional: its mesh types are disabled when it is not installed.
        self.parent.dependencies = ["SVHome", "SVModeling"]
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Creates finite element meshes of SVModeling models and segmentations.
<ul>
<li><b>SimVascular: TetGen</b> meshes an SVModeling model with TetGen through SimVascular's sv.meshing API,
with boundary layers on the faces typed wall, radius-based meshing, and local and sphere refinement.
A model can be created here from a segment of a segmentation.</li>
<li><b>SegmentMesher: TetGen</b> meshes segments of a segmentation directly with the SegmentMesher
extension's TetGen.</li>
</ul>
The mesh's surface and volume are placed in a folder under the project's Meshes folder.
""")
        self.parent.acknowledgementText = _("""
TetGen meshing is provided by SimVascular (https://simvascular.github.io) and TetGen (https://wias-berlin.de/software/tetgen/).
Segmentation meshing is provided by the SegmentMesher extension (https://github.com/lassoan/SlicerSegmentMesher).
""")


#
# Meshing options
#


# The mesh types, in the order of meshTypeComboBox. SegmentMesher's Cleaver is not offered: it
# returned errors, empty meshes or misplaced meshes for test vessels.
MESH_TYPE_SV_TETGEN = "sv_tetgen"
MESH_TYPE_SEGMENTMESHER_TETGEN = "segmentmesher_tetgen"
MESH_TYPES = [MESH_TYPE_SV_TETGEN, MESH_TYPE_SEGMENTMESHER_TETGEN]


@dataclass
class TetGenMeshingOptions:
    """The options SVMeshingLogic.generate_mesh meshes with. Edge sizes are in the model's units.

    local_edge_sizes maps a face ID to that face's max edge size. spheres lists the sphere
    refinements as (center, radius, edge size).
    """

    global_edge_size: float
    surface_meshing: bool = True
    volume_meshing: bool = True
    fast_meshing: bool = False
    allow_multiple_regions: bool = False
    radius_meshing: bool = False
    radius_meshing_scale: float = 0.1
    boundary_layer: bool = False
    boundary_layer_count: int = 2
    boundary_layer_edge_size_fraction: float = 0.5
    boundary_layer_decreasing_ratio: float = 0.8
    boundary_layer_inside: bool = True
    boundary_layer_constant_thickness: bool = False
    optimization_level: int = 3
    quality_ratio: float = 1.4
    min_dihedral_angle: float = 0.0
    no_bisect: bool = True
    no_merge: bool = True
    local_edge_sizes: dict[int, float] = field(default_factory=dict)
    spheres: list[tuple[tuple[float, float, float], float, float]] = field(default_factory=list)


@dataclass
class SegmentMesherOptions:
    """The options create_mesh_with_segment_mesher meshes with, as SegmentMesher's TetGen takes
    them. The max tetrahedron volume is that of a regular tetrahedron with edge length
    global_edge_size.
    """

    global_edge_size: float
    tetgen_ratio: float = 5.0
    tetgen_angle: float = 5.0
    tetgen_additional: str = ""


@dataclass
class MeshResult:
    """A generated mesh: its surface, with the model's ModelFaceID face labels, and its volume, or
    None if volume meshing was off."""

    surface: vtk.vtkPolyData
    volume: vtk.vtkUnstructuredGrid | None


def regular_tetrahedron_volume(edgeSize: float) -> float:
    """The volume of a regular tetrahedron with edges of length edgeSize."""
    return edgeSize**3 / (6 * math.sqrt(2))


def segment_mesher_available() -> bool:
    """Whether the SegmentMesher extension's module is loaded."""
    return hasattr(slicer.modules, "segmentmesher")


def source_representation_name(segmentationNode) -> str:
    """The representation segmentationNode's segments are stored in (called the master
    representation before Slicer 5.4)."""
    segmentation = segmentationNode.GetSegmentation()
    if hasattr(segmentation, "GetSourceRepresentationName"):
        return segmentation.GetSourceRepresentationName()
    return segmentation.GetMasterRepresentationName()


def set_source_representation_name(segmentationNode, name: str) -> None:
    segmentation = segmentationNode.GetSegmentation()
    if hasattr(segmentation, "SetSourceRepresentationName"):
        segmentation.SetSourceRepresentationName(name)
    else:
        segmentation.SetMasterRepresentationName(name)


#
# SVMeshingParameterNode
#


@parameterNodeWrapper
class SVMeshingParameterNode:
    """The meshing panel's settings. See TetGenMeshingOptions and SegmentMesherOptions for what
    they mean.

    mesh - The mesh whose settings the panel shows and which Create mesh replaces, or None for a
      new mesh.
    meshType - One of MESH_TYPES.
    inputModel - The SVModeling model to mesh with SimVascular: TetGen.
    inputSegmentation - The segmentation to create a model from, or to mesh with SegmentMesher.
    faceFeatureAngle - The angle at which a segment's surface is split into faces.
    meshName - The name of the mesh folder created under the project's Meshes folder.
    """

    mesh: vtkMRMLModelNode
    meshType: str = MESH_TYPE_SV_TETGEN
    inputModel: vtkMRMLModelNode
    inputSegmentation: vtkMRMLSegmentationNode
    faceFeatureAngle: Annotated[float, WithinRange(1.0, 180.0), Decimals(1)] = 50.0
    meshName: str = ""
    globalEdgeSize: Annotated[float, WithinRange(0.0, 1.0e5), Decimals(4)] = 0.0
    surfaceMeshing: bool = True
    volumeMeshing: bool = True
    fastMeshing: bool = False
    allowMultipleRegions: bool = False
    radiusMeshing: bool = False
    radiusMeshingScale: Annotated[float, WithinRange(0.001, 10.0), Decimals(3)] = 0.1
    boundaryLayer: bool = False
    boundaryLayerCount: Annotated[int, WithinRange(1, 20)] = 2
    boundaryLayerEdgeSizeFraction: Annotated[float, WithinRange(0.001, 1.0), Decimals(3)] = 0.5
    boundaryLayerDecreasingRatio: Annotated[float, WithinRange(0.01, 1.0), Decimals(3)] = 0.8
    boundaryLayerInside: bool = True
    boundaryLayerConstantThickness: bool = False
    sphereRefinement: bool = False
    optimizationLevel: Annotated[int, WithinRange(0, 10)] = 3
    qualityRatio: Annotated[float, WithinRange(1.0, 10.0), Decimals(3)] = 1.4
    minDihedralAngle: Annotated[float, WithinRange(0.0, 70.0), Decimals(1)] = 0.0
    noBisect: bool = True
    noMerge: bool = True
    smTetGenRatio: Annotated[float, WithinRange(1.0, 20.0), Decimals(2)] = 5.0
    smTetGenAngle: Annotated[float, WithinRange(0.0, 70.0), Decimals(1)] = 5.0
    smTetGenAdditional: str = ""


# Model node attributes holding the per-model meshing settings that are not in the parameter node.
LOCAL_EDGE_SIZES_ATTRIBUTE = "SVMeshing.LocalEdgeSizes"  # JSON {face ID: max edge size}
SPHERES_ATTRIBUTE = "SVMeshing.Spheres"  # JSON [[r, a, s, radius, max edge size], ...]

# Mesh surface node attributes: the project's SVProjectID ("" outside a project), which mesh
# selectors filter on, and the mesh type, one of MESH_TYPES.
MESH_ATTRIBUTE = "SVMesh"
MESH_TYPE_ATTRIBUTE = "SVMeshing.MeshType"

# Face colors given to models created from segments, by face ID - 1.
FACE_COLORS = [
    (0.85, 0.85, 0.85), (0.89, 0.29, 0.20), (0.20, 0.53, 0.84), (0.30, 0.69, 0.29),
    (0.95, 0.62, 0.14), (0.60, 0.31, 0.64), (0.10, 0.75, 0.75), (0.85, 0.40, 0.65),
]


def get_local_edge_sizes(modelNode) -> dict[int, float]:
    """The max edge sizes set on individual faces of modelNode, by face ID."""
    return {int(faceID): size for faceID, size in json.loads(modelNode.GetAttribute(LOCAL_EDGE_SIZES_ATTRIBUTE) or "{}").items()}


def get_spheres(modelNode) -> list[list[float]]:
    """modelNode's refinement spheres, each as [r, a, s, radius, max edge size]."""
    return json.loads(modelNode.GetAttribute(SPHERES_ATTRIBUTE) or "[]")


#
# SVMeshingWidget
#


class SVMeshingWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    """Uses ScriptedLoadableModuleWidget base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    FACE_SIZE_COLUMN = 2
    SPHERE_COLUMNS = 5

    def __init__(self, parent=None) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)  # needed for parameter node observation
        self.logic = None
        self._parameterNode = None
        self._parameterNodeGuiTag = None
        self._observedMeshNode = None
        self._observedModelNode = None
        self._observedSegmentationNode = None
        self._updatingTables = False
        self._meshing = False

    def setup(self) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.setup(self)

        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SVMeshing.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)
        uiWidget.setMRMLScene(slicer.mrmlScene)

        self.logic = SVMeshingLogic()

        for table in (self.ui.faceSizeTableWidget, self.ui.sphereTableWidget):
            table.horizontalHeader().setSectionResizeMode(qt.QHeaderView.Stretch)

        segmentsTable = self.ui.segmentsTableView
        segmentsTable.selectionMode = qt.QAbstractItemView.ExtendedSelection
        segmentsTable.readOnly = True
        for column in ("visibilityColumnVisible", "opacityColumnVisible", "statusColumnVisible", "layerColumnVisible"):
            if hasattr(segmentsTable, column):
                setattr(segmentsTable, column, False)
        segmentsTable.connect("selectionChanged(QItemSelection,QItemSelection)", self._onSegmentSelectionChanged)

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        self.ui.meshTypeComboBox.connect("currentIndexChanged(int)", self.onMeshTypeChanged)
        self.ui.createMeshPushButton.connect("clicked(bool)", self.onCreateMesh)
        self.ui.createModelPushButton.connect("clicked(bool)", self.onCreateModelFromSegment)
        self.ui.estimateEdgeSizePushButton.connect("clicked(bool)", self.onEstimateEdgeSize)
        self.ui.boundaryLayerGroupBox.connect("toggled(bool)", self.onBoundaryLayerToggled)
        self.ui.addSpherePushButton.connect("clicked(bool)", self.onAddSphere)
        self.ui.removeSpherePushButton.connect("clicked(bool)", self.onRemoveSphere)
        self.ui.sphereTableWidget.connect("cellChanged(int,int)", self.onSphereCellChanged)
        self.ui.sphereTableWidget.itemSelectionChanged.connect(self._updateSphereDisplay)

        self.initializeParameterNode()

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self.removeObservers()

    def enter(self) -> None:
        """Called each time the user opens this module."""
        self.initializeParameterNode()

    def exit(self) -> None:
        """Called each time the user opens a different module."""
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self.logic.hide_spheres()

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
        # A mesh finishing after the close would be stored in the new scene.
        if self._meshing:
            self.logic.cancel_meshing()
            slicer.util.warningDisplay(_("Meshing was cancelled because the scene was closed."), windowTitle=_("Meshing cancelled"))
        self.setParameterNode(None)

    def onSceneEndClose(self, caller, event) -> None:
        """Called just after the scene is closed."""
        if self.parent.isEntered:
            self.initializeParameterNode()

    def initializeParameterNode(self) -> None:
        """Ensure parameter node exists and observed, and the model selector follows SVHome's
        active project."""
        self.setParameterNode(self.logic.getParameterNode())

        svHomeParameterNode = slicer.util.getModuleLogic("SVHome").getParameterNode()
        self.removeObservers(self.onSVHomeParameterNodeModified)
        self.addObserver(svHomeParameterNode, vtk.vtkCommand.ModifiedEvent, self.onSVHomeParameterNodeModified)
        self.onSVHomeParameterNodeModified()

    def setParameterNode(self, inputParameterNode: SVMeshingParameterNode | None) -> None:
        """Set and observe parameter node."""
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            if self.hasObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified):
                self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self._parameterNode = inputParameterNode
        if self._parameterNode:
            self._parameterNodeGuiTag = self._parameterNode.connectGui(self.ui)
            self.addObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self._onParameterNodeModified()

    def onSVHomeParameterNodeModified(self, caller=None, event=None) -> None:
        """Limits the model and mesh selectors to the active project's models and meshes, selecting
        the first model as input if none is and no mesh is selected."""
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectID = shNode.GetItemAttribute(projectItemID, "SVProjectID") if projectItemID else ""
        comboBox = self.ui.inputModelSelector
        comboBox.addAttribute("vtkMRMLModelNode", "SVModeling", projectID)
        self.ui.meshSelector.addAttribute("vtkMRMLModelNode", MESH_ATTRIBUTE, projectID)
        p = self._parameterNode
        if p and p.mesh is None and comboBox.currentNode() is None and comboBox.nodeCount():
            p.inputModel = comboBox.nodeFromIndex(0)

    def _meshType(self) -> str:
        """The selected mesh type. One no longer offered, such as SegmentMesher's Cleaver in a
        saved scene, is SimVascular: TetGen."""
        meshType = self._parameterNode.meshType if self._parameterNode else MESH_TYPE_SV_TETGEN
        return meshType if meshType in MESH_TYPES else MESH_TYPE_SV_TETGEN

    def _selectedSegmentIDs(self) -> list[str]:
        if self._observedSegmentationNode is None:
            return []
        return list(self.ui.segmentsTableView.selectedSegmentIDs())

    def onMeshTypeChanged(self, index: int) -> None:
        if self._parameterNode and 0 <= index < len(MESH_TYPES):
            self._parameterNode.meshType = MESH_TYPES[index]
            # Expanded for SegmentMesher, whose input it is
            self.ui.segmentationCollapsibleGroupBox.collapsed = MESH_TYPES[index] == MESH_TYPE_SV_TETGEN

    def _onParameterNodeModified(self, caller=None, event=None) -> None:
        """Updates what the parameter node does not drive directly: the settings of a newly
        selected mesh, the mesh type's sections, the boundary layer group box, the tables of the
        selected model, and the buttons."""
        p = self._parameterNode
        meshNode = p.mesh if p else None
        if meshNode is not self._observedMeshNode:
            self._observedMeshNode = meshNode
            if meshNode is not None:
                self._loadMeshSettings(meshNode)
        meshType = self._meshType()

        meshTypeIndex = MESH_TYPES.index(meshType) if meshType in MESH_TYPES else 0
        if self.ui.meshTypeComboBox.currentIndex != meshTypeIndex:
            # Expanded for SegmentMesher, whose input it is
            self.ui.segmentationCollapsibleGroupBox.collapsed = meshType == MESH_TYPE_SV_TETGEN
        wasBlocked = self.ui.meshTypeComboBox.blockSignals(True)
        self.ui.meshTypeComboBox.currentIndex = meshTypeIndex
        self.ui.meshTypeComboBox.blockSignals(wasBlocked)

        wasBlocked = self.ui.boundaryLayerGroupBox.blockSignals(True)
        self.ui.boundaryLayerGroupBox.checked = bool(p and p.boundaryLayer)
        self.ui.boundaryLayerGroupBox.blockSignals(wasBlocked)

        modelNode = p.inputModel if p else None
        if modelNode is not self._observedModelNode:
            self._onInputModelChanged(modelNode)
            if modelNode is None and meshType == MESH_TYPE_SV_TETGEN:
                self._askToCancelMeshing()
        segmentationNode = p.inputSegmentation if p else None
        if segmentationNode is not self._observedSegmentationNode:
            self._observedSegmentationNode = segmentationNode
            self.ui.segmentsTableView.setSegmentationNode(segmentationNode)
            if segmentationNode is None and meshType != MESH_TYPE_SV_TETGEN:
                self._askToCancelMeshing()

        self._updateMeshTypeSections()
        self._updateButtons()
        self._updateSphereDisplay()

    def _askToCancelMeshing(self) -> None:
        """Asks to cancel meshing whose input was deleted."""
        # The input selectors are disabled while meshing, so an input cleared then was deleted.
        # Without a parameter node, the scene is closing, which cancels meshing itself.
        if self._meshing and self._parameterNode and slicer.util.confirmYesNoDisplay(
            _("The input being meshed was deleted. Cancel meshing?"), windowTitle=_("Input deleted")
        ):
            self.logic.cancel_meshing()

    def _updateMeshTypeSections(self) -> None:
        """Shows the inputs and options of the selected mesh type."""
        meshType = self._meshType()
        svTetGen = meshType == MESH_TYPE_SV_TETGEN
        segmentMesher = not svTetGen

        for widget in (self.ui.inputModelLabel, self.ui.inputModelSelector):
            widget.visible = svTetGen
        self.ui.segmentationCollapsibleGroupBox.title = (
            _("Create new input model from 3D segmentation") if svTetGen else _("Create input mesh from 3D segmentation")
        )
        for widget in (self.ui.faceAngleLabel, self.ui.faceAngleSpinBox, self.ui.createModelPushButton):
            widget.visible = svTetGen
        for widget in (
            self.ui.meshingOptionsCollapsibleButton,
            self.ui.localSizeCollapsibleButton,
            self.ui.regionalRefinementCollapsibleButton,
            self.ui.advancedFlagsCollapsibleButton,
        ):
            widget.visible = svTetGen

        available = segment_mesher_available()
        self.ui.segmentMesherCollapsibleButton.visible = segmentMesher
        self.ui.segmentMesherUnavailableLabel.visible = not available
        self.ui.segmentMesherTetGenGroupBox.visible = available
        p = self._parameterNode
        if p and p.globalEdgeSize > 0:
            self.ui.smTetGenVolumeLabel.text = _("Max tetrahedron volume (-a): {volume:.4g}").format(
                volume=regular_tetrahedron_volume(p.globalEdgeSize)
            )
        else:
            self.ui.smTetGenVolumeLabel.text = _("Set the global max edge size to limit the tetrahedron volume (-a).")

    def _updateButtons(self) -> None:
        """Enables Create mesh, Create model and Estimate when their inputs are set, explaining in
        Create mesh's tooltip what is missing."""
        p = self._parameterNode
        meshType = self._meshType()
        segmentIDs = self._selectedSegmentIDs()

        reason = None
        if p is None:
            reason = _("No parameter node")
        elif meshType == MESH_TYPE_SV_TETGEN:
            if not p.inputModel:
                reason = _("Select a model to mesh")
            elif not p.globalEdgeSize > 0:
                reason = _("Set the global max edge size")
            elif not (p.surfaceMeshing or p.volumeMeshing):
                reason = _("Turn on surface or volume meshing")
        else:
            if not segment_mesher_available():
                reason = _("Install the SegmentMesher extension")
            elif not p.inputSegmentation or not segmentIDs:
                reason = _("Select a segmentation and the segments to mesh")
            elif not p.globalEdgeSize > 0:
                reason = _("Set the global max edge size")
        # While meshing, the button cancels it.
        self.ui.createMeshPushButton.enabled = self._meshing or reason is None
        self.ui.createMeshPushButton.toolTip = reason or _("Create the mesh")
        self.ui.meshNameLineEdit.enabled = bool(p and p.mesh is None)

        self.ui.createModelPushButton.enabled = len(segmentIDs) == 1
        if meshType == MESH_TYPE_SV_TETGEN:
            self.ui.estimateEdgeSizePushButton.enabled = bool(p and p.inputModel)
        else:
            self.ui.estimateEdgeSizePushButton.enabled = bool(segmentIDs)

    def _onSegmentSelectionChanged(self, *args) -> None:
        self._updateButtons()

    def _loadMeshSettings(self, meshNode) -> None:
        """Sets the panel to the mesh type, input and options meshNode was made with. A mesh's
        local edge sizes and spheres are written to its model, where the tables edit them. A mesh
        saved without an edge size, such as a legacy one, gets its model's estimate."""
        p = self._parameterNode
        meshType, options = self.logic.get_mesh_options(meshNode)
        sourceNode = meshNode.GetNodeReference("SVMeshingSource")
        if meshType in MESH_TYPES:
            p.meshType = meshType
        if isinstance(sourceNode, vtkMRMLModelNode):
            p.inputModel = sourceNode
        elif isinstance(sourceNode, vtkMRMLSegmentationNode):
            p.inputSegmentation = sourceNode
        p.meshName = self.logic.mesh_name(meshNode)

        if options is not None and options.global_edge_size > 0:
            self._setGlobalEdgeSize(options.global_edge_size, _("Saved with the mesh {name}").format(name=p.meshName))
        elif isinstance(sourceNode, vtkMRMLModelNode):
            self._setGlobalEdgeSize(
                self.logic.estimate_edge_size(sourceNode), _("Estimated from the model {name}").format(name=sourceNode.GetName())
            )

        if isinstance(options, TetGenMeshingOptions):
            p.surfaceMeshing = options.surface_meshing
            p.volumeMeshing = options.volume_meshing
            p.fastMeshing = options.fast_meshing
            p.allowMultipleRegions = options.allow_multiple_regions
            p.radiusMeshing = options.radius_meshing
            p.radiusMeshingScale = options.radius_meshing_scale
            p.boundaryLayer = options.boundary_layer
            p.boundaryLayerCount = options.boundary_layer_count
            p.boundaryLayerEdgeSizeFraction = options.boundary_layer_edge_size_fraction
            p.boundaryLayerDecreasingRatio = options.boundary_layer_decreasing_ratio
            p.boundaryLayerInside = options.boundary_layer_inside
            p.boundaryLayerConstantThickness = options.boundary_layer_constant_thickness
            p.optimizationLevel = options.optimization_level
            p.qualityRatio = options.quality_ratio
            p.minDihedralAngle = options.min_dihedral_angle
            p.noBisect = options.no_bisect
            p.noMerge = options.no_merge
            p.sphereRefinement = bool(options.spheres)
            if isinstance(sourceNode, vtkMRMLModelNode):
                sourceNode.SetAttribute(LOCAL_EDGE_SIZES_ATTRIBUTE, json.dumps(options.local_edge_sizes))
                if options.spheres:
                    spheres = [[*center, radius, size] for center, radius, size in options.spheres]
                    sourceNode.SetAttribute(SPHERES_ATTRIBUTE, json.dumps(spheres))
                self._populateFaceSizeTable()
                self._populateSphereTable()
        elif isinstance(options, SegmentMesherOptions):
            p.smTetGenRatio = options.tetgen_ratio
            p.smTetGenAngle = options.tetgen_angle
            p.smTetGenAdditional = options.tetgen_additional

    def _onInputModelChanged(self, modelNode) -> None:
        """Fills in the tables, the name of a new mesh and the estimated edge size for a newly
        selected model. A selected mesh's own edge size is set after this (see _loadMeshSettings)."""
        self._observedModelNode = modelNode
        self._populateFaceSizeTable()
        self._populateSphereTable()
        self.ui.meshInfoLabel.text = ""
        if modelNode is None or self._parameterNode is None:
            return
        if self._parameterNode.mesh is None:
            self._parameterNode.meshName = modelNode.GetName()
        self._setGlobalEdgeSize(
            self.logic.estimate_edge_size(modelNode), _("Estimated from the model {name}").format(name=modelNode.GetName())
        )

    def _setGlobalEdgeSize(self, size: float, source: str) -> None:
        """Sets the global max edge size, noting in its tooltip where the value came from."""
        self._parameterNode.globalEdgeSize = size
        self.ui.globalEdgeSizeSpinBox.toolTip = (
            _("The largest edge length of the mesh, in the model's units (mm).") + "\n" + f"{source}: {size:.4g}"
        )

    def onBoundaryLayerToggled(self, checked: bool) -> None:
        if self._parameterNode:
            self._parameterNode.boundaryLayer = checked

    def onEstimateEdgeSize(self) -> None:
        p = self._parameterNode
        if self._meshType() == MESH_TYPE_SV_TETGEN:
            if p.inputModel:
                self._setGlobalEdgeSize(
                    self.logic.estimate_edge_size(p.inputModel), _("Estimated from the model {name}").format(name=p.inputModel.GetName())
                )
        elif p.inputSegmentation:
            self._setGlobalEdgeSize(
                self.logic.estimate_segment_edge_size(p.inputSegmentation, self._selectedSegmentIDs()),
                _("Estimated from the selected segments"),
            )

    def onCreateModelFromSegment(self) -> None:
        """Creates an SVModeling model from the selected segment and selects it as the input."""
        p = self._parameterNode
        segmentIDs = self._selectedSegmentIDs()
        with slicer.util.tryWithErrorDisplay(_("Failed to create a model from the segment."), waitCursor=True):
            modelNode = self.logic.create_model_from_segment(p.inputSegmentation, segmentIDs[0], p.faceFeatureAngle)
            p.inputModel = modelNode
            faces = getModelFaceSettings(modelNode)
            self.ui.meshInfoLabel.text = _("Created model {name} with {walls} wall and {caps} cap faces.").format(
                name=modelNode.GetName(),
                walls=sum(face["type"] == "wall" for face in faces.values()),
                caps=sum(face["type"] == "cap" for face in faces.values()),
            )

    #
    # Local size table
    #

    def _populateFaceSizeTable(self) -> None:
        """Lists the selected model's faces with a spin box for each face's max edge size."""
        table = self.ui.faceSizeTableWidget
        table.setRowCount(0)
        modelNode = self._observedModelNode
        if modelNode is None:
            return
        localSizes = get_local_edge_sizes(modelNode)
        faces = getModelFaceSettings(modelNode)
        table.setRowCount(len(faces))
        for row, (faceID, face) in enumerate(sorted(faces.items())):
            table.setItem(row, 0, qt.QTableWidgetItem(face["name"] or str(faceID)))
            table.setItem(row, 1, qt.QTableWidgetItem(face["type"]))
            spinBox = qt.QDoubleSpinBox()
            spinBox.decimals = 4
            spinBox.maximum = 1.0e5
            spinBox.singleStep = 0.01
            spinBox.specialValueText = _("global")
            spinBox.value = localSizes.get(faceID, 0.0)
            spinBox.connect("valueChanged(double)", lambda value, faceID=faceID: self.onFaceSizeChanged(faceID, value))
            table.setCellWidget(row, self.FACE_SIZE_COLUMN, spinBox)

    def onFaceSizeChanged(self, faceID: int, size: float) -> None:
        modelNode = self._observedModelNode
        localSizes = get_local_edge_sizes(modelNode)
        if size > 0:
            localSizes[faceID] = size
        else:
            localSizes.pop(faceID, None)
        modelNode.SetAttribute(LOCAL_EDGE_SIZES_ATTRIBUTE, json.dumps(localSizes))

    #
    # Sphere table
    #

    def _populateSphereTable(self) -> None:
        table = self.ui.sphereTableWidget
        self._updatingTables = True
        table.setRowCount(0)
        spheres = get_spheres(self._observedModelNode) if self._observedModelNode else []
        table.setRowCount(len(spheres))
        for row, sphere in enumerate(spheres):
            for column, value in enumerate(sphere):
                table.setItem(row, column, qt.QTableWidgetItem(f"{value:g}"))
        self._updatingTables = False
        self.ui.addSpherePushButton.enabled = self._observedModelNode is not None
        self.ui.removeSpherePushButton.enabled = len(spheres) > 0
        self._updateSphereDisplay()

    def _saveSphereTable(self) -> None:
        """Stores the sphere table on the model, skipping rows that are not all numbers."""
        table = self.ui.sphereTableWidget
        spheres = []
        for row in range(table.rowCount):
            try:
                spheres.append([float(table.item(row, column).text()) for column in range(self.SPHERE_COLUMNS)])
            except (AttributeError, ValueError):
                logging.warning(f"Refinement sphere {row + 1} is not all numbers and is ignored")
        self._observedModelNode.SetAttribute(SPHERES_ATTRIBUTE, json.dumps(spheres))

    def onAddSphere(self) -> None:
        """Adds a sphere at the model's center, a tenth of its size across, refined to half the
        global edge size."""
        modelNode = self._observedModelNode
        bounds = [0.0] * 6
        modelNode.GetRASBounds(bounds)
        center = [(bounds[2 * i] + bounds[2 * i + 1]) / 2 for i in range(3)]
        diagonal = math.dist(bounds[0::2], bounds[1::2])
        edgeSize = self._parameterNode.globalEdgeSize / 2 if self._parameterNode.globalEdgeSize > 0 else diagonal / 100
        spheres = get_spheres(modelNode) + [[*center, diagonal / 10, edgeSize]]
        modelNode.SetAttribute(SPHERES_ATTRIBUTE, json.dumps(spheres))
        self._parameterNode.sphereRefinement = True
        self._populateSphereTable()
        self.ui.sphereTableWidget.selectRow(len(spheres) - 1)

    def onRemoveSphere(self) -> None:
        rows = sorted({index.row() for index in self.ui.sphereTableWidget.selectedIndexes()}, reverse=True)
        if not rows:
            rows = [self.ui.sphereTableWidget.rowCount - 1]
        spheres = get_spheres(self._observedModelNode)
        for row in rows:
            if 0 <= row < len(spheres):
                del spheres[row]
        self._observedModelNode.SetAttribute(SPHERES_ATTRIBUTE, json.dumps(spheres))
        self._populateSphereTable()

    def onSphereCellChanged(self, row: int, column: int) -> None:
        if not self._updatingTables and self._observedModelNode:
            self._saveSphereTable()
            self._updateSphereDisplay()

    def _selectedSphere(self) -> tuple[list[list[float]], int | None]:
        """The model's spheres, and the selected row of the sphere table or None."""
        spheres = get_spheres(self._observedModelNode) if self._observedModelNode else []
        rows = self.ui.sphereTableWidget.selectionModel().selectedRows()
        # A row that is not all numbers is not stored, so it has no sphere.
        row = rows[0].row() if rows and rows[0].row() < len(spheres) else None
        return spheres, row

    def _updateSphereDisplay(self) -> None:
        """Shows the model's refinement spheres, and the box editing the selected one, while
        Sphere refinement is on."""
        p = self._parameterNode
        if not (p and p.sphereRefinement and self._meshType() == MESH_TYPE_SV_TETGEN and self._observedModelNode):
            self.logic.hide_spheres()
            return
        spheres, row = self._selectedSphere()
        self.logic.show_spheres(spheres)
        boxNode = self.logic.show_sphere_box(spheres[row] if row is not None else None)
        if not self.hasObserver(boxNode, vtk.vtkCommand.ModifiedEvent, self._onSphereBoxModified):
            self.addObserver(boxNode, vtk.vtkCommand.ModifiedEvent, self._onSphereBoxModified)

    def _onSphereBoxModified(self, caller=None, event=None) -> None:
        """Writes the sphere of the moved or scaled box into the selected row and redraws the
        spheres, leaving the box where the user put it."""
        spheres, row = self._selectedSphere()
        if row is None:
            return
        center, radius = self.logic.fit_sphere_to_box(spheres[row][3])
        # Blocked so that cellChanged does not move the box.
        table = self.ui.sphereTableWidget
        wasBlocked = table.blockSignals(True)
        for column, value in enumerate([*center, radius]):
            table.item(row, column).setText(f"{value:g}")
        table.blockSignals(wasBlocked)
        self._saveSphereTable()
        self.logic.show_spheres(get_spheres(self._observedModelNode))

    #
    # Meshing
    #

    def meshing_options(self) -> TetGenMeshingOptions:
        """The panel's SimVascular: TetGen settings for the selected model, as generate_mesh
        takes them."""
        p = self._parameterNode
        modelNode = p.inputModel
        return TetGenMeshingOptions(
            global_edge_size=p.globalEdgeSize,
            surface_meshing=p.surfaceMeshing,
            volume_meshing=p.volumeMeshing,
            fast_meshing=p.fastMeshing,
            allow_multiple_regions=p.allowMultipleRegions,
            radius_meshing=p.radiusMeshing,
            radius_meshing_scale=p.radiusMeshingScale,
            boundary_layer=p.boundaryLayer,
            boundary_layer_count=p.boundaryLayerCount,
            boundary_layer_edge_size_fraction=p.boundaryLayerEdgeSizeFraction,
            boundary_layer_decreasing_ratio=p.boundaryLayerDecreasingRatio,
            boundary_layer_inside=p.boundaryLayerInside,
            boundary_layer_constant_thickness=p.boundaryLayerConstantThickness,
            optimization_level=p.optimizationLevel,
            quality_ratio=p.qualityRatio,
            min_dihedral_angle=p.minDihedralAngle,
            no_bisect=p.noBisect,
            no_merge=p.noMerge,
            local_edge_sizes=get_local_edge_sizes(modelNode),
            spheres=[(tuple(s[:3]), s[3], s[4]) for s in get_spheres(modelNode)] if p.sphereRefinement else [],
        )

    def segment_mesher_options(self) -> SegmentMesherOptions:
        """The panel's SegmentMesher settings."""
        p = self._parameterNode
        return SegmentMesherOptions(
            global_edge_size=p.globalEdgeSize,
            tetgen_ratio=p.smTetGenRatio,
            tetgen_angle=p.smTetGenAngle,
            tetgen_additional=p.smTetGenAdditional,
        )

    def onCreateMesh(self) -> None:
        """Meshes the selected model or segments into the project's Meshes folder, or cancels the
        meshing under way."""
        if self._meshing:
            self.logic.cancel_meshing()
            return
        p = self._parameterNode
        meshType = self._meshType()
        inputNode = p.inputModel if meshType == MESH_TYPE_SV_TETGEN else p.inputSegmentation
        newMeshName = p.meshName or inputNode.GetName()
        if p.mesh is None and self.logic.find_mesh(newMeshName) is not None:
            if not slicer.util.confirmOkCancelDisplay(
                _("A mesh named {name} already exists. Replace it?").format(name=newMeshName), windowTitle=_("Mesh exists")
            ):
                return

        def showLog(line: str) -> None:
            # appendPlainText scrolls to the new line.
            self.ui.meshLogTextEdit.appendPlainText(line)
            slicer.util.showStatusMessage(line)

        # Slicer stays responsive while meshing: keep the inputs from changing, and make the button cancel.
        sections = (
            self.ui.inputsCollapsibleButton,
            self.ui.segmentMesherCollapsibleButton,
            self.ui.meshingOptionsCollapsibleButton,
            self.ui.localSizeCollapsibleButton,
            self.ui.regionalRefinementCollapsibleButton,
            self.ui.advancedFlagsCollapsibleButton,
        )
        for section in sections:
            section.enabled = False
        self.ui.createMeshPushButton.text = _("Cancel")
        self._meshing = True
        self.ui.meshInfoLabel.text = _("Meshing...")
        self.ui.meshLogTextEdit.clear()
        slicer.app.processEvents()
        succeeded = False
        cancelled = False
        with slicer.util.tryWithErrorDisplay(_("Failed to create the mesh.")):
            startTime = time.time()
            try:
                if meshType == MESH_TYPE_SV_TETGEN:
                    meshName = p.meshName or p.inputModel.GetName()
                    surfaceNode, volumeNode = self.logic.create_mesh(p.inputModel, self.meshing_options(), meshName, showLog)
                else:
                    segmentIDs = self._selectedSegmentIDs()
                    meshName = p.meshName or p.inputSegmentation.GetName()
                    surfaceNode, volumeNode = self.logic.create_mesh_with_segment_mesher(
                        p.inputSegmentation, segmentIDs, self.segment_mesher_options(), meshName, showLog
                    )
            except Exception:
                # A cancelled mesher stops with an error, which is not one to show.
                if not self.logic.meshingCancelled:
                    raise
                cancelled = True
            else:
                p.mesh = surfaceNode
                self.ui.meshInfoLabel.text = self.logic.mesh_summary(surfaceNode, volumeNode, time.time() - startTime)
                succeeded = True
        self._meshing = False
        self.ui.createMeshPushButton.text = _("Create mesh")
        for section in sections:
            section.enabled = True
        self._updateButtons()
        if not succeeded:
            self.ui.meshInfoLabel.text = _("Meshing cancelled.") if cancelled else ""
        slicer.util.showStatusMessage(self.ui.meshInfoLabel.text, 3000)


#
# SVMeshingLogic
#


class SVMeshingLogic(ScriptedLoadableModuleLogic):
    """Meshes SVModeling models with TetGen through SimVascular's sv.meshing Python API, and
    segmentations with the SegmentMesher extension.
    Uses ScriptedLoadableModuleLogic base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self) -> None:
        ScriptedLoadableModuleLogic.__init__(self)
        # The TetGen process generate_mesh is running, for cancel_meshing to stop.
        self._meshingProcess = None
        # Whether cancel_meshing stopped the current or last meshing.
        self.meshingCancelled = False
        # Helper nodes showing the refinement spheres, added the first time, not saved with the scene.
        self.sphereBoxNode = None
        self.spheresModelNode = None

    def getParameterNode(self):
        return SVMeshingParameterNode(super().getParameterNode())

    #
    # Refinement spheres
    #

    def show_spheres(self, spheres: list[list[float]]) -> None:
        """Draws spheres, each [r, a, s, radius, max edge size], as a translucent model."""
        if self.spheresModelNode is None or not slicer.mrmlScene.IsNodePresent(self.spheresModelNode):
            self.spheresModelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "Refinement spheres")
            self.spheresModelNode.SetSaveWithScene(False)
            self.spheresModelNode.SetHideFromEditors(True)
            self.spheresModelNode.CreateDefaultDisplayNodes()
            self.spheresModelNode.GetDisplayNode().SetOpacity(0.3)
            self.spheresModelNode.GetDisplayNode().SetColor(1.0, 0.8, 0.2)
        append = vtk.vtkAppendPolyData()
        for r, a, s, radius, _size in spheres:
            source = vtk.vtkSphereSource()
            source.SetCenter(r, a, s)
            source.SetRadius(radius)
            source.SetThetaResolution(32)
            source.SetPhiResolution(16)
            append.AddInputConnection(source.GetOutputPort())
        polyData = vtk.vtkPolyData()
        if spheres:
            append.Update()
            polyData.DeepCopy(append.GetOutput())
        self.spheresModelNode.SetAndObservePolyData(polyData)
        self.spheresModelNode.GetDisplayNode().SetVisibility(True)

    def show_sphere_box(self, sphere: list[float] | None):
        """Places a box on sphere, [r, a, s, radius, max edge size], for the user to move and scale
        it, or hides the box when sphere is None. Returns the box (vtkMRMLMarkupsROINode)."""
        if self.sphereBoxNode is None or not slicer.mrmlScene.IsNodePresent(self.sphereBoxNode):
            self.sphereBoxNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsROINode", "Refinement sphere box")
            self.sphereBoxNode.SetSaveWithScene(False)
            self.sphereBoxNode.SetHideFromEditors(True)
            self.sphereBoxNode.CreateDefaultDisplayNodes()
            self.sphereBoxNode.GetDisplayNode().SetHandlesInteractive(True)
            self.sphereBoxNode.GetDisplayNode().SetRotationHandleVisibility(False)
            # Faint, so that the sphere inside it shows.
            self.sphereBoxNode.GetDisplayNode().SetFillOpacity(0.1)
        boxDisplayNode = self.sphereBoxNode.GetDisplayNode()
        if sphere is None:
            boxDisplayNode.SetVisibility(False)
        else:
            r, a, s, radius, _size = sphere
            self.sphereBoxNode.SetCenter(r, a, s)
            self.sphereBoxNode.SetSize(2 * radius, 2 * radius, 2 * radius)
            boxDisplayNode.SetVisibility(True)
        return self.sphereBoxNode

    def hide_spheres(self) -> None:
        for node in (self.spheresModelNode, self.sphereBoxNode):
            if node is not None and slicer.mrmlScene.IsNodePresent(node):
                node.GetDisplayNode().SetVisibility(False)

    def fit_sphere_to_box(self, previousRadius: float) -> tuple[list[float], float]:
        """Returns the center and radius of the sphere the box encloses. Slicer's scale handles
        resize one side at a time, so the side furthest from the previous diameter is the new
        one, and the box is made a cube of that side."""
        size = self.sphereBoxNode.GetSize()
        side = max(size, key=lambda length: abs(length - 2 * previousRadius))
        if any(length != side for length in size):
            self.sphereBoxNode.SetSize(side, side, side)
        center = [0.0] * 3
        self.sphereBoxNode.GetCenter(center)
        return center, side / 2

    @staticmethod
    def estimate_edge_size(modelNode) -> float:
        """A starting global max edge size for modelNode: the equivalent radius, sqrt(area / pi),
        of its smallest cap divided by 2.5, or 2% of its bounding box diagonal if it has no faces
        typed cap."""
        surface = modelNode.GetPolyData()
        faceTypes = json.loads(modelNode.GetAttribute("SVModeling.FaceTypes") or "{}")
        capIDs = [int(faceID) for faceID, faceType in faceTypes.items() if faceType == "cap"]
        faceIDArray = surface.GetCellData().GetArray("ModelFaceID") if surface else None
        if capIDs and faceIDArray is not None:
            sizes = vtk.vtkCellSizeFilter()
            sizes.SetInputData(surface)
            sizes.ComputeAreaOn()
            sizes.Update()
            areas = vtk_to_numpy(sizes.GetOutput().GetCellData().GetArray("Area"))
            faceIDs = vtk_to_numpy(faceIDArray)
            capAreas = [areas[faceIDs == capID].sum() for capID in capIDs]
            capAreas = [area for area in capAreas if area > 0]
            if capAreas:
                return round(math.sqrt(min(capAreas) / math.pi) / 2.5, 4)
        bounds = [0.0] * 6
        modelNode.GetRASBounds(bounds)
        return round(math.dist(bounds[0::2], bounds[1::2]) / 50, 4)

    @staticmethod
    def estimate_segment_edge_size(segmentationNode, segmentIDs: list[str]) -> float:
        """A starting global max edge size for meshing segments: 2% of their bounding box
        diagonal."""
        bounds = np.array([np.inf, -np.inf] * 3)
        segmentBounds = [0.0] * 6
        for segmentID in segmentIDs:
            segmentationNode.GetSegmentation().GetSegment(segmentID).GetBounds(segmentBounds)
            bounds[0::2] = np.minimum(bounds[0::2], segmentBounds[0::2])
            bounds[1::2] = np.maximum(bounds[1::2], segmentBounds[1::2])
        if not np.all(np.isfinite(bounds)):
            return 0.0
        return round(math.dist(bounds[0::2], bounds[1::2]) / 50, 4)

    #
    # Models from segments
    #

    @staticmethod
    def split_faces(surface: vtk.vtkPolyData, featureAngle: float) -> np.ndarray:
        """Labels a closed triangulated surface's cells with face IDs from 1: regions bounded by
        edges sharper than featureAngle, numbered from the largest by area."""
        numberOfCells = surface.GetNumberOfCells()
        labeled = vtk.vtkPolyData()
        labeled.ShallowCopy(surface)
        cellIDs = numpy_to_vtk(np.arange(numberOfCells, dtype=np.int64), deep=True, array_type=vtk.VTK_ID_TYPE)
        cellIDs.SetName("SVMeshingCellID")
        labeled.GetCellData().AddArray(cellIDs)

        # Splitting the points along sharp edges leaves each face a separate connected region.
        normals = vtk.vtkPolyDataNormals()
        normals.SetInputData(labeled)
        normals.SetFeatureAngle(featureAngle)
        normals.SplittingOn()
        normals.ConsistencyOff()
        normals.ComputeCellNormalsOff()
        connectivity = vtk.vtkPolyDataConnectivityFilter()
        connectivity.SetInputConnection(normals.GetOutputPort())
        connectivity.SetExtractionModeToAllRegions()
        connectivity.ColorRegionsOn()
        connectivity.Update()
        output = connectivity.GetOutput()

        # RegionId is point data. The split leaves each face its own points, so a cell's region is
        # that of its first point.
        polys = output.GetPolys()
        firstPointIDs = vtk_to_numpy(polys.GetConnectivityArray())[vtk_to_numpy(polys.GetOffsetsArray())[:-1]]
        pointRegions = vtk_to_numpy(output.GetPointData().GetArray("RegionId"))
        regions = np.empty(numberOfCells, dtype=np.int64)
        regions[vtk_to_numpy(output.GetCellData().GetArray("SVMeshingCellID"))] = pointRegions[firstPointIDs]

        sizes = vtk.vtkCellSizeFilter()
        sizes.SetInputData(surface)
        sizes.ComputeAreaOn()
        sizes.ComputeLengthOff()
        sizes.ComputeVolumeOff()
        sizes.ComputeVertexCountOff()
        sizes.Update()
        areas = vtk_to_numpy(sizes.GetOutput().GetCellData().GetArray("Area"))
        regionAreas = np.bincount(regions, weights=areas)
        faceIDByRegion = np.empty(len(regionAreas), dtype=np.int32)
        faceIDByRegion[np.argsort(-regionAreas, kind="stable")] = np.arange(1, len(regionAreas) + 1)
        return faceIDByRegion[regions]

    def create_model_from_segment(self, segmentationNode, segmentID: str, featureAngle: float = 50.0):
        """Creates an SVModeling model from a segment's closed surface, split into faces at edges
        sharper than featureAngle. The largest face is typed wall and the others cap. The model is
        placed in the active project's Models folder."""
        segmentation = segmentationNode.GetSegmentation()
        segment = segmentation.GetSegment(segmentID)
        if segment is None:
            raise ValueError(_("The segmentation has no segment {segmentID}.").format(segmentID=segmentID))

        closedSurfaceName = slicer.vtkSegmentationConverter.GetSegmentationClosedSurfaceRepresentationName()
        hadClosedSurface = segmentation.ContainsRepresentation(closedSurfaceName)
        segmentationNode.CreateClosedSurfaceRepresentation()
        segmentSurface = vtk.vtkPolyData()
        segmentationNode.GetClosedSurfaceRepresentation(segmentID, segmentSurface)
        if not hadClosedSurface:
            segmentation.RemoveRepresentation(closedSurfaceName)
        if segmentSurface.GetNumberOfCells() == 0:
            raise ValueError(_("The segment {name} is empty.").format(name=segment.GetName()))

        triangulator = vtk.vtkTriangleFilter()
        triangulator.SetInputData(segmentSurface)
        triangulator.PassLinesOff()
        triangulator.PassVertsOff()
        cleaner = vtk.vtkCleanPolyData()
        cleaner.SetInputConnection(triangulator.GetOutputPort())
        cleaner.Update()
        surface = vtk.vtkPolyData()
        surface.DeepCopy(cleaner.GetOutput())
        surface.GetPointData().Initialize()
        surface.GetCellData().Initialize()

        faceIDs = self.split_faces(surface, featureAngle)
        faceIDArray = numpy_to_vtk(faceIDs, deep=True, array_type=vtk.VTK_INT)
        faceIDArray.SetName("ModelFaceID")
        surface.GetCellData().AddArray(faceIDArray)

        modelNode = slicer.modules.models.logic().AddModel(surface)
        modelNode.SetName(slicer.mrmlScene.GenerateUniqueName(segment.GetName()))
        faces = {}
        capNumber = 0
        for faceID in range(1, int(faceIDs.max()) + 1):
            if faceID == 1:
                name, faceType = "wall", "wall"
            else:
                capNumber += 1
                name, faceType = f"cap_{capNumber}", "cap"
            faces[faceID] = {"name": name, "type": faceType, "color": FACE_COLORS[(faceID - 1) % len(FACE_COLORS)]}
        updateFaceColorTable(modelNode, faces)

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        if projectItemID:
            set_model_project(modelNode, projectItemID)
            modelsFolderItemID = shNode.GetItemChildWithName(projectItemID, "Models") or shNode.CreateFolderItem(
                projectItemID, "Models"
            )
            shNode.SetItemParent(shNode.GetItemByDataNode(modelNode), modelsFolderItemID)
        else:
            # Matches the model selectors' filter when no project is active.
            modelNode.SetAttribute("SVModeling", "")
        return modelNode

    #
    # SimVascular: TetGen
    #

    def generate_mesh(
        self, surface: vtk.vtkPolyData, wallFaceIDs: list[int], options: TetGenMeshingOptions, logCallback=None
    ) -> MeshResult:
        """Meshes a closed, triangulated model surface with TetGen.

        surface must have a ModelFaceID cell array labeling its faces. wallFaceIDs are the face IDs
        of its walls, which boundary layer meshing needs.

        TetGen runs in a PythonSlicer process (SVMeshingLib/tetgen_mesh.py), so that Slicer stays
        responsive and cancel_meshing can stop it. Each line it prints is passed to logCallback.
        """
        self.meshingCancelled = False
        if surface is None or surface.GetNumberOfCells() == 0:
            raise ValueError(_("The model has no surface."))
        if surface.GetCellData().GetArray("ModelFaceID") is None:
            raise ValueError(_("The model has no faces. Define its faces in SVModeling first."))
        if options.global_edge_size <= 0:
            raise ValueError(_("The global max edge size must be greater than zero."))
        if not (options.surface_meshing or options.volume_meshing):
            raise ValueError(_("Surface or volume meshing must be on."))
        if not wallFaceIDs:
            raise ValueError(_("TetGen meshing needs at least one face of type wall. Set the face types in SVModeling."))
        if options.boundary_layer and not options.volume_meshing:
            raise ValueError(_("Boundary layer meshing needs volume meshing."))

        triangulator = vtk.vtkTriangleFilter()
        triangulator.SetInputData(surface)
        triangulator.PassLinesOff()
        triangulator.PassVertsOff()
        triangulator.Update()

        folder = Path(tempfile.mkdtemp(dir=slicer.app.temporaryPath))
        try:
            writer = vtk.vtkXMLPolyDataWriter()
            writer.SetFileName(str(folder / "model.vtp"))
            writer.SetInputData(triangulator.GetOutput())
            writer.Write()
            (folder / "options.json").write_text(json.dumps({**asdict(options), "wall_face_ids": list(wallFaceIDs)}))

            process = qt.QProcess()
            environment = qt.QProcessEnvironment.systemEnvironment()
            # sv is on a path Slicer adds to sys.path at startup, which a new process would not have.
            environment.insert("PYTHONPATH", os.pathsep.join(sys.path))
            process.setProcessEnvironment(environment)
            process.setProcessChannelMode(qt.QProcess.MergedChannels)
            script = Path(__file__).parent / "SVMeshingLib" / "tetgen_mesh.py"
            process.start(shutil.which("PythonSlicer"), ["-u", str(script), str(folder)])
            if not process.waitForStarted():
                raise RuntimeError(_("TetGen could not be started: {error}").format(error=process.errorString()))
            self._meshingProcess = process

            # Wait in short steps, processing events between them, so that Slicer stays responsive
            # while TetGen is silent. Lines left when it exits are read on the last pass.
            output = []
            while True:
                running = process.state() != qt.QProcess.NotRunning
                if running:
                    process.waitForReadyRead(100)
                while process.canReadLine() or (not running and process.bytesAvailable()):
                    data = process.readLine().data()
                    line = (data.decode(errors="replace") if isinstance(data, bytes) else str(data)).rstrip()
                    if line:
                        output.append(line)
                        logging.info(line)
                        if logCallback:
                            logCallback(line)
                slicer.app.processEvents()
                if not running:
                    break
            if process.exitStatus() != qt.QProcess.NormalExit or process.exitCode() != 0:
                raise RuntimeError(_("TetGen stopped before finishing.") + "\n" + "\n".join(output[-5:]))

            surfaceReader = vtk.vtkXMLPolyDataReader()
            surfaceReader.SetFileName(str(folder / "surface.vtp"))
            surfaceReader.Update()
            meshSurface = surfaceReader.GetOutput()
            if meshSurface.GetNumberOfCells() == 0:
                raise RuntimeError(_("TetGen returned an empty surface mesh."))
            meshVolume = None
            if options.volume_meshing:
                volumeReader = vtk.vtkXMLUnstructuredGridReader()
                volumeReader.SetFileName(str(folder / "volume.vtu"))
                volumeReader.Update()
                meshVolume = volumeReader.GetOutput()
                if meshVolume.GetNumberOfCells() == 0:
                    raise RuntimeError(_("TetGen returned an empty volume mesh."))
        finally:
            self._meshingProcess = None
            shutil.rmtree(folder, ignore_errors=True)
        return MeshResult(meshSurface, meshVolume)

    def cancel_meshing(self) -> None:
        """Stops the mesh being created by generate_mesh or create_mesh_with_segment_mesher."""
        self.meshingCancelled = True
        if self._meshingProcess is not None:
            self._meshingProcess.kill()
        if segment_mesher_available():
            # SegmentMesher stops its TetGen when this is set, and clears it when it starts.
            slicer.util.getModuleLogic("SegmentMesher").abortRequested = True

    def create_mesh(self, modelNode, options: TetGenMeshingOptions, meshName: str, logCallback=None) -> tuple:
        """Meshes modelNode with SimVascular: TetGen and stores the result as the mesh meshName
        (see _store_mesh) in the project active when meshing started, its surface colored by the
        model's faces. logCallback is passed to generate_mesh. Returns (surface node, volume node
        or None)."""
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        faces = getModelFaceSettings(modelNode)
        wallFaceIDs = [faceID for faceID, face in faces.items() if face["type"] == "wall"]
        result = self.generate_mesh(modelNode.GetPolyData(), wallFaceIDs, options, logCallback)
        surfaceNode, volumeNode = self._store_mesh(
            meshName, projectItemID, result, json.dumps(asdict(options)), modelNode, MESH_TYPE_SV_TETGEN
        )
        if faces:
            updateFaceColorTable(surfaceNode, faces)
        return surfaceNode, volumeNode

    #
    # SegmentMesher
    #

    def create_mesh_with_segment_mesher(
        self, segmentationNode, segmentIDs: list[str], options: SegmentMesherOptions, meshName: str, logCallback=None
    ) -> tuple:
        """Meshes segments of segmentationNode with the SegmentMesher extension's TetGen, and
        stores the result as the mesh meshName (see _store_mesh) in the project active when
        meshing started, with the volume mesh's outer surface as its surface. Each line
        SegmentMesher logs is passed to logCallback. Returns (surface node, volume node)."""
        self.meshingCancelled = False
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        if not segment_mesher_available():
            raise RuntimeError(_("The SegmentMesher extension is not installed."))
        if not segmentIDs:
            raise ValueError(_("Select the segments to mesh."))
        if options.global_edge_size <= 0:
            raise ValueError(_("The global max edge size must be greater than zero."))

        segmentMesherLogic = slicer.util.getModuleLogic("SegmentMesher")
        outputNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", slicer.mrmlScene.GenerateUniqueName("SegmentMesher output"))
        meshedSegmentationNode = segmentationNode
        closedSurfaceName = slicer.vtkSegmentationConverter.GetSegmentationClosedSurfaceRepresentationName()
        if source_representation_name(segmentationNode) == closedSurfaceName:
            # SegmentMesher's TetGen removes the closed surface representation when done, which
            # would delete the segments when it is their source. Mesh a copy of them instead.
            meshedSegmentationNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "SVMeshing segments")
            meshedSegmentationNode.HideFromEditorsOn()
            meshedSegmentation = meshedSegmentationNode.GetSegmentation()
            set_source_representation_name(meshedSegmentationNode, closedSurfaceName)
            for segmentID in segmentIDs:
                meshedSegmentation.CopySegmentFromSegmentation(segmentationNode.GetSegmentation(), segmentID)
        # Have SegmentMesher pass on TetGen's output as it runs, for this run only.
        savedLogSettings = (segmentMesherLogic.logCallback, segmentMesherLogic.logStandardOutput)
        segmentMesherLogic.logCallback, segmentMesherLogic.logStandardOutput = logCallback, True
        try:
            volume = regular_tetrahedron_volume(options.global_edge_size)
            # SegmentMesher writes the volume switch with two decimals, so volumes under 0.005
            # become a0.00, which makes TetGen refine without end. TetGen takes the last -a
            # switch, so append one with the volume in full.
            volumeSwitch = "a" + f"{volume:.12f}".rstrip("0").rstrip(".")
            segmentMesherLogic.createMeshFromSegmentationTetGen(
                meshedSegmentationNode,
                outputNode,
                segments=list(segmentIDs),
                additionalParameters=options.tetgen_additional + volumeSwitch,
                ratio=options.tetgen_ratio,
                angle=options.tetgen_angle,
                volume=volume,
            )
            mesh = outputNode.GetMesh()
            if mesh is None or mesh.GetNumberOfCells() == 0:
                raise RuntimeError(_("SegmentMesher returned an empty mesh."))
            volume = vtk.vtkUnstructuredGrid()
            volume.DeepCopy(mesh)
        finally:
            segmentMesherLogic.logCallback, segmentMesherLogic.logStandardOutput = savedLogSettings
            slicer.mrmlScene.RemoveNode(outputNode)
            if meshedSegmentationNode is not segmentationNode:
                slicer.mrmlScene.RemoveNode(meshedSegmentationNode)

        surfacer = vtk.vtkDataSetSurfaceFilter()
        surfacer.SetInputData(volume)
        surfacer.Update()
        surface = vtk.vtkPolyData()
        surface.DeepCopy(surfacer.GetOutput())
        return self._store_mesh(
            meshName, projectItemID, MeshResult(surface, volume), json.dumps(asdict(options)), segmentationNode,
            MESH_TYPE_SEGMENTMESHER_TETGEN,
        )

    #
    # Mesh nodes
    #

    def _store_mesh(
        self, meshName: str, projectItemID: int, result: MeshResult, optionsJSON: str, sourceNode, meshType: str
    ) -> tuple:
        """Stores a mesh as the mesh meshName: a folder of that name under the Meshes folder of
        projectItemID (or the scene, if it is 0) holding a surface model node and, if there is a
        volume, a volume model node. An existing mesh of that name is replaced. The nodes record
        the options and reference the node meshed, and the surface node the mesh type and project.
        Returns (surface node, volume node or None)."""
        folderItemID = self._mesh_folder(meshName, projectItemID)
        surfaceNode = self._mesh_node(folderItemID, "surface", f"{meshName} surface")
        surfaceNode.SetAndObservePolyData(result.surface)
        surfaceNode.CreateDefaultDisplayNodes()
        surfaceNode.GetDisplayNode().SetEdgeVisibility(True)

        volumeNode = None
        if result.volume is not None:
            volumeNode = self._mesh_node(folderItemID, "volume", f"{meshName} volume")
            volumeNode.SetAndObserveMesh(result.volume)
            volumeNode.CreateDefaultDisplayNodes()
            volumeNode.GetDisplayNode().SetVisibility(False)
        else:
            self._remove_mesh_node(folderItemID, "volume")

        for node in filter(None, (surfaceNode, volumeNode)):
            node.SetAttribute("SVMeshing.Options", optionsJSON)
            node.SetNodeReferenceID("SVMeshingSource", sourceNode.GetID())
        surfaceNode.SetAttribute(MESH_TYPE_ATTRIBUTE, meshType)
        surfaceNode.SetAttribute(MESH_ATTRIBUTE, self._project_id(slicer.mrmlScene.GetSubjectHierarchyNode().GetItemParent(folderItemID)))
        return surfaceNode, volumeNode

    @staticmethod
    def mesh_summary(surfaceNode, volumeNode, seconds: float) -> str:
        """A one-line description of a created mesh's size."""
        surface = surfaceNode.GetPolyData()
        text = _("Surface: {triangles} triangles.").format(triangles=surface.GetNumberOfCells())
        if volumeNode is not None:
            mesh = volumeNode.GetMesh()
            text += " " + _("Volume: {nodes} nodes, {elements} elements.").format(
                nodes=mesh.GetNumberOfPoints(), elements=mesh.GetNumberOfCells()
            )
        return text + " " + _("({seconds:.1f} s)").format(seconds=seconds)

    @staticmethod
    def _mesh_folder(meshName: str, projectItemID: int) -> int:
        """The subject hierarchy folder for the mesh meshName: under the Meshes folder of
        projectItemID, or of the scene if it is 0. Created if absent."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        parentItemID = shNode.GetSceneItemID()
        if projectItemID:
            parentItemID = shNode.GetItemChildWithName(projectItemID, "Meshes") or shNode.CreateFolderItem(projectItemID, "Meshes")
        return shNode.GetItemChildWithName(parentItemID, meshName) or shNode.CreateFolderItem(parentItemID, meshName)

    def find_mesh(self, meshName: str):
        """The surface node of the mesh meshName in the active project, or the scene if no project
        is active, or None if there is none."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        parentItemID = shNode.GetSceneItemID()
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        if projectItemID:
            parentItemID = shNode.GetItemChildWithName(projectItemID, "Meshes")
        folderItemID = shNode.GetItemChildWithName(parentItemID, meshName) if parentItemID else 0
        return self._find_mesh_node(folderItemID, "surface") if folderItemID else None

    def get_mesh_volume_node(self, meshNode):
        """The volume node of the mesh whose surface node is meshNode, or None if it has no volume."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        return self._find_mesh_node(shNode.GetItemParent(shNode.GetItemByDataNode(meshNode)), "volume")

    @staticmethod
    def _find_mesh_node(folderItemID: int, role: str):
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        children = vtk.vtkIdList()
        shNode.GetItemChildren(folderItemID, children)
        for i in range(children.GetNumberOfIds()):
            node = shNode.GetItemDataNode(children.GetId(i))
            if node is not None and node.GetAttribute("SVMeshing.Role") == role:
                return node
        return None

    def _mesh_node(self, folderItemID: int, role: str, name: str):
        """The model node in the mesh folder with SVMeshing.Role role, created if absent."""
        node = self._find_mesh_node(folderItemID, role)
        if node is None:
            node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", name)
            node.SetAttribute("SVMeshing.Role", role)
            shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
            shNode.SetItemParent(shNode.GetItemByDataNode(node), folderItemID)
        node.SetName(name)
        return node

    def _remove_mesh_node(self, folderItemID: int, role: str) -> None:
        node = self._find_mesh_node(folderItemID, role)
        if node is not None:
            slicer.mrmlScene.RemoveNode(node)

    @staticmethod
    def _project_id(meshesFolderItemID: int) -> str:
        """The SVProjectID of the project whose Meshes folder is meshesFolderItemID, "" for the
        scene."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        if meshesFolderItemID == shNode.GetSceneItemID():
            return ""
        return shNode.GetItemAttribute(shNode.GetItemParent(meshesFolderItemID), "SVProjectID")

    @staticmethod
    def mesh_name(meshNode) -> str:
        """The name of the mesh whose surface node is meshNode: that of its folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        return shNode.GetItemName(shNode.GetItemParent(shNode.GetItemByDataNode(meshNode)))

    @staticmethod
    def list_meshes(projectItemID: int) -> list:
        """The surface nodes of the meshes of the project at projectItemID."""
        projectID = slicer.mrmlScene.GetSubjectHierarchyNode().GetItemAttribute(projectItemID, "SVProjectID")
        return [node for node in slicer.util.getNodesByClass("vtkMRMLModelNode") if node.GetAttribute(MESH_ATTRIBUTE) == projectID]

    @staticmethod
    def get_mesh_options(meshNode) -> tuple:
        """The mesh type meshNode was made with, and its TetGenMeshingOptions or
        SegmentMesherOptions, or None if it has none."""
        meshType = meshNode.GetAttribute(MESH_TYPE_ATTRIBUTE) or ""
        values = json.loads(meshNode.GetAttribute("SVMeshing.Options") or "null")
        if values is None:
            return meshType, None
        if meshType == MESH_TYPE_SV_TETGEN:
            values["local_edge_sizes"] = {int(faceID): size for faceID, size in values["local_edge_sizes"].items()}
            values["spheres"] = [(tuple(center), radius, size) for center, radius, size in values["spheres"]]
            return meshType, TetGenMeshingOptions(**values)
        if meshType == MESH_TYPE_SEGMENTMESHER_TETGEN:
            return meshType, SegmentMesherOptions(**values)
        return meshType, None

    #
    # Legacy SimVascular meshes
    #

    def read_legacy_mesh(self, mshPath: Path, meshesFolderItemID: int, name: str):
        """Loads a SimVascular mesh as the mesh name in meshesFolderItemID: its .msh file and the
        .vtp surface and .vtu volume next to it. A TetGen mesh's options are read from the .msh
        command history, and the model it names is looked up among the project's models.
        Returns the surface node. SVHome calls this while loading a legacy project."""
        # Older files have a <format> element beside <mitk_mesh>, so the text is wrapped in a single root.
        text = mshPath.read_text(encoding="utf-8")
        if text.lstrip().startswith("<?xml"):
            text = text.split("?>", 1)[1]
        root = ET.fromstring(f"<root>{text}</root>").find("mitk_mesh")
        projectID = self._project_id(meshesFolderItemID)
        modelName = root.get("model_name", "")
        modelNode = next(
            (
                node for node in slicer.util.getNodesByClass("vtkMRMLModelNode")
                if node.GetAttribute("SVModeling") == projectID and node.GetName() == modelName
            ),
            None,
        )

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = shNode.CreateFolderItem(meshesFolderItemID, name)
        surfaceNode = None
        for role, path in (("surface", mshPath.with_suffix(".vtp")), ("volume", mshPath.with_suffix(".vtu"))):
            if not path.exists():
                continue
            loadedNode = slicer.util.loadModel(path)
            node = self._mesh_node(folderItemID, role, f"{name} {role}")
            if role == "surface":
                node.SetAndObservePolyData(loadedNode.GetPolyData())
                node.CreateDefaultDisplayNodes()
                node.GetDisplayNode().SetEdgeVisibility(True)
                surfaceNode = node
            else:
                node.SetAndObserveMesh(loadedNode.GetMesh())
                node.CreateDefaultDisplayNodes()
                node.GetDisplayNode().SetVisibility(False)
            slicer.mrmlScene.RemoveNode(loadedNode)
            if modelNode:
                node.SetNodeReferenceID("SVMeshingSource", modelNode.GetID())
        if surfaceNode is None:
            raise ValueError(_("{name} has no .vtp surface.").format(name=mshPath.name))
        surfaceNode.SetAttribute(MESH_ATTRIBUTE, projectID)

        faces = getModelFaceSettings(modelNode) if modelNode else {}
        if faces:
            updateFaceColorTable(surfaceNode, faces)
        if root.get("type") == "TetGen":
            commands = [command.get("content", "") for command in root.iterfind("timestep/mesh/command_history/command")]
            options = self._options_from_legacy_commands(commands, {face["name"]: faceID for faceID, face in faces.items()})
            surfaceNode.SetAttribute(MESH_TYPE_ATTRIBUTE, MESH_TYPE_SV_TETGEN)
            optionsJSON = json.dumps(asdict(options))
            for node in filter(None, (surfaceNode, self._find_mesh_node(folderItemID, "volume"))):
                node.SetAttribute("SVMeshing.Options", optionsJSON)
        else:
            logging.warning(f"{mshPath.name}: the options of {root.get('type')} meshes are not read")
        return surfaceNode

    def write_legacy_mesh(self, meshNode, mshPath: Path) -> bool:
        """Writes a SimVascular: TetGen mesh out as a SimVascular .msh file, with its surface as
        .vtp and its volume as .vtu next to it. Returns False, writing nothing, for a mesh of
        another type. SVHome calls this while saving a legacy project."""
        meshType, options = self.get_mesh_options(meshNode)
        if not isinstance(options, TetGenMeshingOptions):
            logging.warning(f"{self.mesh_name(meshNode)} is not a SimVascular: TetGen mesh and is not saved")
            return False
        modelNode = meshNode.GetNodeReference("SVMeshingSource")
        faces = getModelFaceSettings(modelNode) if modelNode else {}
        commands = self._legacy_commands_from_options(options, {faceID: face["name"] for faceID, face in faces.items()})

        meshAttributes = {"type": "TetGen", "model_name": modelNode.GetName() if modelNode else "", "version": "1.0"}
        rootElement = ET.Element("mitk_mesh", meshAttributes)
        timestepElement = ET.SubElement(rootElement, "timestep", {"id": "0"})
        meshElement = ET.SubElement(timestepElement, "mesh", {"type": "TetGen"})
        historyElement = ET.SubElement(meshElement, "command_history")
        for command in commands:
            ET.SubElement(historyElement, "command", {"content": command})
        ET.indent(rootElement, space="    ")
        mshPath.write_text(
            f'<?xml version="1.0" encoding="UTF-8" ?>\n{ET.tostring(rootElement, encoding="unicode")}\n', encoding="utf-8"
        )

        slicer.util.saveNode(meshNode, str(mshPath.with_suffix(".vtp")))
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        volumeNode = self._find_mesh_node(shNode.GetItemParent(shNode.GetItemByDataNode(meshNode)), "volume")
        if volumeNode is not None:
            slicer.util.saveNode(volumeNode, str(mshPath.with_suffix(".vtu")))
        return True

    @staticmethod
    def _options_from_legacy_commands(commands: list[str], faceIDsByName: dict[str, int]) -> TetGenMeshingOptions:
        """The options a SimVascular TetGen mesh's command history sets. Walls are set unless the
        mesh was fast, and flags are off unless a command sets them. Sphere centers are converted
        from the file's LPS to RAS."""
        options = TetGenMeshingOptions(global_edge_size=0.0, fast_meshing=True, no_bisect=False, no_merge=False)
        for command in commands:
            words = command.split()
            if words[:1] == ["option"]:
                words = words[1:]
            if not words:
                continue
            key, values = words[0].lower(), words[1:]
            if key in ("surface", "surfacemesh") and len(values) == 1:
                options.surface_meshing = values[0] != "0"
            elif key in ("volume", "volumemesh") and len(values) == 1:
                options.volume_meshing = values[0] != "0"
            elif key == "globaledgesize":
                options.global_edge_size = float(values[-1])
            elif key == "setwalls":
                options.fast_meshing = False
            elif key == "usecenterlineradius":
                options.radius_meshing = True
            elif key == "functionbasedmeshing":
                options.radius_meshing_scale = float(values[0])
            elif key == "boundarylayer":
                options.boundary_layer = True
                options.boundary_layer_count = int(float(values[0]))
                options.boundary_layer_edge_size_fraction = float(values[1])
                options.boundary_layer_decreasing_ratio = float(values[2])
                options.boundary_layer_constant_thickness = len(values) > 3 and values[3] != "0"
            elif key == "boundarylayerdirection":
                options.boundary_layer_inside = values[0] != "0"
            elif key == "localsize":
                if values[0] in faceIDsByName:
                    options.local_edge_sizes[faceIDsByName[values[0]]] = float(values[1])
                else:
                    logging.warning(f"No face {values[0]} for its local edge size")
            elif key == "sphererefinement":
                size, radius, x, y, z = (float(value) for value in values[:5])
                options.spheres.append(((-x, -y, z), radius, size))
            elif key == "optimization":
                options.optimization_level = int(float(values[0]))
            elif key == "qualityratio":
                options.quality_ratio = float(values[0])
            elif key == "mindihedral":
                options.min_dihedral_angle = float(values[0])
            elif key == "nobisect":
                options.no_bisect = True
            elif key == "nomerge":
                options.no_merge = True
            elif key == "allowmultipleregions":
                options.allow_multiple_regions = values[0] != "0"
            elif key not in ("usemmg", "generatemesh", "writemesh"):
                logging.warning(f"Meshing command not supported: {command}")
        return options

    @staticmethod
    def _legacy_commands_from_options(options: TetGenMeshingOptions, faceNamesByID: dict[int, str]) -> list[str]:
        """The SimVascular command history meshing with options, in the order SimVascular writes
        it. Sphere centers are converted from RAS to the file's LPS."""
        commands = [
            f"option surface {int(options.surface_meshing)}",
            f"option volume {int(options.volume_meshing)}",
            f"option UseMMG {int(not options.radius_meshing)}",
            f"option GlobalEdgeSize {options.global_edge_size}",
        ]
        if not options.fast_meshing:
            commands.append("setWalls")
        if options.radius_meshing:
            commands += ["useCenterlineRadius", f"functionBasedMeshing {options.radius_meshing_scale} DistanceToCenterlines"]
        if options.boundary_layer:
            commands += [
                f"boundaryLayer {options.boundary_layer_count} {options.boundary_layer_edge_size_fraction} "
                f"{options.boundary_layer_decreasing_ratio} {int(options.boundary_layer_constant_thickness)}",
                f"option BoundaryLayerDirection {int(options.boundary_layer_inside)}",
            ]
        for faceID, size in sorted(options.local_edge_sizes.items()):
            if faceID in faceNamesByID:
                commands.append(f"localSize {faceNamesByID[faceID]} {size}")
        for (r, a, s), radius, size in options.spheres:
            commands.append(f"sphereRefinement {size} {radius} {-r} {-a} {s}")
        commands += [f"option Optimization {options.optimization_level}", f"option QualityRatio {options.quality_ratio}"]
        if options.min_dihedral_angle > 0:
            commands.append(f"option MinDihedral {options.min_dihedral_angle}")
        if options.no_bisect:
            commands.append("option NoBisect")
        if options.no_merge:
            commands.append("option NoMerge")
        commands += [f"AllowMultipleRegions {int(options.allow_multiple_regions)}", "generateMesh", "writeMesh"]
        return commands


#
# SVMeshingTest
#


def make_test_cylinder(radius: float = 1.0, height: float = 6.0, resolution: int = 48, edgeSize: float | None = 0.25) -> vtk.vtkPolyData:
    """A closed, triangulated cylinder along the A axis with ModelFaceID 1 on the wall, 2 on the
    +A cap and 3 on the -A cap, like a lofted SVModeling model.

    With an edgeSize, it is remeshed by MMG to well-shaped triangles about that size, as
    SimVascular's size controls (local sizes, spheres) act on the model's surface points. Without
    one, it has only the points of its two rims, so the side is long thin triangles."""
    source = vtk.vtkCylinderSource()
    source.SetRadius(radius)
    source.SetHeight(height)
    source.SetResolution(resolution)
    source.CappingOn()
    triangulator = vtk.vtkTriangleFilter()
    triangulator.SetInputConnection(source.GetOutputPort())
    cleaner = vtk.vtkCleanPolyData()
    cleaner.SetInputConnection(triangulator.GetOutputPort())
    normals = vtk.vtkPolyDataNormals()
    normals.SetInputConnection(cleaner.GetOutputPort())
    normals.ComputeCellNormalsOn()
    normals.ComputePointNormalsOff()
    normals.SplittingOff()
    normals.Update()
    surface = vtk.vtkPolyData()
    surface.DeepCopy(normals.GetOutput())
    cellNormals = vtk_to_numpy(surface.GetCellData().GetNormals())
    faceIDs = np.where(cellNormals[:, 1] > 0.9, 2, np.where(cellNormals[:, 1] < -0.9, 3, 1)).astype(np.int32)
    surface.GetCellData().Initialize()
    faceIDArray = numpy_to_vtk(faceIDs, deep=True, array_type=vtk.VTK_INT)
    faceIDArray.SetName("ModelFaceID")
    surface.GetCellData().AddArray(faceIDArray)
    if edgeSize is None:
        return surface

    import sv

    remeshed = vtk.vtkPolyData()
    remeshed.DeepCopy(sv.mesh_utils.remesh(surface, hmin=0.8 * edgeSize, hmax=edgeSize))
    return remeshed


class SVMeshingTest(ScriptedLoadableModuleTest):
    """
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        slicer.mrmlScene.Clear()

    def runTest(self):
        for test in (
            self.test_generate_mesh,
            self.test_refinement,
            self.test_boundary_layer,
            self.test_create_mesh,
            self.test_legacy_mesh_commands,
            self.test_model_from_segment,
            self.test_segment_mesher,
        ):
            self.setUp()
            test()

    def _cylinderModel(self):
        modelNode = slicer.modules.models.logic().AddModel(make_test_cylinder())
        modelNode.SetName("cylinder")
        updateFaceColorTable(modelNode, {
            1: {"name": "wall", "type": "wall"},
            2: {"name": "inlet", "type": "cap"},
            3: {"name": "outlet", "type": "cap"},
        })
        return modelNode

    def assertPositiveTetVolumes(self, mesh):
        quality = vtk.vtkMeshQuality()
        quality.SetInputData(mesh)
        quality.SetTetQualityMeasureToVolume()
        quality.Update()
        volumes = vtk_to_numpy(quality.GetOutput().GetCellData().GetArray("Quality"))
        self.assertGreater(volumes.min(), 0.0)

    def assertFaceIDs(self, surface, expected):
        faceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
        self.assertEqual(set(faceIDs.tolist()), expected)

    @staticmethod
    def medianEdgeLengthNear(mesh, center, radius) -> float:
        """The median edge length, from tetrahedron volume, of mesh's elements centered within
        radius of center."""
        centers = vtk.vtkCellCenters()
        centers.SetInputData(mesh)
        centers.Update()
        points = vtk_to_numpy(centers.GetOutput().GetPoints().GetData())
        quality = vtk.vtkMeshQuality()
        quality.SetInputData(mesh)
        quality.SetTetQualityMeasureToVolume()
        quality.Update()
        volumes = vtk_to_numpy(quality.GetOutput().GetCellData().GetArray("Quality"))
        near = np.linalg.norm(points - np.asarray(center), axis=1) < radius
        return float(np.median((6 * math.sqrt(2) * volumes[near]) ** (1 / 3)))

    def test_generate_mesh(self):
        """The mesh has tetrahedra, and its surface keeps the model's face IDs."""
        self.delayDisplay("Meshing a cylinder")
        result = SVMeshingLogic().generate_mesh(make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3))
        self.assertGreater(result.volume.GetNumberOfCells(), 1000)
        cellTypes = vtk.vtkCellTypes()
        result.volume.GetCellTypes(cellTypes)
        self.assertEqual({cellTypes.GetCellType(i) for i in range(cellTypes.GetNumberOfTypes())}, {vtk.VTK_TETRA})
        self.assertPositiveTetVolumes(result.volume)
        self.assertGreater(result.surface.GetNumberOfCells(), 100)
        self.assertFaceIDs(result.surface, {1, 2, 3})

        self.delayDisplay("Meshing only the surface of a cylinder")
        surfaceOnly = SVMeshingLogic().generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, volume_meshing=False)
        )
        self.assertIsNone(surfaceOnly.volume)
        self.assertFaceIDs(surfaceOnly.surface, {1, 2, 3})

        with self.assertRaises(ValueError):
            SVMeshingLogic().generate_mesh(make_test_cylinder(), [], TetGenMeshingOptions(global_edge_size=0.3))
        self.delayDisplay("Test passed")

    def test_refinement(self):
        """Sphere refinement makes the elements smaller inside the sphere only."""
        self.delayDisplay("Meshing a cylinder with sphere refinement")
        center = (1.0, 0.0, 0.0)
        plain = SVMeshingLogic().generate_mesh(make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3))
        refined = SVMeshingLogic().generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, spheres=[(center, 0.8, 0.1)])
        )
        plainSize = self.medianEdgeLengthNear(plain.volume, center, 0.8)
        refinedSize = self.medianEdgeLengthNear(refined.volume, center, 0.8)
        self.assertLess(refinedSize, 0.7 * plainSize)
        farSize = self.medianEdgeLengthNear(refined.volume, (0.0, 2.5, 0.0), 0.8)
        self.assertGreater(farSize, 0.8 * self.medianEdgeLengthNear(plain.volume, (0.0, 2.5, 0.0), 0.8))

        self.delayDisplay("Meshing a cylinder with a finer cap")
        capRefined = SVMeshingLogic().generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, local_edge_sizes={2: 0.1})
        )
        plainFaceIDs = vtk_to_numpy(plain.surface.GetCellData().GetArray("ModelFaceID"))
        refinedFaceIDs = vtk_to_numpy(capRefined.surface.GetCellData().GetArray("ModelFaceID"))
        self.assertGreater((refinedFaceIDs == 2).sum(), 4 * (plainFaceIDs == 2).sum())
        self.assertLess((refinedFaceIDs == 3).sum(), 2 * (plainFaceIDs == 3).sum())

        self.delayDisplay("Meshing a cylinder with radius-based meshing")
        fineRadius = SVMeshingLogic().generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, radius_meshing=True, radius_meshing_scale=0.1)
        )
        coarseRadius = SVMeshingLogic().generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, radius_meshing=True, radius_meshing_scale=0.5)
        )
        self.assertPositiveTetVolumes(fineRadius.volume)
        self.assertGreater(fineRadius.volume.GetNumberOfCells(), coarseRadius.volume.GetNumberOfCells())

        self.delayDisplay("Meshing a cylinder with fast meshing")
        fast = SVMeshingLogic().generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, fast_meshing=True)
        )
        self.assertPositiveTetVolumes(fast.volume)
        self.assertFaceIDs(fast.surface, {1, 2, 3})
        self.delayDisplay("Test passed")

    def test_boundary_layer(self):
        """Boundary layer meshing adds elements along the wall and keeps the face IDs."""
        self.delayDisplay("Meshing a cylinder with a boundary layer")
        plain = SVMeshingLogic().generate_mesh(make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3))
        layered = SVMeshingLogic().generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, boundary_layer=True, boundary_layer_count=2)
        )
        self.assertGreater(layered.volume.GetNumberOfCells(), plain.volume.GetNumberOfCells())
        self.assertPositiveTetVolumes(layered.volume)
        self.assertFaceIDs(layered.surface, {1, 2, 3})
        self.delayDisplay("Test passed")

    def test_create_mesh(self):
        """create_mesh puts a surface and a volume node in a mesh folder, and replaces them when
        run again with the same name."""
        modelNode = self._cylinderModel()
        logic = SVMeshingLogic()
        self.assertAlmostEqual(logic.estimate_edge_size(modelNode), 0.4, places=2)
        surfaceNode, volumeNode = logic.create_mesh(modelNode, TetGenMeshingOptions(global_edge_size=0.3), "cylinder")
        self.assertIsNotNone(volumeNode)
        self.assertEqual(surfaceNode.GetName(), "cylinder surface")
        self.assertIs(surfaceNode.GetNodeReference("SVMeshingSource"), modelNode)
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = shNode.GetItemParent(shNode.GetItemByDataNode(surfaceNode))
        self.assertEqual(shNode.GetItemName(folderItemID), "cylinder")
        self.assertEqual(shNode.GetItemParent(shNode.GetItemByDataNode(volumeNode)), folderItemID)

        surfaceNode2, volumeNode2 = logic.create_mesh(
            modelNode, TetGenMeshingOptions(global_edge_size=0.5, volume_meshing=False), "cylinder"
        )
        self.assertIs(surfaceNode2, surfaceNode)
        self.assertIsNone(volumeNode2)
        self.assertIsNone(slicer.mrmlScene.GetNodeByID(volumeNode.GetID()))
        self.delayDisplay("Test passed")

    def test_legacy_mesh_commands(self):
        """Options written as a SimVascular command history read back the same."""
        options = TetGenMeshingOptions(
            global_edge_size=0.3,
            radius_meshing=True,
            radius_meshing_scale=0.2,
            boundary_layer=True,
            boundary_layer_count=3,
            no_merge=True,
            local_edge_sizes={2: 0.1},
            spheres=[((1.0, 2.0, 3.0), 0.5, 0.05)],
        )
        commands = SVMeshingLogic._legacy_commands_from_options(options, {1: "wall", 2: "inlet", 3: "outlet"})
        self.assertIn("localSize inlet 0.1", commands)
        self.assertIn("sphereRefinement 0.05 0.5 -1.0 -2.0 3.0", commands)
        self.assertEqual(SVMeshingLogic._options_from_legacy_commands(commands, {"wall": 1, "inlet": 2, "outlet": 3}), options)
        self.delayDisplay("Test passed")

    def _cylinderSegmentation(self):
        """The test cylinder as a segment stored as a closed surface, as an imported surface
        is."""
        segmentationNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "vessels")
        set_source_representation_name(
            segmentationNode, slicer.vtkSegmentationConverter.GetSegmentationClosedSurfaceRepresentationName()
        )
        surface = make_test_cylinder()
        surface.GetCellData().Initialize()
        segmentID = segmentationNode.AddSegmentFromClosedSurfaceRepresentation(surface, "vessel", [0.8, 0.2, 0.2])
        return segmentationNode, segmentID

    def test_model_from_segment(self):
        """A segment's closed surface becomes a model with a wall and two caps, which meshes."""
        self.delayDisplay("Creating a model from a segment")
        segmentationNode, segmentID = self._cylinderSegmentation()
        logic = SVMeshingLogic()
        modelNode = logic.create_model_from_segment(segmentationNode, segmentID, 50.0)
        faces = getModelFaceSettings(modelNode)
        self.assertEqual({faceID: face["type"] for faceID, face in faces.items()}, {1: "wall", 2: "cap", 3: "cap"})
        faceIDs = vtk_to_numpy(modelNode.GetPolyData().GetCellData().GetArray("ModelFaceID"))
        self.assertEqual(set(faceIDs.tolist()), {1, 2, 3})
        self.assertEqual(modelNode.GetAttribute("SVModeling"), "")

        surfaceNode, volumeNode = logic.create_mesh(modelNode, TetGenMeshingOptions(global_edge_size=0.3), "vessel")
        self.assertGreater(volumeNode.GetMesh().GetNumberOfCells(), 1000)
        self.assertFaceIDs(surfaceNode.GetPolyData(), {1, 2, 3})
        self.delayDisplay("Test passed")

    def _cylinderLabelmapSegmentation(self, spacing: float = 0.1):
        """The test cylinder as a segment stored as a binary labelmap of spacing mm voxels, as
        Segment Editor makes them."""
        segmentationNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", "vessels")
        margin = 3 * spacing
        origin = (-1.0 - margin, -3.0 - margin, -1.0 - margin)
        imageData = vtk.vtkImageData()
        imageData.SetDimensions([int(math.ceil(2 * -o / spacing)) + 1 for o in origin])
        imageData.AllocateScalars(vtk.VTK_UNSIGNED_CHAR, 1)
        referenceNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode", "reference")
        referenceNode.SetOrigin(origin)
        referenceNode.SetSpacing(spacing, spacing, spacing)
        referenceNode.SetAndObserveImageData(imageData)
        # The geometry the closed surface is converted to the labelmap with, on adding it.
        segmentationNode.SetReferenceImageGeometryParameterFromVolumeNode(referenceNode)
        slicer.mrmlScene.RemoveNode(referenceNode)
        surface = make_test_cylinder()
        surface.GetCellData().Initialize()
        segmentID = segmentationNode.AddSegmentFromClosedSurfaceRepresentation(surface, "vessel", [0.8, 0.2, 0.2])
        segmentationNode.GetSegmentation().RemoveRepresentation(
            slicer.vtkSegmentationConverter.GetSegmentationClosedSurfaceRepresentationName()
        )
        return segmentationNode, segmentID

    def test_segment_mesher(self):
        """SegmentMesher's TetGen meshes a segment into a mesh folder, when SegmentMesher is
        installed, and leaves the segment as it was."""
        if not segment_mesher_available():
            self.delayDisplay("SegmentMesher is not installed: skipping its test")
            return
        logic = SVMeshingLogic()
        segmentationNode, segmentID = self._cylinderLabelmapSegmentation()
        self.delayDisplay("Meshing a labelmap segment with SegmentMesher's TetGen")
        surfaceNode, volumeNode = logic.create_mesh_with_segment_mesher(
            segmentationNode, [segmentID], SegmentMesherOptions(global_edge_size=0.3), "vessel tetgen"
        )
        self.assertGreater(volumeNode.GetMesh().GetNumberOfCells(), 1000)
        self.assertGreater(surfaceNode.GetPolyData().GetNumberOfCells(), 100)
        self.assertIs(surfaceNode.GetNodeReference("SVMeshingSource"), segmentationNode)
        self.assertPositiveTetVolumes(volumeNode.GetMesh())

        self.delayDisplay("Meshing a closed surface segment with SegmentMesher's TetGen")
        surfaceSegmentationNode, surfaceSegmentID = self._cylinderSegmentation()
        closedSurfaceName = slicer.vtkSegmentationConverter.GetSegmentationClosedSurfaceRepresentationName()
        surfaceNode, volumeNode = logic.create_mesh_with_segment_mesher(
            surfaceSegmentationNode, [surfaceSegmentID], SegmentMesherOptions(global_edge_size=0.3), "vessel surface"
        )
        self.assertGreater(volumeNode.GetMesh().GetNumberOfCells(), 100)
        segmentSurface = surfaceSegmentationNode.GetSegmentation().GetSegment(surfaceSegmentID).GetRepresentation(closedSurfaceName)
        self.assertIsNotNone(segmentSurface)
        self.assertGreater(segmentSurface.GetNumberOfCells(), 100)
        self.delayDisplay("Test passed")
