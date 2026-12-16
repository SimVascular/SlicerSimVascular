#-----------------------------------------------------------------------------
set(MODULE_NAME SV1DSolver)

#-----------------------------------------------------------------------------
set(MODULE_PYTHON_SCRIPTS
  ${MODULE_NAME}.py
  ${MODULE_NAME}Lib/__init__.py
  ${MODULE_NAME}Lib/legacy_romsimjob_io.py
  svromsetup/results_1d.py
  svromsetup/__init__.py
  svromsetup/boundary_conditions.py
  svromsetup/case.py
  svmeshcomplete/__init__.py
  svmeshcomplete/cells.py
  svmeshcomplete/face_table.py
  svmeshcomplete/faces.py
  svmeshcomplete/io.py
  svmeshcomplete/mesh_complete.py
  svmeshcomplete/testing.py
  sv_rom_extract_results/__init__.py
  sv_rom_extract_results/extract_results.py
  sv_rom_extract_results/manage.py
  sv_rom_extract_results/node.py
  sv_rom_extract_results/parameters.py
  sv_rom_extract_results/post.py
  sv_rom_extract_results/segment.py
  sv_rom_extract_results/solver.py
  sv_rom_extract_results/vtk_functions.py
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
