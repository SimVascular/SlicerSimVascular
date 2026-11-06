import json
import logging
import math
import time
from dataclasses import asdict, dataclass, field
from typing import Annotated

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
    Decimals,
    parameterNodeWrapper,
    WithinRange,
)

from slicer import vtkMRMLModelNode

from SVModelingLib.models import getModelFaceSettings, updateFaceColorTable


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
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular-Kitware")]
        self.parent.dependencies = ["SVHome", "SVModeling"]
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Creates a tetrahedral mesh of an SVModeling model with TetGen, through SimVascular's sv.meshing API.
The model's faces typed "wall" in SVModeling are the walls, used for boundary layer meshing.
The mesh's surface (with the model's ModelFaceID face labels) and volume are placed in a folder
under the project's Meshes folder.
""")
        self.parent.acknowledgementText = _("""
TetGen meshing is provided by SimVascular (https://simvascular.github.io) and TetGen (https://wias-berlin.de/software/tetgen/).
""")


#
# Meshing options
#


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
class MeshResult:
    """A generated mesh: its surface, with the model's ModelFaceID face labels, and its volume, or
    None if volume meshing was off."""

    surface: vtk.vtkPolyData
    volume: vtk.vtkUnstructuredGrid | None


#
# SVMeshingParameterNode
#


@parameterNodeWrapper
class SVMeshingParameterNode:
    """The meshing panel's settings. See TetGenMeshingOptions for what they mean.

    inputModel - The SVModeling model to mesh.
    meshName - The name of the mesh folder created under the project's Meshes folder.
    """

    inputModel: vtkMRMLModelNode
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


# Model node attributes holding the per-model meshing settings that are not in the parameter node.
LOCAL_EDGE_SIZES_ATTRIBUTE = "SVMeshing.LocalEdgeSizes"  # JSON {face ID: max edge size}
SPHERES_ATTRIBUTE = "SVMeshing.Spheres"  # JSON [[r, a, s, radius, max edge size], ...]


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
        self._observedModelNode = None
        self._updatingTables = False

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

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        self.ui.createMeshPushButton.connect("clicked(bool)", self.onCreateMesh)
        self.ui.estimateEdgeSizePushButton.connect("clicked(bool)", self.onEstimateEdgeSize)
        self.ui.boundaryLayerGroupBox.connect("toggled(bool)", self.onBoundaryLayerToggled)
        self.ui.addSpherePushButton.connect("clicked(bool)", self.onAddSphere)
        self.ui.removeSpherePushButton.connect("clicked(bool)", self.onRemoveSphere)
        self.ui.sphereTableWidget.connect("cellChanged(int,int)", self.onSphereCellChanged)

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

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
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
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self._parameterNode = inputParameterNode
        if self._parameterNode:
            self._parameterNodeGuiTag = self._parameterNode.connectGui(self.ui)
            self.addObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self._onParameterNodeModified)
        self._onParameterNodeModified()

    def onSVHomeParameterNodeModified(self, caller=None, event=None) -> None:
        """Limits inputModelSelector to the active project's models, as SVModeling does."""
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectID = shNode.GetItemAttribute(projectItemID, "SVProjectID") if projectItemID else ""
        self.ui.inputModelSelector.addAttribute("vtkMRMLModelNode", "SVModeling", projectID)

    def _onParameterNodeModified(self, caller=None, event=None) -> None:
        """Updates what the parameter node does not drive directly: the boundary layer group box,
        the tables of the selected model, and whether a mesh can be created."""
        p = self._parameterNode
        wasBlocked = self.ui.boundaryLayerGroupBox.blockSignals(True)
        self.ui.boundaryLayerGroupBox.checked = bool(p and p.boundaryLayer)
        self.ui.boundaryLayerGroupBox.blockSignals(wasBlocked)

        modelNode = p.inputModel if p else None
        if modelNode is not self._observedModelNode:
            self._onInputModelChanged(modelNode)

        canCreate = bool(p and modelNode and p.globalEdgeSize > 0 and (p.surfaceMeshing or p.volumeMeshing))
        self.ui.createMeshPushButton.enabled = canCreate
        if not modelNode:
            self.ui.createMeshPushButton.toolTip = _("Select a model to mesh")
        elif not p.globalEdgeSize > 0:
            self.ui.createMeshPushButton.toolTip = _("Set the global max edge size")
        elif not (p.surfaceMeshing or p.volumeMeshing):
            self.ui.createMeshPushButton.toolTip = _("Turn on surface or volume meshing")
        else:
            self.ui.createMeshPushButton.toolTip = _("Mesh the model with TetGen")
        self.ui.estimateEdgeSizePushButton.enabled = modelNode is not None

    def _onInputModelChanged(self, modelNode) -> None:
        """Fills in the tables, mesh name and, if unset, the edge size for a newly selected model."""
        self._observedModelNode = modelNode
        self._populateFaceSizeTable()
        self._populateSphereTable()
        self.ui.meshInfoLabel.text = ""
        if modelNode is None or self._parameterNode is None:
            return
        self._parameterNode.meshName = modelNode.GetName()
        if not self._parameterNode.globalEdgeSize > 0:
            self._parameterNode.globalEdgeSize = self.logic.estimate_edge_size(modelNode)

    def onBoundaryLayerToggled(self, checked: bool) -> None:
        if self._parameterNode:
            self._parameterNode.boundaryLayer = checked

    def onEstimateEdgeSize(self) -> None:
        modelNode = self._parameterNode.inputModel if self._parameterNode else None
        if modelNode:
            self._parameterNode.globalEdgeSize = self.logic.estimate_edge_size(modelNode)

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

    #
    # Meshing
    #

    def meshing_options(self) -> TetGenMeshingOptions:
        """The panel's settings for the selected model, as generate_mesh takes them."""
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

    def onCreateMesh(self) -> None:
        """Meshes the selected model and puts the mesh in the project's Meshes folder."""
        p = self._parameterNode
        with slicer.util.tryWithErrorDisplay(_("Failed to create the mesh."), waitCursor=True):
            self.ui.meshInfoLabel.text = _("Meshing...")
            slicer.app.processEvents()
            startTime = time.time()
            surfaceNode, volumeNode = self.logic.create_mesh(p.inputModel, self.meshing_options(), p.meshName or p.inputModel.GetName())
            self.ui.meshInfoLabel.text = self.logic.mesh_summary(surfaceNode, volumeNode, time.time() - startTime)
        if self.ui.meshInfoLabel.text == _("Meshing..."):
            self.ui.meshInfoLabel.text = ""


#
# SVMeshingLogic
#


class SVMeshingLogic(ScriptedLoadableModuleLogic):
    """Meshes SVModeling models with TetGen through SimVascular's sv.meshing Python API.
    Uses ScriptedLoadableModuleLogic base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def getParameterNode(self):
        return SVMeshingParameterNode(super().getParameterNode())

    @staticmethod
    def estimate_edge_size(modelNode) -> float:
        """A starting global max edge size for modelNode: a fifth of the equivalent radius,
        sqrt(area / pi), of its smallest cap, or 2% of its bounding box diagonal if it has no
        faces typed cap."""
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
                return round(math.sqrt(min(capAreas) / math.pi) / 5, 4)
        bounds = [0.0] * 6
        modelNode.GetRASBounds(bounds)
        return round(math.dist(bounds[0::2], bounds[1::2]) / 50, 4)

    @staticmethod
    def generate_mesh(surface: vtk.vtkPolyData, wallFaceIDs: list[int], options: TetGenMeshingOptions) -> MeshResult:
        """Meshes a closed, triangulated model surface with TetGen.

        surface must have a ModelFaceID cell array labeling its faces. wallFaceIDs are the face IDs
        of its walls, which boundary layer meshing needs.
        """
        import sv

        if surface is None or surface.GetNumberOfCells() == 0:
            raise ValueError(_("The model has no surface."))
        if surface.GetCellData().GetArray("ModelFaceID") is None:
            raise ValueError(_("The model has no faces. Define its faces in SVModeling first."))
        if options.global_edge_size <= 0:
            raise ValueError(_("The global max edge size must be greater than zero."))
        if not (options.surface_meshing or options.volume_meshing):
            raise ValueError(_("Surface or volume meshing must be on."))
        if options.boundary_layer and not wallFaceIDs:
            raise ValueError(_("Boundary layer meshing needs at least one face of type wall."))
        if options.boundary_layer and not options.volume_meshing:
            raise ValueError(_("Boundary layer meshing needs volume meshing."))

        triangulator = vtk.vtkTriangleFilter()
        triangulator.SetInputData(surface)
        triangulator.PassLinesOff()
        triangulator.PassVertsOff()
        triangulator.Update()
        modelSurface = vtk.vtkPolyData()
        modelSurface.DeepCopy(triangulator.GetOutput())

        mesher = sv.meshing.TetGen()
        mesher.set_model(sv.modeling.PolyData(modelSurface))
        if wallFaceIDs:
            mesher.set_walls(list(wallFaceIDs))

        tetgenOptions = sv.meshing.TetGenOptions(
            global_edge_size=options.global_edge_size,
            surface_mesh_flag=options.surface_meshing,
            volume_mesh_flag=options.volume_meshing,
        )
        tetgenOptions.use_mmg = not options.fast_meshing
        tetgenOptions.allow_multiple_regions = options.allow_multiple_regions
        tetgenOptions.optimization = options.optimization_level
        tetgenOptions.quality_ratio = options.quality_ratio
        tetgenOptions.minimum_dihedral_angle = options.min_dihedral_angle
        tetgenOptions.no_bisect = options.no_bisect
        tetgenOptions.no_merge = options.no_merge

        if options.local_edge_sizes:
            tetgenOptions.local_edge_size_on = True
            for faceID, size in sorted(options.local_edge_sizes.items()):
                tetgenOptions.local_edge_size.append(tetgenOptions.create_local_edge_size(int(faceID), float(size)))
        if options.spheres:
            tetgenOptions.sphere_refinement_on = True
            for center, radius, size in options.spheres:
                tetgenOptions.sphere_refinement.append(
                    tetgenOptions.create_sphere_refinement(float(size), float(radius), [float(c) for c in center])
                )
        if options.radius_meshing:
            tetgenOptions.radius_meshing_on = True
            tetgenOptions.radius_meshing_scale = options.radius_meshing_scale
            tetgenOptions.radius_meshing_compute_centerlines = True
        if options.boundary_layer:
            tetgenOptions.boundary_layer_inside = options.boundary_layer_inside
            mesher.set_boundary_layer_options(
                number_of_layers=options.boundary_layer_count,
                edge_size_fraction=options.boundary_layer_edge_size_fraction,
                layer_decreasing_ratio=options.boundary_layer_decreasing_ratio,
                constant_thickness=options.boundary_layer_constant_thickness,
            )

        logging.info(f"Meshing with TetGen: {tetgenOptions.get_values()}")
        mesher.generate_mesh(tetgenOptions)

        meshSurface = vtk.vtkPolyData()
        meshSurface.DeepCopy(mesher.get_surface())
        if meshSurface.GetNumberOfCells() == 0:
            raise RuntimeError(_("TetGen returned an empty surface mesh."))
        meshVolume = None
        if options.volume_meshing:
            meshVolume = vtk.vtkUnstructuredGrid()
            meshVolume.DeepCopy(mesher.get_mesh())
            if meshVolume.GetNumberOfCells() == 0:
                raise RuntimeError(_("TetGen returned an empty volume mesh."))
        return MeshResult(meshSurface, meshVolume)

    def create_mesh(self, modelNode, options: TetGenMeshingOptions, meshName: str) -> tuple:
        """Meshes modelNode and stores the result as the mesh meshName: a folder of that name under
        the project's Meshes folder (or the scene, outside a project) holding a surface model node,
        colored by the model's faces, and a volume model node if volume meshing is on. An existing
        mesh of that name is replaced. Returns (surface node, volume node or None)."""
        faces = getModelFaceSettings(modelNode)
        wallFaceIDs = [faceID for faceID, face in faces.items() if face["type"] == "wall"]
        result = self.generate_mesh(modelNode.GetPolyData(), wallFaceIDs, options)

        folderItemID = self._mesh_folder(modelNode, meshName)
        optionsJSON = json.dumps(asdict(options))
        surfaceNode = self._mesh_node(folderItemID, "surface", f"{meshName} surface")
        surfaceNode.SetAndObservePolyData(result.surface)
        surfaceNode.CreateDefaultDisplayNodes()
        if faces:
            updateFaceColorTable(surfaceNode, faces)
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
            node.SetNodeReferenceID("SVMeshingModel", modelNode.GetID())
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
    def _mesh_folder(modelNode, meshName: str) -> int:
        """The subject hierarchy folder for the mesh meshName: under the Meshes folder of the
        active project, or of the scene if no project is active. Created if absent."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        parentItemID = shNode.GetSceneItemID()
        projectItemID = slicer.util.getModuleLogic("SVHome").get_active_project_item_id()
        if projectItemID:
            parentItemID = shNode.GetItemChildWithName(projectItemID, "Meshes") or shNode.CreateFolderItem(projectItemID, "Meshes")
        return shNode.GetItemChildWithName(parentItemID, meshName) or shNode.CreateFolderItem(parentItemID, meshName)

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


#
# SVMeshingTest
#


def make_test_cylinder(radius: float = 1.0, height: float = 6.0, resolution: int = 48) -> vtk.vtkPolyData:
    """A closed, triangulated cylinder along the A axis with ModelFaceID 1 on the wall, 2 on the
    +A cap and 3 on the -A cap."""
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
    surface.GetCellData().SetNormals(None)
    faceIDArray = vtk.vtkIntArray()
    faceIDArray.SetName("ModelFaceID")
    for faceID in faceIDs:
        faceIDArray.InsertNextValue(int(faceID))
    surface.GetCellData().AddArray(faceIDArray)
    return surface


class SVMeshingTest(ScriptedLoadableModuleTest):
    """
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        slicer.mrmlScene.Clear()

    def runTest(self):
        self.setUp()
        self.test_generate_mesh()
        self.setUp()
        self.test_boundary_layer()
        self.setUp()
        self.test_create_mesh()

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

    def _cylinderModel(self):
        modelNode = slicer.modules.models.logic().AddModel(make_test_cylinder())
        modelNode.SetName("cylinder")
        updateFaceColorTable(modelNode, {
            1: {"name": "wall", "type": "wall"},
            2: {"name": "inlet", "type": "cap"},
            3: {"name": "outlet", "type": "cap"},
        })
        return modelNode

    def test_generate_mesh(self):
        """The mesh has tetrahedra, and its surface keeps the model's face IDs."""
        self.delayDisplay("Meshing a cylinder")
        result = SVMeshingLogic.generate_mesh(make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3))
        self.assertGreater(result.volume.GetNumberOfCells(), 1000)
        cellTypes = vtk.vtkCellTypes()
        result.volume.GetCellTypes(cellTypes)
        self.assertEqual({cellTypes.GetCellType(i) for i in range(cellTypes.GetNumberOfTypes())}, {vtk.VTK_TETRA})
        self.assertPositiveTetVolumes(result.volume)
        self.assertGreater(result.surface.GetNumberOfCells(), 100)
        self.assertFaceIDs(result.surface, {1, 2, 3})

        self.delayDisplay("Meshing a cylinder with a finer inlet")
        refined = SVMeshingLogic.generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, local_edge_sizes={2: 0.1})
        )
        self.assertGreater(refined.volume.GetNumberOfCells(), result.volume.GetNumberOfCells())

        self.delayDisplay("Meshing only the surface of a cylinder")
        surfaceOnly = SVMeshingLogic.generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, volume_meshing=False)
        )
        self.assertIsNone(surfaceOnly.volume)
        self.assertFaceIDs(surfaceOnly.surface, {1, 2, 3})
        self.delayDisplay("Test passed")

    def test_boundary_layer(self):
        """Boundary layer meshing adds elements along the wall and keeps the face IDs."""
        self.delayDisplay("Meshing a cylinder with a boundary layer")
        plain = SVMeshingLogic.generate_mesh(make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3))
        layered = SVMeshingLogic.generate_mesh(
            make_test_cylinder(), [1], TetGenMeshingOptions(global_edge_size=0.3, boundary_layer=True, boundary_layer_count=2)
        )
        self.assertGreater(layered.volume.GetNumberOfCells(), plain.volume.GetNumberOfCells())
        self.assertPositiveTetVolumes(layered.volume)
        self.assertFaceIDs(layered.surface, {1, 2, 3})
        with self.assertRaises(ValueError):
            SVMeshingLogic.generate_mesh(make_test_cylinder(), [], TetGenMeshingOptions(global_edge_size=0.3, boundary_layer=True))
        self.delayDisplay("Test passed")

    def test_create_mesh(self):
        """create_mesh puts a surface and a volume node in a mesh folder, and replaces them when
        run again with the same name."""
        modelNode = self._cylinderModel()
        logic = SVMeshingLogic()
        self.assertAlmostEqual(logic.estimate_edge_size(modelNode), 0.2, places=2)
        surfaceNode, volumeNode = logic.create_mesh(modelNode, TetGenMeshingOptions(global_edge_size=0.3), "cylinder")
        self.assertIsNotNone(volumeNode)
        self.assertEqual(surfaceNode.GetName(), "cylinder surface")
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
