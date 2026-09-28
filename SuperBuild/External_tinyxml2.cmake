# Vendored verbatim from SimVascularWIP's own SuperBuild/External_tinyxml2.cmake
# (SimVascular/SimVascularWIP). ExternalProject_Add fetches SimVascular itself
# as a build-time step, so its own External_*.cmake files can't be include()'d
# at our outer configure time -- keep this file in sync with upstream by hand.
set(proj tinyxml2)

set(${proj}_DEPENDS "")

ExternalProject_Include_Dependencies(${proj} PROJECT_VAR proj DEPENDS_VAR ${proj}_DEPENDS)

set(tinyxml2_VERSION "10.0.0")
set(tinyxml2_INSTALL_DIR ${CMAKE_BINARY_DIR}/tinyxml2-install)
set(tinyxml2_DIR ${tinyxml2_INSTALL_DIR}/lib/cmake/tinyxml2)

ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  GIT_REPOSITORY "https://github.com/leethomason/tinyxml2.git"
  GIT_TAG        "${tinyxml2_VERSION}"
  GIT_SHALLOW    TRUE
  GIT_PROGRESS   TRUE
  SOURCE_DIR     ${CMAKE_CURRENT_BINARY_DIR}/tinyxml2
  BINARY_DIR     ${CMAKE_CURRENT_BINARY_DIR}/tinyxml2-build
  CMAKE_ARGS
    ${ep_common_cmake_args}
    -DCMAKE_INSTALL_PREFIX:PATH=${tinyxml2_INSTALL_DIR}
    -DBUILD_SHARED_LIBS:BOOL=ON
    -Dtinyxml2_BUILD_TESTING:BOOL=OFF
  INSTALL_DIR ${tinyxml2_INSTALL_DIR}
  DEPENDS ${${proj}_DEPENDS}
  USES_TERMINAL_DOWNLOAD 1
  USES_TERMINAL_UPDATE   1
  USES_TERMINAL_BUILD    1
)

#-----------------------------------------------------------------------------
# Launcher setting specific to build tree
set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD ${tinyxml2_INSTALL_DIR}/bin ${tinyxml2_INSTALL_DIR}/lib)
mark_as_superbuild(
  VARS ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
  LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"
  )

#-----------------------------------------------------------------------------
# Packaged by the inner build (see EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS in
# the top-level CMakeLists.txt)
set(tinyxml2_BUILD_DIR ${CMAKE_CURRENT_BINARY_DIR}/tinyxml2-build)
mark_as_superbuild(VARS tinyxml2_BUILD_DIR:PATH tinyxml2_INSTALL_DIR:PATH)
