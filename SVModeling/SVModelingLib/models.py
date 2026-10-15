import json

import vtk
import slicer


BLEND_PARAMETER_DEFAULTS = {
    "blend_iters": "2", "sub_blend_iters": "3", "cstr_smooth_iters": "2", "lap_smooth_iters": "50",
    "subdivision_iters": "1", "decimation": "0.01",
}


def get_blend_parameters(modelNode) -> dict[str, str]:
    """A model's blend parameters as strings keyed by BLEND_PARAMETER_DEFAULTS name, with the
    default filled in for any the model does not set."""
    return {
        name: modelNode.GetAttribute(f"SVModeling.Blend.{name}") or default
        for name, default in BLEND_PARAMETER_DEFAULTS.items()
    }


def set_model_project(modelNode, projectItemID: int) -> None:
    """Marks modelNode as a Models-folder model of the project at projectItemID. The SVModeling
    attribute holds the project folder's SVProjectID, which stays valid across project renames."""
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    modelNode.SetAttribute("SVModeling", shNode.GetItemAttribute(projectItemID, "SVProjectID"))


def set_model_node_attributes(
    modelNode,
    segmentationNames: list[str],
    numSamplingPts: int,
    uniformParameters: dict[str, str] | None,
    blendParameters: dict[str, str] | None = None,
    blendRadii: list | None = None,
) -> None:
    """Sets the modelNode attributes describing how the model was made:
    - SVModeling.Segmentations: JSON list of the names of the contour groups it was generated from.
    - SVModeling.NumSampling: the number of sampling points.
    - SVModeling.UseUniform: "1" if every group was lofted with uniformParameters, "0" if each used
      its own (uniformParameters is None).
    - SVModeling.Lofting.<name>: each of uniformParameters.
    - SVModeling.Blend.<name>: each of blendParameters, if given.
    - SVModeling.BlendRadii: JSON list of [face id 1, face id 2, radius], if blendRadii is given.

    SegmentationSelectionDialog opens with the first four.
    """
    modelNode.SetAttribute("SVModeling.Segmentations", json.dumps(segmentationNames))
    modelNode.SetAttribute("SVModeling.NumSampling", str(numSamplingPts))
    modelNode.SetAttribute("SVModeling.UseUniform", "0" if uniformParameters is None else "1")
    for name, value in (uniformParameters or {}).items():
        modelNode.SetAttribute(f"SVModeling.Lofting.{name}", value)
    for name, value in (blendParameters or {}).items():
        modelNode.SetAttribute(f"SVModeling.Blend.{name}", value)
    if blendRadii is not None:
        modelNode.SetAttribute("SVModeling.BlendRadii", json.dumps(blendRadii))


def faceColorTable(modelNode) -> "slicer.vtkMRMLColorTableNode | None":
    """Returns the color table holding the name and color of each of a model's faces, or None if the
    model has no faces defined. It is the color node of the model's display node, told apart
    from Slicer's default color nodes by its SVModelFaces attribute."""
    displayNode = modelNode.GetDisplayNode()
    colorNode = displayNode.GetColorNode() if displayNode else None
    if colorNode is None or colorNode.GetAttribute("SVModelFaces") != "1":
        return None
    return colorNode


def getModelFaceSettings(modelNode) -> dict[int, dict]:
    """Returns a model's faces as updateFaceColorTable takes them: each face ID with the face's
    "name", "type", "color", "visible" and "opacity". Empty if the model has no faces defined."""
    colorTableNode = faceColorTable(modelNode)
    if colorTableNode is None:
        return {}
    faces = {}
    rgba = [0.0] * 4
    for faceID, faceType in json.loads(modelNode.GetAttribute("SVModeling.FaceTypes")).items():
        faceID = int(faceID)
        colorTableNode.GetColor(faceID, rgba)
        faces[faceID] = {
            "name": colorTableNode.GetColorName(faceID),
            "type": faceType,
            "color": tuple(rgba[:3]),
            "visible": rgba[3] > 0,
            "opacity": rgba[3] or 1.0,
        }
    return faces


def updateFaceColorTable(modelNode, faces: dict[int, dict]) -> None:
    """Define a model's faces and color the model by them.

    faces maps each ModelFaceID value in the model's surface to a dict describing the face:
    "name", "type" ("wall", "cap", or "" if unknown), and optionally "color" as (r, g, b),
    "visible" and "opacity". A face without a color is white.

    Names and colors go in the model's face color table, indexed by face ID, which the model is
    then displayed with. The table's alpha is the face's opacity, or zero for a hidden face.
    Types are stored on the model node as its SVModeling.FaceTypes attribute, since a face's
    name can be edited.
    """
    colorTableNode = faceColorTable(modelNode)
    if colorTableNode is None:
        colorTableNode = slicer.mrmlScene.AddNewNodeByClass(
            "vtkMRMLColorTableNode", f"{modelNode.GetName()} faces"
        )
        colorTableNode.SetTypeToUser()
        colorTableNode.SetAttribute("SVModelFaces", "1")

    numberOfColors = max(faces, default=0) + 1
    wasModifying = colorTableNode.StartModify()
    colorTableNode.SetNumberOfColors(numberOfColors)
    for faceID in range(numberOfColors):
        if faceID in faces:
            face = faces[faceID]
            color = face.get("color") or (1.0, 1.0, 1.0)
            alpha = face.get("opacity", 1.0) if face.get("visible", True) else 0.0
            colorTableNode.SetColor(faceID, face["name"], *color, alpha)
        else:
            colorTableNode.SetColor(faceID, "", 0.35, 0.35, 0.35, 1.0)
            colorTableNode.SetColorDefined(faceID, False)
    colorTableNode.GetLookupTable().SetTableRange(0, numberOfColors)
    colorTableNode.EndModify(wasModifying)

    displayNode = modelNode.GetDisplayNode()
    displayNode.SetActiveScalarName("ModelFaceID")
    displayNode.SetActiveAttributeLocation(vtk.vtkAssignAttribute.CELL_DATA)
    displayNode.SetAndObserveColorNodeID(colorTableNode.GetID())
    displayNode.SetScalarRangeFlag(slicer.vtkMRMLDisplayNode.UseColorNodeScalarRange)
    displayNode.SetScalarVisibility(True)
    modelNode.SetAttribute(
        "SVModeling.FaceTypes", json.dumps({faceID: face["type"] for faceID, face in faces.items()})
    )
