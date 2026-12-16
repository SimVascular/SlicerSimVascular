# Vendored verbatim from SimVascularWIP's own SuperBuild/External_FreeType.cmake
# (SimVascular/SimVascularWIP). ExternalProject_Add fetches SimVascular itself
# as a build-time step, so its own External_*.cmake files can't be include()'d
# at our outer configure time -- keep this file in sync with upstream by hand.
set(proj FreeType)

set(${proj}_DEPENDS "")

ExternalProject_Include_Dependencies(${proj} PROJECT_VAR proj DEPENDS_VAR ${proj}_DEPENDS)

set(FreeType_VERSION "2.13.3")
set(FreeType_INSTALL_DIR ${CMAKE_BINARY_DIR}/FreeType-install)

# OpenCASCADE's Visualization module (font/text rendering) hard-requires
# FreeType. On Linux this is normally satisfied by a system FreeType dev
# package, but Windows and macOS have no equivalent, so FreeType is vendored
# here (Windows and macOS only, see External_OpenCASCADE.cmake) rather than
# relying on find_package(Freetype) finding nothing.
ExternalProject_Add(${proj}
  ${${proj}_EP_ARGS}
  GIT_REPOSITORY "https://github.com/freetype/freetype.git"
  GIT_TAG        "VER-2-13-3"
  GIT_SHALLOW    TRUE
  GIT_PROGRESS   TRUE
  SOURCE_DIR     ${CMAKE_CURRENT_BINARY_DIR}/FreeType
  BINARY_DIR     ${CMAKE_CURRENT_BINARY_DIR}/FreeType-build
  CMAKE_ARGS
    ${ep_common_cmake_args}
    -DCMAKE_INSTALL_PREFIX:PATH=${FreeType_INSTALL_DIR}
    -DBUILD_SHARED_LIBS:BOOL=ON
    -DFT_DISABLE_ZLIB:BOOL=ON
    -DFT_DISABLE_BZIP2:BOOL=ON
    -DFT_DISABLE_PNG:BOOL=ON
    -DFT_DISABLE_HARFBUZZ:BOOL=ON
    -DFT_DISABLE_BROTLI:BOOL=ON
  INSTALL_DIR ${FreeType_INSTALL_DIR}
  DEPENDS ${${proj}_DEPENDS}
  USES_TERMINAL_DOWNLOAD 1
  USES_TERMINAL_UPDATE   1
  USES_TERMINAL_BUILD    1
)

#-----------------------------------------------------------------------------
# Launcher setting specific to build tree
set(${proj}_LIBRARY_PATHS_LAUNCHER_BUILD ${FreeType_INSTALL_DIR}/bin ${FreeType_INSTALL_DIR}/lib)
mark_as_superbuild(
  VARS ${proj}_LIBRARY_PATHS_LAUNCHER_BUILD
  LABELS "LIBRARY_PATHS_LAUNCHER_BUILD"
  )

#-----------------------------------------------------------------------------
# Packaged by the inner build (see EXTENSION_CPACK_INSTALL_CMAKE_PROJECTS in
# the top-level CMakeLists.txt)
mark_as_superbuild(VARS FreeType_INSTALL_DIR:PATH)
