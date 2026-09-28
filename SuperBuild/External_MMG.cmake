# Vendored verbatim from SimVascularWIP's own SuperBuild/External_MMG.cmake
# (SimVascular/SimVascularWIP). ExternalProject_Add fetches SimVascular itself
# as a build-time step, so its own External_*.cmake files can't be include()'d
# at our outer configure time -- keep this file in sync with upstream by hand.
set(proj MMG)

set(${proj}_DEPENDS "")

ExternalProject_Include_Dependencies(${proj} PROJECT_VAR proj DEPENDS_VAR ${proj}_DEPENDS)

set(MMG_VERSION "5.3.9")
set(MMG_INSTALL_DIR ${CMAKE_BINARY_DIR}/MMG-install)
set(MMG_DIR ${MMG_INSTALL_DIR}/lib/cmake/mmg)
set(MMG_INCLUDE_DIR ${MMG_INSTALL_DIR}/include)

ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  GIT_REPOSITORY "https://github.com/MmgTools/mmg.git"
  GIT_TAG        "v${MMG_VERSION}"
  GIT_SHALLOW    TRUE
  GIT_PROGRESS   TRUE
  SOURCE_DIR     ${CMAKE_CURRENT_BINARY_DIR}/MMG
  BINARY_DIR     ${CMAKE_CURRENT_BINARY_DIR}/MMG-build
  CMAKE_ARGS
    ${ep_common_cmake_args}
    -DCMAKE_INSTALL_PREFIX:PATH=${MMG_INSTALL_DIR}
    -DCMAKE_POSITION_INDEPENDENT_CODE:BOOL=ON
    -DLIBMMG2D_SHARED:BOOL=OFF
    -DLIBMMG3D_SHARED:BOOL=OFF
    -DLIBMMGS_SHARED:BOOL=OFF
    -DLIBMMG_SHARED:BOOL=OFF
    -DBUILD_TESTING:BOOL=OFF
    -DCMAKE_C_FLAGS:STRING=-fcommon
  INSTALL_DIR ${MMG_INSTALL_DIR}
  DEPENDS ${${proj}_DEPENDS}
  USES_TERMINAL_DOWNLOAD 1
  USES_TERMINAL_UPDATE   1
  USES_TERMINAL_BUILD    1
)

#-----------------------------------------------------------------------------
# Launcher setting specific to build tree
set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD ${MMG_INSTALL_DIR}/bin ${MMG_INSTALL_DIR}/lib)
mark_as_superbuild(
  VARS ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
  LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"
  )
