# Developing the extension

How to build the extension, change its Python modules, change svCore, and launch Slicer
on the result. Paths below use `<build>` for the extension's build folder and `<Slicer-build>`
for Slicer's.

## What gets built

The extension is a CMake superbuild. The first build of `<build>`:

1. Builds the libraries svCore needs that Slicer does not provide: GDCM, HDF5, FreeType,
   OpenCASCADE, MMG, TetGen, tinyxml2 and VMTK (`SuperBuild/External_*.cmake`).
2. Clones [svCore](https://github.com/SimVascular/svCore) at the commit pinned by
   `SimVascular_GIT_TAG` in `SuperBuild/External_SimVascular.cmake`, and builds its `sv` Python
   package in `<build>/SimVascular-build`. svCore uses Slicer's own VTK, ITK and Python, so `sv`
   can be imported inside Slicer.
3. Builds this repository's modules in `<build>/inner-build`. Building them compiles the
   Circle and Ellipse markups and copies every scripted module (`.py` files, UI files, icons
   and the packages beside them) into
   `<build>/inner-build/lib/Slicer-X.Y/qt-scripted-modules`.

It also writes `<build>/inner-build/AdditionalLauncherSettings.ini`, which tells the Slicer
launcher where `sv` and the libraries it loads are.

| You change | You rebuild | Time |
| --- | --- | --- |
| A Python module, its `.ui` file or a package beside it | `<build>/inner-build` | seconds |
| svCore | `<build>/SimVascular-build`, then restart Slicer | minutes |
| The pinned svCore commit, or Slicer's VTK/ITK | the whole superbuild, `<build>` | an hour or more |

You do not have to rebuild svCore for each new Slicer build, as long as that build keeps the same VTK,
ITK and Python. If Slicer's VTK or ITK changes, rebuild the whole superbuild.

## First build

You need a Slicer build tree (Slicer built from source, of the version you develop against),
CMake, Git and the compiler that Slicer was built with.

```sh
cmake -S SlicerSimVascular -B <build> -DSlicer_DIR=<Slicer-build>
cmake --build <build> --config Release --parallel
```

On Linux and macOS, also pass `-DCMAKE_BUILD_TYPE=Release` to the first command.
`--config Release` applies to Visual Studio and Xcode.

To build svCore from a checkout of your own rather than the pinned clone, add
`-DSimVascular_LOCAL_SOURCE_DIR=/path/to/svCore` (see [Changing svCore](#changing-svcore)).

## Launching Slicer on the build

```sh
<Slicer-build>/Slicer \
  --launcher-additional-settings <build>/inner-build/AdditionalLauncherSettings.ini \
  --additional-module-paths \
    <build>/inner-build/lib/Slicer-X.Y/qt-scripted-modules \
    <build>/inner-build/lib/Slicer-X.Y/qt-loadable-modules
```

On Windows, use `Slicer.exe` and `qt-loadable-modules/Release`. Both are needed:

- The launcher settings put `sv` on the Python path and its libraries on the library path.
  Without them, `import sv` fails.
- The module paths make Slicer find the modules. Without them, `import sv` works, but no
  module appears.

To launch without the command-line arguments, add the two module folders under **Edit >
Application Settings > Modules > Additional module paths**. The launcher settings still have to
be passed with `--launcher-additional-settings`.

## Changing a Python module

1. Edit the module in this repository.
2. Rebuild the inner build, which copies your changes into place:

   ```sh
   cmake --build <build>/inner-build --config Release
   ```

3. Reload the module or restart Slicer, as below.

**Don't point `--additional-module-paths` at the source folders instead of the build tree.**
The launcher settings put the build tree's `qt-scripted-modules` folder on the Python path. A
module file is then loaded from your source folder, but the packages it imports (`SVHomeLib`,
`SV1DSolverLib`, `svromsetup` and so on) still come from the build tree. The panel runs your
new code against the previous build's packages, which may fail or may quietly look right. The
same happens with an installed SimVascular extension, whose folder comes first on the path.
Check with:

```python
import svromsetup, SV1DSolverLib; print(svromsetup.__file__, SV1DSolverLib.__file__)
```

**Reload or restart.** With **Edit > Application Settings > Developer > Enable developer mode**
on, each module's panel has **Reload** and **Reload and Test** buttons.

- **Reload** runs the module's own `.py` file again. That is enough after changing that file.
- The packages it imports stay as they were first imported. Restart Slicer after changing
  them: a `...Lib` folder, `svromsetup`, `svmeshcomplete`, `svmpsetup` or `svremesh`.

**Modules that do not need `sv`.** SDFStent, PaintModel, FaceAwareRemesh, SimVascularMeshPrep,
SeqSeg, SimVascularROM and SimVascularMultiPhysics do not import `sv`. To work on them alone, you
can add their source folders to a plain Slicer, without this build. The SV workflow modules
(SVHome, SVPathPlanning, SVSegmentation, SVModeling, SVMeshing, SV1DSolver) need the build.

## Changing svCore

1. Point the build at your svCore checkout, and reconfigure:

   ```sh
   cmake -DSimVascular_LOCAL_SOURCE_DIR=/path/to/svCore <build>
   cmake --build <build> --config Release --parallel
   ```

   If `<build>` has built svCore from the pinned clone before, first delete
   `<build>/SimVascular-build/CMakeCache.txt` and `<build>/SimVascular-build/CMakeFiles`.
   Delete them again when switching back.

2. After each change to svCore, rebuild only svCore:

   ```sh
   cmake --build <build>/SimVascular-build --config Release --parallel
   ```

   Rebuilding the whole superbuild doesn't always notice changes in a local checkout. Rebuilding
   `SimVascular-build` itself always does. The launcher settings already point at
   `SimVascular-build`, so the rebuilt `sv` is picked up the next time Slicer starts.

3. Restart Slicer. `sv`'s compiled modules can't be reloaded in a running session.

On Windows, **close Slicer before rebuilding svCore**. A running Slicer, or a `python.exe` left
behind by one, keeps svCore's DLLs locked, and the link fails with `LNK1104`. Check Task Manager
for leftover `SlicerApp-real.exe` and `python.exe` processes.

### Moving the extension to a new svCore commit

Once a change is merged into svCore, update `SimVascular_GIT_TAG` in
`SuperBuild/External_SimVascular.cmake` to its commit, in a pull request here. The factory
builds from that pin.

`SimVascular_GIT_TAG` is a cache variable, so an existing build folder keeps the commit it was
configured with. To build a new pin in an existing folder, drop the cached value:

```sh
cmake -USimVascular_GIT_TAG <build>
cmake --build <build> --config Release --parallel
```

## Testing

**Headless suites.** The packages beside SimVascularMeshPrep, SimVascularROM,
SimVascularMultiPhysics and FaceAwareRemesh have unit tests that need only numpy and VTK. Neither
Slicer nor a build is needed. `AGENTS.md` says how to run them.

**Module self-tests** run inside Slicer:

- **From the panel:** with developer mode on, use the module's **Reload and Test** button.
- **From the command line:** launch as above and add
  `--python-code "slicer.selfTests['SV1DSolver']()"`, with the module's name.

The superbuild configures the inner build with `BUILD_TESTING=OFF`, so `ctest` in
`<build>/inner-build` lists no tests.
