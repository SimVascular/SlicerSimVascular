import logging
import xml.etree.ElementTree as ET
from pathlib import Path

import vtk
import slicer

# Attributes of <lofting_parameters> carried forward as SVSegmentation.Lofting.<name> node
# attributes on the group segmentation node -- TODO: These can be used later for generating the lofting preview
_LOFTING_PARAMETER_ATTRS = (
    "method", "sampling", "sample_per_seg", "use_linear_sample", "linear_multiplier",
    "use_fft", "num_modes", "u_degree", "v_degree", "u_knot_type", "v_knot_type",
    "u_parametric_type", "v_parametric_type",
)


def read_legacy_ctgr_file(file_path: Path) -> slicer.vtkMRMLSegmentationNode | None:
    """Parses a SimVascular .ctgr file into a vtkMRMLSegmentationNode contour group, linked via
    SVSegmentation.PathNodeID to a path curve node it reslices along (matched by
    the legacy path id, falling back to path name).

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

    path_node = _find_path_node(group_element.get("path_id"), group_element.get("path_name"))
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
        for attr_name in _LOFTING_PARAMETER_ATTRS:
            attr_value = lofting_element.get(attr_name)
            if attr_value is not None:
                segNode.SetAttribute(f"SVSegmentation.Lofting.{attr_name}", attr_value)

    for contour_element in group_element.findall(".//contour"):
        _loadContour(contour_element, segNode)

    return segNode


def _find_path_node(path_id: str | None, path_name: str | None) -> slicer.vtkMRMLMarkupsCurveNode | None:
    """Finds the already-loaded SVPath-tagged curve node matching a legacy path id (as set on the
    node by path_io.read_legacy_pth_file), falling back to matching its name."""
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


def _loadContour(contour_element, segNode: slicer.vtkMRMLSegmentationNode) -> None:
    """Creates one contour markups node from a <contour> element and parents it under segNode
    (via the SVSegmentation.ContourGroupID attribute, matching createContourNode)."""
    path_point_element = contour_element.find("path_point")
    if path_point_element is None:
        logging.warning("Skipping <contour> with no <path_point>")
        return
    path_point_index = int(path_point_element.get("id"))
    name = f"{segNode.GetName()}_contour_{path_point_index}"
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
    contourNode.SetAttribute("SVSegmentation.PathPointIndex", str(path_point_index))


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
