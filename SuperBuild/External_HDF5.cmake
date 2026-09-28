# Vendored verbatim from SimVascularWIP's own SuperBuild/External_HDF5.cmake
# (SimVascular/SimVascularWIP). ExternalProject_Add fetches SimVascular itself
# as a build-time step, so its own External_*.cmake files can't be include()'d
# at our outer configure time -- keep this file in sync with upstream by hand.
set(proj HDF5)

set(${proj}_DEPENDS "")

ExternalProject_Include_Dependencies(${proj} PROJECT_VAR proj DEPENDS_VAR ${proj}_DEPENDS)

set(HDF5_VERSION "1.14.3")
set(HDF5_INSTALL_DIR ${CMAKE_BINARY_DIR}/HDF5-install)
set(HDF5_DIR ${HDF5_INSTALL_DIR}/share/cmake/hdf5)

ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  GIT_REPOSITORY "https://github.com/HDFGroup/hdf5.git"
  GIT_TAG        "hdf5-1_14_3"
  GIT_SHALLOW    TRUE
  GIT_PROGRESS   TRUE
  SOURCE_DIR     ${CMAKE_CURRENT_BINARY_DIR}/HDF5
  BINARY_DIR     ${CMAKE_CURRENT_BINARY_DIR}/HDF5-build
  CMAKE_ARGS
    ${ep_common_cmake_args}
    -DCMAKE_INSTALL_PREFIX:PATH=${HDF5_INSTALL_DIR}
    -DBUILD_SHARED_LIBS:BOOL=ON
    -DHDF5_BUILD_CPP_LIB:BOOL=ON
    -DHDF5_BUILD_HL_LIB:BOOL=ON
    -DHDF5_BUILD_TOOLS:BOOL=OFF
    -DHDF5_BUILD_EXAMPLES:BOOL=OFF
    -DHDF5_ENABLE_Z_LIB_SUPPORT:BOOL=ON
  INSTALL_DIR ${HDF5_INSTALL_DIR}
  DEPENDS ${${proj}_DEPENDS}
  USES_TERMINAL_DOWNLOAD 1
  USES_TERMINAL_UPDATE   1
  USES_TERMINAL_BUILD    1
)

#-----------------------------------------------------------------------------
# Launcher setting specific to build tree
set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD ${HDF5_INSTALL_DIR}/bin ${HDF5_INSTALL_DIR}/lib)
mark_as_superbuild(
  VARS ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
  LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"
  )
