# Adapted from SimVascularWIP's own SuperBuild/External_VMTK.cmake
# (SimVascular/SimVascularWIP). ExternalProject_Add fetches SimVascular itself
# as a build-time step, so its own External_*.cmake files can't be include()'d
# at our outer configure time -- keep this file in sync with upstream by hand.
#
# Difference from upstream: VTK_DIR/ITK_DIR here are Slicer's own VTK/ITK
# build trees (set in SuperBuild.cmake), not local superbuild targets, so
# there's nothing to DEPENDS on for them. Qt6_DIR is only forwarded if set
# (it's optional here -- see the Qt6_DIR cache variable in SuperBuild.cmake):
# unlike SimVascular's own CMakeLists.txt, upstream VMTK's doesn't
# unconditionally require Qt6, so this is just a defensive passthrough in
# case VMTK_USE_RENDERING turns out to need it on some platform/version.
set(proj VMTK)

set(${proj}_DEPENDS "")

ExternalProject_Include_Dependencies(${proj} PROJECT_VAR proj DEPENDS_VAR ${proj}_DEPENDS)

set(VMTK_INSTALL_DIR ${CMAKE_BINARY_DIR}/VMTK-install)
set(VMTK_DIR ${VMTK_INSTALL_DIR}/lib)

set(VMTK_Qt_ARGS "")
if(Qt6_DIR)
  set(VMTK_Qt_ARGS -DQt6_DIR:PATH=${Qt6_DIR})
endif()

# On Linux and macOS, install VMTK's shared libraries where an installed Slicer
# extension's loader looks for them, as SlicerExtension-VMTK does.
set(VMTK_INSTALL_LIBRARY_ARGS)
if(NOT WIN32)
  set(VMTK_INSTALL_LIBRARY_ARGS
    -DVTK_VMTK_INSTALL_LIB_DIR:PATH=${Slicer_THIRDPARTY_LIB_DIR}
    )
endif()

ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  GIT_REPOSITORY "https://github.com/vmtk/vmtk.git"
  GIT_TAG        "9d1ee03052f3aaa3586c4b979bbdad035b26c2e0"
  GIT_SHALLOW    FALSE
  GIT_PROGRESS   TRUE
  SOURCE_DIR     ${CMAKE_CURRENT_BINARY_DIR}/VMTK
  BINARY_DIR     ${CMAKE_CURRENT_BINARY_DIR}/VMTK-build
  CMAKE_ARGS
    ${ep_common_cmake_args}
    # Loads Slicer's ITK and VTK, which look for Python themselves.
    ${ep_slicer_python_args}
    -DCMAKE_INSTALL_PREFIX:PATH=${VMTK_INSTALL_DIR}
    -DBUILD_SHARED_LIBS:BOOL=ON
    -DVMTK_USE_SUPERBUILD:BOOL=OFF
    -DVMTK_USE_RENDERING:BOOL=ON
    -DVMTK_USE_ITK:BOOL=ON
    -DUSE_SYSTEM_VTK:BOOL=ON
    -DVTK_DIR:PATH=${VTK_DIR}
    -DUSE_SYSTEM_ITK:BOOL=ON
    -DITK_DIR:PATH=${ITK_DIR}
    ${VMTK_Qt_ARGS}
    -DVMTK_BUILD_TESTING:BOOL=OFF
    -DVMTK_BUILD_TETGEN:BOOL=OFF
    -DVTK_VMTK_WRAP_PYTHON:BOOL=OFF
    -DVMTK_WRAP_PYTHON:BOOL=OFF
    -DVMTK_SCRIPTS_ENABLED:BOOL=ON
    ${VMTK_INSTALL_LIBRARY_ARGS}
  INSTALL_DIR ${VMTK_INSTALL_DIR}
  DEPENDS ${${proj}_DEPENDS}
  USES_TERMINAL_DOWNLOAD 1
  USES_TERMINAL_UPDATE   1
  USES_TERMINAL_BUILD    1
)

#-----------------------------------------------------------------------------
# Launcher setting specific to build tree
set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD ${VMTK_INSTALL_DIR}/bin ${VMTK_INSTALL_DIR}/lib)
if(NOT WIN32)
  list(APPEND ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD ${VMTK_INSTALL_DIR}/${Slicer_THIRDPARTY_LIB_DIR})
endif()
mark_as_superbuild(
  VARS ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
  LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"
  )

#-----------------------------------------------------------------------------
# Packaged by the inner build (see EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS in
# the top-level CMakeLists.txt)
set(VMTK_BUILD_DIR ${CMAKE_CURRENT_BINARY_DIR}/VMTK-build)
mark_as_superbuild(VARS VMTK_BUILD_DIR:PATH VMTK_INSTALL_DIR:PATH)
