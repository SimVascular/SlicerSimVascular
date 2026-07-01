import logging
import xml.etree.ElementTree as ET
import numpy as np
from enum import IntEnum
from pathlib import Path

import vtk
import slicer


class PathMethod(IntEnum):
    """Corresponds to the 'method' attribute in SimVascular's .pth file format."""
    TOTAL_NUMBER = 0
    SUBDIVISION = 1
    SPACING = 2

    def to_subdiv_type(self) -> str:
        return {
            PathMethod.TOTAL_NUMBER: "Total Number",
            PathMethod.SUBDIVISION: "Subdivision Number",
            PathMethod.SPACING: "Spacing Based",
        }[self]


def read_pth_file(file_path: Path) -> slicer.vtkMRMLMarkupsCurveNode | None:
    """Parses a SimVascular .pth file into a vtkMRMLMarkupsCurveNode.
    A .pth file has two different point lists:
    - <control_points>: the sparse points the user placed/edited.
    - <path_points>: a dense set of points SimVascular resamples along
      the spline through the control points (count set by the path's
      "calculation_number" attribute), each carrying a tangent and
      rotation.
      The curve node generates its own dense, interpolated curve from the control points instead.
    """
    try:
        text = file_path.read_text(encoding="utf-8")
        if text.lstrip().startswith("<?xml"):
            text = text.split("?>", 1)[1]
        root = ET.fromstring(f"<root>{text}</root>")
    except ET.ParseError as e:
        raise RuntimeError(f"Error parsing {file_path}: {e}")

    path_element = root.find("path")
    if path_element is None:
        logging.warning(f"Invalid .pth file: 'path' tag not found in {file_path}")
        return None

    curve_node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLMarkupsCurveNode", file_path.stem)
    curve_node.SetCurveTypeToKochanekSpline()
    curve_node.CreateDefaultDisplayNodes()

    # Read all XML attributes from the <path> tag and save as node attributes
    # This includes id, method, calculation_number, spacing, reslice_size, etc.
    for attr_name, attr_value in path_element.attrib.items():
        curve_node.SetAttribute(attr_name, attr_value)

    # Read in the sparse, user-editable control points (see docstring).
    control_points = root.findall(".//control_points/point")
    for cp in control_points:
        x = float(cp.get("x"))
        y = float(cp.get("y"))
        z = float(cp.get("z"))
        # Coordinate conversion - LPS to RAS
        curve_node.AddControlPoint(vtk.vtkVector3d(-x, -y, z))

    # Translate SimVascular method attribute to SVPathPlanning subdivision settings
    try:
        method = PathMethod(int(path_element.get("method", "0")))
    except ValueError:
        method = PathMethod.TOTAL_NUMBER

    calculation_number = int(path_element.get("calculation_number", "100"))
    spacing = float(path_element.get("spacing", "0.1"))

    subdiv_type = method.to_subdiv_type()
    subdiv_value = spacing if method == PathMethod.SPACING else float(calculation_number)

    curve_node.SetAttribute("SVPathPlanning.SubdivisionType", subdiv_type)
    curve_node.SetAttribute("SVPathPlanning.SubdivisionValue", str(subdiv_value))

    nc = curve_node.GetNumberOfControlPoints()
    if method == PathMethod.TOTAL_NUMBER:
        n_segs = max(1, nc - 1)
        pts_per_seg = max(1, (calculation_number - 1) // n_segs)
    elif method == PathMethod.SUBDIVISION:
        pts_per_seg = calculation_number
    else:  # PathMethod.SPACING
        if nc >= 2:
            positions = np.zeros((nc, 3))
            for i in range(nc):
                curve_node.GetNthControlPointPosition(i, positions[i])
            dists = np.linalg.norm(np.diff(positions, axis=0), axis=1)
            pts_per_seg = max(1, int(dists.mean() / spacing))
        else:
            pts_per_seg = 1

    curve_node.SetNumberOfPointsPerInterpolatingSegment(pts_per_seg)
    return curve_node
