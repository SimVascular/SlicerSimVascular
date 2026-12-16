# Virtual Stent (SDFStent)

## Summary

Simulate stent deployment using SDFStent algorithm (provided by [svMorph](https://github.com/SimVascular/svMorph) Python package).

![](SDFStent01.jpg)

![](SDFStent02.jpg)

## Tutorial

- Go to `Sample Data` module and in `SimVascular` category click `Vessel01`. This loads a vessel segmentation and centerline. For using on your own data: segmentation can be created using `Segment Editor` module, centerline can be automatically created using `SlicerVMTK` extension's `Extract Centerline` module.
- Go to `Virtual Stent (SDFStent)` module
- Select `Vessel segment` -> `Vessel01 Segmentation`
- Select `Segment` -> `aorta`
- Select `Centerline curve` -> `Vessel01 Centerline`
- Select stent location by clicking the arrow button in the `Stent center point` row, then click on the stenosis (the narrowing where stent placement will be simulated)

![](SDFStentCenterPoint.jpg)

- Click the `Update` button to expand the vessel (deploy the stent). The generated expanded vessel model should be visible in about 10-20 seconds. First time it may take a few minutes to download require Python packages.
- Click the checkbox on the `Update` button to make the model update automatically whenever any parameter is changed.
- Increase and decrease the `Stent target radius` and other parameters. The generated mesh will be updated accordingly.

![](SDFStentAutoUpdate.jpg)

## Compute backend

The Advanced section's `Compute backend` chooses the library svMorph computes the deployment with, and `Force CPU` keeps that computation off the GPU. The deployed shape is the same whatever is selected, to within about a hundredth of a millimeter; what differs is how long it takes. A stent on the small `Vessel01` sample deploys in a little over a second with JAX and in a tenth of a second with Warp on a GPU (NVIDIA RTX 3090), and the difference grows with the mesh.

The choice takes svMorph 0.2.0, which the module installs from PyPI at the first deployment, replacing an older svMorph.

| Backend | What it is | With `Force CPU` |
|---|---|---|
| `Automatic` | svMorph's own choice: Warp if it is installed and finds a CUDA GPU, JAX otherwise. The default. | JAX |
| `JAX` | svMorph's reference implementation. Slicer installs the CPU build of JAX. | No change, unless a JAX with CUDA was installed by hand |
| `Warp` | [NVIDIA Warp](https://github.com/NVIDIA/warp). On a CUDA GPU the whole deployment step runs on the GPU. | Warp's CPU kernels |
| `NumPy` | Nothing compiled, and the only one a web browser (SlicerWeb) can load. Listed only where the installed svMorph has a NumPy backend, which svMorph 0.2.0 does not. | No change |

- **Warp is installed the first time it is selected** (the `warp-lang` package, a download of about 150 MB; it depends on nothing but NumPy, so it does not replace any package Slicer came with). From then on `Automatic` uses it too on a computer with a CUDA GPU.
- **A selected backend that cannot be loaded fails the deployment** and says why, instead of quietly running with another. The log shows what ran: `Computing with Warp (cuda:0)`. A backend that the installed svMorph does not have at all — `NumPy` from a scene saved elsewhere, say — is computed with svMorph's automatic choice, and the log says that the selection was ignored.
- **In a web browser neither JAX nor Warp can be loaded.** SlicerWeb builds the extension with the `SlicerWeb` branch of [lassoan/svMorph](https://github.com/lassoan/svMorph), which is svMorph's main branch with a NumPy backend added; there `Automatic` computes with NumPy.
- **The views are updated at most ten times a second during a deployment**, not after every step: updating the models and redrawing takes longer than a whole step does with JAX or Warp.

## References

[svMorph: Interactive geometry-editing tools for virtual patient-specific vascular anatomies](https://arxiv.org/abs/2210.07087)

```
@misc{pham2022svmorphinteractivegeometryeditingtools,
      title={svMorph: Interactive geometry-editing tools for virtual patient-specific vascular anatomies}, 
      author={Jonathan Pham and Sofia Wyetzner and Martin R. Pfaller and David W. Parker and Doug L. James and Alison L. Marsden},
      year={2022},
      eprint={2210.07087},
      archivePrefix={arXiv},
      primaryClass={physics.med-ph},
      url={https://arxiv.org/abs/2210.07087}, 
}
```
