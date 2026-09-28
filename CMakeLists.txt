cmake_minimum_required(VERSION 3.20.6...3.22.6 FATAL_ERROR)

project(SlicerSimVascular)
set(EXTENSION_NAME ${PROJECT_NAME})

#-----------------------------------------------------------------------------
# Extension meta-information
set(EXTENSION_HOMEPAGE "https://www.slicer.org/wiki/Documentation/Nightly/Extensions/SlicerSimVascular")
set(EXTENSION_CONTRIBUTORS " (Kitware Inc), Anonymous (UT Austin)")
set(EXTENSION_DESCRIPTION "Open-source platform for patient-specific cardiovascular modeling and simulation. ")
set(EXTENSION_ICONURL "https://www.example.com/Slicer/Extensions/SlicerSimVascular.png")
set(EXTENSION_SCREENSHOTURLS "https://www.example.com/Slicer/Extensions/SlicerSimVascular/Screenshots/1.png")
set(EXTENSION_DEPENDS "NA") # Specified as a list or "NA" if no dependencies
set(EXTENSION_BUILD_SUBDIRECTORY inner-build)

set(SUPERBUILD_TOPLEVEL_PROJECT inner)

#-----------------------------------------------------------------------------
# Extension dependencies
find_package(Slicer REQUIRED)
include(${Slicer_USE_FILE})
mark_as_superbuild(Slicer_DIR)

#-----------------------------------------------------------------------------
# Superbuild
#
# ON by default: builds SimVascular (SimVascular/SimVascularWIP) and the
# external libraries it needs that Slicer doesn't already provide (VTK/ITK
# are reused from Slicer's own build), then re-configures/builds this
# extension itself as an inner, non-superbuild step. See SuperBuild.cmake and
# SuperBuild/External_SimVascular.cmake.
option(${EXTENSION_NAME}_SUPERBUILD "Build ${EXTENSION_NAME} and its SimVascular dependency via CMake superbuild." ON)
mark_as_advanced(${EXTENSION_NAME}_SUPERBUILD)

if(${EXTENSION_NAME}_SUPERBUILD)
  include(${CMAKE_CURRENT_SOURCE_DIR}/SuperBuild.cmake)
  return()
endif()

#-----------------------------------------------------------------------------
# The following only runs for the inner, non-superbuild configure (either
# driven by the superbuild above, or directly with
# -D${EXTENSION_NAME}_SUPERBUILD=OFF if SimVascular is already built and
# SimVascular_PYTHON_PACKAGE_DIR is supplied by hand).
set(SimVascular_PYTHON_PACKAGE_DIR "" CACHE PATH
  "Directory containing the superbuild-built SimVascular `sv` Python package. Set automatically by the superbuild; leave empty to build this extension without it.")
mark_as_advanced(SimVascular_PYTHON_PACKAGE_DIR)

#-----------------------------------------------------------------------------
# Extension modules
add_subdirectory(SVPathPlanning)
add_subdirectory(SVSegmentation)
add_subdirectory(SVSolver)
add_subdirectory(SVMeshing)
add_subdirectory(SVModeling)
add_subdirectory(SVHome)
add_subdirectory(Circle)
add_subdirectory(Ellipse)
## NEXT_MODULE

#-----------------------------------------------------------------------------
# Packaging of SimVascular and the runtime libraries it loads
#
# Installed extensions get <extension>/bin on PATH and
# <extension>/${PYTHON_SITE_PACKAGES_SUBDIR} on sys.path, which is where
# the entries below put SimVascular's DLLs and its `sv` package. Only what
# `sv` actually loads is packaged: SimVascular, VMTK, tinyxml2, OpenCASCADE
# and (on Windows) FreeType; GDCM, HDF5, MMG and TetGen are build-time only.
#
# Only implemented for Windows so far: elsewhere these projects install their
# libraries to lib/ rather than ${Slicer_THIRDPARTY_LIB_DIR}.
set(EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS)
if(SimVascular_BUILD_DIR AND WIN32)
  # Projects with a runtime-only install component are installed by CPack
  # straight from their build trees.
  list(APPEND EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS
    "${SimVascular_BUILD_DIR};SimVascular;runtime;/"
    "${SimVascular_BUILD_DIR};SimVascular;python;/"
    # sv/__init__.py
    "${SimVascular_BUILD_DIR};SimVascular;Unspecified;/"
    "${VMTK_BUILD_DIR};VMTK;RuntimeExecutables;/"
    "${tinyxml2_BUILD_DIR};tinyxml2;tinyxml2_runtime;/"
    )
  # OpenCASCADE and FreeType install everything (headers included) in a
  # single component, so only their DLLs are copied here instead.
  foreach(dir IN ITEMS "${OpenCASCADE_INSTALL_DIR}/bin" "${FreeType_INSTALL_DIR}/bin")
    install(DIRECTORY "${dir}/"
      DESTINATION ${Slicer_INSTALL_THIRDPARTY_BIN_DIR}
      COMPONENT RuntimeLibraries
      FILES_MATCHING PATTERN "*.dll"
      )
  endforeach()
elseif(SimVascular_BUILD_DIR)
  message(STATUS "Packaging SimVascular runtime libraries is not implemented on this platform yet")
endif()
set(${EXTENSION_NAME}_CPACK_INSTALL_CMAKE_PROJECTS "${EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS}" CACHE STRING "List of external projects to install" FORCE)

#-----------------------------------------------------------------------------
list(APPEND CPACK_INSTALL_CMAKE_PROJECTS "${CMAKE_BINARY_DIR};${EXTENSION_NAME};ALL;/")
list(APPEND CPACK_INSTALL_CMAKE_PROJECTS "${${EXTENSION_NAME}_CPACK_INSTALL_CMAKE_PROJECTS}")
include(${Slicer_EXTENSION_GENERATE_CONFIG})
include(${Slicer_EXTENSION_CPACK})
