import qt
import slicer
import vtk
from SubjectHierarchyPlugins import AbstractScriptedSubjectHierarchyPlugin

from SVHome import ImportDialog
from SVModeling import CreateModelDialog
from SVPathPlanning import CreatePathDialog
from SVSegmentation import CreateContourGroupDialog


class SVHomeSubjectHierarchyPlugin(AbstractScriptedSubjectHierarchyPlugin):
    """Adds right-click context-menu actions for SimVascular project folders
    in the Subject Hierarchy tree. Actions are folder-specific: the set of
    actions shown depends on the name of the category folder (Images, Paths,
    etc.). Native Slicer context-menu items are preserved; SV actions appear
    as an additional section."""

    filePath = __file__

    def __init__(self, scriptedPlugin):
        scriptedPlugin.name = "SimVascular"

        # Adds actions to their own separate section
        setPos = slicer.qSlicerSubjectHierarchyAbstractPlugin.setActionPosition
        svSection = slicer.qSlicerSubjectHierarchyAbstractPlugin.SectionBottom + 100

        # Images folder actions
        self.addReplaceImageAction = qt.QAction("SV: Add/Replace Image", scriptedPlugin)
        self.addReplaceImageAction.objectName = "SVAddReplaceImage"
        self.addReplaceImageAction.connect("triggered()", self.onAddReplaceImage)
        setPos(self.addReplaceImageAction, svSection)

        # Paths folder actions
        self.createPathAction = qt.QAction("SV: Create Path", scriptedPlugin)
        self.createPathAction.objectName = "SVCreatePath"
        self.createPathAction.triggered.connect(self.onCreatePath)
        setPos(self.createPathAction, svSection)

        self.importPathsAction = qt.QAction("SV: Import Paths", scriptedPlugin)
        self.importPathsAction.objectName = "SVImportPaths"
        self.importPathsAction.triggered.connect(self.onImport)
        setPos(self.importPathsAction, svSection)

        # Segmentations folder actions
        self.createContourGroupAction = qt.QAction("SV: Create Contour Group", scriptedPlugin)
        self.createContourGroupAction.objectName = "SVCreateContourGroup"
        self.createContourGroupAction.triggered.connect(self.onCreateContourGroup)
        setPos(self.createContourGroupAction, svSection)

        self.importSegmentationsAction = qt.QAction("SV: Import Segmentations", scriptedPlugin)
        self.importSegmentationsAction.objectName = "SVImportSegmentations"
        self.importSegmentationsAction.triggered.connect(self.onImport)
        setPos(self.importSegmentationsAction, svSection)

        # Models folder actions
        self.createPolyDataModelAction = qt.QAction("SV: Create PolyData Model", scriptedPlugin)
        self.createPolyDataModelAction.objectName = "SVCreatePolyDataModel"
        self.createPolyDataModelAction.triggered.connect(self.onCreatePolyDataModel)
        setPos(self.createPolyDataModelAction, svSection)

        self.importSolidModelAction = qt.QAction("SV: Import Solid Model", scriptedPlugin)
        self.importSolidModelAction.objectName = "SVImportSolidModel"
        self.importSolidModelAction.triggered.connect(self.onImport)
        setPos(self.importSolidModelAction, svSection)

        # Meshes folder actions
        self.createMeshAction = qt.QAction("SV: Create Mesh", scriptedPlugin)
        self.createMeshAction.objectName = "SVCreateMesh"
        self.createMeshAction.connect("triggered()", self.onCreateMesh)
        setPos(self.createMeshAction, svSection)

        # Simulations folder actions
        self.createSimulationJobAction = qt.QAction("SV: Create Simulation Job", scriptedPlugin)
        self.createSimulationJobAction.objectName = "SVCreateSimulationJob"
        self.createSimulationJobAction.connect("triggered()", self.onCreateSimulationJob)
        setPos(self.createSimulationJobAction, svSection)

        # svFSI (MultiPhysics) folder actions
        self.createMultiPhysicsJobAction = qt.QAction("SV: Create MultiPhysics Job", scriptedPlugin)
        self.createMultiPhysicsJobAction.objectName = "SVCreateMultiPhysicsJob"
        self.createMultiPhysicsJobAction.connect("triggered()", self.onCreateMultiPhysicsJob)
        setPos(self.createMultiPhysicsJobAction, svSection)

        # ROMSimulations folder actions
        self.createROMSimulationJobAction = qt.QAction("SV: Create ROM Simulation Job", scriptedPlugin)
        self.createROMSimulationJobAction.objectName = "SVCreateROMSimulationJob"
        self.createROMSimulationJobAction.connect("triggered()", self.onCreateROMSimulationJob)
        setPos(self.createROMSimulationJobAction, svSection)

        self._allActions = [
            self.addReplaceImageAction,
            self.createPathAction,
            self.importPathsAction,
            self.createContourGroupAction,
            self.importSegmentationsAction,
            self.createPolyDataModelAction,
            self.importSolidModelAction,
            self.createMeshAction,
            self.createSimulationJobAction,
            self.createMultiPhysicsJobAction,
            self.createROMSimulationJobAction,
        ]

        self._folderActions = {
            "Images": [self.addReplaceImageAction],
            "Paths": [self.createPathAction, self.importPathsAction],
            "Segmentations": [self.createContourGroupAction, self.importSegmentationsAction],
            "Models": [self.createPolyDataModelAction, self.importSolidModelAction],
            "Meshes": [self.createMeshAction],
            "Simulations": [self.createSimulationJobAction],
            "svFSI": [self.createMultiPhysicsJobAction],
            "ROMSimulations": [self.createROMSimulationJobAction],
        }

    def onImport(self):
        """Imports a file into the right-clicked Paths, Segmentations or Models folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = slicer.qSlicerSubjectHierarchyPluginHandler.instance().currentItem()
        importType = shNode.GetItemName(folderItemID)
        returncode, filePath, name = ImportDialog(importType, self._childNames(folderItemID)).customexec_()
        if not returncode:
            return

        logic = slicer.util.getModuleLogic("SVHome")
        importFile = {
            "Paths": logic.import_path,
            "Segmentations": logic.import_contour_group,
            "Models": logic.import_model,
        }[importType]
        with slicer.util.tryWithErrorDisplay(f"Failed to import {filePath.name}.", waitCursor=True):
            result = importFile(filePath, folderItemID, name)
            if not result:
                slicer.util.warningDisplay(
                    f"Nothing was imported from {filePath.name}. For a segmentation, its path must be in this project.",
                    windowTitle="Import Failed",
                )
            elif importType == "Models" and not result.GetPolyData().GetCellData().GetArray("ModelFaceID"):
                self._offerExtractFaces(result)

    @staticmethod
    def _offerExtractFaces(modelNode):
        """Asks whether to extract faces for a model imported without any, and at what separation
        angle."""
        if not slicer.util.confirmYesNoDisplay(
            "No face info found. Would you like to extract faces for the model?", windowTitle="No Face Info"
        ):
            return
        angleDialog = qt.QInputDialog(slicer.util.mainWindow())
        angleDialog.setWindowTitle("Extract Faces")
        angleDialog.setLabelText("Separation Angle:")
        angleDialog.setInputMode(qt.QInputDialog.DoubleInput)
        angleDialog.setDoubleRange(0, 90)
        angleDialog.setDoubleDecimals(0)
        angleDialog.setDoubleValue(50)
        if angleDialog.exec_():
            slicer.util.getModuleLogic("SVModeling").extract_faces(modelNode, angleDialog.doubleValue)

    def onCreatePath(self):
        """Creates an empty path in the right-clicked Paths folder."""
        folderItemID = slicer.qSlicerSubjectHierarchyPluginHandler.instance().currentItem()
        returncode, name, curveType, subdivType, value = CreatePathDialog().customexec_()
        if returncode:
            slicer.util.getModuleLogic("SVPathPlanning").create_path(name, curveType, subdivType, value, folderItemID)

    def onCreateContourGroup(self):
        """Creates an empty contour group in the right-clicked Segmentations folder."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        folderItemID = slicer.qSlicerSubjectHierarchyPluginHandler.instance().currentItem()
        returncode, name, pathNode = CreateContourGroupDialog(shNode.GetItemParent(folderItemID)).customexec_()
        if returncode:
            slicer.util.getModuleLogic("SVSegmentation").create_contour_group(name, pathNode, folderItemID)

    def onCreatePolyDataModel(self):
        """Creates an empty model in the right-clicked Models folder."""
        folderItemID = slicer.qSlicerSubjectHierarchyPluginHandler.instance().currentItem()
        returncode, name = CreateModelDialog(self._childNames(folderItemID)).customexec_()
        if returncode:
            slicer.util.getModuleLogic("SVModeling").create_model(name, folderItemID)

    @staticmethod
    def _childNames(folderItemID) -> set[str]:
        """The names of folderItemID's direct children."""
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        childItemIDs = vtk.vtkIdList()
        shNode.GetItemChildren(folderItemID, childItemIDs)
        return {shNode.GetItemName(childItemIDs.GetId(i)) for i in range(childItemIDs.GetNumberOfIds())}

    # Place holder callbacks

    def onAddReplaceImage(self):
        slicer.util.infoDisplay("Add/Replace Image — not yet implemented")

    def onCreateMesh(self):
        slicer.util.infoDisplay("Create Mesh — not yet implemented")

    def onCreateSimulationJob(self):
        slicer.util.infoDisplay("Create Simulation Job — not yet implemented")

    def onCreateMultiPhysicsJob(self):
        slicer.util.infoDisplay("Create MultiPhysics Job — not yet implemented")

    def onCreateROMSimulationJob(self):
        slicer.util.infoDisplay("Create ROM Simulation Job — not yet implemented")

    # Subject Hierarchy tree item context menu

    def itemContextMenuActions(self):
        return self._allActions

    def showContextMenuActionsForItem(self, itemID):
        for action in self._allActions:
            action.visible = False
        self._setActionVisibilityForItem(itemID)

    # 3D/slice view background context menu 

    def viewContextMenuActions(self):
        return self._allActions

    def showViewContextMenuActionsForItem(self, itemID, eventData=None):
        for action in self._allActions:
            action.visible = False
        self._setActionVisibilityForItem(itemID)

    # --- shared visibility logic ---

    def _setActionVisibilityForItem(self, itemID):
        if not self._belongsToSVHomeProject(itemID):
            return

        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        projectItemID = self._svHomeProjectItemID(itemID)

        # Only show actions on category folders (direct children of the project root)
        if shNode.GetItemParent(itemID) != projectItemID:
            return

        folderName = shNode.GetItemName(itemID)
        for action in self._folderActions.get(folderName, []):
            action.visible = True

    def _belongsToSVHomeProject(self, itemID) -> bool:
        return self._svHomeProjectItemID(itemID) is not None

    def _svHomeProjectItemID(self, itemID):
        shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
        currentID = itemID
        while currentID and currentID != shNode.GetSceneItemID():
            if shNode.GetItemAttribute(currentID, "SimVascularProject"):
                return currentID
            currentID = shNode.GetItemParent(currentID)
        return None
