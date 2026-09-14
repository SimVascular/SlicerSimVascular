import logging
import math
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import vtk
import slicer

from SVHomeLib.utils import (
    closest_curve_point_index,
    get_curve_point,
    get_curve_points,
    ras_to_lps_matrix,
)

# Fallback <lofting_parameters> values for a contour group that was never loaded from a legacy
# .ctgr file TODO: Move this to contour group creation? Revisit when implementing lofting
# Its keys also double as the set of attributes carried forward as SVSegmentation.Lofting.<name>
# node attributes on the group segmentation node -- TODO: These can be used later for generating
# the lofting preview
_LOFTING_PARAMETER_DEFAULTS = {
    "method": "nurbs", "sampling": "60", "sample_per_seg": "12", "use_linear_sample": "1",
    "linear_multiplier": "10", "use_fft": "0", "num_modes": "20", "u_degree": "2", "v_degree": "2",
    "u_knot_type": "average", "v_knot_type": "average", "u_parametric_type": "chord",
    "v_parametric_type": "chord",
}

# Per contour-type <contour> attribute defaults
_CONTOUR_ATTR_DEFAULTS = {
    "Circle": {"min_control_number": "2", "max_control_number": "2"},
    "Ellipse": {"min_control_number": "4", "max_control_number": "4"},
    "Polygon": {"min_control_number": "4", "max_control_number": "200"},
    "SplinePolygon": {"min_control_number": "4", "max_control_number": "200"},
}

_CONTOUR_ATTR_TRAILING_DEFAULTS = {
    "Ellipse": {"as_circle": "false"},
}

_BOUNDARY_SAMPLE_COUNT = 36  # Circle/Ellipse <contour_points> density

# How far a contour may sit from the curve point it snaps to before that is worth warning about (see
# _resolveContourPathPointIndex).
_CONTOUR_SNAP_WARN_MM = 1.0

def read_legacy_ctgr_file(
    file_path: Path, path_nodes: list | None = None
) -> slicer.vtkMRMLSegmentationNode | None:
    """Parses a SimVascular .ctgr file into a vtkMRMLSegmentationNode contour group, linked via
    SVSegmentation.PathNodeID to a path curve node it reslices along (matched by the legacy path id,
    falling back to path name, among `path_nodes` -- see _find_path_node).

    Each contour's SVSegmentation.PathPointIndex is re-derived from where the contour actually sits
    on the loaded curve, rather than taken from the file: the file's <path_point id> indexes
    SimVascular's own dense path-point list, which is not reproduced on load. See
    _resolveContourPathPointIndex.

    Each <contour> is loaded as a markups node matching what manual contour creation produces (see
    SVSegmentation.py's createContourNode), using a sparse set of control points -- not
    <contour_points>, SimVascular's own densified render of the boundary -- as the node's editable
    points, same as native SimVascular itself does:
    - Circle/Ellipse: vtkMRMLMarkupsCircleNode/EllipseNode from <control_points> (center + radius
      point, or center + 2 conjugate semi-diameter points).
    - Polygon/SplinePolygon/TensionPolygon: a Linear or Cardinal Spline vtkMRMLMarkupsClosedCurveNode
      from <control_points>, skipping its first 2 entries -- a center/scaling drag-handle pair every
      sv4guiContourPolygon-family type carries that aren't real vertices (confirmed against real
      data: control_points[2], [3], ... land exactly on points in <contour_points>, e.g. index 0, 5,
      10, ... for a spline poly with subdivision spacing giving 5 interpolated points per segment).
    - Everything else (plain freehand "Contour", or per-slice "Threshold"-traced #NOTE: To be encountered) 
        are treated as a spline poly with sparse control points sampled every Nth point of <contour_points>.
    """
    try:
        text = file_path.read_text(encoding="utf-8")
        if text.lstrip().startswith("<?xml"):
            text = text.split("?>", 1)[1]
        root = ET.fromstring(f"<root>{text}</root>")
    except ET.ParseError as e:
        raise RuntimeError(f"Error parsing {file_path}: {e}")

    group_element = root.find("contourgroup")
    if group_element is None:
        logging.warning(f"Invalid .ctgr file: 'contourgroup' tag not found in {file_path}")
        return None

    path_node = _find_path_node(
        group_element.get("path_id"), group_element.get("path_name"), path_nodes
    )
    if path_node is None:
        logging.warning(
            f"Could not find a matching path for contour group in {file_path} "
            f"(path_id={group_element.get('path_id')!r}, path_name={group_element.get('path_name')!r})"
        )
        return None

    segNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLSegmentationNode", file_path.stem)
    segNode.CreateDefaultDisplayNodes()
    segNode.SetAttribute("SVContourGroup", "1")
    segNode.SetAttribute("SVSegmentation.PathNodeID", path_node.GetID())

    reslice_size = group_element.get("reslice_size")
    if reslice_size and not path_node.GetAttribute("reslice_size"):
        path_node.SetAttribute("reslice_size", reslice_size)

    lofting_element = group_element.find(".//lofting_parameters")
    if lofting_element is not None:
        for attr_name in _LOFTING_PARAMETER_DEFAULTS:
            attr_value = lofting_element.get(attr_name)
            if attr_value is not None:
                segNode.SetAttribute(f"SVSegmentation.Lofting.{attr_name}", attr_value)

    # Fetched once for the whole group -- every contour is re-indexed against this same point list.
    curvePoints = get_curve_points(path_node)

    indexOwners: dict[int, str] = {}
    for contour_element in group_element.findall(".//contour"):
        contourNode = _loadContour(contour_element, segNode, curvePoints)
        if contourNode is None:
            continue
        index = int(contourNode.GetAttribute("SVSegmentation.PathPointIndex"))
        if index in indexOwners:
            logging.warning(
                f"Contours '{indexOwners[index]}' and '{contourNode.GetName()}' in {file_path.name} "
                f"both snapped to path point {index}; the path's curve is too coarse to separate "
                "them, so only one of them can be reached from the reslice slider."
            )
        indexOwners[index] = contourNode.GetName()

    return segNode


def _find_path_node(
    path_id: str | None, path_name: str | None, path_nodes: list | None = None
) -> slicer.vtkMRMLMarkupsCurveNode | None:
    """Finds the already-loaded SVPath-tagged curve node matching a legacy path id (as set on the
    node by path_io.read_legacy_pth_file), falling back to matching its name.

    `path_nodes` is the candidate list to search: pass the paths of the project being loaded. Legacy
    path ids are only unique *within* a project, while a scene can hold several projects at once, so
    searching the whole scene lets one project's path win another's id match -- 0059_H_PULMFON_TAT's
    RMB.pth and 0061_H_PULMGLN_SVD's RML.ctgr both use id 400. Defaults to every SVPath node in the
    scene when not given."""
    if path_nodes is None:
        path_nodes = [
            node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsCurveNode")
            if node.GetAttribute("SVPath") == "1"
        ]
    if path_id is not None:
        for node in path_nodes:
            if node.GetAttribute("id") == path_id:
                return node
    if path_name is not None:
        for node in path_nodes:
            if node.GetName() == path_name:
                return node
    return None


_FREEHAND_SPLINE_CONTROL_POINT_TARGET = 12  # sparse points synthesized for freehand/thresholded
# contours, which don't record a meaningful sparse point set of their own (see _loadContour).


def _loadContour(
    contour_element, segNode: slicer.vtkMRMLSegmentationNode, curvePoints: np.ndarray
) -> "slicer.vtkMRMLMarkupsNode | None":
    """Creates one contour markups node from a <contour> element and parents it under segNode
    (via the SVSegmentation.ContourGroupID attribute, matching createContourNode). Returns the new
    node, or None if the element could not be read."""
    path_point_element = contour_element.find("path_point")
    if path_point_element is None:
        logging.warning("Skipping <contour> with no <path_point>")
        return None
    legacy_path_point_index = int(path_point_element.get("id"))
    name = f"{segNode.GetName()}_contour_{legacy_path_point_index}"
    contour_type = contour_element.get("type")

    if contour_type == "Circle":
        cp = _readPoints(contour_element, "control_points")
        contourNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsCircleNode", name)
        _setControlPoints(contourNode, [cp[0], cp[1]])
        contourNode.SetNormalWorld(_readTangent(path_point_element))
        markupsContourType = "Circle"
    elif contour_type == "Ellipse":
        cp = _readPoints(contour_element, "control_points")
        contourNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsEllipseNode", name)
        # index 0 = center, index 1 = unused scaling point, index 2/3 = the two axis points.
        _setControlPoints(contourNode, [cp[0], cp[2], cp[3]])
        contourNode.SetNormalWorld(_readTangent(path_point_element))
        markupsContourType = "Ellipse"
    elif contour_type in ("Polygon", "SplinePolygon", "TensionPolygon"):
        # index 0/1 are a center + scaling drag-handle pair every sv4guiContourPolygon-family type
        # carries (not real vertices); the actual editable points start at index 2.
        cp = _readPoints(contour_element, "control_points")[2:]
        contourNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsClosedCurveNode", name)
        if contour_type == "Polygon":
            contourNode.SetCurveTypeToLinear()
            markupsContourType = "Polygon"
        else:
            contourNode.SetCurveTypeToCardinalSpline()
            markupsContourType = "SplinePolygon"
        _setControlPoints(contourNode, cp)
    else:
        # Plain freehand ("Contour") or per-slice thresholded ("Threshold"):
        # treat it as a spline poly and synthesize sparse control points by sampling every Nth
        # boundary point.
        boundary = _readPoints(contour_element, "contour_points")
        contourNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsClosedCurveNode", name)
        contourNode.SetCurveTypeToCardinalSpline()
        stride = max(1, round(len(boundary) / _FREEHAND_SPLINE_CONTROL_POINT_TARGET))
        _setControlPoints(contourNode, boundary[::stride])
        markupsContourType = "SplinePolygon"

    contourNode.CreateDefaultDisplayNodes()
    display_node = contourNode.GetDisplayNode()
    display_node.SetVisibility(False)
    display_node.SetPropertiesLabelVisibility(False)
    contourNode.SetAttribute("SVContour", "1")
    contourNode.SetAttribute("SVSegmentation.ContourGroupID", segNode.GetID())
    contourNode.SetAttribute("SVSegmentation.ContourType", markupsContourType)

    path_point_index = _resolveContourPathPointIndex(
        path_point_element, contourNode, curvePoints, legacy_path_point_index
    )
    contourNode.SetAttribute("SVSegmentation.PathPointIndex", str(path_point_index))
    if path_point_index != legacy_path_point_index:
        # Name after the index actually in use, matching createContourNode's convention.
        contourNode.SetName(f"{segNode.GetName()}_contour_{path_point_index}")
    return contourNode


def _setControlPoints(node: slicer.vtkMRMLMarkupsNode, points: list[list[float]]) -> None:
    """Bulk-sets a freshly-created markups node's control points in world coordinates.
    SetControlPointPositionsWorld replaces the whole point list (unlike
    SetNthControlPointPositionWorld, which requires the point to already exist)."""
    vtkPoints = vtk.vtkPoints()
    for p in points:
        vtkPoints.InsertNextPoint(*p)
    node.SetControlPointPositionsWorld(vtkPoints)


def _readPoints(contour_element, pointsTag: str) -> list[list[float]]:
    """Reads <pointsTag>/point x/y/z elements, converting LPS to RAS (negate x, y)."""
    points = []
    for point_element in contour_element.findall(f"{pointsTag}/point"):
        x = float(point_element.get("x"))
        y = float(point_element.get("y"))
        z = float(point_element.get("z"))
        points.append([-x, -y, z])
    return points


def _readTangent(path_point_element) -> list[float]:
    """Reads <path_point>/<tangent> x/y/z, converting LPS to RAS (negate x, y). Used as the
    reslice-plane normal for Circle/Ellipse contours, which can't derive one from their own
    control points."""
    tangent_element = path_point_element.find("tangent")
    x = float(tangent_element.get("x"))
    y = float(tangent_element.get("y"))
    z = float(tangent_element.get("z"))
    return [-x, -y, z]


def _readPathPointPos(path_point_element) -> "np.ndarray | None":
    """Reads <path_point>/<pos> x/y/z, converting LPS to RAS (negate x, y) -- the origin of the plane
    SimVascular recorded this contour on. None if the element has no <pos>."""
    pos_element = path_point_element.find("pos")
    if pos_element is None:
        return None
    return np.array([
        -float(pos_element.get("x")),
        -float(pos_element.get("y")),
        float(pos_element.get("z")),
    ])


def _resolveContourPathPointIndex(
    path_point_element, contourNode, curvePoints: np.ndarray, legacy_index: int
) -> int:
    """The index of the dense curve point this contour actually sits on.

    The <path_point id> in the file indexes SimVascular's *own* densified path-point list, which
    read_legacy_pth_file does not reproduce -- it regenerates the dense curve from <control_points>,
    and SimVascular's sampling is not reconstructible from the file's attributes.
    Re-derive it from geometry instead, anchored on the plane origin
    SimVascular recorded for this contour, falling back to the contour's own centroid."""
    anchor = _readPathPointPos(path_point_element)
    if anchor is None:
        anchor = np.mean(
            [
                contourNode.GetNthControlPointPositionWorld(i)
                for i in range(contourNode.GetNumberOfControlPoints())
            ],
            axis=0,
        )
    index = closest_curve_point_index(curvePoints, anchor)
    distance = float(np.linalg.norm(curvePoints[index] - anchor)) if len(curvePoints) else float("inf")
    if distance > _CONTOUR_SNAP_WARN_MM:
        logging.warning(
            f"Contour '{contourNode.GetName()}' snapped to path point {index}, {distance:.2f} mm "
            f"from the plane origin recorded in the file (legacy id {legacy_index}). It may belong "
            "to a different path, or the path's control points may have changed since."
        )
    return index


def write_legacy_ctgr_file(segNode: "slicer.vtkMRMLSegmentationNode", file_path: str | Path) -> None:
    """Serializes a vtkMRMLSegmentationNode contour group into a legacy SimVascular .ctgr file.
    Inverse of read_legacy_ctgr_file.

    A contour group's contour markups nodes are reachable via the SVSegmentation.ContourGroupID 
    back-attribute each contour node carries -- so
    this does its own scene scan for them (see _findGroupContourNodes), ordered by
    SVSegmentation.PathPointIndex for a deterministic <contour id="N"> sequence.
    """
    file_path = Path(file_path)
    pathNodeID = segNode.GetAttribute("SVSegmentation.PathNodeID")
    pathNode = slicer.mrmlScene.GetNodeByID(pathNodeID) if pathNodeID else None
    if pathNode is None:
        raise RuntimeError(
            f"Contour group '{segNode.GetName()}' has no associated path -- "
            "every contour group must be linked to a path."
        )

    group_attrs = {
        "path_name": pathNode.GetName(),
        "path_id": pathNode.GetAttribute("id") or "0",
        "reslice_size": pathNode.GetAttribute("reslice_size") or "",
        "point_2D_display_size": "",
        "point_size": "",
        "version": segNode.GetAttribute("version") or "1.0",
    }
    group_element = ET.Element("contourgroup", group_attrs)
    timestep_element = ET.SubElement(group_element, "timestep", {"id": "0"})

    lofting_attrs = {
        name: segNode.GetAttribute(f"SVSegmentation.Lofting.{name}") or _LOFTING_PARAMETER_DEFAULTS[name]
        for name in _LOFTING_PARAMETER_DEFAULTS
    }
    ET.SubElement(timestep_element, "lofting_parameters", lofting_attrs)

    ras_to_lps = ras_to_lps_matrix()
    for contourID, contourNode in enumerate(_findGroupContourNodes(segNode)):
        _writeContour(timestep_element, contourID, contourNode, pathNode, ras_to_lps)

    ET.indent(group_element, space="    ")
    xml_body = ET.tostring(group_element, encoding="unicode")
    file_path.write_text(
        f'<?xml version="1.0" encoding="UTF-8" ?>\n<format version="1.0" />\n{xml_body}\n', encoding="utf-8"
    )


def _findGroupContourNodes(segNode: "slicer.vtkMRMLSegmentationNode") -> list:
    """Scene-scans for segNode's contour markups nodes (matched via the SVSegmentation.ContourGroupID
    back-attribute each contour node carries)."""
    groupID = segNode.GetID()
    contourNodes = [
        node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsNode")
        if node.GetAttribute("SVContour") == "1" and node.GetAttribute("SVSegmentation.ContourGroupID") == groupID
    ]
    # Sort by path point index
    contourNodes.sort(key=lambda node: int(node.GetAttribute("SVSegmentation.PathPointIndex")))
    return contourNodes


def _writeContour(timestep_element, contourID: int, contourNode, pathNode, ras_to_lps) -> None:
    """Builds one <contour> element for contourNode and appends it under timestep_element."""
    contourType = contourNode.GetAttribute("SVSegmentation.ContourType")
    pathPointIndex = int(contourNode.GetAttribute("SVSegmentation.PathPointIndex"))

    if contourType == "Circle":
        controlPoints = [
            list(contourNode.GetNthControlPointPositionWorld(0)),
            list(contourNode.GetNthControlPointPositionWorld(1)),
        ]
        boundaryPoints = _sampleCircleBoundary(contourNode, _BOUNDARY_SAMPLE_COUNT)
    elif contourType == "Ellipse":
        center = [0]*3
        contourNode.GetCenterWorld(center)
        axis1 = [0]*3
        contourNode.GetAxis1VectorWorld(axis1)
        axis1 = np.array(center) + axis1
        axis2 = [0]*3
        contourNode.GetAxis2VectorWorld(axis2)
        axis2 = np.array(center) + axis2
        # Legacy index 1 is a "scaling" drag-handle slot the reader ignores unconditionally
        # (see _loadContour) -- reuse center as a harmless placeholder.
        controlPoints = [center, center, list(axis1), list(axis2)]
        boundaryPoints = _sampleEllipseBoundary(contourNode, _BOUNDARY_SAMPLE_COUNT)
    else:  # Polygon / SplinePolygon
        realVertices = [
            list(contourNode.GetNthControlPointPositionWorld(i))
            for i in range(contourNode.GetNumberOfControlPoints())
        ]
        # Legacy indices 0/1 are a center + scaling drag-handle pair, not real vertices (see
        # _loadContour) -- the reader skips them unconditionally, so the centroid is a reasonable
        # placeholder for both slots.
        centroid = list(np.mean(realVertices, axis=0))
        controlPoints = [centroid, centroid, *realVertices]
        boundaryPoints = _readCurveBoundaryPoints(contourNode)

    contour_attrs = {
        "id": str(contourID),
        "type": contourType,
        "method": "Manual",
        "closed": "true",
        **_CONTOUR_ATTR_DEFAULTS[contourType],
        "subdivision_type": "2",
        "subdivision_number": str(len(boundaryPoints)),
        "subdivision_spacing": "0.004",
        **_CONTOUR_ATTR_TRAILING_DEFAULTS.get(contourType, {}),
    }
    contour_element = ET.SubElement(timestep_element, "contour", contour_attrs)

    frame = get_curve_point(pathNode, pathPointIndex)
    path_point_element = ET.SubElement(contour_element, "path_point", {"id": str(pathPointIndex)})
    _writePoint(path_point_element, "pos", frame.pos, ras_to_lps)
    _writePoint(path_point_element, "tangent", frame.tangent, ras_to_lps)
    _writePoint(path_point_element, "rotation", frame.rotation, ras_to_lps)

    control_points_element = ET.SubElement(contour_element, "control_points")
    _writePoints(control_points_element, controlPoints, ras_to_lps)

    contour_points_element = ET.SubElement(contour_element, "contour_points")
    _writePoints(contour_points_element, boundaryPoints, ras_to_lps)


def _readCurveBoundaryPoints(contourNode) -> list[list[float]]:
    """Dense boundary positions (world) for a Polygon/SplinePolygon contour's rendered curve."""
    return [
        get_curve_point(contourNode, i).pos
        for i in range(contourNode.GetCurve().GetNumberOfPoints())
    ]


def _sampleCircleBoundary(circleNode, n: int) -> list[list[float]]:
    """Parametrically samples n points around the circle's rendered boundary, phase-aligned to
    the radius control point (matches real .ctgr files, where contour_points[0] is bit-identical
    to the radius control point)."""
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


def _sampleEllipseBoundary(ellipseNode, n: int) -> list[list[float]]:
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


def _writePoint(parent_element, tag: str, point_ras, ras_to_lps: vtk.vtkMatrix4x4) -> None:
    """Writes a single <tag x y z /> from an RAS point/vector, converting to LPS."""
    x, y, z, _ = ras_to_lps.MultiplyPoint((*point_ras, 1.0))
    ET.SubElement(parent_element, tag, {"x": str(x), "y": str(y), "z": str(z)})


def _writePoints(parent_element, points_ras: list, ras_to_lps: vtk.vtkMatrix4x4) -> None:
    """Inverse of _readPoints: writes <point id x y z /> entries from a list of RAS points,
    converting each to LPS."""
    for i, point in enumerate(points_ras):
        x, y, z, _ = ras_to_lps.MultiplyPoint((*point, 1.0))
        ET.SubElement(parent_element, "point", {"id": str(i), "x": str(x), "y": str(y), "z": str(z)})
