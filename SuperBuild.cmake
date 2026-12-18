# Top-level superbuild driver, included (and returned from) by CMakeLists.txt
# when ${EXTENSION_NAME}_SUPERBUILD is ON (the default).
#
# Builds the external dependencies SimVascular needs that Slicer doesn't
# already provide (GDCM, HDF5, FreeType [Windows and macOS], OpenCASCADE, MMG,
# TetGen, tinyxml2, VMTK), builds SimVascular itself (Qt-free -- see below)
# against those plus Slicer's own VTK/ITK, then re-invokes this extension's
# own CMakeLists.txt as an inner, non-superbuild ExternalProject once
# SimVascular is ready.
#
# No Qt6 install is required: SimVascular is configured with SV_BUILD_QT=OFF
# (see SuperBuild/External_SimVascular.cmake), which skips its find_package(Qt6
# REQUIRED) entirely -- the `sv` Python package this extension actually
# consumes doesn't need it, and Qt6 would otherwise have to be a separate
# install alongside whatever Qt Slicer itself was built against (Slicer is
# Qt5-based). Set Qt6_DIR only if VMTK's own (upstream, non-SimVascular)
# CMakeLists.txt turns out to need it for VMTK_USE_RENDERING.

find_package(Git REQUIRED)
include(ExternalProject)

set(Qt6_DIR "" CACHE PATH
  "Path to a Qt6 lib/cmake/Qt6 directory, only if VMTK's build needs it. Leave empty -- SimVascular itself is built with SV_BUILD_QT=OFF and needs no Qt6 at all.")

#-----------------------------------------------------------------------------
# Common CMake arguments forwarded to every external project
#-----------------------------------------------------------------------------
set(ep_common_cmake_args
  -DCMAKE_BUILD_TYPE:STRING=${CMAKE_BUILD_TYPE}
  -DCMAKE_C_COMPILER:FILEPATH=${CMAKE_C_COMPILER}
  -DCMAKE_CXX_COMPILER:FILEPATH=${CMAKE_CXX_COMPILER}
  -DCMAKE_CXX_STANDARD:STRING=17
  -DCMAKE_CXX_STANDARD_REQUIRED:BOOL=ON
  -DCMAKE_CXX_EXTENSIONS:BOOL=OFF
  -DCMAKE_POLICY_VERSION_MINIMUM:STRING=3.5
  -DBUILD_TESTING:BOOL=OFF
)

#-----------------------------------------------------------------------------
# Slicer's Python, for projects that load Slicer's VTK or ITK
#-----------------------------------------------------------------------------
# Loading Slicer's VTK runs its own find_package(Python3 3.12 ...), which
# otherwise searches the machine and can pick up another installation first
# (e.g. python.org's 3.10 on macOS). Slicer provides its Python through the
# old-style PYTHON_* variables; the root dir hint also helps FindPython find
# the headers/libraries next to a wrapper executable like PythonSlicer.
get_filename_component(_slicer_python_bin_dir "${PYTHON_EXECUTABLE}" DIRECTORY)
get_filename_component(Slicer_PYTHON_ROOT_DIR "${_slicer_python_bin_dir}" DIRECTORY)
set(ep_slicer_python_args
  -DPython3_EXECUTABLE:FILEPATH=${PYTHON_EXECUTABLE}
  -DPython3_ROOT_DIR:PATH=${Slicer_PYTHON_ROOT_DIR}
  -DPython3_INCLUDE_DIR:PATH=${PYTHON_INCLUDE_DIR}
  -DPython3_LIBRARY:FILEPATH=${PYTHON_LIBRARY}
)

#-----------------------------------------------------------------------------
# Project dependencies
#-----------------------------------------------------------------------------
# Each SuperBuild/External_<proj>.cmake declares its own dependencies and is
# included on demand by ExternalProject_Include_Dependencies() (Slicer's
# ExternalProjectDependency), starting from SimVascular. VTK_DIR / ITK_DIR /
# PYTHON_EXECUTABLE come from find_package(Slicer REQUIRED) in
# CMakeLists.txt: Slicer's own VTK and ITK builds are reused rather than
# building a second copy of either.
#
# Each dependency also publishes the directories holding its runtime
# libraries with mark_as_superbuild(... LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"),
# and SimVascular its `sv` package with "PYTHONPATH_LAUNCHER_BUILD". The inner
# build below receives those as ${SUPERBUILD_TOPLEVEL_PROJECT}_EP_LABEL_*, and
# Slicer's SlicerBlockAdditionalLauncherSettings writes them into the
# extension's AdditionalLauncherSettings.ini, so launching Slicer with it
# (e.g. via ctest or --launcher-additional-settings) can load them.

set(proj ${SUPERBUILD_TOPLEVEL_PROJECT})
set(${proj}_DEPENDS SimVascular)

ExternalProject_Include_Dependencies(${proj}
  PROJECT_VAR proj
  SUPERBUILD_VAR ${EXTENSION_NAME}_SUPERBUILD
  )

#-----------------------------------------------------------------------------
# Inner (non-superbuild) configure/build of this extension itself
#-----------------------------------------------------------------------------
ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  DOWNLOAD_COMMAND ""
  INSTALL_COMMAND ""
  SOURCE_DIR ${CMAKE_CURRENT_SOURCE_DIR}
  BINARY_DIR ${EXTENSION_BUILD_SUBDIRECTORY}
  CMAKE_CACHE_ARGS
    ${ep_common_cmake_args}
    -D${EXTENSION_NAME}_SUPERBUILD:BOOL=OFF
    -DEXTENSION_SUPERBUILD_BINARY_DIR:PATH=${${EXTENSION_NAME}_BINARY_DIR}
    -DSimVascular_PYTHON_PACKAGE_DIR:PATH=${SimVascular_PYTHON_PACKAGE_DIR}
  DEPENDS
    ${${proj}_DEPENDS}
  USES_TERMINAL_BUILD 1
  )
