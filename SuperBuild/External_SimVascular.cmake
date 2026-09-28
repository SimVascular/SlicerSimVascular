# Builds SimVascular (SimVascular/SimVascularWIP) as a superbuild dependency
# of this Slicer extension, with its own SimVascular_SUPERBUILD turned off so
# it configures against the dependencies built above instead of fetching its
# own (in particular, VTK and ITK are Slicer's own builds -- see
# SuperBuild.cmake -- rather than a second, separately-built copy of either).
#
# Only the `sv` Python extension module (SV_WRAP_PYTHON, the default) is
# consumed today: Source/sv1, sv3, vtkSV, and the Python bindings on top of
# them don't link Qt, so the built module can be imported into Slicer's own
# (Qt5-based) Python process without pulling in a second, conflicting Qt.
# Built with SV_BUILD_QT=OFF so no Qt6 install is required at all. That
# option, and the fixes needed to build against Slicer's VTK, aren't in
# SimVascularWIP's `main` yet: SimVascular_GIT_TAG below points at the
# slicer-compat branch, which has them.
set(proj SimVascular)

set(${proj}_DEPENDS
  GDCM
  HDF5
  OpenCASCADE
  MMG
  TetGen
  tinyxml2
  VMTK
  )

ExternalProject_Include_Dependencies(${proj} PROJECT_VAR proj DEPENDS_VAR ${proj}_DEPENDS)

# For active co-development against a local SimVascular checkout, point
# -DSimVascular_SOURCE_DIR=/path/to/checkout at configure time instead of
# letting this clone its own copy.
set(SimVascular_GIT_REPOSITORY "https://github.com/SimVascular/SimVascularWIP.git" CACHE STRING
  "SimVascular git repository to clone when SimVascular_SOURCE_DIR is not set.")
set(SimVascular_GIT_TAG "c823149d03bed350a4d51ae797d9023a1985c063" CACHE STRING
  "SimVascular commit/tag/branch to clone when SimVascular_SOURCE_DIR is not set.")
set(SimVascular_SOURCE_DIR "" CACHE PATH
  "Path to an existing SimVascular checkout to build from (skips the git clone) -- for local co-development.")
mark_as_advanced(SimVascular_GIT_REPOSITORY SimVascular_GIT_TAG SimVascular_SOURCE_DIR)

if(SimVascular_SOURCE_DIR)
  set(SimVascular_ep_source_args
    SOURCE_DIR     ${SimVascular_SOURCE_DIR}
    DOWNLOAD_COMMAND ""
  )
else()
  set(SimVascular_ep_source_args
    GIT_REPOSITORY ${SimVascular_GIT_REPOSITORY}
    GIT_TAG        ${SimVascular_GIT_TAG}
    GIT_SHALLOW    TRUE
    GIT_PROGRESS   TRUE
    SOURCE_DIR     ${CMAKE_CURRENT_BINARY_DIR}/SimVascular
  )
endif()

# Slicer exposes its own Python via the old-style PYTHON_EXECUTABLE variable;
# SimVascular's CMakeLists uses the modern FindPython module (Python_* /
# Python3_*), which needs an explicit root dir hint to reliably find the
# matching headers/libs next to a wrapper executable like PythonSlicer.
get_filename_component(_simvascular_python_bin_dir "${PYTHON_EXECUTABLE}" DIRECTORY)
get_filename_component(_simvascular_python_root_dir "${_simvascular_python_bin_dir}" DIRECTORY)

# SimVascular's own superbuild never installs itself either (see its
# SuperBuild/CMakeLists.txt: INSTALL_COMMAND ""): the built `sv` Python
# package is consumed straight out of the build tree, under
# lib/python3.12/site-packages/sv (matching Slicer's pinned Python 3.12), or
# lib/site-packages/sv on Windows, following VTK's
# vtk_module_python_default_destination() layout.
set(SimVascular_BUILD_DIR ${CMAKE_CURRENT_BINARY_DIR}/SimVascular-build)
if(WIN32)
  set(SimVascular_PYTHON_PACKAGE_DIR ${SimVascular_BUILD_DIR}/lib/site-packages)
else()
  set(SimVascular_PYTHON_PACKAGE_DIR ${SimVascular_BUILD_DIR}/lib/python3.12/site-packages)
endif()

# On Linux and macOS, put SimVascular's shared libraries where an installed
# Slicer extension's loader looks for them (lib/Slicer-X.Y). On Windows they
# are DLLs in bin/, which is already on PATH.
set(SimVascular_INSTALL_LIBRARY_ARGS)
if(NOT WIN32)
  set(SimVascular_INSTALL_LIBRARY_ARGS
    -DSV_INSTALL_LIBRARY_DIR:STRING=${Slicer_THIRDPARTY_LIB_DIR}
    )
endif()

ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  ${SimVascular_ep_source_args}
  BINARY_DIR ${SimVascular_BUILD_DIR}
  CMAKE_ARGS
    ${ep_common_cmake_args}
    -DSimVascular_SUPERBUILD:BOOL=OFF
    ${SimVascular_INSTALL_LIBRARY_ARGS}
    -DSV_WRAP_PYTHON:BOOL=ON
    -DSV_BUILD_QT:BOOL=OFF
    -DBUILD_SHARED_LIBS:BOOL=ON
    -DPython_EXECUTABLE:FILEPATH=${PYTHON_EXECUTABLE}
    -DPython_ROOT_DIR:PATH=${_simvascular_python_root_dir}
    -DPython3_EXECUTABLE:FILEPATH=${PYTHON_EXECUTABLE}
    -DPython3_ROOT_DIR:PATH=${_simvascular_python_root_dir}
    # Reuse Slicer's own VTK and ITK instead of building a second copy of
    # either (set alongside find_package(Slicer REQUIRED) in SuperBuild.cmake).
    -DVTK_DIR:PATH=${VTK_DIR}
    -DITK_DIR:PATH=${ITK_DIR}
    # Dependencies built above, not provided by Slicer.
    -DGDCM_DIR:PATH=${GDCM_DIR}
    -DHDF5_DIR:PATH=${HDF5_DIR}
    -DOpenCASCADE_DIR:PATH=${OpenCASCADE_DIR}
    -DMMG_DIR:PATH=${MMG_DIR}
    -DMMG_INCLUDE_DIR:PATH=${MMG_INCLUDE_DIR}
    -DTETGEN_INCLUDE_DIR:PATH=${TETGEN_INCLUDE_DIR}
    -DTETGEN_LIBRARY:FILEPATH=${TETGEN_LIBRARY}
    -Dtinyxml2_DIR:PATH=${tinyxml2_DIR}
    -DVMTK_DIR:PATH=${VMTK_DIR}
  INSTALL_COMMAND ""
  DEPENDS ${${proj}_DEPENDS}
  USES_TERMINAL_DOWNLOAD 1
  USES_TERMINAL_UPDATE   1
  USES_TERMINAL_BUILD    1
)

#-----------------------------------------------------------------------------
# Launcher setting specific to build tree

# library paths: vtkSV*/SV* libraries land in bin/<config> on Windows
# (multi-config) and in SV_INSTALL_LIBRARY_DIR elsewhere.
if(WIN32)
  set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
    ${SimVascular_BUILD_DIR}/bin/<CMAKE_CFG_INTDIR>
    )
else()
  set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
    ${SimVascular_BUILD_DIR}/${Slicer_THIRDPARTY_LIB_DIR}
    )
endif()
mark_as_superbuild(
  VARS ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
  LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"
  )

# pythonpath: the `sv` package
set(${proj}_PYTHONPATH_LAUNCHER_BUILD
  ${SimVascular_PYTHON_PACKAGE_DIR}
  )
mark_as_superbuild(
  VARS ${proj}_PYTHONPATH_LAUNCHER_BUILD
  LABELS "PYTHONPATH_LAUNCHER_BUILD"
  )

#-----------------------------------------------------------------------------
# Packaged by the inner build (see EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS in
# the top-level CMakeLists.txt)
mark_as_superbuild(VARS SimVascular_BUILD_DIR:PATH)
