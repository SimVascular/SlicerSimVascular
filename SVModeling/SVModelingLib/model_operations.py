"""Operations on a PolyData model, from SimVascular's sv4guiModelElementPolyData.

A model is its surface, a vtkPolyData whose ModelFaceID cell array gives each cell's face, and its
faces, a dict from face ID to a dict with the face's "name" and "type" and optionally its "color",
"visible" and "opacity" (see models.updateFaceColorTable).

Every operation takes a surface it may change in place, the faces and its own parameters, and
returns the resulting (surface, faces). SVModelingLogic.applyModelOperation applies one to a model
node.

The operations use VTK and numpy only, except remesh_faces, which remeshes with the sv package, and
cut_by_plane and cut_by_box, which cut with Slicer's Dynamic Modeler.
"""

import numpy as np
import vtk
from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy

import slicer


def _setFaceIDs(surface, faceIDs) -> None:
    """Sets a numpy array of each cell's face ID as surface's ModelFaceID cell array."""
    faceIDArray = numpy_to_vtk(np.asarray(faceIDs, dtype=np.int32), deep=True, array_type=vtk.VTK_INT)
    faceIDArray.SetName("ModelFaceID")
    surface.GetCellData().RemoveArray("ModelFaceID")
    surface.GetCellData().AddArray(faceIDArray)


def _removeNormals(surface) -> None:
    """Removes surface's point and cell normals, which no longer fit once points have moved or
    been added."""
    for attributes in (surface.GetPointData(), surface.GetCellData()):
        attributes.SetNormals(None)
        attributes.RemoveArray("Normals")


def _cellRegions(surface) -> np.ndarray:
    """Returns the index, from 0, of the connected region each cell of surface is in. Cells are
    connected when they share a point."""
    connectivity = vtk.vtkConnectivityFilter()
    connectivity.SetInputData(surface)
    connectivity.SetExtractionModeToAllRegions()
    connectivity.ColorRegionsOn()
    connectivity.Update()
    return vtk_to_numpy(connectivity.GetOutput().GetCellData().GetArray("RegionId"))


def _extractCells(surface, cellIDs) -> vtk.vtkPolyData:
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


def _regionCells(surface, faceIDs: list[int], roiNode) -> np.ndarray:
    """Returns a boolean mask of the cells in the region a local operation works on: the cells of
    the faces in faceIDs and, if roiNode is given, the cells whose centers are inside that
    vtkMRMLMarkupsROINode."""
    region = np.zeros(surface.GetNumberOfCells(), dtype=bool)
    if faceIDs:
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
    return region


def delete_faces(surface, faces: dict[int, dict], faceIDs: list[int]) -> tuple:
    """Removes the cells of the faces in faceIDs, leaving holes in the surface."""
    cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
    surface = _extractCells(surface, np.flatnonzero(~np.isin(cellFaceIDs, faceIDs)))
    return surface, {faceID: face for faceID, face in faces.items() if faceID not in faceIDs}


def combine_faces(surface, faces: dict[int, dict], faceIDs: list[int]) -> tuple:
    """Merges the faces in faceIDs into the first of them, which keeps its name, type and color."""
    targetID, otherIDs = faceIDs[0], faceIDs[1:]
    cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
    _setFaceIDs(surface, np.where(np.isin(cellFaceIDs, otherIDs), targetID, cellFaceIDs))
    return surface, {faceID: face for faceID, face in faces.items() if faceID not in otherIDs}


def fill_holes_with_ids(surface, faces: dict[int, dict]) -> tuple:
    """Fills every hole in the surface. Each fill becomes a new cap face named noname_<face ID>,
    numbered on from the highest existing face ID."""
    cellFaceIDs = vtk_to_numpy(surface.GetCellData().GetArray("ModelFaceID"))
    numCells = surface.GetNumberOfCells()
    fillHoles = vtk.vtkFillHolesFilter()
    fillHoles.SetHoleSize(fillHoles.GetHoleSizeMaxValue())
    fillHoles.SetInputData(surface)
    fillHoles.Update()
    filled = fillHoles.GetOutput()
    if filled.GetNumberOfCells() == numCells:
        return surface, faces

    # The fill triangles are appended after the existing cells. Those of one hole are connected.
    fills = _extractCells(filled, range(numCells, filled.GetNumberOfCells()))
    fillFaceIDs = max(faces) + 1 + _cellRegions(fills)
    _setFaceIDs(filled, np.concatenate([cellFaceIDs, fillFaceIDs]))

    # The fill triangles are not oriented like their neighbors.
    normals = vtk.vtkPolyDataNormals()
    normals.SetInputData(filled)
    normals.SplittingOff()
    normals.ConsistencyOn()
    normals.AutoOrientNormalsOn()
    normals.ComputePointNormalsOff()
    normals.ComputeCellNormalsOn()
    normals.Update()

    newFaces = {int(faceID): {"name": f"noname_{faceID}", "type": "cap"} for faceID in np.unique(fillFaceIDs)}
    return normals.GetOutput(), {**faces, **newFaces}


def remesh_faces(surface, faces: dict[int, dict], faceIDs: list[int], edgeSize: float) -> tuple:
    """Remeshes the faces in faceIDs to triangles with edges of about edgeSize, leaving the other
    faces as they are. The cells of the other faces and the points they share with the remeshed
    faces do not move, so a closed surface stays closed. Of the surface's arrays, only ModelFaceID
    is kept.

    The result follows SlicerExtension-VMTK's ClipVessel module, so that either module can take the
    other's surfaces: all triangles, wound outwards, without normals arrays."""
    import sv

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
    normals = vtk.vtkPolyDataNormals()
    normals.SetInputData(remeshed)
    normals.SplittingOff()
    normals.ConsistencyOn()
    normals.AutoOrientNormalsOn()
    normals.ComputePointNormalsOff()
    normals.ComputeCellNormalsOn()
    normals.Update()
    surface = normals.GetOutput()
    _removeNormals(surface)
    return surface, faces


def laplacian_smooth(surface, faces: dict[int, dict], numIterations: int, relaxationFactor: float) -> tuple:
    """Moves each point towards the mean of its neighbors, numIterations times by relaxationFactor
    of the distance. Edges between faces are smoothed like any other point, and the rims of an open
    surface stay where they are."""
    smoother = vtk.vtkSmoothPolyDataFilter()
    smoother.SetInputData(surface)
    smoother.SetNumberOfIterations(numIterations)
    smoother.SetRelaxationFactor(relaxationFactor)
    smoother.FeatureEdgeSmoothingOff()
    smoother.BoundarySmoothingOff()
    smoother.Update()
    surface = smoother.GetOutput()
    _removeNormals(surface)
    return surface, faces


def windowed_sinc_smooth(surface, faces: dict[int, dict], numIterations: int, passBand: float) -> tuple:
    """Smooths the surface with a windowed sinc filter, which shrinks it less than Laplacian
    smoothing. A lower passBand smooths more. Edges between faces are smoothed like any other
    point, and the rims of an open surface stay where they are."""
    smoother = vtk.vtkWindowedSincPolyDataFilter()
    smoother.SetInputData(surface)
    smoother.SetNumberOfIterations(numIterations)
    smoother.SetPassBand(passBand)
    smoother.FeatureEdgeSmoothingOff()
    smoother.BoundarySmoothingOff()
    smoother.Update()
    surface = smoother.GetOutput()
    _removeNormals(surface)
    return surface, faces


def butterfly_subdivide(surface, faces: dict[int, dict], numSubdivisions: int) -> tuple:
    """Splits every triangle into four, numSubdivisions times. The new points lie on a smooth
    surface through the old ones, and each new triangle keeps the face of the triangle it came
    from. The surface must be all triangles, as models made here are."""
    subdivide = vtk.vtkButterflySubdivisionFilter()
    subdivide.SetInputData(surface)
    subdivide.SetNumberOfSubdivisions(numSubdivisions)
    subdivide.Update()
    surface = subdivide.GetOutput()
    _removeNormals(surface)
    return surface, faces


def _extractRegion(surface, faceIDs: list[int], roiNode) -> tuple:
    """Returns the cells of the region given by _regionCells, extracted from surface, and the ID
    in surface of each of its points. The region's rim, the points it shares with the rest of the
    surface, is its boundary."""
    cellIDs = np.flatnonzero(_regionCells(surface, faceIDs, roiNode))
    if len(cellIDs) == 0:
        raise ValueError("The region has no cells.")
    surfacePointIDs = numpy_to_vtk(np.arange(surface.GetNumberOfPoints()), deep=True, array_type=vtk.VTK_ID_TYPE)
    surfacePointIDs.SetName("SurfacePointIds")
    surface.GetPointData().AddArray(surfacePointIDs)
    region = _extractCells(surface, cellIDs)
    surface.GetPointData().RemoveArray("SurfacePointIds")
    regionPointIDs = vtk_to_numpy(region.GetPointData().GetArray("SurfacePointIds")).copy()
    region.GetPointData().RemoveArray("SurfacePointIds")
    return region, regionPointIDs


def local_laplacian_smooth(
    surface, faces: dict[int, dict], faceIDs: list[int], roiNode, numIterations: int, relaxationFactor: float
) -> tuple:
    """Smooths the region made of the faces in faceIDs and the cells whose centers are inside
    roiNode, as laplacian_smooth does. The region's rim, the points it shares with the rest of the
    surface, does not move, nor does anything outside it. The cells and faces are unchanged."""
    region, regionPointIDs = _extractRegion(surface, faceIDs, roiNode)
    # The rim is the boundary of the region on its own, which BoundarySmoothingOff keeps in place.
    smoother = vtk.vtkSmoothPolyDataFilter()
    smoother.SetInputData(region)
    smoother.SetNumberOfIterations(numIterations)
    smoother.SetRelaxationFactor(relaxationFactor)
    smoother.FeatureEdgeSmoothingOff()
    smoother.BoundarySmoothingOff()
    smoother.Update()

    # The smoother keeps the order of the points.
    points = vtk_to_numpy(surface.GetPoints().GetData())
    points[regionPointIDs] = vtk_to_numpy(smoother.GetOutput().GetPoints().GetData())
    surface.GetPoints().Modified()
    _removeNormals(surface)
    return surface, faces


def local_constrained_smooth(
    surface, faces: dict[int, dict], faceIDs: list[int], roiNode, numIterations: int, constrainFactor: float
) -> tuple:
    """Smooths the region made of the faces in faceIDs and the cells whose centers are inside
    roiNode, pulling points back out as it shrinks, as vtkSVConstrainedSmoothing does. The region's
    rim and everything outside it do not move, and the cells and faces are unchanged. The surface
    must be all triangles, as models made here are.

    Each of the numIterations passes solves, in the least squares sense, for points that sit at the
    mean of their neighbors and stay where they are, except that a point which has moved inwards
    from where it started is held constrainFactor times that distance further out along its normal.
    The solve takes up to 30 conjugate gradient steps on the normal equations, from the current
    points.
    """
    region, regionPointIDs = _extractRegion(surface, faceIDs, roiNode)
    numPoints = region.GetNumberOfPoints()
    original = vtk_to_numpy(region.GetPoints().GetData()).astype(np.float64)
    points = original.copy()

    # Each edge once, and whether it is on the rim: used by one triangle only.
    triangles = vtk_to_numpy(region.GetPolys().GetConnectivityArray()).reshape(-1, 3)
    edges = np.sort(np.concatenate([triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]]), axis=1)
    edges, edgeUses = np.unique(edges, axis=0, return_counts=True)
    first, second = edges[:, 0], edges[:, 1]
    numNeighbors = np.bincount(first, minlength=numPoints) + np.bincount(second, minlength=numPoints)
    free = np.ones(numPoints, dtype=bool)
    free[edges[edgeUses == 1].ravel()] = False

    def neighborSum(values):
        return np.column_stack([
            np.bincount(first, weights=values[second, i], minlength=numPoints)
            + np.bincount(second, weights=values[first, i], minlength=numPoints)
            for i in range(3)
        ])

    def laplacian(values):
        """Rows of free points: each point less the mean of its neighbors."""
        return np.where(free[:, None], values - neighborSum(values) / numNeighbors[:, None], 0.0)

    def laplacianTransposed(values):
        return values - neighborSum(values / numNeighbors[:, None])

    def normalMatrix(values):
        return values + laplacianTransposed(laplacian(values))

    normals = vtk.vtkPolyDataNormals()
    normals.SetInputData(region)
    normals.SplittingOff()
    for _ in range(numIterations):
        region.GetPoints().SetData(numpy_to_vtk(points, deep=True))
        normals.Modified()
        normals.Update()
        pointNormals = vtk_to_numpy(normals.GetOutput().GetPointData().GetNormals())
        displacement = original - points
        inwards = np.einsum("ij,ij->i", pointNormals, displacement) > 0
        push = np.where(inwards, constrainFactor * np.linalg.norm(displacement, axis=1), 0.0)
        target = points + push[:, None] * pointNormals

        # Conjugate gradient on the normal equations, as vtkSVMathUtils::ConjugateGradient does.
        solution = points.copy()
        residual = target - normalMatrix(solution)
        direction = residual.copy()
        residualNorm = np.sum(residual * residual)
        for _ in range(30):
            if np.sqrt(residualNorm) < 1e-8:
                break
            product = normalMatrix(direction)
            step = residualNorm / np.sum(direction * product)
            solution += step * direction
            residual -= step * product
            newResidualNorm = np.sum(residual * residual)
            direction = residual + (newResidualNorm / residualNorm) * direction
            residualNorm = newResidualNorm
        points[free] = solution[free]

    surfacePoints = vtk_to_numpy(surface.GetPoints().GetData())
    surfacePoints[regionPointIDs] = points
    surface.GetPoints().Modified()
    _removeNormals(surface)
    return surface, faces


def _runDynamicModelerCut(surface, toolName: str, inputRoles: dict, attributes: dict, outputRole: str):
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


def cut_by_plane(surface, faces: dict[int, dict], planeNode, above: bool) -> tuple:
    """Keeps the part of the surface behind planeNode's normal (above) or in front of it, then fills
    the openings smaller than vtkFillHolesFilter's default hole size. The faces are cleared, so they
    are extracted again afterwards."""
    cut = _runDynamicModelerCut(
        surface,
        "Plane cut",
        {"PlaneCut.InputModel": None, "PlaneCut.InputPlane": planeNode},
        {"CapSurface": "0"},
        "PlaneCut.OutputNegativeModel" if above else "PlaneCut.OutputPositiveModel",
    )
    fillHoles = vtk.vtkFillHolesFilter()
    fillHoles.SetInputData(cut)
    fillHoles.Update()
    surface = fillHoles.GetOutput()
    # The face IDs left on the cells no longer name any face.
    surface.GetCellData().RemoveArray("ModelFaceID")
    return surface, {}


def cut_by_box(surface, faces: dict[int, dict], roiNode) -> tuple:
    """Removes the part of the surface inside roiNode, leaving the openings. The faces are cleared,
    so they are extracted again afterwards."""
    cut = _runDynamicModelerCut(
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
    # The face IDs left on the cells no longer name any face.
    surface.GetCellData().RemoveArray("ModelFaceID")
    return surface, {}


def extract_faces(surface, faces: dict[int, dict], angle: float) -> tuple:
    """Replaces the faces with the regions the surface divides into where neighboring cells meet at
    more than angle degrees. Faces are numbered from 1 and named noname_<face ID>. The region with
    the most cells is the wall and the others are caps."""
    # Splitting gives each side of a sharp edge its own points, which disconnects the regions.
    # The cells stay in order.
    split = vtk.vtkPolyDataNormals()
    split.SetInputData(surface)
    split.SplittingOn()
    split.SetFeatureAngle(angle)
    split.ConsistencyOff()
    split.Update()
    cellFaceIDs = _cellRegions(split.GetOutput()) + 1
    _setFaceIDs(surface, cellFaceIDs)

    faceIDs, cellCounts = np.unique(cellFaceIDs, return_counts=True)
    wallID = faceIDs[np.argmax(cellCounts)]
    return surface, {
        int(faceID): {"name": f"noname_{faceID}", "type": "wall" if faceID == wallID else "cap"}
        for faceID in faceIDs
    }
