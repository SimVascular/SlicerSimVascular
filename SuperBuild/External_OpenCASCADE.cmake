# Adapted from SimVascularWIP's own SuperBuild/External_OpenCASCADE.cmake
# (SimVascular/SimVascularWIP). ExternalProject_Add fetches SimVascular itself
# as a build-time step, so its own External_*.cmake files can't be include()'d
# at our outer configure time -- keep this file in sync with upstream by hand.
#
# Difference from upstream: this extension reuses Slicer's own VTK build
# (VTK_DIR is set to Slicer's VTK build tree in SuperBuild.cmake) instead of
# building a private VTK, so there is no local VTK target to DEPENDS on and
# the 3RDPARTY_VTK_* paths are derived from Slicer's VTK build tree layout
# (a raw, uninstalled CMake build tree, not a `make install` prefix) rather
# than a versioned "vtk-9.3" install layout.
set(proj OpenCASCADE)

set(${proj}_DEPENDS "")
if(WIN32 OR APPLE)
  # See External_FreeType.cmake: vendored where there is no system FreeType.
  list(APPEND ${proj}_DEPENDS FreeType)
endif()

ExternalProject_Include_Dependencies(${proj} PROJECT_VAR proj DEPENDS_VAR ${proj}_DEPENDS)

set(OpenCASCADE_VERSION "7.6.0")
set(OpenCASCADE_INSTALL_DIR ${CMAKE_BINARY_DIR}/OpenCASCADE-install)
set(OpenCASCADE_DIR ${OpenCASCADE_INSTALL_DIR}/lib/cmake/opencascade)

# OCCT's Visualization module requires FreeType. Linux normally finds a
# system install via find_package(Freetype); Windows and macOS have none, so
# a vendored FreeType (see External_FreeType.cmake) is pointed to explicitly
# instead. FreeType names its Debug libraries with a "d" postfix.
set(OpenCASCADE_FreeType_ARGS "")
if(WIN32 OR APPLE)
  set(_opencascade_freetype_postfix "$<$<CONFIG:Debug>:d>")
  set(OpenCASCADE_FreeType_ARGS
    -D3RDPARTY_FREETYPE_DIR:PATH=${FreeType_INSTALL_DIR}
    -D3RDPARTY_FREETYPE_INCLUDE_DIR_ft2build:PATH=${FreeType_INSTALL_DIR}/include/freetype2
    -D3RDPARTY_FREETYPE_INCLUDE_DIR_freetype2:PATH=${FreeType_INSTALL_DIR}/include/freetype2
    -D3RDPARTY_FREETYPE_LIBRARY_DIR:PATH=${FreeType_INSTALL_DIR}/lib
  )
  if(WIN32)
    list(APPEND OpenCASCADE_FreeType_ARGS
      -D3RDPARTY_FREETYPE_LIBRARY:FILEPATH=${FreeType_INSTALL_DIR}/lib/freetype${_opencascade_freetype_postfix}.lib
      -D3RDPARTY_FREETYPE_DLL:FILEPATH=${FreeType_INSTALL_DIR}/bin/freetype${_opencascade_freetype_postfix}.dll
      -D3RDPARTY_FREETYPE_DLL_DIR:PATH=${FreeType_INSTALL_DIR}/bin
      )
  else()
    list(APPEND OpenCASCADE_FreeType_ARGS
      -D3RDPARTY_FREETYPE_LIBRARY:FILEPATH=${FreeType_INSTALL_DIR}/lib/libfreetype${_opencascade_freetype_postfix}.dylib
      )
  endif()
endif()

# Slicer's VTK build tree is a raw (uninstalled) multi- or single-config
# CMake build directory: headers land under include/vtk-<major>.<minor> and
# libraries under lib/ (single-config generators, e.g. Makefiles/Ninja) or
# lib/<CONFIG>/ (multi-config generators, e.g. Visual Studio).
set(_opencascade_vtk_include_dir "${VTK_DIR}/include/vtk-${Slicer_VTK_VERSION_MAJOR}.${Slicer_VTK_VERSION_MINOR}")
if(CMAKE_CONFIGURATION_TYPES)
  set(_opencascade_vtk_library_dir "${VTK_DIR}/lib/$<CONFIG>")
else()
  set(_opencascade_vtk_library_dir "${VTK_DIR}/lib")
endif()

ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  GIT_REPOSITORY "https://github.com/Open-Cascade-SAS/OCCT.git"
  GIT_TAG        "V7_6_0"
  GIT_SHALLOW    TRUE
  GIT_PROGRESS   TRUE
  SOURCE_DIR     ${CMAKE_CURRENT_BINARY_DIR}/OpenCASCADE
  BINARY_DIR     ${CMAKE_CURRENT_BINARY_DIR}/OpenCASCADE-build
  PATCH_COMMAND
    ${CMAKE_COMMAND}
      -DOpenCASCADE_SOURCE_DIR:PATH=${CMAKE_CURRENT_BINARY_DIR}/OpenCASCADE
      # CMAKE_CURRENT_LIST_DIR (not CMAKE_CURRENT_SOURCE_DIR): this file is
      # include()'d, not add_subdirectory()'d, from SuperBuild.cmake, so
      # CMAKE_CURRENT_SOURCE_DIR stays at the repo root.
      -P ${CMAKE_CURRENT_LIST_DIR}/PatchOpenCASCADEMacOS.cmake
  CMAKE_ARGS
    ${ep_common_cmake_args}
    -DCMAKE_INSTALL_PREFIX:PATH=${OpenCASCADE_INSTALL_DIR}
    -DBUILD_SHARED_LIBS:BOOL=ON
    -DBUILD_MODULE_Draw:BOOL=OFF
    -DBUILD_MODULE_Visualization:BOOL=ON
    -DBUILD_MODULE_ApplicationFramework:BOOL=ON
    -DBUILD_TESTING:BOOL=OFF
    -DBUILD_DOC_Overview:BOOL=OFF
    -DUSE_VTK:BOOL=ON
    -D3RDPARTY_VTK_DIR:PATH=${VTK_DIR}
    -D3RDPARTY_VTK_INCLUDE_DIR:PATH=${_opencascade_vtk_include_dir}
    -D3RDPARTY_VTK_LIBRARY_DIR:PATH=${_opencascade_vtk_library_dir}
    -DINSTALL_DIR_LIB:STRING=lib
    -DINSTALL_DIR_INCLUDE:STRING=include/opencascade
    -DINSTALL_DIR_CMAKE:STRING=lib/cmake/opencascade
    -DINSTALL_DIR_BIN:STRING=bin
    ${OpenCASCADE_FreeType_ARGS}
  INSTALL_DIR ${OpenCASCADE_INSTALL_DIR}
  DEPENDS ${${proj}_DEPENDS}
  USES_TERMINAL_DOWNLOAD 1
  USES_TERMINAL_UPDATE   1
  USES_TERMINAL_BUILD    1
)

#-----------------------------------------------------------------------------
# Launcher setting specific to build tree
set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD ${OpenCASCADE_INSTALL_DIR}/bin ${OpenCASCADE_INSTALL_DIR}/lib)
mark_as_superbuild(
  VARS ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
  LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"
  )

#-----------------------------------------------------------------------------
# Packaged by the inner build (see EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS in
# the top-level CMakeLists.txt)
mark_as_superbuild(VARS OpenCASCADE_INSTALL_DIR:PATH)
