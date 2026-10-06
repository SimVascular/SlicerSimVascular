import numpy as np
import vtk
from vtk.util.numpy_support import vtk_to_numpy
import slicer

from SVSegmentationLib.contours import contour_boundary_points, create_closed_polyline, find_group_contour_nodes


def loft_contour_group(
    groupItemID: int, parameters: dict[str, str], numSamplingPts: int = 0, addCaps: bool = False
) -> "vtk.vtkPolyData | None":
    """Loft a contour group's contours into a surface, or None if the group has fewer than two usable
    contours.

    parameters: are the lofting parameters to use, keyed by LOFTING_PARAMETER_DEFAULTS names.
    numSamplingPts: is the number of points each profile is sampled with; values of 3 or less use
    the default.
    addCaps: closes both ends of the surface, as model construction needs; the
    segmentation preview leaves them open.
    """
    # Profile density. SimVascular resamples every profile to its lofting `sampling` parameter
    # instead (60 by default), which is part of the preprocessing loft_profiles does not do yet.
    profileSampleCount = numSamplingPts if numSamplingPts > 3 else 36

    groupName = slicer.mrmlScene.GetSubjectHierarchyNode().GetItemName(groupItemID)
    profiles = [
        profile
        for profile in (
            create_closed_polyline(contour_boundary_points(contourNode, profileSampleCount))
            for contourNode in find_group_contour_nodes(groupName)
        )
        if profile.GetNumberOfPoints() > 2
    ]
    return loft_profiles(profiles, parameters, addCaps)


def loft_profiles(profiles: list, parameters: dict[str, str], addCaps: bool) -> "vtk.vtkPolyData | None":
    """Fit a surface through a list of closed profile curves, one per contour, and return it.
    None if there are fewer than two profiles.

    PLACEHOLDER. This stands in for SimVascular's sv.geometry.loft(polydata_list, loft_options),
    which is not available for testing yet.

    Two things have to be added along with the real call, because sv.geometry.loft does none of
    them itself:
    - Resample every profile to a common point count, via sv.geometry.interpolate_closed_curve:
      first up to max(largest profile point count, sampling), then down to `sampling` (60).
    - Rotate each profile's point order into correspondence with the previous one, via
      sv.geometry.align_profile(reference, align, use_distance=True), applied in a cascade (profile
      i against the already-aligned profile i-1, never against profile 0). Without this the lofted
      surface twists between contours.
    `parameters` are the lofting parameters, to be converted to an sv.LoftOptions for the real call;
    this placeholder ignores them.
    """
    if len(profiles) < 2:
        return None

    tubeSides = 20

    centroids = vtk.vtkPoints()
    radii = vtk.vtkDoubleArray()
    radii.SetName("Radius")
    for profile in profiles:
        points = vtk_to_numpy(profile.GetPoints().GetData())
        centroid = points.mean(axis=0)
        centroids.InsertNextPoint(*centroid)
        radii.InsertNextValue(float(np.linalg.norm(points - centroid, axis=1).mean()))

    centerline = vtk.vtkPolyData()
    centerline.SetPoints(centroids)
    line = vtk.vtkCellArray()
    line.InsertNextCell(centroids.GetNumberOfPoints())
    for i in range(centroids.GetNumberOfPoints()):
        line.InsertCellPoint(i)
    centerline.SetLines(line)
    centerline.GetPointData().SetScalars(radii)

    tubeFilter = vtk.vtkTubeFilter()
    tubeFilter.SetInputData(centerline)
    tubeFilter.SetNumberOfSides(tubeSides)
    tubeFilter.SetVaryRadiusToVaryRadiusByAbsoluteScalar()
    tubeFilter.SetCapping(addCaps)
    tubeFilter.Update()
    return tubeFilter.GetOutput()
