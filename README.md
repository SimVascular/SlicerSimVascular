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

TBD

## Contributing

TBD

## License

This project is licensed under the terms described in the [LICENSE](LICENSE) file.



