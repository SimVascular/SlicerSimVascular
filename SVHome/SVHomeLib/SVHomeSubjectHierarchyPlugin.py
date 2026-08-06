import qt
import slicer
from SubjectHierarchyPlugins import AbstractScriptedSubjectHierarchyPlugin

from SVHomeLib.utils import SV_PROJECT_FOLDERS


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
        self.createPathAction.connect("triggered()", self.onCreatePath)
        setPos(self.createPathAction, svSection)

        self.importPathsAction = qt.QAction("SV: Import Paths", scriptedPlugin)
        self.importPathsAction.objectName = "SVImportPaths"
        self.importPathsAction.connect("triggered()", self.onImportPaths)
        setPos(self.importPathsAction, svSection)

        self.exportLegacyPathsAction = qt.QAction("SV: Export All as Legacy Paths", scriptedPlugin)
        self.exportLegacyPathsAction.objectName = "SVExportLegacyPaths"
        self.exportLegacyPathsAction.connect("triggered()", self.onExportLegacyPaths)
        setPos(self.exportLegacyPathsAction, svSection)

        # Segmentations folder actions
        self.createContourGroupAction = qt.QAction("SV: Create Contour Group", scriptedPlugin)
        self.createContourGroupAction.objectName = "SVCreateContourGroup"
        self.createContourGroupAction.connect("triggered()", self.onCreateContourGroup)
        setPos(self.createContourGroupAction, svSection)

        self.importSegmentationsAction = qt.QAction("SV: Import Segmentations", scriptedPlugin)
        self.importSegmentationsAction.objectName = "SVImportSegmentations"
        self.importSegmentationsAction.connect("triggered()", self.onImportSegmentations)
        setPos(self.importSegmentationsAction, svSection)

        # Models folder actions
        self.createModelAction = qt.QAction("SV: Create Model", scriptedPlugin)
        self.createModelAction.objectName = "SVCreateModel"
        self.createModelAction.connect("triggered()", self.onCreateModel)
        setPos(self.createModelAction, svSection)

        self.importSolidModelAction = qt.QAction("SV: Import Solid Model", scriptedPlugin)
        self.importSolidModelAction.objectName = "SVImportSolidModel"
        self.importSolidModelAction.connect("triggered()", self.onImportSolidModel)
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
            self.exportLegacyPathsAction,
            self.createContourGroupAction,
            self.importSegmentationsAction,
            self.createModelAction,
            self.importSolidModelAction,
            self.createMeshAction,
            self.createSimulationJobAction,
            self.createMultiPhysicsJobAction,
            self.createROMSimulationJobAction,
        ]

        self._folderActions = {
            "Images": [self.addReplaceImageAction],
            "Paths": [self.createPathAction, self.importPathsAction, self.exportLegacyPathsAction],
            "Segmentations": [self.createContourGroupAction, self.importSegmentationsAction],
            "Models": [self.createModelAction, self.importSolidModelAction],
            "Meshes": [self.createMeshAction],
            "Simulations": [self.createSimulationJobAction],
            "svFSI": [self.createMultiPhysicsJobAction],
            "ROMSimulations": [self.createROMSimulationJobAction],
        }

    # Place holder callbacks

    def onAddReplaceImage(self):
        slicer.util.infoDisplay("Add/Replace Image — not yet implemented")

    def onCreatePath(self):
        slicer.util.infoDisplay("Create Path — not yet implemented")

    def onImportPaths(self):
        slicer.util.infoDisplay("Import Paths — not yet implemented")

    def onExportLegacyPaths(self):
        slicer.util.infoDisplay("Export All as Legacy Paths — not yet implemented")

    def onCreateContourGroup(self):
        slicer.util.infoDisplay("Create Contour Group — not yet implemented")

    def onImportSegmentations(self):
        slicer.util.infoDisplay("Import Segmentations — not yet implemented")

    def onCreateModel(self):
        slicer.util.infoDisplay("Create Model — not yet implemented")

    def onImportSolidModel(self):
        slicer.util.infoDisplay("Import Solid Model — not yet implemented")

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
