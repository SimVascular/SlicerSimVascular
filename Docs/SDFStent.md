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
- Click the checkbox on the `Update` button to make the model update automatically whenever any parameter is changed. The checkbox is saved with the scene: a scene saved with it on opens with it on, and the stent then follows the center point as soon as it is moved (nothing is deployed just for opening the scene).
- Increase and decrease the `Stent target radius` and other parameters. The generated mesh will be updated accordingly.

![](SDFStentAutoUpdate.jpg)

## Flared (funnel/trumpet shaped) stent

By default the stent radius is uniform along its length (svMorph's "pill" shape). One or both ends of the stent can be flared into a funnel/trumpet shape:

- `Flared end`: which ends of the stent are flared. An end is named relative to the direction of the input centerline: `Centerline start` is the stent end that is closer to the first point of the centerline curve, `Centerline end` the opposite one. `Symmetric` flares both ends alike, with one radius and one length; `Centerline start and end` flares both, each with a radius and a length of its own. Select `None` for a uniform-radius stent. Only the inputs that the selection uses are shown.
- `Flare radius`: stent radius at the tip of the flared end (typically larger than the `Stent target radius`, but a smaller value can be used for a tapered stent).
- `Flare length`: length of the transition from the `Stent target radius` to the `Flare radius`, measured along the centerline from the flared stent end. The transition uses a smoothstep profile.
- `Start flare radius`, `Start flare length`, `End flare radius`, `End flare length`: the same two for each end, with `Centerline start and end`. If the two transitions are long enough to reach each other, their radius changes add up.

During deployment the whole radius profile is expanded proportionally, so when the stent body reaches the target radius, the flared end reaches the flare radius. The optional stent transform output warps the straight stent model accordingly, so a stent mesh transformed with it becomes flared as well.

Internally the stent surface is modeled by svMorph's variable-radius capsule-chain signed distance field: one radius per stent axis vertex, interpolated smoothly along the stent axis, so arbitrary radius profiles (not just flares) can be produced programmatically via `svmorph.core.stent_radius_profile` (from control points) or `svmorph.core.flared_stent_radius_profile`. The radius is taken off the distance to the stent axis as a whole, not segment by segment, so the profile can express concave features — a narrowing between two wide parts stays a narrowing — and the stent surface does not ripple from one axis segment to the next. The two stent ends are closed by flattened half ellipsoids instead of half spheres, which rounds off a flared end smoothly without inflating a large spherical bulge around the vessel beyond the stent end. The cap height is adjustable in the Advanced section (`End cap height fraction`): the axial semi-axis of the two caps as a fraction of the stent radius at that end, 0.35 by default; 1.0 reproduces svMorph's original spherical caps (pill shape). svMorph has this shape since version 0.1.3; the module installs the svMorph it needs automatically (see [Compute backend](#compute-backend) for which).

## Compute backend

The Advanced section's `Compute backend` chooses what svMorph computes the deployment with: the library, and for Warp whether it is kept off the GPU. The deployed shape is the same whatever is selected, to within about a hundredth of a millimeter; what differs is how long it takes. A stent on the small `Vessel01` sample deploys in a little over a second with JAX and in a tenth of a second with Warp on a GPU (NVIDIA RTX 3090), and the difference grows with the mesh.

The choice takes svMorph 0.2.0, which the module installs from PyPI at the first deployment, replacing an older svMorph.

| Backend | What it is |
|---|---|
| `Automatic` | svMorph's own choice: Warp if it is installed and finds a CUDA GPU, and its reference implementation otherwise, which is JAX, or NumPy where JAX is not installed. The default. |
| `Warp` | [NVIDIA Warp](https://github.com/NVIDIA/warp). On a CUDA GPU the whole deployment step runs on the GPU; on a computer without one, Warp's CPU kernels, on one CPU core. |
| `Warp (CPU)` | Warp kept off the GPU: its CPU kernels on a computer that has a GPU too. To see how long a deployment takes without one, or to leave the GPU to something else. |
| `JAX` | svMorph's reference implementation. Slicer installs the CPU build of JAX. |
| `NumPy` | Nothing compiled, and the one a web browser (SlicerWeb) can always load. Listed only where the installed svMorph has a NumPy backend, which svMorph 0.2.0 does not. |

- **A choice is a library and where it runs, in one name.** They used to be two settings, the library and a `Force CPU` check box, and half of what the two could say together meant nothing — NumPy has no GPU to be kept off, and the JAX that Slicer installs has none either — or something roundabout: `Automatic` with the box checked was JAX, and where there was no JAX it was left to svMorph, which settled on Warp and the GPU with the box checked. A list whose entries name the device cannot say that. There is no `JAX (CPU)` entry: whoever installed a JAX with CUDA by hand and wants it kept off the GPU can set `JAX_PLATFORMS=cpu`. A scene saved with the check box loads with the box forgotten and the library as it was.
- **Warp is installed the first time it is selected** (the `warp-lang` package, a download of about 150 MB; it depends on nothing but NumPy, so it does not replace any package Slicer came with). From then on `Automatic` uses it too on a computer with a CUDA GPU.
- **A selected backend that cannot be loaded fails the deployment** and says why, instead of quietly running with another. The log shows what ran: `Computing with Warp (cuda:0)`. A backend that the installed svMorph does not have at all — `NumPy` from a scene saved elsewhere, say — is computed with svMorph's automatic choice, and the log says that the selection was ignored.
- **In a web browser JAX cannot be loaded, and neither can Warp unless SlicerWeb supplies one.** SlicerWeb builds the extension with the `SlicerWeb` branch of [lassoan/svMorph](https://github.com/lassoan/svMorph), which is svMorph's main branch with a NumPy backend added; there `Automatic` computes with NumPy, and a named `JAX` or `Warp` that cannot be loaded fails the deployment as it does anywhere.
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
