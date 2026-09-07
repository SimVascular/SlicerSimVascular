import logging
import xml.etree.ElementTree as ET
import numpy as np
from enum import IntEnum
from pathlib import Path

import vtk
import slicer

from SVHomeLib.utils import get_curve_point, ras_to_lps_matrix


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

    @classmethod
    def from_subdiv_type(cls, subdiv_type: str) -> "PathMethod":
        return {
            "Total Number": cls.TOTAL_NUMBER,
            "Subdivision Number": cls.SUBDIVISION,
            "Spacing Based": cls.SPACING,
        }[subdiv_type]


def read_legacy_pth_file(file_path: Path) -> slicer.vtkMRMLMarkupsCurveNode | None:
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
    curve_node.SetAttribute("SVPath", "1")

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

    # Paths load with no control points selected by default.
    for i in range(curve_node.GetNumberOfControlPoints()):
        curve_node.SetNthControlPointSelected(i, False)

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

def _ras_to_lps_matrix() -> vtk.vtkMatrix4x4:
    """SimVascular .pth files store points/vectors in LPS; Slicer curve nodes use RAS.
    This is a pure axis flip with no translation, so the same matrix can transform
    both positions and direction vectors (tangent/rotation)."""
    matrix = vtk.vtkMatrix4x4()
    matrix.Identity()
    matrix.SetElement(0, 0, -1)
    matrix.SetElement(1, 1, -1)
    return matrix


def write_legacy_pth_file(curve_node: slicer.vtkMRMLMarkupsCurveNode, file_path: str | Path) -> None:
    """Serializes a vtkMRMLMarkupsCurveNode into a legacy SimVascular .pth file.
    Inverse of read_legacy_pth_file (see its docstring for the file format)."""
    file_path = Path(file_path)
    subdiv_type = curve_node.GetAttribute("SVPathPlanning.SubdivisionType")
    subdiv_value_str = curve_node.GetAttribute("SVPathPlanning.SubdivisionValue")
    if subdiv_type and subdiv_value_str:
        method = PathMethod.from_subdiv_type(subdiv_type)
        subdiv_value = float(subdiv_value_str)
        if method == PathMethod.SPACING:
            spacing = subdiv_value
            calculation_number = int(curve_node.GetAttribute("calculation_number") or 100)
        else:
            calculation_number = int(subdiv_value)
            spacing = float(curve_node.GetAttribute("spacing") or 0.1)
    else:
        method = PathMethod(int(curve_node.GetAttribute("method") or 0))
        calculation_number = int(curve_node.GetAttribute("calculation_number") or 100)
        spacing = float(curve_node.GetAttribute("spacing") or 0.1)

    path_attrs = {
        "id": curve_node.GetAttribute("id") or "0",
        "method": str(int(method)),
        "calculation_number": str(calculation_number),
        "spacing": str(spacing),
        "version": curve_node.GetAttribute("version") or "1.0",
    }
    # Not every .pth file has these attributes - only write them back if they were
    # actually present on the node (e.g. from a previously loaded .pth file).
    for optional_attr in ("reslice_size", "point_2D_display_size", "point_size"):
        value = curve_node.GetAttribute(optional_attr)
        if value is not None:
            path_attrs[optional_attr] = value

    path_element = ET.Element("path", path_attrs)
    timestep_element = ET.SubElement(path_element, "timestep", {"id": "0"})
    path_element_tag = ET.SubElement(timestep_element, "path_element", {
        "method": path_attrs["method"],
        "calculation_number": path_attrs["calculation_number"],
        "spacing": path_attrs["spacing"],
    })

    ras_to_lps = _ras_to_lps_matrix()

    # Write the sparse, user-editable control points (see read_legacy_pth_file docstring).
    control_points_element = ET.SubElement(path_element_tag, "control_points")
    nc = curve_node.GetNumberOfControlPoints()
    for i in range(nc):
        pos = [0.0, 0.0, 0.0]
        curve_node.GetNthControlPointPosition(i, pos)
        x, y, z, _ = ras_to_lps.MultiplyPoint((*pos, 1.0))
        ET.SubElement(control_points_element, "point", {
            "id": str(i), "x": str(x), "y": str(y), "z": str(z),
        })

    # Write the dense, resampled path points with their tangent/rotation frame.
    path_points_element = ET.SubElement(path_element_tag, "path_points")
    num_points = curve_node.GetCurve().GetNumberOfPoints()
    for i in range(num_points):
        # Go through get_curve_point rather than reading the curve-point-to-world matrix directly, so the
        # rotation written here is the same reference-pinned axis the reslice views and .ctgr files use.
        frame = get_curve_point(curve_node, i)
        # The RAS-to-LPS flip negates x and y; it has no translation, so it applies to vectors as well.
        pos = ras_to_lps.MultiplyPoint((*frame.pos, 1.0))[:3]
        rotation = ras_to_lps.MultiplyPoint((*frame.rotation, 1.0))[:3]
        tangent = ras_to_lps.MultiplyPoint((*frame.tangent, 1.0))[:3]

        path_point_element = ET.SubElement(path_points_element, "path_point", {"id": str(i)})
        ET.SubElement(path_point_element, "pos", {"x": str(pos[0]), "y": str(pos[1]), "z": str(pos[2])})
        ET.SubElement(path_point_element, "tangent", {"x": str(tangent[0]), "y": str(tangent[1]), "z": str(tangent[2])})
        ET.SubElement(path_point_element, "rotation", {"x": str(rotation[0]), "y": str(rotation[1]), "z": str(rotation[2])})

    ET.indent(path_element, space="    ")
    xml_body = ET.tostring(path_element, encoding="unicode")
    file_path.write_text(
        f'<?xml version="1.0" encoding="UTF-8" ?>\n<format version="1.0" />\n{xml_body}\n', encoding="utf-8"
    )