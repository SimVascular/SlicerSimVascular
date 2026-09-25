#-----------------------------------------------------------------------------
set(MODULE_NAME SVHome)

#-----------------------------------------------------------------------------
# Generated from sv_package.py.in with the superbuild-built SimVascular `sv`
# Python package's location (see the top-level SuperBuild.cmake); empty if
# built without the SimVascular superbuild dependency.
configure_file(
  ${CMAKE_CURRENT_SOURCE_DIR}/SVHomeLib/sv_package.py.in
  ${CMAKE_CURRENT_BINARY_DIR}/SVHomeLib/sv_package.py
  @ONLY
  )

set(MODULE_PYTHON_SCRIPTS
  ${MODULE_NAME}.py
  SVHomeLib/__init__.py
  SVHomeLib/SVHomeSubjectHierarchyPlugin.py
  SVHomeLib/custom_layouts.py
  SVHomeLib/undo_history.py
  SVHomeLib/utils.py
  ${CMAKE_CURRENT_BINARY_DIR}/SVHomeLib/sv_package.py
  )

set(MODULE_PYTHON_RESOURCES
  Resources/Icons/${MODULE_NAME}.png
  Resources/UI/${MODULE_NAME}.ui
  )

#-----------------------------------------------------------------------------
slicerMacroBuildScriptedModule(
  NAME ${MODULE_NAME}
  SCRIPTS ${MODULE_PYTHON_SCRIPTS}
  RESOURCES ${MODULE_PYTHON_RESOURCES}
  WITH_GENERIC_TESTS
  )

#-----------------------------------------------------------------------------
if(BUILD_TESTING)

  # Register the unittest subclass in the main script as a ctest.
  # Note that the test will also be available at runtime.
  slicer_add_python_unittest(SCRIPT ${MODULE_NAME}.py)

  # Additional build-time testing
  add_subdirectory(Testing)
endif()
