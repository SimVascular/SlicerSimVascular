# SimVascular extension for 3D Slicer

This repository provides 3D Slicer modules for [SimVascular](https://github.com/SimVascular/SimVascular), a widely used open-source platform for patient-specific cardiovascular modeling and simulation, developed by Marsden lab members and associates and by Kitware.

![](Docs/SDFStent01.jpg)

## Modules

### SimVascular workflow

These modules move SimVascular's GUI workflow into Slicer. They are a work in progress.

- **SVHome**: Create, open and save SimVascular projects.
- **SVPathPlanning**: Define vessel centerline paths on medical images.
- **SVSegmentation**: Segment vessels with contours along the paths (uses the **Circle** and **Ellipse** markups).
- **SVModeling**: Build solid models of the anatomy from the segmented contours.
- **SVMeshing**: Generate finite element meshes for CFD with SimVascular's TetGen meshing, or with SegmentMesher when it is installed.
- **SV1DSolver**: Set up, run and read back svOneDSolver reduced-order simulations.

### Further modules

- [Virtual Stent (SDFStent)](Docs/SDFStent.md): Expand vessel to simulate stent deployment using SDFStent algorithm (provided by svMorph Python package).
- [Paint Model (PaintModel)](Docs/PaintModel.md): Interactively paint, group, and export face regions on surface models, with a face-grouping workflow inspired by Autodesk Meshmixer.
- [Face Aware Remesh (FaceAwareRemesh)](Docs/FaceAwareRemesh.md): Remesh a surface model to a uniform edge length while keeping its `ModelFaceID` face labels, the seams between them, and the corners where they meet.
- [SimVascular Mesh Prep (SimVascularMeshPrep)](Docs/SimVascularMeshPrep.md): Name the faces of a volume mesh and write the mesh-complete folder an svMultiPhysics case reads.
- [SeqSeg Vessel Segmentation (seqseg)](Docs/SeqSeg.md): Seed-based segmentation of vessels and other tubular structures, using the SeqSeg package and pretrained nnUNet weights. The first run installs PyTorch and nnUNet into Slicer; the PyTorch and NNUNet extensions are optional.
- [SimVascular ROM Simulation (SimVascularROM)](Docs/SimVascularROM.md): Set up, run and look at a 0D svZeroDSolver simulation of a model whose faces Mesh Prep named, with centerlines from SlicerVMTK.
- [SimVascular MultiPhysics (SimVascularMultiPhysics)](Docs/SimVascularMultiPhysics.md): Write the svMultiPhysics rigid-wall CFD case (solver.xml, mesh folder and inflow waveforms) for a model whose faces Mesh Prep named, with the boundary conditions shared with the ROM panel.

## Building

The extension is a CMake superbuild. By default it builds SimVascular's core libraries and their `sv` Python package ([svCore](https://github.com/SimVascular/svCore)), with the libraries they need that Slicer does not provide (GDCM, HDF5, FreeType, OpenCASCADE, MMG, TetGen, tinyxml2, VMTK), reusing Slicer's own VTK and ITK. It then builds the modules in `inner-build`. See `SuperBuild.cmake` and `SuperBuild/`.

```sh
cmake -S SlicerSimVascular -B build -DSlicer_DIR=/path/to/Slicer-build
cmake --build build --config Release --parallel
```

To build against a local SimVascular checkout instead of the pinned commit, add `-DSimVascular_LOCAL_SOURCE_DIR=/path/to/checkout`.

## Copied code

SV1DSolver reuses two packages of [SlicerSimVascular](https://github.com/SimVascular/SlicerSimVascular), copied
at commit [`4a52c4b`](https://github.com/SimVascular/SlicerSimVascular/tree/4a52c4bbaa9a500f0012c8488331e9546a1abc74), and SimVascular's results converter, copied from
[SimVascular](https://github.com/SimVascular/SimVascular) at commit
[`b8c30d7`](https://github.com/SimVascular/SimVascular/tree/b8c30d7d6194f16246ae9a435514cc55f6f6ab0b):

| Copied from | Copied to |
| --- | --- |
| [`SimVascularROM/svromsetup/boundary_conditions.py`, `case.py`](https://github.com/SimVascular/SlicerSimVascular/tree/4a52c4bbaa9a500f0012c8488331e9546a1abc74/SimVascularROM/svromsetup) | `SV1DSolver/svromsetup/` |
| [`SimVascularMeshPrep/svmeshcomplete/`](https://github.com/SimVascular/SlicerSimVascular/tree/4a52c4bbaa9a500f0012c8488331e9546a1abc74/SimVascularMeshPrep/svmeshcomplete) | `SV1DSolver/svmeshcomplete/` |
| [`Python/site-packages/sv_rom_extract_results/`](https://github.com/SimVascular/SimVascular/tree/b8c30d7d6194f16246ae9a435514cc55f6f6ab0b/Python/site-packages/sv_rom_extract_results) | `SV1DSolver/sv_rom_extract_results/` |

Changes made to the copies:

- [`2431ddb`](https://github.com/SimVascular/SlicerSimVascular-Kitware/commit/2431ddb): `svmeshcomplete/face_table.py` and
  `svromsetup/case.py`. A face can carry its type (cap or wall), and only a face without one is classified by its
  `cap_`/`wall_` name prefix. SimVascular models record each face's type, so their faces need not be renamed. Face
  names are also checked to be safe as file and boundary condition names. A surface case folder holds the cap files
  only, since svromutils reads any face file whose name does not start with `wall` as a cap.
- [`e265b1c`](https://github.com/SimVascular/SlicerSimVascular-Kitware/commit/e265b1c),
  [`39edbf7`](https://github.com/SimVascular/SlicerSimVascular-Kitware/commit/39edbf7): `svromsetup/results_1d.py`
  is added, and is not in SlicerSimVascular. It converts svOneDSolver's results with `sv_rom_extract_results`. The
  package's `results.py` is for svZeroDSolver only.
- [`a9cebf3`](https://github.com/SimVascular/SlicerSimVascular-Kitware/commit/a9cebf3): `svromsetup/boundary_conditions.py`
  and `svromsetup/case.py`. A Coronary kind (Ra, Ca, Ra-micro, Cim, Rv and the intramyocardial pressure) is added,
  written to SimVascular's `cort.dat`, which svromutils reads for svOneDSolver. Its constants are computed as SimVascular's `CreateCORTFileContent` computes them, but every
  block opens with the file's first line, because svromutils finds the blocks by that line.
- [`090ea82`](https://github.com/SimVascular/SlicerSimVascular-Kitware/commit/090ea82):
  `sv_rom_extract_results/post.py`.
  - The check that each branch is as long in the 1D model as on the centerlines is removed, since the 1D model is in
    cm and the centerlines in the model's units and it is not needed.
  - The check that each centerline branch's path starts at 0 is removed. A branch's path is measured from the
    bifurcation, whose last point belongs to the bifurcation, so the branch's first point is one step along it.
- [`3384075`](https://github.com/SimVascular/SlicerSimVascular-Kitware/commit/3384075):
  `sv_rom_extract_results/extract_results.py`, `parameters.py`, `post.py` and
  `svromsetup/results_1d.py`. The converter takes a `units` argument (mm or cm, cm by default as upstream), the
  units of the centerlines and volume mesh. For mm, the section area is converted from mm² to cm² before the
  flow, in cm³/s, is divided by it for the velocity on the 3D mesh.
- [`dc31db4`](https://github.com/SimVascular/SlicerSimVascular-Kitware/commit/dc31db4):
  `sv_rom_extract_results/extract_results.py`. The warning that no segment options are set is logged only when
  neither outlet nor all segments is set. The original tests `and`, so it is logged on every conversion.

## Licence

This repository is under [LICENSE.txt](LICENSE.txt). Two modules carry code
under their own licence, one of them ported third-party code; see
[THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt).

## How to cite?

See [SimVascular website](https://simvascular.github.io/).

## Contact information

See [SimVascular website](https://simvascular.github.io/).
