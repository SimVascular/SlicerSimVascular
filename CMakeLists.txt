cmake_minimum_required(VERSION 3.20.6...3.22.6 FATAL_ERROR)

project(SlicerSimVascular)

#-----------------------------------------------------------------------------
# Extension meta-information
set(EXTENSION_HOMEPAGE "https://www.slicer.org/wiki/Documentation/Nightly/Extensions/SlicerSimVascular")
set(EXTENSION_CONTRIBUTORS " (Kitware Inc), Anonymous (UT Austin)")
set(EXTENSION_DESCRIPTION "Open-source platform for patient-specific cardiovascular modeling and simulation. ")
set(EXTENSION_ICONURL "https://www.example.com/Slicer/Extensions/SlicerSimVascular.png")
set(EXTENSION_SCREENSHOTURLS "https://www.example.com/Slicer/Extensions/SlicerSimVascular/Screenshots/1.png")
set(EXTENSION_DEPENDS "NA") # Specified as a list or "NA" if no dependencies

#-----------------------------------------------------------------------------
# Extension dependencies
find_package(Slicer REQUIRED)
include(${Slicer_USE_FILE})

#-----------------------------------------------------------------------------
# Extension modules
add_subdirectory(SVPathPlanning)
add_subdirectory(SVSegmentation)
add_subdirectory(SVSolver)
add_subdirectory(SVMeshing)
add_subdirectory(SVModeling)
add_subdirectory(SVHome)
add_subdirectory(Circle)
add_subdirectory(Ellipse)
## NEXT_MODULE

#-----------------------------------------------------------------------------
include(${Slicer_EXTENSION_GENERATE_CONFIG})
include(${Slicer_EXTENSION_CPACK})
