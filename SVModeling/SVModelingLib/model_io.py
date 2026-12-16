import json
import xml.etree.ElementTree as ET

import slicer

from SVSegmentationLib.contours import LOFTING_PARAMETER_DEFAULTS
from SVModelingLib.models import (
    get_blend_parameters,
    getModelFaceSettings,
    set_model_node_attributes,
    set_model_project,
    updateFaceColorTable,
)


def read_legacy_model_file(vtpPath, projectItemID: int) -> "slicer.vtkMRMLModelNode":
    """Load a SimVascular PolyData model's .vtp surface as a model node of the project at
    projectItemID, returning the node.

    The surface's ModelFaceID cell array numbers its faces. If a .mdl file sits next to the
    surface, the faces are named, typed, colored and shown as it describes, and the segmentations,
    lofting choices and blend settings it lists are set as node attributes (see
    set_model_node_attributes)."""
    modelNode = slicer.util.loadModel(vtpPath)
    modelNode.SetAttribute("filename", vtpPath.name)
    set_model_project(modelNode, projectItemID)
    mdlPath = vtpPath.with_suffix(".mdl")
    if not mdlPath.exists():
        return modelNode

    mdl = read_legacy_mdl_file(mdlPath)
    set_model_node_attributes(
        modelNode,
        mdl["segmentations"],
        mdl["num_sampling"],
        mdl["lofting_parameters"] if mdl["use_uniform"] else None,
        mdl["blend_param"],
        mdl["blend_radii"],
    )
    if mdl["faces"]:
        updateFaceColorTable(modelNode, mdl["faces"])
    return modelNode


def read_legacy_mdl_file(filePath) -> dict:
    """Read the model element of a SimVascular .mdl file, the description saved next to a model's
    surface file.

    Returns a dict with:
    - segmentations: names of the contour groups the model was built from.
    - num_sampling: number of points each contour was sampled with, 0 for each group's own.
    - use_uniform: whether one set of lofting parameters was used for every group.
    - lofting_parameters: those parameters, keyed by LOFTING_PARAMETER_DEFAULTS name. Only the ones
      the file sets.
    - faces: {face id: {"name", "type", "visible", "opacity", "color"}}, where the face id is the
      face's ModelFaceID value in the surface and color is an (r, g, b) tuple.
    - blend_radii: a [face id 1, face id 2, radius] list per blended face pair.
    - blend_param: the blend_param element's attributes, as strings.
    """
    # Older files have a <format> element beside <model>, so the text is wrapped in a single root.
    text = filePath.read_text(encoding="utf-8")
    if text.lstrip().startswith("<?xml"):
        text = text.split("?>", 1)[1]
    modelElement = ET.fromstring(f"<root>{text}</root>").find("model/timestep/model_element")
    faces = {
        int(face.get("id")): {
            "name": face.get("name", ""),
            "type": face.get("type", ""),
            "visible": face.get("visible", "true") == "true",
            "opacity": float(face.get("opacity", 1.0)),
            "color": tuple(float(face.get(f"color{i}", 1.0)) for i in (1, 2, 3)),
        }
        for face in modelElement.iterfind("faces/face")
    }
    blendParamElement = modelElement.find("blend_param")
    return {
        "segmentations": [seg.get("name") for seg in modelElement.iterfind("segmentations/seg")],
        "num_sampling": int(modelElement.get("num_sampling", 0)),
        "use_uniform": int(modelElement.get("use_uniform", 0)) != 0,
        "lofting_parameters": {
            name: modelElement.get(name) for name in LOFTING_PARAMETER_DEFAULTS if modelElement.get(name) is not None
        },
        "faces": faces,
        "blend_radii": [
            [int(pair.get("face_id1")), int(pair.get("face_id2")), float(pair.get("radius"))]
            for pair in modelElement.iterfind("blend_radii/face_pair")
        ],
        "blend_param": dict(blendParamElement.attrib) if blendParamElement is not None else {},
    }


def write_legacy_model_file(modelNode, vtpPath) -> None:
    """Write a model node out as a SimVascular PolyData model: its surface to vtpPath and the .mdl
    file describing it next to it. Inverse of read_legacy_model_file.

    The .mdl lists the model's faces and the SVModeling.* node attributes recording how it was made
    (see set_model_node_attributes), with blend parameters from get_blend_parameters."""
    slicer.util.saveNode(modelNode, str(vtpPath))

    useUniform = modelNode.GetAttribute("SVModeling.UseUniform") == "1"
    modelElementAttributes = {
        "type": "PolyData",
        "num_sampling": modelNode.GetAttribute("SVModeling.NumSampling") or "0",
        "use_uniform": "1" if useUniform else "0",
    }
    if useUniform:
        for name in LOFTING_PARAMETER_DEFAULTS:
            value = modelNode.GetAttribute(f"SVModeling.Lofting.{name}")
            if value is not None:
                modelElementAttributes[name] = value

    modelElement = ET.Element("model", {"type": "PolyData", "version": "1.0"})
    timestepElement = ET.SubElement(modelElement, "timestep", {"id": "0"})
    meElement = ET.SubElement(timestepElement, "model_element", modelElementAttributes)

    segsElement = ET.SubElement(meElement, "segmentations")
    for name in json.loads(modelNode.GetAttribute("SVModeling.Segmentations") or "[]"):
        ET.SubElement(segsElement, "seg", {"name": name})

    facesElement = ET.SubElement(meElement, "faces")
    for faceID, face in getModelFaceSettings(modelNode).items():
        ET.SubElement(facesElement, "face", {
            "id": str(faceID),
            "name": face["name"],
            "type": face["type"],
            "visible": "true" if face["visible"] else "false",
            "opacity": str(face["opacity"]),
            **{f"color{i + 1}": str(c) for i, c in enumerate(face["color"])},
        })

    blendRadiiElement = ET.SubElement(meElement, "blend_radii")
    for faceID1, faceID2, radius in json.loads(modelNode.GetAttribute("SVModeling.BlendRadii") or "[]"):
        ET.SubElement(blendRadiiElement, "face_pair", {
            "face_id1": str(faceID1), "face_id2": str(faceID2), "radius": str(radius),
        })

    ET.SubElement(meElement, "blend_param", get_blend_parameters(modelNode))

    ET.indent(modelElement, space="    ")
    vtpPath.with_suffix(".mdl").write_text(
        f'<?xml version="1.0" encoding="UTF-8" ?>\n{ET.tostring(modelElement, encoding="unicode")}\n',
        encoding="utf-8",
    )
