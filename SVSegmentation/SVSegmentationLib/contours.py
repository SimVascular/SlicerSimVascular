from enum import Enum

import vtk
import slicer


class ContourType(Enum):
    POLYGON = "Polygon"
    SPLINE_POLYGON = "SplinePolygon"
    CIRCLE = "Circle"
    ELLIPSE = "Ellipse"


_CONTOUR_CURVE_TYPE = {
    ContourType.POLYGON: 0, # Linear
    ContourType.SPLINE_POLYGON: 1, # Cardinal Spline
}

_CONTOUR_NODE_CLASS = {
    ContourType.POLYGON: "vtkMRMLMarkupsClosedCurveNode",
    ContourType.SPLINE_POLYGON: "vtkMRMLMarkupsClosedCurveNode",
    ContourType.CIRCLE: "vtkMRMLMarkupsCircleNode",
    ContourType.ELLIPSE: "vtkMRMLMarkupsEllipseNode",
}


def get_or_create_segmentations_folder(projectItemID: int) -> int:
    """The project's "Segmentations" folder item, creating it if it doesn't exist."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    folderItemID = shNode.GetItemChildWithName(projectItemID, "Segmentations")
    if not folderItemID:
        folderItemID = shNode.CreateFolderItem(projectItemID, "Segmentations")
    return folderItemID


def list_contour_group_items(segmentationsFolderItemID: int) -> list[int]:
    """The contour group folder items directly under a project's "Segmentations" folder."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    if not segmentationsFolderItemID:
        return []
    childItemIDs = vtk.vtkIdList()
    shNode.GetItemChildren(segmentationsFolderItemID, childItemIDs)
    return [
        childItemIDs.GetId(i)
        for i in range(childItemIDs.GetNumberOfIds())
        if shNode.GetItemAttribute(childItemIDs.GetId(i), "SVContourGroup") == "1"
    ]


def find_group_contour_nodes(groupName: str) -> list:
    """A contour group's contour markups nodes, sorted by path point index.

    Contours name their group rather than pointing at its folder item: item ids are renumbered on
    every scene load, while names and attributes are saved with the scene. Group names are kept
    unique when a group is created."""
    contourNodes = [
        node for node in slicer.util.getNodesByClass("vtkMRMLMarkupsNode")
        if node.GetAttribute("SVContour") == "1"
        and node.GetAttribute("SVSegmentation.ContourGroupName") == groupName
    ]
    contourNodes.sort(key=lambda node: int(node.GetAttribute("SVSegmentation.PathPointIndex")))
    return contourNodes

def create_contour_group(name: str, pathNode, segmentationsFolderItemID: int) -> int:
    """Create a new contour-group folder associated with a path curve node, and return its item
    id. The caller is responsible for `name` being unique among the folder's contour groups."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    groupItemID = shNode.CreateFolderItem(segmentationsFolderItemID, name)
    shNode.SetItemAttribute(groupItemID, "SVContourGroup", "1")
    shNode.SetItemAttribute(groupItemID, "SVSegmentation.PathNodeID", pathNode.GetID())
    return groupItemID


def create_contour_node(
    groupItemID: int, contourType: ContourType, pathPointIndex: int
) -> "slicer.vtkMRMLMarkupsNode":
    """Create a new contour markups node of the given style, belonging to the contour group
    folder groupItemID, at the given dense path-point index."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    groupName = shNode.GetItemName(groupItemID)
    name = f"{groupName}_contour_{pathPointIndex}"
    contourNode = slicer.mrmlScene.AddNewNodeByClass(_CONTOUR_NODE_CLASS[contourType], name)
    if contourType in _CONTOUR_CURVE_TYPE:
        contourNode.SetCurveType(_CONTOUR_CURVE_TYPE[contourType])
    contourNode.SetAttribute("SVContour", "1")
    contourNode.SetAttribute("SVSegmentation.ContourGroupName", groupName)
    contourNode.SetAttribute("SVSegmentation.ContourType", contourType.value)
    contourNode.SetAttribute("SVSegmentation.PathPointIndex", str(pathPointIndex))
    # Reduce default glyph size
    contourNode.CreateDefaultDisplayNodes()
    contourNode.GetDisplayNode().SetGlyphScale(1.0)
    return contourNode
