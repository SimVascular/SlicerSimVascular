"""SimVascular's ROM simulation job files: `ROMSimulations/<job>.romsimjob`, an XML `mitk_job` of property groups,
with `inlet_face_names.dat` and `centerlines.vtp` in the job's folder `ROMSimulations/<job>/`. The functions take
the SV1DSolver logic, whose job methods they read and set the job through."""

import logging
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import slicer

from svromsetup import boundary_conditions as bcs

# The job settings a .romsimjob holds, as (property group, key, SV1DSolverParameterNode field). The Linear and
# Olufsen keys are written and read only for that material model.
LEGACY_JOB_PROPERTIES = (
    ("basic_props", "Fluid Density", "density"),
    ("basic_props", "Fluid Viscosity", "viscosity"),
    ("mesh_props", "Number of segments per branch", "numberOfSegments"),
    ("mesh_props", "Adaptive Meshing", "adaptiveMeshing"),
    ("wall_props", "Linear Material Ehr", "ehR"),
    ("wall_props", "Linear Material Pressure", "pressure"),
    ("wall_props", "Olufsen Material K1", "olufsenK1"),
    ("wall_props", "Olufsen Material K2", "olufsenK2"),
    ("wall_props", "Olufsen Material K3", "olufsenK3"),
    ("wall_props", "Olufsen Material Exponent", "olufsenExponent"),
    ("wall_props", "Olufsen Material Pressure", "pressure"),
    ("solver_props", "Number of Timesteps", "numTimeSteps"),
    ("solver_props", "Time Step Size", "timeStepSize"),
    ("solver_props", "Number of Timesteps between Saving Data", "numTimeStepsSavingData"),
)
# SimVascular's property groups, in the order it writes them.
LEGACY_JOB_GROUPS = (
    "model_props", "basic_props", "cap_props", "convert_results_props", "mesh_props", "wall_props", "var_props",
    "solver_props", "run_props",
)
# SimVascular's name for an inflow, and the file in a job's folder naming its inlet.
LEGACY_INFLOW = "Prescribed Velocities"
INLET_FACE_NAMES_FILE = "inlet_face_names.dat"


def read_legacy_job_file(logic, jobPath: Path, folderItemID: int):
    """Loads a .romsimjob as a job named after the file in the ROMSimulations folder folderItemID, with the inlet
    named in inlet_face_names.dat and the centerlines.vtp in the job's folder. Returns the job node, or None if
    the model it names is not among the project's models. A cap whose boundary condition cannot be read is left
    without one."""
    # SimVascular writes the waveforms' line breaks into attributes as they are, which an XML parser reads
    # as spaces, so they are escaped first.
    text = jobPath.read_text(encoding="utf-8")
    text = re.sub(r'="[^"]*"', lambda match: match.group(0).replace("\r\n", "&#10;").replace("\n", "&#10;"), text)
    root = ET.fromstring(text)
    shNode = slicer.mrmlScene.GetSubjectHierarchyNode()
    projectID = shNode.GetItemAttribute(shNode.GetItemParent(folderItemID), "SVProjectID")
    modelName = root.get("model_name", "")
    modelNode = next(
        (
            node for node in slicer.util.getNodesByClass("vtkMRMLModelNode")
            if node.GetAttribute("SVModeling") == projectID and node.GetName() == modelName
        ),
        None,
    )
    if modelNode is None:
        logging.warning(f"{jobPath.name} is not loaded: its model {modelName!r} is not in the project")
        return None
    jobNode = logic.create_job(jobPath.stem, modelNode, folderItemID)

    props = {
        group: {prop.get("key"): prop.get("value", "") for prop in root.iterfind(f"job/{group}/prop")}
        for group in LEGACY_JOB_GROUPS
    }
    # SimVascular's ROM jobs are always in cm, which the file does not record.
    values = {"units": "cm"}
    materialModel = props["wall_props"].get("Material Model", "").capitalize()
    if materialModel in ("Linear", "Olufsen"):
        values["materialModel"] = materialModel
    for group, key, name in LEGACY_JOB_PROPERTIES:
        value = props[group].get(key, "").strip()
        if not value or (key.startswith(("Linear", "Olufsen")) and not key.startswith(materialModel or "Linear")):
            continue
        try:
            values[name] = value == "1" if name == "adaptiveMeshing" else float(value)
        except ValueError:
            logging.warning(f"{jobPath.name}: {key} {value!r} is not a number and is left at its default")
    logic.set_job_parameters(jobNode, values)

    capIDs = {name: faceID for faceID, name in logic.get_caps(modelNode).items()}
    jobDirectory = jobPath.with_suffix("")
    inletNamesPath = jobDirectory / INLET_FACE_NAMES_FILE
    inletNames = inletNamesPath.read_text(encoding="utf-8").splitlines() if inletNamesPath.is_file() else []
    inletName = inletNames[0].strip() if inletNames else props["model_props"].get("Inlet Face Name", "")
    if inletName in capIDs:
        logic.set_inlet_face_id(jobNode, capIDs[inletName])

    for capElement in root.iterfind("job/cap_props/cap"):
        capName = capElement.get("name", "")
        capProps = {prop.get("key"): prop.get("value", "") for prop in capElement.iterfind("prop")}
        kind = capProps.get("BC Type", "")
        numbers = [value for value in re.split(r"[(),{}\s]+", capProps.get("Values", "")) if value]
        try:
            if capName not in capIDs:
                raise ValueError("the model has no cap of that name")
            if kind == LEGACY_INFLOW:
                condition = _read_waveform(capProps.get("Flow Rate", ""), capProps.get("Original File", ""))
                if capProps.get("Flip Normal") == "True":
                    condition = condition.flipped()
            elif kind == bcs.RCR_KIND and len(numbers) == 3:
                condition = bcs.from_fields(kind, numbers + [capProps.get("Pressure", "")])
            elif kind == bcs.RESISTANCE_KIND and len(numbers) == 1 and float(capProps.get("Pressure") or 0) == 0:
                condition = bcs.from_fields(kind, numbers)
            elif kind == bcs.CORONARY_KIND and len(numbers) == 5:
                pim = _read_waveform(capProps.get("Timed Pressure", ""), capProps.get("Original File", ""))
                fields = numbers + [capProps.get("Pressure Period", ""), capProps.get("Pressure Scaling", "")]
                condition = bcs.from_fields(kind, fields, pressure=(pim.time, pim.flow, pim.source))
            else:
                raise ValueError(f"{kind or 'no type'} with values {capProps.get('Values', '')!r} cannot be read")
        except (ValueError, OSError) as error:
            logging.warning(f"{jobPath.name}: cap {capName} is left without a boundary condition: {error}")
            continue
        logic.set_boundary_condition(jobNode, capIDs[capName], condition)

    centerlinesPath = jobDirectory / "centerlines.vtp"
    if centerlinesPath.is_file():
        loadedNode = slicer.util.loadModel(str(centerlinesPath))
        # SimVascular's are not split into branches; only centerlines split as compute_centerlines splits them are kept.
        if loadedNode.GetPolyData().GetPointData().GetArray("BranchId") is not None:
            centerlinesNode = logic.get_results_node(jobNode, "SV1DSolverCenterlines", f"{jobPath.stem} centerlines")
            centerlinesNode.SetAndObservePolyData(loadedNode.GetPolyData())
        else:
            logging.info(f"{jobPath.name}: {centerlinesPath.name} is not split into branches and is not loaded")
        slicer.mrmlScene.RemoveNode(loadedNode)
    return jobNode


def _read_waveform(text: str, fileName: str) -> bcs.Inflow:
    """A waveform from the file text a .romsimjob holds, named after the file it came from."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "waveform.dat"
        path.write_text(text)
        waveform = bcs.read_flow_file(path)
    return bcs.Inflow(waveform.time, waveform.flow, bcs.file_name(fileName))


def write_legacy_job_file(logic, jobNode, jobPath: Path) -> None:
    """Writes a job out as a .romsimjob, with inlet_face_names.dat and the centerlines.vtp in the job's folder."""
    modelNode = logic.get_job_model(jobNode)
    caps = logic.get_caps(modelNode) if modelNode else {}
    values = logic.get_job_settings(jobNode)

    props = {group: {} for group in LEGACY_JOB_GROUPS}
    inletName = caps.get(logic.get_inlet_face_id(jobNode), "")
    if inletName:
        props["model_props"]["Inlet Face Name"] = inletName
    props["wall_props"]["Material Model"] = values["materialModel"].upper()
    for group, key, name in LEGACY_JOB_PROPERTIES:
        if key.startswith(("Linear", "Olufsen")) and not key.startswith(values["materialModel"]):
            continue
        value = values[name]
        if isinstance(value, bool):
            props[group][key] = "1" if value else "0"
        else:
            props[group][key] = str(int(value)) if float(value).is_integer() else repr(float(value))

    capProps = {}
    for faceID, condition in logic.get_boundary_conditions(jobNode).items():
        if faceID not in caps:
            continue
        fields = bcs.fields_of(condition)
        if isinstance(condition, bcs.Inflow):
            # The file's flows, which Flip Normal negates.
            waveform = condition.flipped() if condition.negated else condition
            entry = {
                "BC Type": LEGACY_INFLOW, "Analytic Shape": "parabolic", "Period": repr(float(waveform.period)),
                "Point Number": "201", "Fourier Modes": "10", "Flip Normal": "True" if condition.negated else "False",
                "Flow Rate": "".join(f"{float(t)!r} {float(q)!r}\n" for t, q in zip(waveform.time, waveform.flow)),
                "Original File": waveform.source,
            }
        elif isinstance(condition, bcs.RCR):
            entry = {
                "BC Type": condition.kind, "Values": " ".join(fields[:3]), "Pressure": fields[3],
                "R Values": f"{fields[0]} {fields[2]}", "C Values": fields[1],
            }
        elif isinstance(condition, bcs.Resistance):
            entry = {"BC Type": condition.kind, "Values": fields[0], "Pressure": "0"}
        else:
            entry = {
                "BC Type": condition.kind, "Values": " ".join(fields[:5]), "Pressure": "0",
                "Original File": condition.source,
                "Timed Pressure": "".join(f"{float(t)!r} {float(p)!r}\n" for t, p in zip(condition.time, condition.pressure)),
                "Pressure Period": repr(float(condition.pim_period or condition.time[-1])), "Pressure Scaling": fields[6],
                "R Values": f"{fields[0]} {fields[2]} {fields[4]}", "C Values": f"{fields[1]} {fields[3]}",
            }
        capProps[caps[faceID]] = entry

    attributes = {"model_name": modelNode.GetName() if modelNode else "", "model_order": "1", "mesh_name": "", "status": "", "version": "1.0"}
    rootElement = ET.Element("mitk_job", attributes)
    jobElement = ET.SubElement(rootElement, "job")
    for group in LEGACY_JOB_GROUPS:
        groupElement = ET.SubElement(jobElement, group)
        for capName, entry in sorted(capProps.items()) if group == "cap_props" else ():
            capElement = ET.SubElement(groupElement, "cap", {"name": capName})
            for key, value in sorted(entry.items()):
                ET.SubElement(capElement, "prop", {"key": key, "value": value})
        for key, value in sorted(props[group].items()):
            ET.SubElement(groupElement, "prop", {"key": key, "value": value})
    ET.indent(rootElement, space="    ")
    jobPath.write_text(
        f'<?xml version="1.0" encoding="UTF-8" ?>\n{ET.tostring(rootElement, encoding="unicode")}\n', encoding="utf-8"
    )

    jobDirectory = jobPath.with_suffix("")
    jobDirectory.mkdir(parents=True, exist_ok=True)
    if inletName:
        (jobDirectory / INLET_FACE_NAMES_FILE).write_text(inletName + "\n", encoding="utf-8")
    centerlinesNode = logic.get_centerlines_node(jobNode)
    if centerlinesNode is not None:
        slicer.util.saveNode(centerlinesNode, str(jobDirectory / "centerlines.vtp"))
