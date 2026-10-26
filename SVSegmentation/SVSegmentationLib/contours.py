import math
from enum import Enum

import numpy as np
import vtk
from vtk.util.numpy_support import vtk_to_numpy
import slicer

from SVPathPlanningLib.reslice import get_curve_points


class ContourType(Enum):
    POLYGON = "Polygon"
    SPLINE_POLYGON = "SplinePolygon"
    CIRCLE = "Circle"
    ELLIPSE = "Ellipse"
    # A polydata contour: a model node holding a closed polyline, with no control points, as made by
    # thresholding. The value is SimVascular's type name for it in .ctgr files.
    POLYDATA = "Contour"


_CONTOUR_CURVE_TYPE = {
    ContourType.POLYGON: 0, # Linear
    ContourType.SPLINE_POLYGON: 1, # Cardinal Spline
}

_CONTOUR_NODE_CLASS = {
    ContourType.POLYGON: "vtkMRMLMarkupsClosedCurveNode",
    ContourType.SPLINE_POLYGON: "vtkMRMLMarkupsClosedCurveNode",
    ContourType.CIRCLE: "vtkMRMLMarkupsCircleNode",
    ContourType.ELLIPSE: "vtkMRMLMarkupsEllipseNode",
    ContourType.POLYDATA: "vtkMRMLModelNode",
}

# A contour group's lofting parameters, named as in a .ctgr file's <lofting_parameters> element and
# stored as SVSegmentation.Lofting.<name> item attributes on the group folder. These are the values a
# group uses until it is given its own.
LOFTING_PARAMETER_DEFAULTS = {
    "method": "nurbs", "sampling": "60", "sample_per_seg": "12", "use_linear_sample": "1",
    "linear_multiplier": "10", "use_fft": "0", "num_modes": "20", "u_degree": "2", "v_degree": "2",
    "u_knot_type": "average", "v_knot_type": "average", "u_parametric_type": "chord",
    "v_parametric_type": "chord",
}


def get_or_create_segmentations_folder(projectItemID: int) -> int:
    """The project's "Segmentations" folder item, creating it if it doesn't exist."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    folderItemID = shNode.GetItemChildWithName(projectItemID, "Segmentations")
    if not folderItemID:
        folderItemID = shNode.CreateFolderItem(projectItemID, "Segmentations")
    return folderItemID


def list_contour_group_items(segmentationsFolderItemID: int) -> list[int]:
    """The contour group folder items directly under a project's "Segmentations" folder."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    if not segmentationsFolderItemID:
        return []
    childItemIDs = vtk.vtkIdList()
    shNode.GetItemChildren(segmentationsFolderItemID, childItemIDs)
    return [
        childItemIDs.GetId(i)
        for i in range(childItemIDs.GetNumberOfIds())
        if shNode.GetItemAttribute(childItemIDs.GetId(i), "SVContourGroup") == "1"
    ]


def find_group_contour_nodes(groupName: str) -> list:
    """A contour group's contour nodes (markups, or models for polydata contours), sorted by path
    point index.

    Contours name their group rather than pointing at its folder item: item ids are renumbered on
    every scene load, while names and attributes are saved with the scene. Group names are kept
    unique when a group is created."""
    contourNodes = [
        node
        for node in slicer.util.getNodesByClass("vtkMRMLMarkupsNode") + slicer.util.getNodesByClass("vtkMRMLModelNode")
        if node.GetAttribute("SVContour") == "1"
        and node.GetAttribute("SVSegmentation.ContourGroupName") == groupName
    ]
    contourNodes.sort(key=lambda node: int(node.GetAttribute("SVSegmentation.PathPointIndex")))
    return contourNodes


def find_group_loft_node(groupName: str) -> "slicer.vtkMRMLModelNode | None":
    """A contour group's lofted preview surface, or None if the group has never been lofted.

    Found by attribute rather than by looking under the group's folder, and tied to the group by name,
    for the same reason contours are (see find_group_contour_nodes)."""
    return next(
        (
            node for node in slicer.util.getNodesByClass("vtkMRMLModelNode")
            if node.GetAttribute("SVLoftPreview") == "1"
            and node.GetAttribute("SVSegmentation.ContourGroupName") == groupName
        ),
        None,
    )


def create_contour_group(name: str, pathNode, segmentationsFolderItemID: int) -> int:
    """Create a new contour-group folder associated with a path curve node, and return its item
    id. The caller is responsible for `name` being unique among the folder's contour groups."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    groupItemID = shNode.CreateFolderItem(segmentationsFolderItemID, name)
    shNode.SetItemAttribute(groupItemID, "SVContourGroup", "1")
    shNode.SetItemAttribute(groupItemID, "SVSegmentation.PathNodeID", pathNode.GetID())
    return groupItemID


def get_lofting_parameters(groupItemID: int) -> dict[str, str]:
    """A contour group's lofting parameters as strings keyed by LOFTING_PARAMETER_DEFAULTS name, with
    the default filled in for any the group does not set."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    return {
        name: shNode.GetItemAttribute(groupItemID, f"SVSegmentation.Lofting.{name}") or default
        for name, default in LOFTING_PARAMETER_DEFAULTS.items()
    }


def set_contour_method(contourNode, method: str) -> None:
    """Sets a contour's SVSegmentation.ContourMethod and names the contour after it: LevelSet, Threshold
    or ML, the type for Manual, and Legacy for any other method SimVascular recorded."""
    contourNode.SetAttribute("SVSegmentation.ContourMethod", method)
    baseMethod = method.split(" + ")[0]
    if baseMethod in ("LevelSet", "Threshold", "ML"):
        label = baseMethod
    elif baseMethod == "Manual":
        label = contourNode.GetAttribute("SVSegmentation.ContourType")
    else:
        label = "Legacy"
    groupName = contourNode.GetAttribute("SVSegmentation.ContourGroupName")
    pathPointIndex = contourNode.GetAttribute("SVSegmentation.PathPointIndex")
    contourNode.SetName(f"{groupName}_{pathPointIndex}_{label}")


def create_contour_node(
    groupItemID: int, contourType: ContourType, pathPointIndex: int
) -> "slicer.vtkMRMLMarkupsNode | slicer.vtkMRMLModelNode":
    """Create a new contour node of the given style (markups, or a model for a polydata contour),
    belonging to the contour group folder groupItemID, at the given dense path-point index. The node is
    placed under the group folder in path point order, so the group's contour list stays sorted."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    groupName = shNode.GetItemName(groupItemID)
    name = f"{groupName}_{pathPointIndex}_{contourType.value}"
    contourNode = slicer.mrmlScene.AddNewNodeByClass(_CONTOUR_NODE_CLASS[contourType], name)
    if contourType in _CONTOUR_CURVE_TYPE:
        contourNode.SetCurveType(_CONTOUR_CURVE_TYPE[contourType])
    contourNode.SetAttribute("SVContour", "1")
    contourNode.SetAttribute("SVSegmentation.ContourGroupName", groupName)
    contourNode.SetAttribute("SVSegmentation.ContourType", contourType.value)
    contourNode.SetAttribute("SVSegmentation.PathPointIndex", str(pathPointIndex))
    contourNode.SetAttribute("SVSegmentation.ContourMethod", "Manual")
    contourNode.CreateDefaultDisplayNodes()
    displayNode = contourNode.GetDisplayNode()
    if contourType == ContourType.POLYDATA:
        # The slice intersection of a polyline lying in the slice plane is unreliable, so it is projected
        # instead. The widget shows it in 2D only while the reslice is at its path point; a new one is
        # shown, as contours are created at the reslice's path point.
        displayNode.SetSliceDisplayModeToProjection()
        displayNode.SetVisibility2D(True)
        displayNode.SetColor(1.0, 0.5, 0.5)  # A markups contour's selected color
        displayNode.SetLineWidth(2)
    else:
        # Reduce default glyph size
        displayNode.SetGlyphScale(1.0)
        # Hide the name label, and a Circle/Ellipse's radius measurement labels.
        displayNode.SetPropertiesLabelVisibility(False)
    # Insert before the first contour at a later path point. The group's loft preview is also a child,
    # so only contours are compared.
    contourItemID = shNode.GetItemByDataNode(contourNode)
    shNode.SetItemParent(contourItemID, groupItemID)
    childItemIDs = vtk.vtkIdList()
    shNode.GetItemChildren(groupItemID, childItemIDs)
    for i in range(childItemIDs.GetNumberOfIds()):
        childNode = shNode.GetItemDataNode(childItemIDs.GetId(i))
        if (
            childNode is not None
            and childNode.GetAttribute("SVContour") == "1"
            and int(childNode.GetAttribute("SVSegmentation.PathPointIndex")) > pathPointIndex
        ):
            shNode.MoveItem(contourItemID, childItemIDs.GetId(i))
            break
    return contourNode


def contour_boundary_points(contourNode, sampleCount: int) -> list:
    """Dense positions (world) around a contour's rendered boundary.

    A Polygon/SplinePolygon is a curve node, so its boundary is the curve Slicer already renders.
    Circle and Ellipse nodes expose no polydata at all - only a center, a radius or two conjugate
    semi-diameter vectors, and an explicitly stored plane normal - so their boundary has to be
    sampled parametrically, `sampleCount` points around it. A polydata contour's boundary is its
    polyline's points.
    """
    contourType = ContourType(contourNode.GetAttribute("SVSegmentation.ContourType"))
    if contourType == ContourType.CIRCLE:
        return sample_circle_boundary(contourNode, sampleCount)
    if contourType == ContourType.ELLIPSE:
        return sample_ellipse_boundary(contourNode, sampleCount)
    if contourType == ContourType.POLYDATA:
        return vtk_to_numpy(contourNode.GetPolyData().GetPoints().GetData()).copy()
    return curve_boundary_points(contourNode)


def curve_boundary_points(contourNode) -> np.ndarray:
    """Dense boundary positions (world) for a Polygon/SplinePolygon contour's rendered curve, as an
    (N, 3) array."""
    return get_curve_points(contourNode)


def sample_circle_boundary(circleNode, n: int) -> list[list[float]]:
    """Parametrically samples n points around the circle's rendered boundary, phase-aligned to
    the radius control point."""
    center = [0]*3
    circleNode.GetCenterWorld(center)
    u = np.array(circleNode.GetNthControlPointPositionWorld(1)) - center  # radius vector
    normal = [0]*3
    circleNode.GetNormalWorld(normal)
    v = np.cross(normal, u)
    v = v / np.linalg.norm(v) * np.linalg.norm(u)
    return [
        list(center + u * math.cos(2 * math.pi * i / n) + v * math.sin(2 * math.pi * i / n))
        for i in range(n)
    ]


def sample_ellipse_boundary(ellipseNode, n: int) -> list[list[float]]:
    """Parametrically samples n points around the ellipse's rendered boundary -- mirrors
    vtkSlicerEllipseRepresentation2D::BuildEllipseGeometry's P(t) = center + v1*cos(t) + v2*sin(t)."""
    center = [0]*3
    ellipseNode.GetCenterWorld(center)
    center = np.array(center)
    v1 = [0]*3
    ellipseNode.GetAxis1VectorWorld(v1)
    v1 = np.array(v1)
    v2 = [0]*3
    ellipseNode.GetAxis2VectorWorld(v2)
    v2 = np.array(v2)
    return [
        list(center + v1 * math.cos(2 * math.pi * i / n) + v2 * math.sin(2 * math.pi * i / n))
        for i in range(n)
    ]


def resample_closed_boundary(points, n: int) -> np.ndarray:
    """n points spaced evenly by arc length around a closed boundary, starting at points[0].

    The wrap sample back onto points[0] makes the boundary periodic; without it np.interp clamps the
    closing segment flat. The end of the arc length range is excluded so points[0] is not sampled twice."""
    points = np.asarray(points, dtype=float)
    closed = np.vstack([points, points[:1]])
    t = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(closed, axis=0), axis=1))])
    sampleT = np.arange(n) * (t[-1] / n)
    return np.column_stack([np.interp(sampleT, t, closed[:, dim]) for dim in range(points.shape[1])])


def fit_contour_points(
    boundaryUV, contourType: ContourType, splineControlPointCount: int = 10
) -> list[tuple[float, float]]:
    """Control points, as in-plane (u, v) coordinates, of a contour of the given type fitted to a closed
    (u, v) boundary. Mirrors SimVascular's sv4guiContour*::CreateByFitting: a Circle or Ellipse keeps the
    boundary's center (mean of its points) and area, with an Ellipse's first axis pointing at the farthest
    boundary point; a SplinePolygon places splineControlPointCount points evenly by arc length along the
    boundary (10 by default, as SimVascular's spline control point number spin box), and so does a Polygon."""
    points = np.asarray(boundaryUV, dtype=float)
    if contourType in (ContourType.POLYGON, ContourType.SPLINE_POLYGON):
        return [(float(u), float(v)) for u, v in resample_closed_boundary(points, splineControlPointCount)]
    center = points.mean(axis=0)
    u, v = points[:, 0], points[:, 1]
    area = 0.5 * abs(np.dot(u, np.roll(v, -1)) - np.dot(v, np.roll(u, -1)))
    if contourType == ContourType.CIRCLE:
        radius = math.sqrt(area / math.pi)
        return [tuple(center), (center[0] + radius, center[1])]
    if contourType == ContourType.ELLIPSE:
        distances = np.linalg.norm(points - center, axis=1)
        a = distances.max()
        axis1Point = points[np.argmax(distances)]
        axis1 = (axis1Point - center) / a
        axis2Point = center + np.array([-axis1[1], axis1[0]]) * area / (math.pi * a)
        return [tuple(center), tuple(axis1Point), tuple(axis2Point)]
    raise ValueError(f"Fitting a {contourType.value} contour is not supported.")


def create_closed_polyline(boundaryPoints) -> vtk.vtkPolyData:
    """A closed polyline through boundaryPoints: the points plus one 2-point line cell per edge,
    including the closing cell back to point 0. Used for lofting profiles and polydata contours."""
    points = vtk.vtkPoints()
    for point in boundaryPoints:
        points.InsertNextPoint(*point)
    lines = vtk.vtkCellArray()
    numPoints = points.GetNumberOfPoints()
    for i in range(numPoints):
        lines.InsertNextCell(2)
        lines.InsertCellPoint(i)
        lines.InsertCellPoint((i + 1) % numPoints)
    polyData = vtk.vtkPolyData()
    polyData.SetPoints(points)
    polyData.SetLines(lines)
    return polyData
