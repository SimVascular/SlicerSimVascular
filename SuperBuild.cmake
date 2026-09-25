# Top-level superbuild driver, included (and returned from) by CMakeLists.txt
# when ${EXTENSION_NAME}_SUPERBUILD is ON (the default).
#
# Builds the external dependencies SimVascular needs that Slicer doesn't
# already provide (GDCM, HDF5, FreeType [Windows only], OpenCASCADE, MMG,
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
# External dependencies
#-----------------------------------------------------------------------------
# VTK_DIR / ITK_DIR / PYTHON_EXECUTABLE come from find_package(Slicer
# REQUIRED) in CMakeLists.txt (before this file is include()'d): Slicer's own
# VTK and ITK builds are reused rather than building a second copy of either.
set(SimVascular_DEPENDENCIES "")

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_GDCM.cmake)
list(APPEND SimVascular_DEPENDENCIES GDCM)

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_HDF5.cmake)
list(APPEND SimVascular_DEPENDENCIES HDF5)

if(WIN32)
  include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_FreeType.cmake)
  list(APPEND SimVascular_DEPENDENCIES FreeType)
endif()

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_OpenCASCADE.cmake)
list(APPEND SimVascular_DEPENDENCIES OpenCASCADE)

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_MMG.cmake)
list(APPEND SimVascular_DEPENDENCIES MMG)

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_TetGen.cmake)
list(APPEND SimVascular_DEPENDENCIES TetGen)

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_tinyxml2.cmake)
list(APPEND SimVascular_DEPENDENCIES tinyxml2)

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_VMTK.cmake)
list(APPEND SimVascular_DEPENDENCIES VMTK)

include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild/External_SimVascular.cmake)

#-----------------------------------------------------------------------------
# Inner (non-superbuild) configure/build of this extension itself
#-----------------------------------------------------------------------------
ExternalProject_Add(${EXTENSION_NAME}
  SOURCE_DIR ${CMAKE_SOURCE_DIR}
  BINARY_DIR ${CMAKE_BINARY_DIR}/${EXTENSION_NAME}-build
  CMAKE_ARGS
    ${ep_common_cmake_args}
    -D${EXTENSION_NAME}_SUPERBUILD:BOOL=OFF
    -DSlicer_DIR:PATH=${Slicer_DIR}
    -DSimVascular_PYTHON_PACKAGE_DIR:PATH=${SimVascular_PYTHON_PACKAGE_DIR}
  INSTALL_COMMAND ""
  DEPENDS SimVascular
  USES_TERMINAL_BUILD 1
)
