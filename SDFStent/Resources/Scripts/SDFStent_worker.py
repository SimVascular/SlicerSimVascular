#!/usr/bin/env python3
"""
Standalone worker for SDFStent - runs svmorph stent deployment in an external Python environment.

Usage: python SDFStent_worker.py <workdir>

Expects in workdir:
  surface_input.vtp    - vessel surface polydata (mm)
  centerline_input.vtp - centerline polydata (mm)
  params.json          - computation parameters; "backend" is the library svmorph computes with
                         (auto, jax, warp or numpy), which must be installed in this environment,
                         and "forceCpu" keeps the computation off the GPU. See choose_backend.

Writes to workdir:
  surface_output.vtp    - deployed surface polydata (mm)
  centerline_output.vtp - deployed centerline polydata (mm)
  stent_axis.json       - resampled stent axis points (cm)
  result.json           - {"success": bool, "error": str, "actualRadius": float}
"""

import importlib.util
import json
import logging
import pathlib
import sys
import traceback

MM_TO_CM = 0.1
CM_TO_MM = 10.0

# What the log calls each backend, by svmorph's name for it
BACKEND_DISPLAY_NAMES = {"auto": "Automatic", "jax": "JAX", "warp": "Warp", "numpy": "NumPy"}


def _say(message):
    print(message, flush=True)


def choose_backend(backend_name, force_cpu=False, log=_say):
    """Have svmorph compute with *backend_name* (auto, or svmorph's name for a backend) from here
    on, off the GPU if *force_cpu*, and return what it then computes with: (svmorph's name for the
    backend, the device it was put on).

    The device is Warp's name for it (cuda:0, cpu) under Warp, "cpu" where JAX was held to the
    CPU, and None where the library was left to its own choice - which for NumPy is the CPU, and
    for JAX is too unless somebody installed a JAX with a GPU.

    This is here and not in the Slicer module because both need it, and must agree: the module
    calls it for a deployment in its own process, and main() for one in a process or worker.

    What is asked for and what svmorph can do are not the same list. A backend the installed
    svmorph does not have is taken for "auto", and the log says so: the selection is a way to
    deploy faster, and failing over it would take the deployment away. That is NumPy with every
    svmorph released so far (svmorph.core.backend.BACKENDS is jax and warp); the name is passed
    on as soon as an svmorph lists it, with no change here.

    A backend svmorph does have, and cannot load here, is an error and not a deployment computed
    with another: there the reason to name one is to know what ran.

    *force_cpu* asks for the device, and each backend takes that its own way. Warp is given its
    "cpu" device. JAX has its default device set, which is where it puts what svmorph hands it.
    "auto" is svmorph's choice between Warp on a GPU and JAX, so off the GPU it is JAX - the same
    answer svmorph gives on a computer that has no GPU. Warp's CPU kernels are had by naming Warp.

    :raises ImportError, ValueError: from svmorph, if the backend cannot be loaded or has no such
      device - or, the ImportError, if svmorph is older than 0.2.0 and has no backend to choose.
    """
    from svmorph.core import backend

    requested = backend_name
    if requested != "auto" and requested not in backend.BACKENDS:
        log(f"The installed svmorph has no {BACKEND_DISPLAY_NAMES.get(requested, requested)} backend: "
            "the selection is ignored, and the deployment is computed with the backend svmorph chooses.")
        requested = "auto"
    if force_cpu and requested == "auto" and importlib.util.find_spec("jax") is not None:
        requested = "jax"

    if requested == "warp" and force_cpu:
        backend.set_backend("warp", device="cpu")
    else:
        backend.set_backend(requested)
    # Asked for now and not left to the first step: "auto" is settled here (which loads Warp where
    # it is installed), so the log can say what the deployment is computed with before it starts
    name = backend.get_backend()
    device = backend.warp_device()
    if name == "jax":
        device = _hold_jax_to_cpu(force_cpu)

    log(f"Computing with {BACKEND_DISPLAY_NAMES.get(name, name)}" + (f" ({device})" if device else ""))
    return name, device


def _hold_jax_to_cpu(hold):
    """Set, or clear, JAX's default device, and return "cpu" if JAX is now held to the CPU.

    The JAX that pip installs has no GPU, so for nearly everybody this changes nothing: it is for
    a JAX with CUDA that somebody put into this Python by hand. Clearing matters as much as
    setting: in Slicer the process outlives the deployment, and a JAX left on the CPU by one
    deployment would compute the next one there too, after the box was unchecked. Only a CPU
    default is cleared, so a GPU that somebody chose by name is left as they chose it."""
    import jax

    if hold:
        jax.config.update("jax_default_device", jax.devices("cpu")[0])
        return "cpu"
    default_device = jax.config.jax_default_device
    if default_device is not None and getattr(default_device, "platform", None) == "cpu":
        jax.config.update("jax_default_device", None)
    return None


def _read_vtp(path):
    import vtk
    reader = vtk.vtkXMLPolyDataReader()
    reader.SetFileName(str(path))
    reader.Update()
    return reader.GetOutput()


def _write_vtp(poly_data, path):
    import vtk
    writer = vtk.vtkXMLPolyDataWriter()
    writer.SetFileName(str(path))
    writer.SetInputData(poly_data)
    writer.Write()


def _add_displacement_array(poly_data, current_pts_cm, initial_pts_cm):
    """Add a "Displacement" point data array (in mm) that points from each deployed point position
    back to its initial (undeployed) position."""
    import numpy as np
    from vtk.util.numpy_support import numpy_to_vtk
    displacements_mm = np.ascontiguousarray(
        (np.asarray(initial_pts_cm) - np.asarray(current_pts_cm)) * CM_TO_MM, dtype=np.float32)
    displacement_array = numpy_to_vtk(displacements_mm, deep=True)
    displacement_array.SetName("Displacement")
    poly_data.GetPointData().AddArray(displacement_array)
    poly_data.GetPointData().SetActiveVectors("Displacement")


def _add_strain_arrays(poly_data, current_pts, initial_pts):
    """Add per-triangle Green-Lagrange principal strain and area strain cell data arrays
    ("PrincipalStrainMax", "PrincipalStrainMin", "AreaStrain") for the surface deformation from
    the initial to the current point positions. No-op for non-triangle meshes."""
    import numpy as np
    from vtk.util.numpy_support import numpy_to_vtk, vtk_to_numpy

    number_of_triangles = poly_data.GetNumberOfPolys()
    if number_of_triangles == 0:
        return
    connectivity = vtk_to_numpy(poly_data.GetPolys().GetConnectivityArray())
    if len(connectivity) != 3 * number_of_triangles:
        return
    triangles = connectivity.reshape(-1, 3)

    initial = np.asarray(initial_pts, dtype=float)
    current = np.asarray(current_pts, dtype=float)
    rest_edge1 = initial[triangles[:, 1]] - initial[triangles[:, 0]]
    rest_edge2 = initial[triangles[:, 2]] - initial[triangles[:, 0]]
    current_edge1 = current[triangles[:, 1]] - current[triangles[:, 0]]
    current_edge2 = current[triangles[:, 2]] - current[triangles[:, 0]]

    def tangent_components(edge1, edge2):
        # 2D components [[a, b], [0, d]] of the two edge vectors in the triangle's tangent basis
        normal = np.cross(edge1, edge2)
        double_area = np.linalg.norm(normal, axis=1)
        u = edge1 / np.maximum(np.linalg.norm(edge1, axis=1), 1e-12)[:, None]
        v = np.cross(normal / np.maximum(double_area, 1e-12)[:, None], u)
        a = np.einsum("ij,ij->i", edge1, u)
        b = np.einsum("ij,ij->i", edge2, u)
        d = np.einsum("ij,ij->i", edge2, v)
        return a, b, d, double_area

    a, b, d, rest_double_area = tangent_components(rest_edge1, rest_edge2)
    p, q, r, _ = tangent_components(current_edge1, current_edge2)

    valid = (rest_double_area > 1e-12) & (np.abs(a) > 1e-12) & (np.abs(d) > 1e-12)
    a = np.where(valid, a, 1.0)
    d = np.where(valid, d, 1.0)
    # Deformation gradient F = [[p, q], [0, r]] @ inv([[a, b], [0, d]]) (upper triangular)
    f11 = p / a
    f12 = (q * a - p * b) / (a * d)
    f22 = r / d
    # Green-Lagrange strain tensor E = (F^T F - I) / 2, principal strains from its eigenvalues
    e11 = 0.5 * (f11 * f11 - 1.0)
    e12 = 0.5 * (f11 * f12)
    e22 = 0.5 * (f12 * f12 + f22 * f22 - 1.0)
    strain_mean = 0.5 * (e11 + e22)
    strain_radius = np.sqrt((0.5 * (e11 - e22)) ** 2 + e12 ** 2)
    arrays = {
        "PrincipalStrainMax": np.where(valid, strain_mean + strain_radius, 0.0),
        "PrincipalStrainMin": np.where(valid, strain_mean - strain_radius, 0.0),
        "AreaStrain": np.where(valid, f11 * f22 - 1.0, 0.0),
    }
    for array_name, values in arrays.items():
        strain_array = numpy_to_vtk(np.ascontiguousarray(values, dtype=np.float32), deep=True)
        strain_array.SetName(array_name)
        poly_data.GetCellData().AddArray(strain_array)
    poly_data.GetCellData().SetActiveScalars("PrincipalStrainMax")


def _scaled_polydata(poly_data, scale):
    import vtk
    transform = vtk.vtkTransform()
    transform.Scale(scale, scale, scale)
    f = vtk.vtkTransformPolyDataFilter()
    f.SetTransform(transform)
    f.SetInputData(poly_data)
    f.Update()
    result = vtk.vtkPolyData()
    result.DeepCopy(f.GetOutput())
    return result


def main(workdir):
    workdir = pathlib.Path(workdir)
    result = {"success": False, "error": "", "actualRadius": 0.0}

    try:
        print("Worker started, reading parameters...", flush=True)
        with open(workdir / "params.json") as f:
            params = json.load(f)

        target_radius_cm = float(params["targetRadius"]) * MM_TO_CM
        start_radius_cm = float(params["startRadius"]) * MM_TO_CM
        stent_length_cm = float(params["stentLength"]) * MM_TO_CM
        # [flare radius, flare length] in mm at each end of the centerline, None where there is none
        flare_at_centerline_start = params.get("flareAtCenterlineStart")
        flare_at_centerline_end = params.get("flareAtCenterlineEnd")
        flattened_cap_height_fraction = float(params.get("flattenedCapHeightFraction", 0.35))
        backend_name = str(params.get("backend", "auto"))
        force_cpu = bool(params.get("forceCpu", False))
        start_point_id = int(params["startPointId"])
        verbose_logging = bool(params.get("verboseLogging", False))
        enable_snapshots = bool(params.get("enableSnapshots", False))
        compute_output_arrays = bool(params.get("computeOutputModelArrays", False))
        save_step_cm = float(params.get("saveStep", 1.0)) * MM_TO_CM if enable_snapshots else None

        print("Loading vtk... (it may take a few minutes)", flush=True)
        import vtk  # noqa: F401 — ensures vtk is loaded before the first _read_vtp call
        print("Reading input geometry...", flush=True)
        surface_pd_mm = _read_vtp(workdir / "surface_input.vtp")
        centerline_pd_mm = _read_vtp(workdir / "centerline_input.vtp")
        surface_pd_cm = _scaled_polydata(surface_pd_mm, MM_TO_CM)
        centerline_pd_cm = _scaled_polydata(centerline_pd_mm, MM_TO_CM)

        print("Loading svmorph (jax startup may take a minute on first run)...", flush=True)
        from svmorph.core import deformation, geometry, mesh_data
        from svmorph.core.defaults import FORESHORTENING_PERCENTAGE
        from svmorph.core.units import L, set_unit_scale
        from svmorph.logging import setup_logging as svmorph_setup_logging, TIMING
        from svmorph.scripts import common
        from svmorph.visualization import vtk_io

        set_unit_scale(1.0)
        svmorph_setup_logging(TIMING if verbose_logging else logging.INFO)

        # After svmorph is imported, not through SVMORPH_BACKEND before it: svmorph reads that
        # variable itself, and fails the deployment over a name it does not know, where
        # choose_backend computes with svmorph's own choice and says so.
        choose_backend(backend_name, force_cpu)

        data = vtk_io.extract_mesh_arrays(surface_pd_cm, centerline_pd_cm)
        parent_tip_map, segment_base_mask = vtk_io.build_parent_tip_map(centerline_pd_cm)
        tangents = vtk_io.extract_centerline_tangents(centerline_pd_cm)
        inscribed_sphere_radii = vtk_io.extract_inscribed_sphere_radii(centerline_pd_cm)
        ctx = common.SimulationContext(
            data=data,
            parent_tip_map=parent_tip_map,
            segment_base_mask=segment_base_mask,
            tangents=tangents,
            inscribed_sphere_radii=inscribed_sphere_radii,
            surface_pd=surface_pd_cm,
            centerline_pd=centerline_pd_cm,
        )

        initial_surface_pts = ctx.data["points"]["surface"].copy()
        initial_centerline_pts = ctx.data["points"]["centerline"].copy()

        deformation.set_node_indices(ctx.data, [start_point_id])
        deformation.set_force_center(ctx.data, start_point_id)

        # Foreshortening convention from svmorph:
        # https://github.com/SimVascular/svMorph/blob/main/svmorph/core/defaults.py
        deployed_length = stent_length_cm * (1 - FORESHORTENING_PERCENTAGE)
        axis_pts = geometry.resample_stent_axis(
            ctx.data["points"]["centerline_points_view_np"],
            ctx.parent_tip_map,
            ctx.segment_base_mask,
            start_point_id,
            deployed_length,
            0.1 * L(),
            sampling_direction=-1,
        )

        # Optional flared (funnel/trumpet) ends: per-axis-vertex radius profile as fractions of
        # the nominal target radius, deployed through svmorph's variable-radius stent SDF
        # (with the two stent end caps flattened into half ellipsoids, as high as
        # cap_height_fraction says). The stent axis is resampled walking backward along the
        # centerline, so its last vertex is on the centerline start side and its first on the
        # centerline end side.
        #
        # Each end has a flare of its own, so the profile is svmorph's for one end and then for
        # the other, added up as departures from the target radius: svmorph's "both" takes one
        # radius and one length for the two. The Slicer module computes the same profile without
        # svmorph (SDFStentLogic._radiusProfileFractions), and the two must agree.
        import numpy as np
        profile_fractions = None
        flares_by_axis_end = {"end": flare_at_centerline_start, "start": flare_at_centerline_end}
        if any(flares_by_axis_end.values()):
            target_radii = np.full(len(axis_pts), target_radius_cm)
            for axis_end, flare in flares_by_axis_end.items():
                if flare:
                    target_radii += geometry.flared_stent_radius_profile(
                        np.asarray(axis_pts), target_radius_cm, float(flare[0]) * MM_TO_CM, float(flare[1]) * MM_TO_CM,
                        flare_end=axis_end) - target_radius_cm
            profile_fractions = target_radii / target_radius_cm

        mesh_data.compute_material_constants(1.0, 0.2)
        smoothing_k = 0.01 * L()
        cur_R = start_radius_cm - smoothing_k

        snapshotMgr = None
        if enable_snapshots:
            snapshotMgr = common.SnapshotManager(
                start_value=start_radius_cm,
                target_value=target_radius_cm,
                save_step=save_step_cm,
                out_mesh_path=str(workdir / "deployed_surface.vtp"),
                out_cl_path=str(workdir / "deployed_centerline.vtp"),
                surface_pd=ctx.surface_pd,
                centerline_pd=ctx.centerline_pd,
                data=ctx.data,
            )

        iteration = 0
        displayed_R = start_radius_cm
        while True:
            if profile_fractions is None:
                current_stent_radius = cur_R
                bounding_box_radius_cm = target_radius_cm
            else:
                # Scale the whole radius profile proportionally with the nominal radius, keeping
                # the smooth-min smoothing offset constant along the stent
                current_stent_radius = profile_fractions * (cur_R + smoothing_k) - smoothing_k
                bounding_box_radius_cm = float(profile_fractions.max()) * target_radius_cm
            surf_disp, cl_disp, dR = deformation.compute_sdf_contact_displacements(
                ctx.data,
                axis_pts,
                s=-1.0,
                target_stent_radius=bounding_box_radius_cm,
                current_stent_radius=current_stent_radius,
                cap_height_fraction=flattened_cap_height_fraction,
            )
            if cur_R + dR > target_radius_cm:
                print(f"Step {iteration:3d}: next increment would overshoot target -- done.", flush=True)
                break

            mesh_data.apply_displacements(ctx.data, surf_disp, "surface")
            mesh_data.apply_displacements(ctx.data, cl_disp, "centerline")
            cur_R += dR
            iteration += 1
            displayed_R = cur_R + smoothing_k

            print(f"Step {iteration:3d}: dR={dR:.5f}  R={displayed_R:.5f}", flush=True)

            if snapshotMgr:
                snapshotMgr.check_and_save(displayed_R)

        vtk_io.sync_polydata(ctx.surface_pd, ctx.data, "surface")
        vtk_io.sync_polydata(ctx.centerline_pd, ctx.data, "centerline")

        output_surface_mm = _scaled_polydata(ctx.surface_pd, CM_TO_MM)
        output_centerline_mm = _scaled_polydata(ctx.centerline_pd, CM_TO_MM)
        if compute_output_arrays:
            _add_displacement_array(output_surface_mm, ctx.data["points"]["surface"], initial_surface_pts)
            _add_displacement_array(output_centerline_mm, ctx.data["points"]["centerline"], initial_centerline_pts)
            _add_strain_arrays(output_surface_mm, ctx.data["points"]["surface"], initial_surface_pts)

        _write_vtp(output_surface_mm, workdir / "surface_output.vtp")
        _write_vtp(output_centerline_mm, workdir / "centerline_output.vtp")

        import numpy as np
        with open(workdir / "stent_axis.json", "w") as f:
            json.dump(np.asarray(axis_pts, dtype=float).tolist(), f)

        result["success"] = True
        result["actualRadius"] = displayed_R * CM_TO_MM

    except Exception as e:
        result["error"] = str(e)
        print(f"ERROR: {e}", flush=True)
        traceback.print_exc(file=sys.stdout)
        sys.stdout.flush()

    with open(workdir / "result.json", "w") as f:
        json.dump(result, f)

    sys.exit(0 if result["success"] else 1)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print(f"Usage: {sys.argv[0]} <workdir>", file=sys.stderr)
        sys.exit(1)
    main(sys.argv[1])
