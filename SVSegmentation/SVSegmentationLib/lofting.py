import numpy as np
import vtk
from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy
import slicer

from SVSegmentationLib.contours import contour_boundary_points, create_closed_polyline, find_group_contour_nodes


def fill_holes(surface) -> tuple:
    """Fills every hole in surface. Returns the filled surface, whose fill triangles come after the
    existing cells, and the index, from 0, of the hole each fill triangle fills. Returns (None, None)
    if there is no hole.

    Holes are numbered in the order they are filled, as SimVascular's vtkSVFillHolesWithIdsFilter,
    which fills them in the same order as vtkFillHolesFilter, numbers its caps.
    """
    numCells = surface.GetNumberOfCells()
    fillHoles = vtk.vtkFillHolesFilter()
    fillHoles.SetHoleSize(fillHoles.GetHoleSizeMaxValue())
    fillHoles.SetInputData(surface)
    fillHoles.Update()
    filled = fillHoles.GetOutput()
    if filled.GetNumberOfCells() == numCells:
        return None, None
    # The fill triangles of one hole are connected, and the regions are numbered from the first cell.
    extract = vtk.vtkExtractCells()
    extract.SetInputData(filled)
    extract.AddCellRange(numCells, filled.GetNumberOfCells() - 1)
    connectivity = vtk.vtkConnectivityFilter()
    connectivity.SetInputConnection(extract.GetOutputPort())
    connectivity.SetExtractionModeToAllRegions()
    connectivity.ColorRegionsOn()
    connectivity.Update()
    return filled, vtk_to_numpy(connectivity.GetOutput().GetCellData().GetArray("RegionId"))


def loft_contour_group(
    groupItemID: int, parameters: dict[str, str], numSamplingPts: int = 0, addCaps: bool = False
) -> "vtk.vtkPolyData | None":
    """Loft a contour group's contours into a surface, or None if the group has fewer than two usable
    contours.

    parameters: are the lofting parameters to use, keyed by LOFTING_PARAMETER_DEFAULTS names.
    numSamplingPts: is the number of points each profile is sampled with; values of 3 or less use
    the `sampling` lofting parameter.
    addCaps: closes both ends of the surface, as model construction needs; the
    segmentation preview leaves them open.
    """
    groupName = slicer.mrmlScene.GetSubjectHierarchyNode().GetItemName(groupItemID)
    profiles = [
        profile
        for profile in (
            create_closed_polyline(contour_boundary_points(contourNode, int(parameters["sampling"])))
            for contourNode in find_group_contour_nodes(groupName)
        )
        if profile.GetNumberOfPoints() > 2
    ]
    return loft_profiles(profiles, parameters, numSamplingPts, addCaps)


def loft_profiles(
    profiles: list, parameters: dict[str, str], numSamplingPts: int, addCaps: bool
) -> "vtk.vtkPolyData | None":
    """Fit a surface through a list of closed profile contours.
    Returns None if there are fewer than two profiles.

    Mirrors SimVascular's CreateLoftSurface on top of its Python API:
    - Every profile is resampled to a common point count, first up to the densest profile and then
      down to the sampling count, which sv.geometry's loft functions require.
    - Each profile's point order is rotated into correspondence with the previous, already aligned
      one. Without this the lofted surface twists between contours.
    - The profiles are lofted with the method named by the `method` lofting parameter.
    - The surface is cleaned and its normals oriented consistently, with its ends capped if addCaps.

    A capped surface carries a CapID cell array: 0 on the vessel wall, 1 on the cap filled first and
    2 on the other, numbered as SimVascular's capper (sys_geom_cap_with_ids) does.

    The `use_fft` and `num_modes` lofting parameters have no effect: sv.geometry.loft does not
    expose them and always lofts with their default, no FFT smoothing of the profiles. They are
    still kept with the group so that its `.ctgr` file keeps them.
    """
    # Imported here so the module still loads in a build without the SimVascular package.
    import sv

    if len(profiles) < 2:
        return None

    sampling = int(parameters["sampling"])
    numSamples = numSamplingPts if numSamplingPts > 3 else sampling
    numSuperPts = max(max(profile.GetNumberOfPoints() for profile in profiles), sampling, numSamples)

    alignedProfiles = []
    for profile in profiles:
        superSampled = sv.geometry.interpolate_closed_curve(polydata=profile, number_of_points=numSuperPts)
        if alignedProfiles:
            superSampled = sv.geometry.align_profile(
                reference=alignedProfiles[-1], align=superSampled, use_distance=True
            )
        alignedProfiles.append(superSampled)
    sampledProfiles = [
        sv.geometry.interpolate_closed_curve(polydata=profile, number_of_points=numSamples)
        for profile in alignedProfiles
    ]

    samplesPerSegment = int(parameters["sample_per_seg"])
    if parameters["method"] == "spline":
        numPointsAlongLength = samplesPerSegment * len(sampledProfiles)
        options = sv.geometry.LoftOptions()
        options.num_long_points = numPointsAlongLength
        options.num_spline_points = int(parameters["linear_multiplier"]) * numPointsAlongLength
        options.interpolate_spline_points = parameters["use_linear_sample"] == "1"
        surface = sv.geometry.loft(polydata_list=sampledProfiles, loft_options=options)
    else:
        options = sv.geometry.LoftNurbsOptions()
        options.u_degree = int(parameters["u_degree"])
        options.v_degree = int(parameters["v_degree"])
        options.u_knot_span_type = parameters["u_knot_type"]
        options.v_knot_span_type = parameters["v_knot_type"]
        options.u_parametric_span_type = parameters["u_parametric_type"]
        options.v_parametric_span_type = parameters["v_parametric_type"]
        if len(sampledProfiles) == 2:
            # Two profiles leave no interior knots for the other longitudinal span types to place.
            options.u_knot_span_type = "average"
            options.u_parametric_span_type = "chord"
        surface = sv.geometry.loft_nurbs(
            polydata_list=sampledProfiles, loft_options=options, num_sections=samplesPerSegment
        )

    # Normals can only be oriented consistently on a closed surface, so the ends are filled either
    # way. An open surface gets its fill triangles removed again.
    filled, holes = fill_holes(surface)
    capIDs = np.zeros(filled.GetNumberOfCells(), dtype=np.int32)
    capIDs[surface.GetNumberOfCells():] = holes + 1
    capIDArray = numpy_to_vtk(capIDs, deep=True)
    capIDArray.SetName("CapID")
    filled.GetCellData().AddArray(capIDArray)

    cleaner = vtk.vtkCleanPolyData()
    cleaner.PointMergingOn()
    cleaner.ConvertLinesToPointsOff()
    cleaner.ConvertPolysToLinesOff()
    cleaner.SetInputData(filled)

    # Compute point normals
    normals = vtk.vtkPolyDataNormals()
    normals.SetInputConnection(cleaner.GetOutputPort())
    normals.SplittingOff()
    normals.ConsistencyOn()
    normals.AutoOrientNormalsOn()
    normals.ComputePointNormalsOn()
    normals.ComputeCellNormalsOff()
    normals.Update()

    oriented = vtk.vtkPolyData()
    oriented.DeepCopy(normals.GetOutput())
    if not addCaps:
        oriented.BuildCells()
        for cellID in np.nonzero(vtk_to_numpy(oriented.GetCellData().GetArray("CapID")) > 0)[0]:
            oriented.DeleteCell(int(cellID))
        oriented.RemoveDeletedCells()
        oriented.GetCellData().RemoveArray("CapID")
    return oriented
