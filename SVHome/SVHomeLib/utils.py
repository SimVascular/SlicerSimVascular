from dataclasses import dataclass

import numpy as np
import vtk
import slicer

# The 8 top-level category folders every SimVascular project contains.
SV_PROJECT_FOLDERS = [
    "Images",
    "Paths",
    "Segmentations",
    "Meshes",
    "Models",
    "Simulations",
    "svFSI",  # renamed from MultiPhysics?
    "ROMSimulations",
]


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
    """A contour group's contour markups nodes, sorted by path point index.

    Contours name their group rather than pointing at its folder item: item ids are renumbered on
    every scene load, while names and attributes are saved with the scene. Group names are kept
    unique when a group is created."""
    contourNodes = [
        node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsNode")
        if node.GetAttribute("SVContour") == "1"
        and node.GetAttribute("SVSegmentation.ContourGroupName") == groupName
    ]
    contourNodes.sort(key=lambda node: int(node.GetAttribute("SVSegmentation.PathPointIndex")))
    return contourNodes


def ras_to_lps_matrix() -> vtk.vtkMatrix4x4:
    """SimVascular legacy XML files (.pth, .ctgr) store points/vectors in LPS;
    Slicer nodes use RAS."""
    matrix = vtk.vtkMatrix4x4()
    matrix.Identity()
    matrix.SetElement(0, 0, -1)
    matrix.SetElement(1, 1, -1)
    return matrix


@dataclass
class CurveFramePoint:
    """Position and reslice-plane frame at one point along a markups curve node's dense, interpolated
    curve, in world coordinates. `rotation` and `binormal` are the cross-section's screen-right and
    screen-up axes (the names match SimVascular's path-point fields)."""
    pos: np.ndarray
    tangent: np.ndarray
    rotation: np.ndarray
    binormal: np.ndarray

    @property
    def normal(self) -> np.ndarray:
        """The cross-section's normal, pointing toward the viewer: the tangent, or its negation where
        that keeps the view on its standard view's side (see get_frame)."""
        return np.cross(self.rotation, self.binormal)


# Screen-right and screen-up (RAS) of Slicer's standard views, with its default patient-right-on-screen-left
# convention (vtkMRMLSliceNode::Get{Axial,Coronal,Sagittal}SliceToRASMatrix). Only used if the scene's
# default slice node doesn't carry the orientation presets.
_DEFAULT_STANDARD_VIEW_AXES = {
    "Axial": ((-1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),     # L right, A up
    "Coronal": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0)),   # L right, S up
    "Sagittal": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0)),  # P right, S up
}


def _standard_view_axes() -> list[tuple[np.ndarray, np.ndarray]]:
    """(screen-right, screen-up) of Slicer's Axial, Coronal and Sagittal views, read from the scene's slice
    orientation presets so the application's patient-right-is-screen-left setting is honoured."""
    defaultSliceNode = slicer.mrmlScene.GetDefaultNodeByClass("vtkMRMLSliceNode") if slicer.mrmlScene else None
    axes = []
    for name, (right, up) in _DEFAULT_STANDARD_VIEW_AXES.items():
        preset = defaultSliceNode.GetSliceOrientationPreset(name) if defaultSliceNode else None
        if preset is not None:
            right = [preset.GetElement(row, 0) for row in range(3)]
            up = [preset.GetElement(row, 1) for row in range(3)]
        axes.append((np.array(right, dtype=float), np.array(up, dtype=float)))
    return axes


def get_curve_points(curveNode: "slicer.vtkMRMLMarkupsCurveNode") -> np.ndarray:
    """World positions of a curve node's dense, interpolated curve points, as an (N, 3) array.
    A path with no control points has no curve poly data at all, which
    slicer.util.arrayFromMarkupsCurvePoints raises an AttributeError on -
      that case comes back as an empty (0, 3) array here."""
    if curveNode is None or curveNode.GetCurvePointsWorld() is None:
        return np.zeros((0, 3))
    return slicer.util.arrayFromMarkupsCurvePoints(curveNode, world=True)


def get_path_view_axes(curveNode: "slicer.vtkMRMLMarkupsCurveNode") -> tuple[np.ndarray, np.ndarray]:
    """The standard view (screen-right, screen-up) a path's cross-sections are oriented from: the one whose
    viewing direction the path travels along the most, so e.g. a head-foot vessel reads like an axial slice.
    Chosen once per path rather than per point, so the view doesn't jump as the path bends."""
    points = get_curve_points(curveNode)
    travel = np.abs(np.diff(points, axis=0)).sum(axis=0) if len(points) > 1 else np.zeros(3)
    return max(_standard_view_axes(), key=lambda axes: float(travel @ np.abs(np.cross(*axes))))


def get_frame(tangent: np.ndarray, viewAxes: tuple[np.ndarray, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Screen-right and screen-up axes of the cross-section perpendicular to `tangent`, following Slicer's
    anatomical view conventions: the standard view `viewAxes` is turned by the smallest rotation that makes
    its plane perpendicular to the tangent -- the rule Slicer's Reformat module applies when it sets a slice
    normal. The viewer stays on the standard view's side of the plane (the normal is the tangent or its
    negation, whichever is within 90 degrees of the view's), so a cross-section is never mirrored relative to
    Slicer's standard views, and the rotation angle stays at most 90 degrees, so it is always well defined."""
    right, up = viewAxes
    viewNormal = np.cross(right, up)
    normal = tangent / np.linalg.norm(tangent)
    if np.dot(normal, viewNormal) < 0:
        normal = -normal
    # Rodrigues' rotation taking viewNormal onto normal: R = I + [v]x + [v]x^2 / (1 + c), with c >= 0 here.
    v = np.cross(viewNormal, normal)
    c = float(np.dot(viewNormal, normal))
    vx = np.array([[0.0, -v[2], v[1]], [v[2], 0.0, -v[0]], [-v[1], v[0], 0.0]])
    rotation = np.eye(3) + vx + vx @ vx / (1.0 + c)
    return rotation @ right, rotation @ up


def get_curve_point(curveNode: "slicer.vtkMRMLMarkupsCurveNode", index: int) -> CurveFramePoint:
    """Position, tangent, and cross-section frame of the dense curve point at `index`. Position and tangent
    come from vtkMRMLMarkupsCurveNode.GetCurvePointToWorldTransformAtPointIndex; the in-plane axes follow
    Slicer's anatomical view conventions (get_frame) rather than that matrix's arbitrarily seeded
    parallel-transport normal."""
    matrix = vtk.vtkMatrix4x4()
    curveNode.GetCurvePointToWorldTransformAtPointIndex(index, matrix)
    pos = np.array([matrix.GetElement(r, 3) for r in range(3)])
    tangent = np.array([matrix.GetElement(r, 2) for r in range(3)])
    rotation, binormal = get_frame(tangent, get_path_view_axes(curveNode))
    return CurveFramePoint(pos=pos, tangent=tangent, rotation=rotation, binormal=binormal)


def closest_curve_point_index(curvePoints: np.ndarray, posWorld) -> int:
    """Index of the dense curve point nearest `posWorld` (world/RAS), or 0 for an empty curve.

    Binding something recorded at a world position -- a legacy contour, or the reslice slider across a
    curve recomputation -- back to a curve point index. Position is the only stable link: a stored
    index is meaningless once the dense curve has been regenerated with different point numbering."""
    if len(curvePoints) == 0:
        return 0
    return int(np.argmin(np.linalg.norm(curvePoints - np.asarray(posWorld), axis=1)))


def compute_points_per_segment(curveNode, subdivType: str, value: float) -> int:
    """Points per interpolating segment implied by a path's subdivision settings.

    Shared by SVPathPlanning (which re-applies it whenever control points are edited) and
    path_io.read_legacy_pth_file (which applies it when reconstructing a loaded .pth), so a path's
    dense point count does not change out from under the contours bound to it on the first edit."""
    if subdivType == "Total Number":
        # The curve ends up with nSegments * pointsPerSegment + 1 points, so the exact answer is
        # (value - 1) / nSegments. Round rather than floor: flooring loses a whole point per segment
        # as soon as the division isn't exact, which for a many-segment path costs a sizeable
        # fraction of the requested total (0141_H_AO_H's aorta: 50 segments, 200 requested -- 151
        # points floored, 201 rounded, against SimVascular's own 201). A coarser curve means legacy
        # contours snap to path points further from the plane they were drawn on (see
        # contour_io._resolveContourPathPointIndex).
        nSegments = max(1, curveNode.GetNumberOfControlPoints() - 1)
        return max(1, round((int(value) - 1) / nSegments))
    elif subdivType == "Spacing Based":
        nc = curveNode.GetNumberOfControlPoints()
        if nc < 2:
            return 1
        # Compute the average distance between control points
        positions = np.zeros((nc, 3))
        for i in range(nc):
            curveNode.GetNthControlPointPosition(i, positions[i])
        avg_l = float(np.linalg.norm(np.diff(positions, axis=0), axis=1).mean())
        return max(1, int(avg_l / value))
    else:
        return int(value)
