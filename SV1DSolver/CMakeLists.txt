#-----------------------------------------------------------------------------
set(MODULE_NAME SV1DSolver)

#-----------------------------------------------------------------------------
set(MODULE_PYTHON_SCRIPTS
  ${MODULE_NAME}.py
  ${MODULE_NAME}Lib/__init__.py
  ${MODULE_NAME}Lib/legacy_romsimjob_io.py
  ${MODULE_NAME}Lib/svromsetup/results_1d.py
  ${MODULE_NAME}Lib/svromsetup/__init__.py
  ${MODULE_NAME}Lib/svromsetup/boundary_conditions.py
  ${MODULE_NAME}Lib/svromsetup/case.py
  ${MODULE_NAME}Lib/svmeshcomplete/__init__.py
  ${MODULE_NAME}Lib/svmeshcomplete/cells.py
  ${MODULE_NAME}Lib/svmeshcomplete/face_table.py
  ${MODULE_NAME}Lib/svmeshcomplete/faces.py
  ${MODULE_NAME}Lib/svmeshcomplete/io.py
  ${MODULE_NAME}Lib/svmeshcomplete/mesh_complete.py
  ${MODULE_NAME}Lib/svmeshcomplete/testing.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/__init__.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/extract_results.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/manage.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/node.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/parameters.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/post.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/segment.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/solver.py
  ${MODULE_NAME}Lib/sv_rom_extract_results/vtk_functions.py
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
