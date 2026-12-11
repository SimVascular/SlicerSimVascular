# SlicerSimVascular-Kitware

> [!WARNING]
> Note that this is a WIP repository for the migration of SimVascular GUI functionality into a new set of 3D Slicer modules. Already published SimVascular-related Slicer modules live in the public repository https://github.com/SimVascular/SlicerSimVascular. Once these modules are complete, they will be merged into that repository and published open-source.

[![License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![3D Slicer](https://img.shields.io/badge/3D%20Slicer-compatible-brightgreen.svg)](https://www.slicer.org/)

[SimVascular](https://github.com/SimVascular/SimVascular) is a widely used open-source platform for patient-specific cardiovascular modeling and simulation.

This repository is a 3D Slicer extension that includes and modernizes the SV workflows for path planning, segmentation, model construction, and meshing. By leveraging 3D Slicer as the integration environment, this extension modernizes the user experience, streamlines development, and enables the cardiovascular research community to take advantage of a broader set of medical imaging, visualization, and extension capabilities.

## Features

- **Path Planning** – Define vessel centerline paths from medical imaging data
- **Segmentation** – Perform vessel segmentation along planned paths 
- **Model Construction** – Build 3D solid models of cardiovascular anatomy from segmented contours
- **Solver** - Use Reduced-Order Modeling (ROM) Solvers
- **Meshing** – Generate finite element meshes suitable for computational fluid dynamics (CFD) simulation

## Installation

### Prerequisites

- [3D Slicer](https://download.slicer.org/) (version 5.x or later recommended)

### Install via Extension Manager

1. Open 3D Slicer
2. Navigate to **View → Extension Manager**
3. Search for `SlicerSimVascular`
4. Click **Install** and restart Slicer when prompted

### Install from Source

```bash
git clone https://github.com/SimVascular/SlicerSimVascular-Kitware.git
```

Then load the extension into Slicer via **Edit → Application Settings → Modules → Additional module paths**.


## Documentation

### Copied code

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

## Contributing

TBD

## License

This project is licensed under the terms described in the [LICENSE](LICENSE) file.



