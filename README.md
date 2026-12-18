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

[Docs/Development.md](Docs/Development.md) covers the development workflow: launching Slicer on the build, changing a Python module or svCore, what to rebuild for each, and running the tests.

## Roadmap

The plan is to publish svCore's `sv` package on PyPI, as VMTK is for SlicerVMTK. The extension would then install `sv` with pip when a module first needs it, and stop building svCore and its libraries in a superbuild. That would mean:

- Building the extension only means building the Circle and Ellipse markups and copying the Python modules, which takes minutes rather than an hour or more.
- Changing a Python module needs no build at all. You add the checkout's folders to a Slicer release, with nothing to delete from an installed extension.
- svCore is changed and tested in its own repository. The extension moves to a new svCore release by changing the `sv` version it requires, in place of the pinned commit.
- `sv` links against VTK and ITK, so its wheels have to work with the VTK and ITK of each Slicer release the extension supports.

Until then, the superbuild above is how `sv` gets into Slicer.

## Copied code

SV1DSolver's `sv_rom_extract_results` is SimVascular's results converter, copied from
[SimVascular](https://github.com/SimVascular/SimVascular) at commit
[`b8c30d7`](https://github.com/SimVascular/SimVascular/tree/b8c30d7d6194f16246ae9a435514cc55f6f6ab0b/Python/site-packages/sv_rom_extract_results)
(`Python/site-packages/sv_rom_extract_results/`). `SV1DSolverLib/results_1d.py` converts svOneDSolver's results with it.

Changes made to the copy:

- [`eb425b3`](https://github.com/SimVascular/SlicerSimVascular/commit/eb425b3): `post.py`.
  - The check that each branch is as long in the 1D model as on the centerlines is removed, since the 1D model is in
    cm and the centerlines in the model's units and it is not needed.
  - The check that each centerline branch's path starts at 0 is removed. A branch's path is measured from the
    bifurcation, whose last point belongs to the bifurcation, so the branch's first point is one step along it.
- [`b61438d`](https://github.com/SimVascular/SlicerSimVascular/commit/b61438d): `extract_results.py`, `parameters.py`
  and `post.py`. The converter takes a `units` argument (mm or cm, cm by default as upstream), the units of the
  centerlines and volume mesh. For mm, the section area is converted from mm² to cm² before the flow, in cm³/s, is
  divided by it for the velocity on the 3D mesh.
- [`c57a7c7`](https://github.com/SimVascular/SlicerSimVascular/commit/c57a7c7): `extract_results.py`. The warning that
  no segment options are set is logged only when neither outlet nor all segments is set. The original tests `and`,
  so it is logged on every conversion.

The SimVascular-Kitware modules were developed in
[SlicerSimVascular-Kitware](https://github.com/SimVascular/SlicerSimVascular-Kitware) and merged here with their
history. SV1DSolver had its own copies of `svromsetup` and `svmeshcomplete` there. Their changes, a face's cap or wall
kind ([`9074082`](https://github.com/SimVascular/SlicerSimVascular/commit/9074082)) and the Coronary condition
([`e659c2b`](https://github.com/SimVascular/SlicerSimVascular/commit/e659c2b)), are now in the packages themselves.

## Licence

This repository is under [LICENSE.txt](LICENSE.txt). Two modules carry code
under their own licence, one of them ported third-party code; see
[THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt).

## How to cite?

See [SimVascular website](https://simvascular.github.io/).

## Contact information

See [SimVascular website](https://simvascular.github.io/).
