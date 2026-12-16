cmake_minimum_required(VERSION 3.20.6...3.22.6 FATAL_ERROR)

# The name the Slicer Extensions Index knows this extension by (SimVascular.json).
project(SimVascular)
set(EXTENSION_NAME ${PROJECT_NAME})

#-----------------------------------------------------------------------------
# Extension meta-information
set(EXTENSION_HOMEPAGE "https://github.com/SimVascular/SlicerSimVascular")
set(EXTENSION_CONTRIBUTORS "Alison Marsden (Cardiovascular Biomechanics Computation Lab, Stanford University), Bohan Jeff Li (Cardiovascular Biomechanics Computation Lab, Stanford University), Numi Sveinsson Cepero (UT Austin), Kitware Inc.")
set(EXTENSION_DESCRIPTION "SimVascular for 3D Slicer: path planning, segmentation, modeling, meshing and simulation set-up for patient-specific cardiovascular modeling, from the Marsden lab, its associates and Kitware.")
set(EXTENSION_ICONURL "https://github.com/SimVascular/SlicerSimVascular/raw/main/SimVascular.png")
# TODO: Update with real screenshot URL
set(EXTENSION_SCREENSHOTURLS "https://github.com/SimVascular/SlicerSimVascular/raw/main/Docs/SDFStent01.jpg https://github.com/SimVascular/SlicerSimVascular/raw/main/Docs/SDFStent02.jpg")
set(EXTENSION_DEPENDS "SegmentMesher") # Specified as a list or "NA" if no dependencies. SVMeshing uses SegmentMesher when it is installed.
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
add_subdirectory(SV1DSolver)
add_subdirectory(SVMeshing)
add_subdirectory(SVModeling)
add_subdirectory(SVHome)
add_subdirectory(Circle)
add_subdirectory(Ellipse)
add_subdirectory(SDFStent)
add_subdirectory(PaintModel)
add_subdirectory(FaceAwareRemesh)
add_subdirectory(SimVascularMeshPrep)
add_subdirectory(SeqSeg)
add_subdirectory(SimVascularROM)
add_subdirectory(SimVascularMultiPhysics)
## NEXT_MODULE

#-----------------------------------------------------------------------------
# Packaging of SimVascular and the runtime libraries it loads
#
# The `sv` package goes in <extension>/${PYTHON_SITE_PACKAGES_SUBDIR}, which
# installed extensions get on sys.path. The libraries it loads go where the
# loader looks for an installed extension's libraries: <extension>/bin (on
# PATH) for Windows DLLs, <extension>/${Slicer_THIRDPARTY_LIB_DIR} (on
# LD_LIBRARY_PATH/DYLD_LIBRARY_PATH) for Linux/macOS shared libraries, where
# SimVascular and VMTK are configured to install them (see their
# SuperBuild/External_*.cmake). Only what `sv` actually loads is packaged:
# SimVascular, VMTK, tinyxml2, OpenCASCADE and (on Windows and macOS) FreeType; GDCM,
# HDF5, MMG and TetGen are build-time only.
set(EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS)
if(SimVascular_BUILD_DIR)
  # Where in the package the projects below install: the extension's own
  # folder inside the application bundle on macOS, the top level elsewhere.
  # CPack appends this to its staging directory as is, so it must start with
  # a slash.
  set(_sv_package_subdir "/")
  if(APPLE)
    set(_sv_package_subdir "/${Slicer_INSTALL_ROOT}${Slicer_BUNDLE_EXTENSIONS_LOCATION}")
  endif()

  # Projects with a runtime-only install component are installed by CPack
  # straight from their build trees.
  list(APPEND EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS
    "${SimVascular_BUILD_DIR};SimVascular;runtime;${_sv_package_subdir}"
    "${SimVascular_BUILD_DIR};SimVascular;python;${_sv_package_subdir}"
    # sv/__init__.py
    "${SimVascular_BUILD_DIR};SimVascular;Unspecified;${_sv_package_subdir}"
    )
  if(WIN32)
    list(APPEND EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS
      "${VMTK_BUILD_DIR};VMTK;RuntimeExecutables;/"
      "${tinyxml2_BUILD_DIR};tinyxml2;tinyxml2_runtime;/"
      )
  else()
    list(APPEND EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS
      "${VMTK_BUILD_DIR};VMTK;RuntimeLibraries;${_sv_package_subdir}"
      )
  endif()

  # The rest install everything (headers included) in a single component,
  # or into lib/ rather than ${Slicer_THIRDPARTY_LIB_DIR}, so only their
  # shared libraries are copied here instead.
  if(WIN32)
    foreach(dir IN ITEMS "${OpenCASCADE_INSTALL_DIR}/bin" "${FreeType_INSTALL_DIR}/bin")
      install(DIRECTORY "${dir}/"
        DESTINATION ${Slicer_INSTALL_THIRDPARTY_BIN_DIR}
        COMPONENT RuntimeLibraries
        FILES_MATCHING PATTERN "*.dll"
        )
    endforeach()
  else()
    set(_sv_library_dirs "${OpenCASCADE_INSTALL_DIR}/lib" "${tinyxml2_INSTALL_DIR}/lib")
    if(APPLE)
      # Vendored on macOS only; Linux uses the system FreeType.
      list(APPEND _sv_library_dirs "${FreeType_INSTALL_DIR}/lib")
    endif()
    foreach(dir IN LISTS _sv_library_dirs)
      install(DIRECTORY "${dir}/"
        DESTINATION ${Slicer_INSTALL_THIRDPARTY_LIB_DIR}
        COMPONENT RuntimeLibraries
        FILES_MATCHING PATTERN "*.so*" PATTERN "*.dylib"
        PATTERN "cmake" EXCLUDE
        PATTERN "pkgconfig" EXCLUDE
        )
    endforeach()
  endif()

  if(APPLE)
    # Slicer's macOS packaging "fixup" rewrites library references to @rpath
    # and copies in any it resolves from outside the package. Let it process
    # the `sv` Python modules, find our libraries, and keep both where they
    # were installed rather than in Slicer's own lib folder.
    #
    # The fixup's candidates are globs relative to the install prefix. Its
    # default pattern for the extension's ${Slicer_THIRDPARTY_LIB_DIR}
    # ("<dir>/[^/]+") is a regex rather than a glob and matches nothing, so
    # our libraries there are listed explicitly too.
    set(_sv_bundle_dir "${Slicer_INSTALL_ROOT}${Slicer_BUNDLE_EXTENSIONS_LOCATION}")
    set(${EXTENSION_NAME}_FIXUP_BUNDLE_CANDIDATES_PATTERNS
      "${_sv_bundle_dir}${PYTHON_SITE_PACKAGES_SUBDIR}/sv/*.so"
      "${_sv_bundle_dir}${Slicer_THIRDPARTY_LIB_DIR}/*.dylib"
      CACHE STRING "Additional files for the macOS packaging fixup to process" FORCE)
    set(${EXTENSION_NAME}_FIXUP_BUNDLE_LIBRARY_DIRECTORIES
      "${SimVascular_BUILD_DIR}/${Slicer_THIRDPARTY_LIB_DIR}"
      "${VMTK_INSTALL_DIR}/${Slicer_THIRDPARTY_LIB_DIR}"
      "${OpenCASCADE_INSTALL_DIR}/lib"
      "${tinyxml2_INSTALL_DIR}/lib"
      "${FreeType_INSTALL_DIR}/lib"
      CACHE STRING "Directories the macOS packaging fixup looks up libraries in" FORCE)
    set(${EXTENSION_NAME}_FIXUP_BUNDLE_EMBEDDED_PATH_OVERRIDES
      "site-packages/sv/[^/]+\\.so$|${PYTHON_SITE_PACKAGES_SUBDIR}/sv"
      "SimVascular-build/.+\\.dylib$|${Slicer_THIRDPARTY_LIB_DIR}"
      "VMTK-build/.+\\.dylib$|${Slicer_THIRDPARTY_LIB_DIR}"
      "VMTK-install/.+\\.dylib$|${Slicer_THIRDPARTY_LIB_DIR}"
      "OpenCASCADE-install/.+\\.dylib$|${Slicer_THIRDPARTY_LIB_DIR}"
      "tinyxml2-install/.+\\.dylib$|${Slicer_THIRDPARTY_LIB_DIR}"
      "FreeType-install/.+\\.dylib$|${Slicer_THIRDPARTY_LIB_DIR}"
      CACHE STRING "Where the macOS packaging fixup embeds libraries" FORCE)
  endif()
endif()
set(${EXTENSION_NAME}_CPACK_INSTALL_CMAKE_PROJECTS "${EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS}" CACHE STRING "List of external projects to install" FORCE)

#-----------------------------------------------------------------------------
list(APPEND CPACK_INSTALL_CMAKE_PROJECTS "${CMAKE_BINARY_DIR};${EXTENSION_NAME};ALL;/")
list(APPEND CPACK_INSTALL_CMAKE_PROJECTS "${${EXTENSION_NAME}_CPACK_INSTALL_CMAKE_PROJECTS}")
include(${Slicer_EXTENSION_GENERATE_CONFIG})
include(${Slicer_EXTENSION_CPACK})
