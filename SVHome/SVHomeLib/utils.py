"""Project-level helpers: the folder layout of a SimVascular project, and the coordinate convention
its legacy files use. The .pth and .ctgr readers/writers live with the modules that own those node
types (SVPathPlanningLib.path_io, SVSegmentationLib.contour_io) and both come back here for
ras_to_lps_matrix."""

import vtk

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


def ras_to_lps_matrix() -> vtk.vtkMatrix4x4:
    """SimVascular legacy XML files (.pth, .ctgr) store points/vectors in LPS;
    Slicer nodes use RAS."""
    matrix = vtk.vtkMatrix4x4()
    matrix.Identity()
    matrix.SetElement(0, 0, -1)
    matrix.SetElement(1, 1, -1)
    return matrix
