import logging
import uuid

import vtk
import qt
from pathlib import Path
import xml.etree.ElementTree as ET

import slicer
from slicer.i18n import tr as _
from slicer.i18n import translate
from slicer.ScriptedLoadableModule import *
from slicer.util import VTKObservationMixin
from slicer.parameterNodeWrapper import (
    parameterNodeWrapper,
)

from slicer import vtkMRMLScalarVolumeNode
from SVHomeLib.utils import SV_PROJECT_FOLDERS


class CreateSVProjectDialog(qt.QDialog):
    """Dialog for creating a new SimVascular project: prompts for a project name and a parent folder location."""

    def __init__(self, parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.setWindowTitle("Create New SimVascular Project")
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        self.setup()

    def setup(self) -> None:
        formLayout = qt.QFormLayout()

        self.nameLineEdit = qt.QLineEdit()
        formLayout.addRow("Project Name:", self.nameLineEdit)

        self.locationLineEdit = qt.QLineEdit()
        self.locationLineEdit.setReadOnly(True)
        browseButton = qt.QPushButton("Browse...")
        browseButton.clicked.connect(self._onBrowse)

        locationLayout = qt.QHBoxLayout()
        locationLayout.addWidget(self.locationLineEdit)
        locationLayout.addWidget(browseButton)
        formLayout.addRow("Location:", locationLayout)

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)

        buttonBox.accepted.connect(self.validateInputs)
        buttonBox.rejected.connect(self.reject)

    def _onBrowse(self) -> None:
        folder_path: str = qt.QFileDialog.getExistingDirectory(self, "Select Location")
        if folder_path:
            self.locationLineEdit.text = folder_path

    def validateInputs(self) -> None:
        name = self.nameLineEdit.text.strip()
        location = self.locationLineEdit.text.strip()
        if not name:
            slicer.util.warningDisplay("Please enter a project name.", windowTitle="Invalid Project Name")
            return
        if Path(name).name != name:
            slicer.util.warningDisplay(
                "Project name cannot contain path separators.",
                windowTitle="Invalid Project Name",
            )
            return
        if not location:
            slicer.util.warningDisplay("Please choose a location for the project.", windowTitle="No Location Selected")
            return
        self.accept()

    def customexec_(self) -> tuple:
        """Returns (returncode, name, location)."""
        returncode = self.exec_()
        name = self.nameLineEdit.text.strip()
        location = self.locationLineEdit.text.strip()
        return (returncode, name, location)


class ImportDialog(qt.QDialog):
    """Dialog for importing a SimVascular file into a project folder: prompts for the file and the
    name to give it. importType is the folder's name ("Images", "Paths", "Segmentations" or
    "Models"), which sets the title and file filter. A name in existingNames, the names already in
    the folder, is refused while the dialog stays open."""

    IMPORT_TYPES = {
        "Images": ("Add/Replace Image", "Images (*.vti *.nrrd *.nhdr *.nii *.nii.gz *.mha *.mhd *.dcm)"),
        "Paths": ("Import Path", "SimVascular Paths (*.pth)"),
        "Segmentations": ("Import Segmentation", "SimVascular Segmentations (*.ctgr)"),
        "Models": ("Import Solid Model", "Models (*.vtp *.vtk *.stl *.ply *.mdl)"),
    }

    def __init__(self, importType: str, existingNames: set[str], parent="mainWindow"):
        super().__init__(slicer.util.mainWindow() if parent == "mainWindow" else parent)
        self.existingNames = existingNames
        title, self.fileFilter = self.IMPORT_TYPES[importType]
        self.setWindowTitle(title)
        self.setWindowModality(qt.Qt.WindowModal)
        self.setWindowFlags(self.windowFlags() & ~qt.Qt.WindowContextHelpButtonHint)
        self.setup()

    def setup(self) -> None:
        formLayout = qt.QFormLayout()

        self.fileLineEdit = qt.QLineEdit()
        self.fileLineEdit.setReadOnly(True)
        browseButton = qt.QPushButton("Browse...")
        browseButton.clicked.connect(self._onBrowse)
        fileLayout = qt.QHBoxLayout()
        fileLayout.addWidget(self.fileLineEdit)
        fileLayout.addWidget(browseButton)
        formLayout.addRow("File:", fileLayout)

        self.nameLineEdit = qt.QLineEdit()
        formLayout.addRow("Name:", self.nameLineEdit)

        buttonBox = qt.QDialogButtonBox()
        buttonBox.setStandardButtons(qt.QDialogButtonBox.Ok | qt.QDialogButtonBox.Cancel)
        mainLayout = qt.QVBoxLayout()
        mainLayout.addLayout(formLayout)
        mainLayout.addWidget(buttonBox)
        self.setLayout(mainLayout)

        buttonBox.accepted.connect(self.validateInputs)
        buttonBox.rejected.connect(self.reject)

    def _onBrowse(self) -> None:
        filePath: str = qt.QFileDialog.getOpenFileName(self, self.windowTitle, "", self.fileFilter)
        if filePath:
            self.fileLineEdit.text = filePath
            self.nameLineEdit.text = Path(filePath).stem

    def validateInputs(self) -> None:
        if not self.fileLineEdit.text:
            slicer.util.warningDisplay("Please choose a file to import.", windowTitle="No File Selected")
            return
        name = self.nameLineEdit.text.strip()
        if not name:
            slicer.util.warningDisplay("Please enter a name.", windowTitle="Invalid Name")
            return
        if name in self.existingNames:
            slicer.util.warningDisplay(f"'{name}' already exists. Please use a different name.", windowTitle="Invalid Name")
            return
        self.accept()

    def customexec_(self) -> tuple:
        """Returns (returncode, filePath, name)."""
        returncode = self.exec_()
        return (returncode, Path(self.fileLineEdit.text), self.nameLineEdit.text.strip())


#
# SVHome
#


class SVHome(ScriptedLoadableModule):
    """Uses ScriptedLoadableModule base class, available at:
    https://github.com/Slicer/Slicer/blob/main/Base/Python/slicer/ScriptedLoadableModule.py
    """

    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        self.parent.title = _("SVHome")
        self.parent.categories = [translate("qSlicerAbstractCoreModule", "SimVascular")]
        self.parent.dependencies = []
        self.parent.contributors = ["Kitware Inc."]
        self.parent.helpText = _("""
Creates, loads and saves SimVascular projects.
<ul>
<li>A project is a folder in the data tree with a folder for each kind of item (Images, Paths,
Segmentations, Models, Meshes and simulations), whose items are created and imported from the folders'
right-click menus.</li>
<li>Legacy SimVascular projects are loaded and saved with their .pth path, .ctgr contour group and
.vtp/.mdl model files, .msh meshes and .romsimjob ROM simulation jobs, so they stay readable by SimVascular.</li>
</ul>
The SimVascular toolbar selects the active project and switches between the SimVascular modules.
""")
        self.parent.acknowledgementText = _("""
This module is based on SimVascular (https://simvascular.github.io).
""")
        slicer.app.connect("startupCompleted()", self.onStartupCompleted)

    def onStartupCompleted(self):
        """Register the Subject Hierarchy plugin and add the SimVascular
        module-switch buttons/active-project combo box to the main window
        toolbar, once the app is initialized."""
        from SVHomeLib.SVHomeSubjectHierarchyPlugin import SVHomeSubjectHierarchyPlugin
        scriptedPlugin = slicer.qSlicerSubjectHierarchyScriptedPlugin(None)
        scriptedPlugin.setPythonSource(SVHomeSubjectHierarchyPlugin.filePath)
        pluginHandler = slicer.qSlicerSubjectHierarchyPluginHandler.instance()
        pluginHandler.registerPlugin(scriptedPlugin)
        print("SVHomeSubjectHierarchyPlugin loaded")

        svHomeWidget = slicer.util.getModuleWidget("SVHome")
        svHomeWidget.modifyWindowUI()
        slicer.app.connect("aboutToQuit()", svHomeWidget.removeWindowUI)


#
# SVHomeParameterNode
#


@parameterNodeWrapper
class SVHomeParameterNode:
    """
    The parameters needed by module.
    """

    # Name of the SimVascular project (Subject Hierarchy item) that new
    # content (paths, etc.) from other modules should be added to. "" means
    # no active project is selected.
    activeProject: str = ""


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
        self.SVToolBar = None
        self._activeProjectComboBox = None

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
        self.ui.createSVProjectPushButton.clicked.connect(self.onCreateSVProjectPushButton)
        self.ui.loadLegacyProjPushButton.clicked.connect(self.onLoadLegacyProjPushButton)
        self.ui.saveLegacyProjPushButton.clicked.connect(self.onSaveLegacyProjPushButton)

        # Make sure parameter node is initialized (needed for module reload)
        self.initializeParameterNode()

        # Initialize the toolbar if it has not been added
        self.modifyWindowUI()

    def cleanup(self) -> None:
        """Called when the application closes and the module widget is destroyed."""
        self.removeWindowUI()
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
        # The toolbar's active project is live in every module, so the
        # parameter node is re-initialized whichever module is open.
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
            # Otherwise the old parameter node is still observed, e.g. while the scene is closed
            # (onSceneStartClose), when acting on its changes crashes Slicer.
            self.removeObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self.onParameterNodeModified)
        self._parameterNode = inputParameterNode
        if self._parameterNode:
            # Note: in the .ui file, a Qt dynamic property called "SlicerParameterName" is set on each
            # ui element that needs connection.
            self._parameterNodeGuiTag = self._parameterNode.connectGui(self.ui)
            self.addObserver(self._parameterNode, vtk.vtkCommand.ModifiedEvent, self.onParameterNodeModified)
            self.onParameterNodeModified()

    def onParameterNodeModified(self, caller=None, event=None) -> None:
        """Reacts to activeProject changes: hides content belonging to
        every other loaded project, sets the active project's image
        volume (if any) as the slice-viewer background, and collapses every
        other project's item in the project tree view while expanding the
        active one."""
        activeProjectName = self._parameterNode.activeProject if self._parameterNode else ""
        self.logic.apply_active_project_visibility(activeProjectName)

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        for name, projectItemID in self.logic.list_project_items():
            shNode.SetItemExpanded(projectItemID, name == activeProjectName)

    def modifyWindowUI(self) -> None:
        """Adds a SimVascular toolbar (module-switch buttons and an
        active-project combo box) to Slicer's main window, so they're
        visible no matter which module is currently open. Called once at
        application startup: see SVHome.onStartupCompleted()."""
        mainWindow = slicer.util.mainWindow()
        if self._activeProjectComboBox is not None or mainWindow is None:
            return  # Already added, or no main window (e.g. --no-main-window)

        self.SVToolBar = qt.QToolBar("SimVascularToolBar")
        self.SVToolBar.objectName = "SimVascularToolBar"
        # Force the toolbar onto its own row underneath Slicer's existing
        # toolbars, so it stays visible instead of competing for horizontal
        # space with them.
        mainWindow.addToolBarBreak()
        mainWindow.addToolBar(self.SVToolBar)

        self.SVToolBar.addWidget(qt.QLabel("SimVascular Active Project:"))

        comboBox = qt.QComboBox()
        comboBox.objectName = "svActiveProjectComboBox"
        comboBox.setMinimumWidth(160)
        comboBox.currentIndexChanged.connect(self._onActiveProjectComboBoxChanged)
        self.SVToolBar.addWidget(comboBox)
        self._activeProjectComboBox = comboBox

        self._refreshActiveProjectComboBox()

        self.SVToolBar.addSeparator()

        for moduleName, text, toolTip in (
            ("SVHome", "Home", "Open the Home module"),
            ("SVPathPlanning", "Path Planning", "Open the Path Planning module"),
            ("SVSegmentation", "Segmentation", "Open the Segmentation module"),
            ("SVModeling", "Modeling", "Open the Modeling module"),
            ("SVMeshing", "Meshing", "Open the Meshing module"),
            ("SV1DSolver", "1D Simulation", "Open the 1D Simulation module"),
        ):
            action = self.SVToolBar.addAction(text)
            action.toolTip = toolTip
            action.connect("triggered()", lambda moduleName=moduleName: slicer.util.selectModule(moduleName))   

    def removeWindowUI(self) -> None:
        """Deletes the SimVascular toolbar while Python is still running. Left to the main window's
        destructor, its Python-created widgets are deleted after Python shuts down, which crashes."""
        mainWindow = slicer.util.mainWindow()
        if self.SVToolBar is None or mainWindow is None:
            return
        mainWindow.removeToolBar(self.SVToolBar)
        self.SVToolBar.setParent(None)
        self.SVToolBar.delete()
        self.SVToolBar = None
        self._activeProjectComboBox = None

    def _onActiveProjectComboBoxChanged(self, index: int) -> None:
        """Updates activeProject whenever the user changes the active project selection."""
        if self._parameterNode:
            self._parameterNode.activeProject = self._activeProjectComboBox.currentText

    def _refreshActiveProjectComboBox(self, selectName: str | None = None) -> None:
        """Repopulates the toolbar's active-project combo box from the
        projects currently loaded in the scene, and updates activeProject to
        match the resolved selection.

        Selection priority: `selectName` if given and present; else the
        current activeProject if still present; else the last project in
        Subject Hierarchy child order; else "" if no projects are loaded."""
        comboBox = self._activeProjectComboBox
        if comboBox is None:
            return

        projects = self.logic.list_project_items()
        names = [name for name, _ in projects]

        if selectName in names:
            resolvedName = selectName
        elif self._parameterNode and self._parameterNode.activeProject in names:
            resolvedName = self._parameterNode.activeProject
        elif names:
            resolvedName = names[-1]
        else:
            resolvedName = ""

        wasBlocked = comboBox.blockSignals(True)
        comboBox.clear()
        comboBox.addItems(names)
        comboBox.currentText = resolvedName
        comboBox.blockSignals(wasBlocked)

        if self._parameterNode:
            self._parameterNode.activeProject = resolvedName

    def onCreateSVProjectPushButton(self) -> None:
        """Creates a new SimVascular project"""
        dialog = CreateSVProjectDialog()
        returncode, name, location = dialog.customexec_()

        if not returncode:
            return None

        projectItemID = self.logic.create_new_project(name, location)
        if projectItemID is not None:
            self._refreshActiveProjectComboBox(selectName=name)

    def onLoadLegacyProjPushButton(self) -> None:
        """Loads a legacy project."""
        folder_path: str = qt.QFileDialog.getExistingDirectory(
            slicer.util.mainWindow(),
            'Load Legacy Project', 
        )

        if not folder_path:
            return None
        
        # Check for a valid project file: a SimVascular project root has
        # either the current marker file, the deprecated one, or (for
        # old projects predating both markers) the Images manifest, as
        # checked in sv4gui_FileOpenProjectAction.cxx:
        # https://github.com/SimVascular/SimVascular/blob/b8c30d7d6194f16246ae9a435514cc55f6f6ab0b/Code/Source/sv4gui/Plugins/org.sv.gui.qt.application/sv4gui_FileOpenProjectAction.cxx#L145
        pdir = Path(folder_path)
        valid = (
            (pdir / "simvascular.proj").exists()
            or (pdir / ".svproj").exists()
            or (pdir / "Images" / "image_information.xml").exists()
        )

        if valid:
            projectItemID = self.logic.load_legacy_project(folder_path)
            if projectItemID is not None:
                self._refreshActiveProjectComboBox(selectName=pdir.name)

            slicer.util.setSliceViewerLayers(fit=True)
            slicer.util.resetSliceViews()
            slicer.util.resetThreeDViews()

            for color in ("Red", "Yellow", "Green"):
                sliceNode = slicer.mrmlScene.GetNodeByID(f"vtkMRMLSliceNode{color}")
                if sliceNode:
                    sliceNode.SetSliceVisible(True)
        else:
            # Warn and re-prompt
            slicer.util.warningDisplay(
                f"The selected folder does not contain a project image.\n"
                f"Please choose a different folder.",
                windowTitle="Invalid Project"
            )

    def onSaveLegacyProjPushButton(self) -> None:
        """Saves the current image, paths, segmentations and models to a legacy SimVascular project directory."""
        folder_path: str = qt.QFileDialog.getExistingDirectory(
            slicer.util.mainWindow(),
            'Save Legacy Project',
        )

        if not folder_path:
            return None

        self.logic.save_legacy_project(folder_path)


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

    # The one wrapper of the parameter node that getParameterNode returns. A parameter node wrapper
    # caches its values and refreshes them from its own observer of the node, so a second wrapper
    # can read a value from before a change in observers that run before that refresh. SVHome's
    # widget read the previous activeProject when another module set a new one, and so hid it.
    _sharedParameterNode = None

    def getParameterNode(self):
        parameterNode = super().getParameterNode()
        if SVHomeLogic._sharedParameterNode is None or SVHomeLogic._sharedParameterNode.parameterNode is not parameterNode:
            SVHomeLogic._sharedParameterNode = SVHomeParameterNode(parameterNode)
        return SVHomeLogic._sharedParameterNode

    def list_project_items(self) -> list[tuple[str, int]]:
        """Returns (displayName, itemID) for every direct child of the scene
        root tagged SimVascularProject, in Subject Hierarchy child order."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        sceneItemID = shNode.GetSceneItemID()

        childItemIDs = vtk.vtkIdList()
        shNode.GetItemChildren(sceneItemID, childItemIDs)

        projects = []
        for i in range(childItemIDs.GetNumberOfIds()):
            itemID = childItemIDs.GetId(i)
            if shNode.GetItemAttribute(itemID, "SimVascularProject"):
                projects.append((shNode.GetItemName(itemID), itemID))
        return projects

    def get_active_project_item_id(self) -> int | None:
        """Resolves the parameter node's activeProject name to a live
        Subject Hierarchy item ID. Falls back to the sole project if exactly
        one is loaded and no project is explicitly marked active. Returns
        None if zero projects are loaded, or activeProject doesn't match any
        of them.

        Projects are matched by name, so two loaded projects sharing the
        same name are ambiguous (first match wins)."""
        projects = self.list_project_items()
        if not projects:
            return None

        activeProject = self.getParameterNode().activeProject
        for name, itemID in projects:
            if name == activeProject:
                return itemID

        if len(projects) == 1:
            return projects[0][1]

        return None

    def apply_active_project_visibility(self, activeProjectName: str) -> None:
        """Shows the active project's folder and hides every other project's folder, and updates the
        slice-viewer background to the active project's image, if it has one.

        A hidden folder hides everything under it in the views whatever the nodes' own visibility,
        so the modules can set their nodes' visibility without showing another project's nodes, and
        a project shows again as it was left when it is made active."""
        folderPlugin = slicer.qSlicerSubjectHierarchyPluginHandler.instance().pluginByName("Folder")
        activeVolumeNode = None
        for name, projectItemID in self.list_project_items():
            active = name == activeProjectName
            folderPlugin.setDisplayVisibility(projectItemID, active)
            if active:
                activeVolumeNode = self.get_project_volume(projectItemID)

        if activeVolumeNode is not None:
            slicer.util.setSliceViewerLayers(background=activeVolumeNode)
            # If volume rendering is on for the active volume, resize its ROI 
            volRenLogic = slicer.modules.volumerendering.logic()
            activeVolRenDisplayNode = volRenLogic.GetFirstVolumeRenderingDisplayNode(activeVolumeNode)
            if activeVolRenDisplayNode is not None:
                volRenLogic.FitROIToVolume(activeVolRenDisplayNode)

        # Reset FOV
        if slicer.app.layoutManager() is not None:
            slicer.util.setSliceViewerLayers(fit=True)
            slicer.util.resetSliceViews()
            slicer.util.resetThreeDViews()

    def _list_folder_nodes(self, projectItemID: int, folderName: str, nodeClass: str) -> list:
        """Returns every direct child of projectItemID's `folderName` subfolder whose node
        IsA(nodeClass), or [] if there is no such folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = shNode.GetItemChildWithName(projectItemID, folderName)
        if not folderItemID:
            return []
        childItemIDs = vtk.vtkIdList()
        shNode.GetItemChildren(folderItemID, childItemIDs)  # direct children only
        nodes = []
        for i in range(childItemIDs.GetNumberOfIds()):
            node = shNode.GetItemDataNode(childItemIDs.GetId(i))
            if node is not None and node.IsA(nodeClass):
                nodes.append(node)
        return nodes

    def list_project_volumes(self, projectItemID: int) -> list:
        """Returns every scalar volume node directly under projectItemID's "Images" subfolder."""
        return self._list_folder_nodes(projectItemID, "Images", "vtkMRMLScalarVolumeNode")

    def list_project_paths(self, projectItemID: int) -> list:
        """Returns every markups curve node directly under projectItemID's "Paths" subfolder."""
        return self._list_folder_nodes(projectItemID, "Paths", "vtkMRMLMarkupsCurveNode")

    def list_project_segmentations(self, projectItemID: int) -> list[int]:
        """Returns the item id of every contour group folder directly under projectItemID's
        "Segmentations" subfolder. Item ids, not nodes, unlike the listings above."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        segLogic = slicer.util.getModuleLogic("SVSegmentation")
        return segLogic.list_contour_group_items(
            shNode.GetItemChildWithName(projectItemID, "Segmentations")
        )

    def get_project_volume(self, projectItemID: int) -> vtkMRMLScalarVolumeNode | None:
        """Returns the project's volume, of which a project should have only one. Logs a warning and
        returns the first one (Subject Hierarchy child order) if more than one is found."""
        volumes = self.list_project_volumes(projectItemID)
        if len(volumes) > 1:
            logging.warning(
                f"Project has {len(volumes)} volumes in its Images folder; expected 1. Using the first."
            )
        return volumes[0] if volumes else None

    def get_project_directory(self, projectItemID: int) -> str:
        """The folder the project was created in, loaded from or last saved to, "" if unknown."""
        return slicer.mrmlScene.GetSubjectHierarchyNode().GetItemAttribute(projectItemID, "SVProjectDirectory")

    def create_new_project(self, name: str, location: str) -> int | None:
        """Creates a new, empty SimVascular project's folder structure on disk
        and its Subject Hierarchy representation in the scene. The folder holds simvascular.proj and an
        image_information.xml naming no image, as SimVascular writes for a new project, so that both
        SimVascular and this extension can open it."""
        project_dir = Path(location) / name

        if project_dir.exists():
            slicer.util.warningDisplay(
                f"A project already exists at {project_dir}.\n"
                f"Please choose a different name or location.",
                windowTitle="Project Already Exists",
            )
            return None

        project_dir.mkdir(parents=True, exist_ok=True)
        for folder in SV_PROJECT_FOLDERS:
            (project_dir / folder).mkdir(exist_ok=True)
        self._write_image_info_manifest(project_dir / "Images", "", "", "", "1")
        self._write_project_file(project_dir)

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = shNode.CreateSubjectItem(shNode.GetSceneItemID(), name)
        # Set node attribute to later identify simvascular related nodes
        shNode.SetItemAttribute(projectItemID, "SimVascularProject", "1")
        # Stable project identity for tagging project nodes, since the project name is user-editable
        shNode.SetItemAttribute(projectItemID, "SVProjectID", str(uuid.uuid4()))
        shNode.SetItemAttribute(projectItemID, "SVProjectDirectory", str(project_dir.resolve()))
        for folder in SV_PROJECT_FOLDERS:
            shNode.CreateFolderItem(projectItemID, folder)

        return projectItemID

    def load_legacy_project(self, project_dir: str):

        pdir = Path(project_dir)
        project_dir_name = pdir.name

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = shNode.CreateSubjectItem(shNode.GetSceneItemID(), project_dir_name)
        # Set node attribute to later identify simvascular related nodes
        shNode.SetItemAttribute(projectItemID, "SimVascularProject", "1")
        # Stable project identity for tagging project nodes, since the project name is user-editable
        shNode.SetItemAttribute(projectItemID, "SVProjectID", str(uuid.uuid4()))
        shNode.SetItemAttribute(projectItemID, "SVProjectDirectory", str(pdir.resolve()))
        meshesFolder = None
        for folder in SV_PROJECT_FOLDERS:

            folderItemID = shNode.CreateFolderItem(projectItemID, folder)

            folder_dir = pdir / folder
            if not folder_dir.exists():
                continue

            if folder == "Meshes":
                # Loaded last, since each mesh names the model it meshes
                meshesFolder = (folder_dir, shNode, folderItemID)
            elif folder == "Models":
                self._load_model_folder(folder_dir, folderItemID)
            elif folder == "Images":
                volume_node = self._load_image_folder(folder_dir, shNode, folderItemID)
                if volume_node is not None:
                    slicer.util.setSliceViewerLayers(background=volume_node)

            elif folder == "Paths":
                self._load_paths_folder(folder_dir, folderItemID)
            elif folder == "Segmentations":
                self._load_segmentations_folder(folder_dir, folderItemID)
            elif folder == "Simulations":
                self._load_simulations_folder(folder_dir, shNode, folderItemID)
            elif folder == "ROMSimulations":
                self._load_rom_simulations_folder(folder_dir, folderItemID)

        if meshesFolder is not None:
            self._load_mesh_folder(*meshesFolder)
        return projectItemID

    def save_legacy_project(self, project_dir: str) -> None:
        """Saves the active project's image, paths, segmentations, models, meshes and ROM simulation jobs to
        project_dir, and
        writes SimVascular's simvascular.proj marker file if it is absent, so that both SimVascular
        and this extension can open the folder as a project."""
        pdir = Path(project_dir)
        projectItemID = self.get_active_project_item_id()
        if projectItemID:
            slicer.mrmlScene.GetSubjectHierarchyNode().SetItemAttribute(
                projectItemID, "SVProjectDirectory", str(pdir.resolve())
            )
        self._save_legacy_images_folder(pdir / "Images")
        self._save_legacy_paths_folder(pdir / "Paths")
        self._save_legacy_segmentations_folder(pdir / "Segmentations")
        self._save_legacy_models_folder(pdir / "Models")
        self._save_legacy_meshes_folder(pdir / "Meshes")
        self._save_legacy_rom_simulations_folder(pdir / "ROMSimulations")
        if not (pdir / "simvascular.proj").exists():
            self._write_project_file(pdir)

    @staticmethod
    def _write_project_file(project_dir: Path) -> None:
        """Writes SimVascular's simvascular.proj marker file to project_dir. SimVascular reads only the
        root's version attribute, so created_with records the writer without affecting it."""
        (project_dir / "simvascular.proj").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<simvascular_project version="1.0" created_with="SlicerSimVascular"/>\n',
            encoding="utf-8",
        )

    def _save_legacy_images_folder(self, folder_dir: Path) -> None:
        """Writes the active project's volume to folder_dir as a .vti image with its .vti.hdr header,
        and the image_information.xml naming them, so the saved project holds its own copy of the
        image wherever it was loaded from. Nothing is written if the volume's SVImageFile, the .vti
        it was read from or last saved to, is already in folder_dir. The image files the existing
        image_information.xml names are deleted first, so the project holds one image."""
        projectItemID = self.get_active_project_item_id()
        volume_node = self.get_project_volume(projectItemID) if projectItemID else None
        if volume_node is None:
            return
        image_file = volume_node.GetAttribute("SVImageFile")
        if image_file and Path(image_file).exists() and Path(image_file).parent.resolve() == folder_dir.resolve():
            return

        folder_dir.mkdir(parents=True, exist_ok=True)
        # An empty path marks the old image as a copy in the folder, rather than an outside file
        old_manifest = self._read_image_info_manifest(folder_dir)
        if old_manifest is not None and not old_manifest["path"]:
            for old_file_name in (old_manifest["image_file_name"], old_manifest["image_header_file_name"]):
                if old_file_name:
                    (folder_dir / old_file_name).unlink(missing_ok=True)

        name = volume_node.GetName()
        image_file_name = f"{name}.vti"
        header_file_name = f"{image_file_name}.hdr"
        try:
            self.write_vti_image(volume_node, folder_dir / image_file_name, folder_dir / header_file_name)
        except Exception as e:
            raise RuntimeError(f"Failed to save image '{name}' to {folder_dir}: {e}")
        self._write_image_info_manifest(
            folder_dir, image_file_name, header_file_name, name, volume_node.GetAttribute("SVImageScaleFactor") or "1"
        )
        volume_node.SetAttribute("SVImageFile", str(folder_dir / image_file_name))

        message = f"Saved image to {folder_dir}"
        logging.info(message)
        slicer.util.showStatusMessage(message, 3000)

    def _save_legacy_paths_folder(self, folder_dir: Path) -> None:
        """Writes every path of the active project out as a legacy .pth file (see
        SVPathPlanningLogic.write_legacy_path)."""
        projectItemID = self.get_active_project_item_id()
        path_nodes = self.list_project_paths(projectItemID) if projectItemID else []
        if not path_nodes:
            return

        folder_dir.mkdir(parents=True, exist_ok=True)
        pathLogic = slicer.util.getModuleLogic("SVPathPlanning")
        for node in path_nodes:
            file_path = folder_dir / f"{node.GetName()}.pth"
            try:
                pathLogic.write_legacy_path(node, file_path)
            except Exception as e:
                raise RuntimeError(f"Failed to save path '{node.GetName()}' to {file_path}: {e}")

        message = f"Saved {len(path_nodes)} path(s) to {folder_dir}"
        logging.info(message)
        slicer.util.showStatusMessage(message, 3000)

    def _save_legacy_segmentations_folder(self, folder_dir: Path) -> None:
        """Writes every SVContourGroup-tagged folder in the active project out as a legacy .ctgr
        file (see SVSegmentationLogic.write_legacy_contour_group)."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = self.get_active_project_item_id()
        group_item_ids = self.list_project_segmentations(projectItemID) if projectItemID else []
        if not group_item_ids:
            return

        folder_dir.mkdir(parents=True, exist_ok=True)
        segLogic = slicer.util.getModuleLogic("SVSegmentation")
        for groupItemID in group_item_ids:
            groupName = shNode.GetItemName(groupItemID)
            file_path = folder_dir / f"{groupName}.ctgr"
            try:
                segLogic.write_legacy_contour_group(groupItemID, file_path)
            except Exception as e:
                raise RuntimeError(f"Failed to save contour group '{groupName}' to {file_path}: {e}")

        message = f"Saved {len(group_item_ids)} segmentation(s) to {folder_dir}"
        logging.info(message)
        slicer.util.showStatusMessage(message, 3000)

    def _save_legacy_models_folder(self, folder_dir: Path) -> None:
        """Writes every model of the active project out as a legacy .vtp + .mdl pair (see
        SVModelingLogic.write_legacy_model)."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = self.get_active_project_item_id()
        if not projectItemID:
            return
        projectID = shNode.GetItemAttribute(projectItemID, "SVProjectID")
        model_nodes = [
            node for node in slicer.util.getNodesByClass("vtkMRMLModelNode")
            if node.GetAttribute("SVModeling") == projectID
        ]
        if not model_nodes:
            return

        folder_dir.mkdir(parents=True, exist_ok=True)
        modelingLogic = slicer.util.getModuleLogic("SVModeling")
        for node in model_nodes:
            file_path = folder_dir / f"{node.GetName()}.vtp"
            try:
                modelingLogic.write_legacy_model(node, file_path)
            except Exception as e:
                raise RuntimeError(f"Failed to save model '{node.GetName()}' to {file_path}: {e}")

        message = f"Saved {len(model_nodes)} model(s) to {folder_dir}"
        logging.info(message)
        slicer.util.showStatusMessage(message, 3000)

    def _save_legacy_meshes_folder(self, folder_dir: Path) -> None:
        """Writes every SimVascular: TetGen mesh of the active project out as a legacy .msh with its
        .vtp and .vtu (see SVMeshingLogic.write_legacy_mesh)."""
        projectItemID = self.get_active_project_item_id()
        meshingLogic = slicer.util.getModuleLogic("SVMeshing")
        mesh_nodes = meshingLogic.list_meshes(projectItemID) if projectItemID else []
        if not mesh_nodes:
            return

        folder_dir.mkdir(parents=True, exist_ok=True)
        saved = 0
        for node in mesh_nodes:
            file_path = folder_dir / f"{meshingLogic.mesh_name(node)}.msh"
            try:
                saved += meshingLogic.write_legacy_mesh(node, file_path)
            except Exception as e:
                raise RuntimeError(f"Failed to save mesh '{meshingLogic.mesh_name(node)}' to {file_path}: {e}")

        message = f"Saved {saved} mesh(es) to {folder_dir}"
        logging.info(message)
        slicer.util.showStatusMessage(message, 3000)

    def _save_legacy_rom_simulations_folder(self, folder_dir: Path) -> None:
        """Writes every ROM simulation job of the active project out as a legacy .romsimjob (see
        SV1DSolverLogic.write_legacy_job)."""
        projectItemID = self.get_active_project_item_id()
        solverLogic = slicer.util.getModuleLogic("SV1DSolver")
        job_nodes = solverLogic.list_jobs(projectItemID) if projectItemID else []
        if not job_nodes:
            return

        folder_dir.mkdir(parents=True, exist_ok=True)
        for node in job_nodes:
            file_path = folder_dir / f"{solverLogic.get_job_name(node)}.romsimjob"
            try:
                solverLogic.write_legacy_job(node, file_path)
            except Exception as e:
                raise RuntimeError(f"Failed to save job '{solverLogic.get_job_name(node)}' to {file_path}: {e}")

        message = f"Saved {len(job_nodes)} ROM simulation job(s) to {folder_dir}"
        logging.info(message)
        slicer.util.showStatusMessage(message, 3000)

    def _load_rom_simulations_folder(self, folder_dir: Path, romSimulationsFolderItemID) -> None:
        """Loads each .romsimjob file as a job under romSimulationsFolderItemID (see
        SV1DSolverLogic.read_legacy_job)."""
        solverLogic = slicer.util.getModuleLogic("SV1DSolver")
        for f in sorted(folder_dir.iterdir()):
            if not f.is_file() or f.suffix.lower() != ".romsimjob":
                continue
            try:
                solverLogic.read_legacy_job(f, romSimulationsFolderItemID)
            except Exception as e:
                raise RuntimeError(f"Failed to load {f}: {e}")

    def _load_mesh_folder(self, folder_dir: Path, shNode, meshesFolderItemID) -> None:
        """Loads each .msh file, with the .vtp and .vtu next to it, as a mesh under
        meshesFolderItemID (see SVMeshingLogic.read_legacy_mesh). Each mesh's folder starts
        hidden."""
        folderPlugin = slicer.qSlicerSubjectHierarchyPluginHandler.instance().pluginByName("Folder")
        meshingLogic = slicer.util.getModuleLogic("SVMeshing")
        for f in sorted(folder_dir.iterdir()):
            if not f.is_file() or f.suffix.lower() != ".msh":
                continue
            try:
                meshNode = meshingLogic.read_legacy_mesh(f, meshesFolderItemID, f.stem)
            except Exception as e:
                raise RuntimeError(f"Failed to load {f}: {e}")
            folderPlugin.setDisplayVisibility(shNode.GetItemParent(shNode.GetItemByDataNode(meshNode)), False)

    def _load_model_folder(self, folder_dir: Path, modelsFolderItemID) -> None:
        """Loads each .vtp file in the Models folder with import_model."""
        for f in sorted(folder_dir.iterdir()):
            if not f.is_file() or f.suffix.lower() != ".vtp":
                continue
            try:
                self.import_model(f, modelsFolderItemID, f.stem)
            except Exception as e:
                raise RuntimeError(f"Failed to load {f}: {e}")

    @staticmethod
    def _check_name_available(folderItemID: int, name: str) -> None:
        """Raises ValueError if folderItemID already has a child named name, since a project save
        writes each node to a file named after it."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        if shNode.GetItemChildWithName(folderItemID, name):
            raise ValueError(f"'{name}' already exists in {shNode.GetItemName(folderItemID)}. Please use a different name.")

    def import_path(self, filePath: Path, pathsFolderItemID: int, name: str) -> slicer.vtkMRMLMarkupsCurveNode | None:
        """Loads a .pth file as a path named name under pathsFolderItemID. Returns the node, or None
        if the file holds no path."""
        self._check_name_available(pathsFolderItemID, name)
        node = self._read_data_from_pth_file(filePath)
        if node is None:
            return None
        node.SetName(name)
        slicer.mrmlScene.GetSubjectHierarchyNode().CreateItem(pathsFolderItemID, node)
        return node

    def import_contour_group(self, filePath: Path, segmentationsFolderItemID: int, name: str) -> int:
        """Loads a .ctgr file as a contour group named name under segmentationsFolderItemID, matched
        against the paths of the folder's project. The group starts collapsed and hidden. Returns its
        item id, or 0 if no project path matches.

        Legacy path ids are unique within a project, not across the several a scene can hold at
        once (see _find_path_node), so only this project's paths are searched."""
        self._check_name_available(segmentationsFolderItemID, name)
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = shNode.GetItemParent(segmentationsFolderItemID)
        groupItemID = slicer.util.getModuleLogic("SVSegmentation").read_legacy_contour_group(
            filePath, segmentationsFolderItemID, self.list_project_paths(projectItemID), name
        )
        if groupItemID:
            shNode.SetItemExpanded(groupItemID, False)
            folderPlugin = slicer.qSlicerSubjectHierarchyPluginHandler.instance().pluginByName("Folder")
            folderPlugin.setDisplayVisibility(groupItemID, False)
        return groupItemID

    def import_model(self, filePath: Path, modelsFolderItemID: int, name: str) -> slicer.vtkMRMLModelNode:
        """Loads a surface file as a model named name under modelsFolderItemID, of the folder's
        project. For a .mdl file, the .vtp next to it is loaded. A .mdl next to the surface describes
        its faces (see SVModelingLogic.read_legacy_model)."""
        self._check_name_available(modelsFolderItemID, name)
        if filePath.suffix.lower() == ".mdl":
            filePath = filePath.with_suffix(".vtp")
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = shNode.GetItemParent(modelsFolderItemID)
        node = slicer.util.getModuleLogic("SVModeling").read_legacy_model(filePath, projectItemID)
        node.SetName(name)
        shNode.CreateItem(modelsFolderItemID, node)
        return node

    def add_image(
        self, filePath: Path, imagesFolderItemID: int, name: str, scaleFactor: float = 1.0
    ) -> vtkMRMLScalarVolumeNode:
        """Loads an image as the volume named name under imagesFolderItemID, replacing the volume
        there, since a project has one image. A .vti is read with the .vti.hdr beside it, if any,
        and other formats by Slicer. The old volume is removed once the new one has loaded.
        scaleFactor scales the image's origin and spacing, for unit conversion."""
        volumeNode = self.read_image(filePath, filePath.with_name(filePath.name + ".hdr"))
        volumeNode.SetName(name)
        self.set_image(volumeNode, imagesFolderItemID, scaleFactor)
        return volumeNode

    def set_image(
        self, volumeNode: vtkMRMLScalarVolumeNode, imagesFolderItemID: int, scaleFactor: float = 1.0
    ) -> None:
        """Makes volumeNode the image of imagesFolderItemID's project, removing the volume there, since a
        project has one image. scaleFactor scales the image's origin and spacing, for unit conversion."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        oldVolumes = [
            v for v in self.list_project_volumes(shNode.GetItemParent(imagesFolderItemID)) if v is not volumeNode
        ]
        if scaleFactor != 1.0:
            ijkToRAS = vtk.vtkMatrix4x4()
            volumeNode.GetIJKToRASMatrix(ijkToRAS)
            for row in range(3):
                for col in range(4):
                    ijkToRAS.SetElement(row, col, scaleFactor * ijkToRAS.GetElement(row, col))
            volumeNode.SetIJKToRASMatrix(ijkToRAS)
            volumeNode.SetAttribute("SVImageScaleFactor", str(scaleFactor))
            # The file no longer matches the volume, so the project save must write it
            volumeNode.RemoveAttribute("SVImageFile")
        for oldVolume in oldVolumes:
            slicer.mrmlScene.RemoveNode(oldVolume)
        shNode.SetItemParent(shNode.GetItemByDataNode(volumeNode), imagesFolderItemID)
        slicer.util.setSliceViewerLayers(background=volumeNode, fit=True)

    def _load_image_folder(self, folder_dir: Path, shNode, imagesFolderItemID) -> vtkMRMLScalarVolumeNode | None:
        """Loads the Images folder. If Images/image_information.xml
        (SimVascular's image manifest) names an image, that image is loaded in whatever format, with
        its header and display name, and a missing image is an error. Otherwise falls back to
        scanning the directory for .vti/.vti.hdr pairs by filename. Returns None if there is no image."""

        manifest = self._read_image_info_manifest(folder_dir)
        if manifest is not None:
            logging.info(f"Using image manifest {folder_dir / 'image_information.xml'}")
            image_dir = Path(manifest["path"]) if manifest["path"] else folder_dir
            image_path = image_dir / manifest["image_file_name"]
            if not image_path.exists():
                raise FileNotFoundError(f"Image {image_path} named in image_information.xml not found")
            header_name = manifest["image_header_file_name"]
            header_path = (image_dir / header_name) if header_name else None
            try:
                volume_node = self.read_image(image_path, header_path)
                volume_node.SetName(manifest["image_name"])
                shNode.CreateItem(imagesFolderItemID, volume_node)
            except Exception as e:
                raise RuntimeError(f"Failed to load {image_path}: {e}")
            return volume_node

        # No manifest -  fall back to scanning the directory directly. 
        # Older projects (predating image_information.xml, with only a .svproj
        # config file) name the header file "<imageName>.transform.xml"
        # instead of "<name>.vti.hdr" 
        header_suffixes = (".vti.hdr", ".transform.xml")
        volume_node = None
        headers = {}
        for f in folder_dir.iterdir():
            if not f.is_file():
                continue
            for suffix in header_suffixes:
                if f.name.lower().endswith(suffix):
                    headers[f.name[: -len(suffix)]] = f
                    logging.info(f"Using header information from {folder_dir / f.name}")
                    break

        for f in folder_dir.iterdir():
            if not f.is_file() or f.name.lower().endswith(header_suffixes):
                continue
            # image_information.xml is the manifest checked above
            if f.name == "image_information.xml":
                continue

            ext = f.suffix.lower()
            try:
                if ext == ".vti":
                    header_file = headers.get(f.stem)
                    volume_node = self.read_vti_image(f, header_file)
                    if header_file is not None:
                        volume_node.SetAttribute("header", header_file.read_text(encoding="utf-8"))
                else:
                    logging.warning("File {f} not recognized by project loader")
                    continue
                shNode.CreateItem(imagesFolderItemID, volume_node)
            except Exception as e:
                raise RuntimeError(f"Failed to load {f}: {e}")
        
        return volume_node

    def _read_image_info_manifest(self, images_dir: Path):
        """Parses Images/image_information.xml (SimVascular's image manifest)
        for the image's file name, header file name, and display name.
        Returns None if the manifest is absent/unparseable so the caller
        falls back to scanning the directory directly (legacy projects
        predating the manifest)."""

        manifest_path = images_dir / "image_information.xml"
        if not manifest_path.exists():
            return None
        try:
            root = ET.parse(manifest_path).getroot()
        except ET.ParseError as e:
            raise RuntimeError(f"Failed to parse {manifest_path}: {e}")

        timestep = root.find("timestep")
        if timestep is None:
            return None

        def text(tag):
            elem = timestep.find(tag)
            return elem.text.strip() if elem is not None and elem.text else ""

        image_file_name = text("image_file_name")
        if not image_file_name:
            return None
        return {
            "path": text("path"),
            "image_file_name": image_file_name,
            "image_header_file_name": text("image_header_file_name"),
            "image_name": text("image_name") or Path(image_file_name).stem,
        }

    @staticmethod
    def _write_image_info_manifest(
        images_dir: Path, image_file_name: str, header_file_name: str, image_name: str, scale_factor: str
    ) -> None:
        """Writes Images/image_information.xml for an image copied into the project, which an empty
        path marks as a local copy."""
        root = ET.Element("ImageObjectInformation", version="1.0")
        timestep = ET.SubElement(root, "timestep", id="0")
        for tag, value in (
            ("created_with_simvascular_version", "0"),
            ("path", ""),
            ("image_file_name", image_file_name),
            ("image_header_file_name", header_file_name),
            ("image_name", image_name),
            ("data_is_local_copy", "true"),
            ("scale_factor", scale_factor),
        ):
            ET.SubElement(timestep, tag).text = value
        ET.indent(root, space="    ")
        ET.ElementTree(root).write(images_dir / "image_information.xml", encoding="UTF-8", xml_declaration=True)

    def _load_paths_folder(self, folder_dir: Path, pathsFolderItemID) -> None:
        """Loads each .pth file in the Paths folder with import_path."""
        for f in folder_dir.iterdir():
            if not f.is_file():
                continue
            if f.suffix.lower() != ".pth":
                logging.warning(f"Detected unknown file {f} in paths folder")
                continue
            try:
                self.import_path(f, pathsFolderItemID, f.stem)
            except Exception as e:
                raise RuntimeError(f"Failed to load {f}: {e}")

    def _load_segmentations_folder(self, folder_dir: Path, segmentationsFolderItemID) -> None:
        """Loads each .ctgr file in the Segmentations folder with import_contour_group.
        SV_PROJECT_FOLDERS puts Paths before Segmentations, so the paths are already loaded by now.

        TODO: extension to read: .s3d"""
        for f in folder_dir.iterdir():
            if not f.is_file():
                continue
            if f.suffix.lower() != ".ctgr":
                logging.warning(f"Detected unknown file {f} in segmentations folder")
                continue
            try:
                self.import_contour_group(f, segmentationsFolderItemID, f.stem)
            except Exception as e:
                raise RuntimeError(f"Failed to load {f}: {e}")

    def _load_simulations_folder(self, folder_dir: Path, shNode, simulationsFolderItemID) -> None:
        """Placeholder for loading the Simulations folder. SimVascular
        stores each simulation job as a .sjb file"""
        # TODO: extension to read: .sjb
        pass

    def read_image(self, file_path: Path, header_path: Path | None = None) -> vtkMRMLScalarVolumeNode:
        """Reads an image file as a volume named after the file. A .vti is oriented by its header
        (see read_vti_image), and any other format is read by Slicer. The header's text, if the
        header exists, is kept in the volume's header attribute to be written back on save."""
        if file_path.suffix.lower() == ".vti":
            volumeNode = self.read_vti_image(file_path, header_path)
        else:
            volumeNode = slicer.util.loadVolume(str(file_path))
            volumeNode.SetName(file_path.stem)
            # The legacy project save skips an image already in the folder it saves to
            volumeNode.SetAttribute("SVImageFile", str(file_path))
        if header_path is not None and header_path.exists():
            volumeNode.SetAttribute("header", header_path.read_text(encoding="utf-8"))
        return volumeNode

    def read_vti_image(self, file_path: Path, header_path: Path | None = None):

        ext = file_path.suffix.lower()
        if ext != ".vti":
            raise ValueError("The provided file is not a VTI file")

        reader = vtk.vtkXMLImageDataReader()
        reader.SetFileName(file_path)
        reader.Update()
        imageData = reader.GetOutput()

        origin = imageData.GetOrigin()
        spacing = imageData.GetSpacing()

        # Slicer requires vtkImageData attached to a volume node to have
        # origin (0,0,0), spacing (1,1,1), and identity direction.All
        # geometry is carried by the IJKToRAS matrix instead.
        imageData.SetOrigin(0.0, 0.0, 0.0)
        imageData.SetSpacing(1.0, 1.0, 1.0)

        volumeNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLScalarVolumeNode", file_path.stem)
        volumeNode.SetAndObserveImageData(imageData)
        # The legacy project save skips an image already in the folder it saves to
        volumeNode.SetAttribute("SVImageFile", str(file_path))

        # Linear (rotation*scale) part of the IJK->LPS transform. SimVascular
        # stores this in the project's <name>.vti.hdr file as the
        # "transform_lps" element and reapplies it on top of the .vti's own
        # geometry.
        linear_lps = self._read_image_header_transform(header_path) if header_path else None
        if linear_lps is None:
            linear_lps = [[spacing[0], 0, 0], [0, spacing[1], 0], [0, 0, spacing[2]]]

        # LPS to RAS conversion - negate the X and Y rows of the linear part
        # and the origin.
        ijkToRAS = vtk.vtkMatrix4x4()
        for row in range(3):
            sign = -1 if row < 2 else 1
            for col in range(3):
                ijkToRAS.SetElement(row, col, sign * linear_lps[row][col])
        ijkToRAS.SetElement(0, 3, -origin[0])
        ijkToRAS.SetElement(1, 3, -origin[1])
        ijkToRAS.SetElement(2, 3, origin[2])
        volumeNode.SetIJKToRASMatrix(ijkToRAS)
        return volumeNode

    def write_vti_image(self, volumeNode, file_path: Path, header_path: Path) -> None:
        """Writes volumeNode as a .vti image and its .vti.hdr header, the pair read_vti_image reads.
        The .vti holds the LPS origin and the spacing, and the header's transform_lps the IJK to LPS
        rotation and spacing."""
        ijkToRAS = vtk.vtkMatrix4x4()
        volumeNode.GetIJKToRASMatrix(ijkToRAS)

        # RAS to LPS negates the X and Y rows. The copy shares the scalars with the volume.
        imageData = vtk.vtkImageData()
        imageData.ShallowCopy(volumeNode.GetImageData())
        imageData.SetOrigin(-ijkToRAS.GetElement(0, 3), -ijkToRAS.GetElement(1, 3), ijkToRAS.GetElement(2, 3))
        imageData.SetSpacing(volumeNode.GetSpacing())

        writer = vtk.vtkXMLImageDataWriter()
        writer.SetFileName(str(file_path))
        writer.SetInputData(imageData)
        if not writer.Write():
            raise RuntimeError(f"Failed to write {file_path}")

        linear_lps = [[(-1 if row < 2 else 1) * ijkToRAS.GetElement(row, col) for col in range(3)] for row in range(3)]
        self._write_image_header(
            header_path, linear_lps, volumeNode.GetAttribute("header"), volumeNode.GetAttribute("SVImageScaleFactor")
        )

    @staticmethod
    def _write_image_header(header_path: Path, linear_lps, header_text: str | None, scale_factor: str | None) -> None:
        """Writes a SimVascular .vti.hdr file whose transform_lps element is linear_lps. The other
        elements come from header_text, the header the image was loaded with, or else are
        SimVascular's defaults for an unscaled image in mm. A scale_factor, given when the image was
        scaled on adding it, marks the image as scaled to cm."""
        if header_text:
            root = ET.fromstring(header_text)
            # SimVascular applies the deprecated transform element too, and it would override transform_lps
            for elem in root.findall("transform") + root.findall("transform_lps"):
                root.remove(elem)
        else:
            root = ET.Element("ImageHeaderInformation", version="1.0")
            for tag, value in (
                ("created_with_simvascular_version", "0"),
                ("modality", "unknown"),
                ("age", "0"),
                ("gender", "unknown"),
                ("ethnicity", "unknown"),
                ("image_is_scaled", "false"),
                ("scale_factor", "1"),
                ("original_units", "mm"),
                ("current_units", "mm"),
            ):
                ET.SubElement(root, tag).text = value
        if scale_factor:
            for tag, value in (("image_is_scaled", "true"), ("scale_factor", scale_factor), ("current_units", "cm")):
                elem = root.find(tag)
                if elem is None:
                    elem = ET.SubElement(root, tag)
                elem.text = value

        transform_elem = ET.SubElement(root, "transform_lps")
        for row in range(3):
            for col in range(3):
                transform_elem.set(f"t{row}{col}", str(linear_lps[row][col]))
        ET.indent(root, space="    ")
        ET.ElementTree(root).write(header_path, encoding="UTF-8", xml_declaration=True)

    def _read_image_header_transform(self, header_path: Path):
        """Parses the transform_lps 3x3 matrix (t00..t22) out of a
        SimVascular .vti.hdr file, the same element
        sv4guiProjectManager::setTransformFromImageHeaderFile reads and
        reapplies to the image's geometry on every project load. Returns
        None if the file is missing or has no transform_lps element, so the
        caller falls back to axis-aligned spacing."""

        if not header_path.exists():
            return None
        try:
            root = ET.parse(header_path).getroot()
        except ET.ParseError as e:
            raise RuntimeError(f"Failed to parse {header_path}: {e}")

        transform_elem = root.find("transform_lps")
        if transform_elem is None:
            return None

        matrix = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
        for row in range(3):
            for col in range(3):
                attr = f"t{row}{col}"
                if attr in transform_elem.attrib:
                    matrix[row][col] = float(transform_elem.attrib[attr])
        return matrix

    def _read_data_from_pth_file(self, file_path: Path) -> slicer.vtkMRMLMarkupsCurveNode | None:
        path_curve_node = slicer.util.getModuleLogic("SVPathPlanning").read_legacy_path(file_path)
        # Turn off visibility and name label by default
        if path_curve_node is not None:
            display_node = path_curve_node.GetDisplayNode()
            if display_node is not None:
                display_node.SetVisibility(False)
                display_node.SetPropertiesLabelVisibility(False)
        return path_curve_node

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
