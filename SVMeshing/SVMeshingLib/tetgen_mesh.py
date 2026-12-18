"""Meshes a model surface with SimVascular's TetGen, run by SVMeshingLogic.generate_mesh as
`PythonSlicer tetgen_mesh.py <folder>`. Meshing in a process of its own keeps Slicer responsive, lets
the mesher's output be shown as it runs, and lets the meshing be stopped.

The folder holds model.vtp, the triangulated surface with its ModelFaceID faces, and options.json,
SVMeshing's TetGenMeshingOptions as a dict plus wall_face_ids. The mesh is written to the folder as
surface.vtp and, with volume meshing, volume.vtu.
"""

import ctypes
import json
import sys
import types
from pathlib import Path

import sv
import vtk


def unbuffer_c_stdout() -> None:
    """Has the C runtime write stdout unbuffered, so that the lines TetGen and MMG print reach the
    pipe as they are printed rather than when the process exits."""
    if sys.platform == "win32":
        crt = ctypes.CDLL("ucrtbase")
        crt.__acrt_iob_func.restype = ctypes.c_void_p
        stdout = crt.__acrt_iob_func(1)
        unbuffered = 4
    else:
        crt = ctypes.CDLL(None)
        stdout = ctypes.c_void_p.in_dll(crt, "__stdoutp" if sys.platform == "darwin" else "stdout").value
        unbuffered = 2
    crt.setvbuf.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_size_t]
    crt.setvbuf(stdout, None, unbuffered, 0)


def main(folder: Path) -> None:
    unbuffer_c_stdout()
    options = types.SimpleNamespace(**json.loads((folder / "options.json").read_text()))
    reader = vtk.vtkXMLPolyDataReader()
    reader.SetFileName(str(folder / "model.vtp"))
    reader.Update()

    mesher = sv.meshing.TetGen()
    mesher.set_model(sv.modeling.PolyData(reader.GetOutput()))
    mesher.set_walls(list(options.wall_face_ids))

    tetgenOptions = sv.meshing.TetGenOptions(
        global_edge_size=options.global_edge_size,
        surface_mesh_flag=options.surface_meshing,
        volume_mesh_flag=options.volume_meshing,
    )
    tetgenOptions.use_mmg = not options.fast_meshing
    tetgenOptions.allow_multiple_regions = options.allow_multiple_regions
    tetgenOptions.optimization = options.optimization_level
    tetgenOptions.quality_ratio = options.quality_ratio
    tetgenOptions.minimum_dihedral_angle = options.min_dihedral_angle
    tetgenOptions.no_bisect = options.no_bisect
    tetgenOptions.no_merge = options.no_merge

    if options.local_edge_sizes:
        tetgenOptions.local_edge_size_on = True
        # JSON keys are strings: sort by face ID, not by text.
        for faceID, size in sorted(options.local_edge_sizes.items(), key=lambda item: int(item[0])):
            tetgenOptions.local_edge_size.append(tetgenOptions.create_local_edge_size(int(faceID), float(size)))
    if options.spheres:
        tetgenOptions.sphere_refinement_on = True
        for center, radius, size in options.spheres:
            tetgenOptions.sphere_refinement.append(
                tetgenOptions.create_sphere_refinement(float(size), float(radius), [float(c) for c in center])
            )
    if options.radius_meshing:
        tetgenOptions.radius_meshing_on = True
        tetgenOptions.radius_meshing_scale = options.radius_meshing_scale
        tetgenOptions.radius_meshing_compute_centerlines = True
    if options.boundary_layer:
        tetgenOptions.boundary_layer_inside = options.boundary_layer_inside
        mesher.set_boundary_layer_options(
            number_of_layers=options.boundary_layer_count,
            edge_size_fraction=options.boundary_layer_edge_size_fraction,
            layer_decreasing_ratio=options.boundary_layer_decreasing_ratio,
            constant_thickness=options.boundary_layer_constant_thickness,
        )

    print(f"Meshing with TetGen: {tetgenOptions.get_values()}")
    mesher.generate_mesh(tetgenOptions)

    surfaceWriter = vtk.vtkXMLPolyDataWriter()
    surfaceWriter.SetFileName(str(folder / "surface.vtp"))
    surfaceWriter.SetInputData(mesher.get_surface())
    surfaceWriter.Write()
    if options.volume_meshing:
        volumeWriter = vtk.vtkXMLUnstructuredGridWriter()
        volumeWriter.SetFileName(str(folder / "volume.vtu"))
        volumeWriter.SetInputData(mesher.get_mesh())
        volumeWriter.Write()


if __name__ == "__main__":
    main(Path(sys.argv[1]))
