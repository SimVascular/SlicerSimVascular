import logging
import os
from typing import Annotated

import vtk
import qt
from pathlib import Path

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.parameterNodeWrapper import (
    parameterNodeWrapper,
    WithinRange,
)

from slicer import vtkMRMLScalarVolumeNode


#
# SVHome
#


class SVHome(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVHome")  # TODO: make this more human readable by adding spaces
        # TODO: set categories (folders where the module shows up in the module selector)
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        self.parent.dependencies = []  # TODO: add here list of module names that this module requires
        self.parent.contributors = ["John Doe (AnyWare Corp.)"]  # TODO: replace with "Firstname Lastname (Organization)"
        # TODO: update with short description of the module and a link to online module documentation
        # _() function marks text as translatable to other languages
        self.parent.helpText = _("""
This is an example of scripted loadable module bundled in an extension.
See more information in <a href="https://github.com/organization/projectname#SVHome">module documentation</a>.
""")
        # TODO: replace with organization, grant and thanks
        self.parent.acknowledgementText = _("""
This file was originally developed by Jean-Christophe Fillion-Robin, Kitware Inc., Andras Lasso, PerkLab,
and Steve Pieper, Isomics, Inc. and was partially funded by NIH grant 3P41RR013218-12S1.
""")



#
# SVHomeParameterNode
#


@parameterNodeWrapper
class SVHomeParameterNode:
    """
    The parameters needed by module.
    """


#
# SVHomeWidget
#


class SVHomeWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    """Uses ScriptedLoadableModuleWidget base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent=None) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)  # needed for parameter node observation
        self.logic = None
        self._parameterNode = None
        self._parameterNodeGuiTag = None

    def setup(self) -> None:
        """Called when the user opens the module the first time and the widget is initialized."""
        ScriptedLoadableModuleWidget.setup(self)

        # Load widget from .ui file (created by Qt Designer).
        # Additional widgets can be instantiated manually and added to self.layout.
        uiWidget = slicer.util.loadUI(self.resourcePath("UI/SVHome.ui"))
        self.layout.addWidget(uiWidget)
        self.ui = slicer.util.childWidgetVariables(uiWidget)

        # Set scene in MRML widgets. Make sure that in Qt designer the top-level qMRMLWidget's
        # "mrmlSceneChanged(vtkMRMLScene*)" signal in is connected to each MRML widget's.
        # "setMRMLScene(vtkMRMLScene*)" slot.
        uiWidget.setMRMLScene(slicer.mrmlScene)

        # Create logic class. Logic implements all computations that should be possible to run
        # in batch mode, without a graphical user interface.
        self.logic = SVHomeLogic()

        # Connections

        # These connections ensure that we update parameter node when scene is closed
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self.onSceneStartClose)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndCloseEvent, self.onSceneEndClose)

        # Buttons
        self.ui.loadLegacyProjPushButton.connect("clicked(bool)", self.onLoadLegacyProjPushButton)

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self.removeObservers()

    def enter(self) -> None:
        """Called each time the user opens this module."""
        # Make sure parameter node exists and observed
        self.initializeParameterNode()

    def exit(self) -> None:
        """Called each time the user opens a different module."""
        # Do not react to parameter node changes (GUI will be updated when the user enters into the module)
        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
            self._parameterNodeGuiTag = None

    def onSceneStartClose(self, caller, event) -> None:
        """Called just before the scene is closed."""
        # Parameter node will be reset, do not use it anymore
        self.setParameterNode(None)

    def onSceneEndClose(self, caller, event) -> None:
        """Called just after the scene is closed."""
        # If this module is shown while the scene is closed then recreate a new parameter node immediately
        if self.parent.isEntered:
            self.initializeParameterNode()

    def initializeParameterNode(self) -> None:
        """Ensure parameter node exists and observed."""
        # Parameter node stores all user choices in parameter values, node selections, etc.
        # so that when the scene is saved and reloaded, these settings are restored.

        self.setParameterNode(self.logic.getParameterNode())

    def setParameterNode(self, inputParameterNode: SVHomeParameterNode | None) -> None:
        """
        Set and observe parameter node.
        Observation is needed because when the parameter node is changed then the GUI must be updated immediately.
        """

        if self._parameterNode:
            self._parameterNode.disconnectGui(self._parameterNodeGuiTag)
        self._parameterNode = inputParameterNode
        if self._parameterNode:
            # Note: in the .ui file, a Qt dynamic property called "SlicerParameterName" is set on each
            # ui element that needs connection.
            self._parameterNodeGuiTag = self._parameterNode.connectGui(self.ui)

    def onLoadLegacyProjPushButton(self) -> None:
        """Loads a legacy projects"""

        # Can select a folder that contains a .proj file
        #DICOM to VTI
        # or VTI directly
        folder_path: str = qt.QFileDialog.getExistingDirectory(
            slicer.util.mainWindow(), # parent
            'Load Legacy Project', # title of dialog'
        )

        if not folder_path:
            return None
        
        # Check for a valid project file
        valid = [
            f for f in os.listdir(folder_path)
            if f.lower().endswith((".proj", ".svproj"))
        ]

        if valid:
            self.logic.load_legacy_project(folder_path)
            slicer.app.layoutManager().resetSliceViews()
        else:
            # Warn and re-prompt
            slicer.util.warningDisplay(
                f"The selected folder does not contain a project image.\n"
                f"Please choose a different folder.",
                windowTitle="Invalid Project"
            )
        

#
# SVHomeLogic
#


class SVHomeLogic(ScriptedLoadableModuleLogic):
    """This class should implement all the actual
    computation done by your module.  The interface
    should be such that other python code can import
    this class and make use of the functionality without
    requiring an instance of the Widget.
    Uses ScriptedLoadableModuleLogic base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self) -> None:
        """Called when the logic class is instantiated. Can be used for initializing member variables."""
        ScriptedLoadableModuleLogic.__init__(self)

    def getParameterNode(self):
        return SVHomeParameterNode(super().getParameterNode())

    def load_legacy_project(self, project_dir: str):

        # TODO: Unload existing project of the same name?

        pdir = Path(project_dir)
        print(pdir)
        project_dir_name = pdir.name

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = shNode.CreateSubjectItem(shNode.GetSceneItemID(), project_dir_name)
        for folder in ["Images", "Paths", "Segmentations", "Meshes", "Models", "Simulations"]:

            folderItemID = shNode.CreateFolderItem(projectItemID, folder)

            folder_dir = pdir / folder
            if not folder_dir.exists():
                continue

            if folder == "Meshes":
                self._load_mesh_folder(folder_dir, shNode, folderItemID)
                continue
            elif folder == "Models":
                self._load_model_folder(folder_dir, shNode, folderItemID)
                continue
            elif folder == "Images":
                self_load_image_folder(folder_dir, shNode, folderItemID)
                continue

        # load images, paths, segmentation,models, meshes, simulations
        return projectItemID

    def _load_mesh_folder(self, folder_dir: Path, shNode, meshesFolderItemID) -> None:
        """Groups mesh files by filename stem (e.g. XXX.vtp, XXX.vtu, XXX.msh
        -> group "XXX") and loads each group into its own subfolder under
        meshesFolderItemID. .vtp/.vtu files are loaded as model nodes via
        slicer.util.loadModel (source file name stored as a node attribute,
        since same-stem model nodes otherwise share the same default name).
        .msh files have no VTK reader, so their raw contents are loaded into
        a vtkMRMLTextNode instead."""

        mesh_extensions = {".vtp", ".vtu", ".msh"}

        groups: dict[str, list[Path]] = {}
        for f in sorted(folder_dir.iterdir()):
            if not f.is_file() or f.suffix.lower() not in mesh_extensions:
                continue
            groups.setdefault(f.stem, []).append(f)

        for stem, files in groups.items():
            groupFolderItemID = shNode.CreateFolderItem(meshesFolderItemID, stem)

            for f in files:
                ext = f.suffix.lower()
                print(f)
                try:
                    if ext in {".vtp", ".vtu"}:
                        node = slicer.util.loadModel(f)
                        node.SetAttribute("filename", f.name)
                    elif ext == ".msh":
                        node = self.read_text_file(f)
                    else:
                        continue
                    shNode.CreateItem(groupFolderItemID, node)
                except Exception as e:
                    print(f"Failed to load {f}: {e}")

    def _load_model_folder(self, folder_dir: Path, shNode, modelsFolderItemID) -> None:
        """Groups model files by filename stem and loads each group into its own 
        subfolder under modelsFolderItemID. .vtp files are loaded as model nodes via
        slicer.util.loadModel (source file name stored as a node attribute).
        .mdl files have no VTK reader, so their raw XML metadata is loaded
        into a vtkMRMLTextNode instead."""

        model_extensions = {".vtp", ".mdl"}

        groups: dict[str, list[Path]] = {}
        for f in sorted(folder_dir.iterdir()):
            if not f.is_file() or f.suffix.lower() not in model_extensions:
                continue
            groups.setdefault(f.stem, []).append(f)

        for stem, files in groups.items():
            groupFolderItemID = shNode.CreateFolderItem(modelsFolderItemID, stem)

            for f in files:
                ext = f.suffix.lower()
                print(f)
                try:
                    if ext == ".vtp":
                        node = slicer.util.loadModel(f)
                        node.SetAttribute("filename", f.name)
                    elif ext == ".mdl":
                        node = self.read_text_file(f)
                    else:
                        continue
                    shNode.CreateItem(groupFolderItemID, node)
                except Exception as e:
                    print(f"Failed to load {f}: {e}")

    def _load_image_folder(self, folder_dir: Path, shNode, imagesFolderItemID) -> None:
        """Loads files in the Images folder. .vti files are loaded as volume
        nodes via read_vti_image; if a matching XXX.vti.hdr file is present
        (sharing the base name with XXX.vti), its text contents are stored
        as a "header" attribute on the volume node.
        Any .xml files are loaded as text nodes via read_text_file."""

        header_suffix = ".vti.hdr"
        headers = {
            f.name[: -len(header_suffix)]: f
            for f in folder_dir.iterdir()
            if f.is_file() and f.name.lower().endswith(header_suffix)
        }

        for f in folder_dir.iterdir():
            if not f.is_file() or f.name.lower().endswith(header_suffix):
                continue

            ext = f.suffix.lower()
            print(f)
            try:
                if ext == ".vti":
                    node = self.read_vti_image(f)
                    header_file = headers.get(f.stem)
                    if header_file is not None:
                        node.SetAttribute("header", header_file.read_text(encoding="utf-8"))
                elif ext == ".xml":
                    node = self.read_text_file(f)
                else:
                    continue
                shNode.CreateItem(imagesFolderItemID, node)
            except Exception as e:
                print(f"Failed to load {f}: {e}")

    def read_text_file(self, file_path: Path):
        """Reads a plain-text file (e.g. .msh, .mdl) into a vtkMRMLTextNode,
        since these formats have no dedicated VTK reader."""
        try:
            text = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = file_path.read_text(encoding="latin-1")

        node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLTextNode", file_path.name)
        node.SetText(text)
        return node

    def read_vti_image(self, file_path: Path):
        
        ext = file_path.suffix.lower()
        if ext != ".vti":
            raise ValueError("The provided file is not a VTI file")

        reader = vtk.vtkXMLImageDataReader()
        reader.SetFileName(file_path)
        reader.Update()
        imageData = reader.GetOutput() 

        volumeNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode", file_path.name)
        volumeNode.SetAndObserveImageData(imageData)

        origin = imageData.GetOrigin()
        spacing = imageData.GetSpacing()
        volumeNode.SetOrigin(origin)
        volumeNode.SetSpacing(spacing)

        # LPS to RAS conversion - Flip first two coords
        ijkToRAS = vtk.vtkMatrix4x4()
        ijkToRAS.SetElement(0, 0, -1) 
        ijkToRAS.SetElement(1, 1, -1)  
        ijkToRAS.SetElement(2, 2,  1)  
        volumeNode.SetIJKToRASMatrix(ijkToRAS)

        # # Need to be able to load/save as vti
        # # C++ - file reader writer plugin without it whining. - in Python

        slicer.util.setSliceViewerLayers(background=volumeNode)

        return volumeNode



#
# SVHomeTest
#


class SVHomeTest(ScriptedLoadableModuleTest):
    """
    This is the test case for your scripted module.
    Uses ScriptedLoadableModuleTest base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def setUp(self):
        """Do whatever is needed to reset the state - typically a scene clear will be enough."""
        slicer.mrmlScene.Clear()

    def runTest(self):
        """Run as few or as many tests as needed here."""
        self.setUp()
        self.test_SVHome1()

    def test_SVHome1(self):
        """Ideally you should have several levels of tests.  At the lowest level
        tests should exercise the functionality of the logic with different inputs
        (both valid and invalid).  At higher levels your tests should emulate the
        way the user would interact with your code and confirm that it still works
        the way you intended.
        One of the most important features of the tests is that it should alert other
        developers when their changes will have an impact on the behavior of your
        module.  For example, if a developer removes a feature that you depend on,
        your test should break so they know that the feature is needed.
        """

        self.delayDisplay("Starting the test")

        # Get/create input data

        import SampleData

        registerSampleData()
        inputVolume = SampleData.downloadSample("SVHome1")
        self.delayDisplay("Loaded test data set")

        inputScalarRange = inputVolume.GetImageData().GetScalarRange()
        self.assertEqual(inputScalarRange[0], 0)
        self.assertEqual(inputScalarRange[1], 695)

        outputVolume = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode")
        threshold = 100

        # Test the module logic

        logic = SVHomeLogic()

        # Test algorithm with non-inverted threshold
        logic.process(inputVolume, outputVolume, threshold, True)
        outputScalarRange = outputVolume.GetImageData().GetScalarRange()
        self.assertEqual(outputScalarRange[0], inputScalarRange[0])
        self.assertEqual(outputScalarRange[1], threshold)

        # Test algorithm with inverted threshold
        logic.process(inputVolume, outputVolume, threshold, False)
        outputScalarRange = outputVolume.GetImageData().GetScalarRange()
        self.assertEqual(outputScalarRange[0], inputScalarRange[0])
        self.assertEqual(outputScalarRange[1], inputScalarRange[1])

        self.delayDisplay("Test passed")
