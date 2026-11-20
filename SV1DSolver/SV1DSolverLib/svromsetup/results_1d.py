"""Reading svOneDSolver's results and putting them on the centerlines.

Ported from SimVascular's sv_rom_extract_results/post.py (read_results_1d, res_rom_to_path and
project_results_to_centerline), with numpy's interp in place of scipy's interp1d.
"""

import glob
import os
import re

import numpy as np
from vtk.util.numpy_support import vtk_to_numpy


def read_results(folder: str, field: str) -> dict:
    """{branch: {segment: array[node, saved step]}} of one field ("flow", "pressure", ...), from the
    TEXT files svOneDSolver writes, one per segment: <model>branch<b>_seg<s>_<field>.dat, a row per node.
    The first column of a row is skipped, as SimVascular does; the others are the saved steps."""
    results = {}
    for path in glob.glob(os.path.join(folder, f"*branch*seg*_{field}.dat")):
        numbers = re.findall(r"\d+", os.path.basename(path))
        branch, segment = int(numbers[-2]), int(numbers[-1])
        with open(path) as file:
            rows = [[float(value) for value in line.split()][1:] for line in file if line.strip()]
        results.setdefault(branch, {})[segment] = np.array(rows)
    return results


def read_solver_options(path: str) -> tuple[float, int]:
    """The time step and save frequency in a solver input file's SOLVEROPTIONS line."""
    with open(path) as file:
        for line in file:
            tokens = line.split()
            if tokens and tokens[0] == "SOLVEROPTIONS":
                return float(tokens[1]), int(tokens[2])
    raise ValueError(f"{path} has no SOLVEROPTIONS line.")


def saved_times(count: int, time_step: float, save_frequency: int) -> np.ndarray:
    """The time of each saved step: column k is step (k + 1) * save_frequency, the solver not saving time 0."""
    return np.arange(1, count + 1) * save_frequency * time_step


def _along_branch(path: np.ndarray, segments: dict) -> tuple[np.ndarray, np.ndarray]:
    """A branch's nodes as distances along it, and their values. path holds the distance of each segment
    end, as in the 1D model; a segment's nodes are taken as evenly spaced, and the node two segments share
    is kept once."""
    distances, values = [], []
    for segment, nodes in sorted(segments.items()):
        start = 0 if segment == 0 else 1
        distances += np.linspace(path[segment], path[segment + 1], nodes.shape[0])[start:].tolist()
        values += nodes[start:].tolist()
    return np.array(distances), np.array(values)


def project_to_centerlines(centerlines, oned_model, results: dict, time_indices, times) -> dict:
    """{"<field>_<time>": array per centerline point} for each field in results ({field: read_results})
    at the saved steps time_indices, whose times are times.

    Each branch's values are interpolated along it, by distance from its start as a fraction of its length:
    the 1D model is scaled to cm and the centerlines are not, so only fractions agree. Within a junction,
    each centerline through it goes from the upstream branch's last value to its own branch's first, and
    where several do, their mean is taken.
    """

    def pointArray(polydata, name):
        array = polydata.GetPointData().GetArray(name)
        if array is None:
            raise ValueError(f"The {'1D model' if polydata is oned_model else 'centerlines'} have no {name} array.")
        return vtk_to_numpy(array)

    branchIds = pointArray(centerlines, "BranchId")
    path = pointArray(centerlines, "Path")
    bifurcationIds = pointArray(centerlines, "BifurcationId")
    centerlineIds = pointArray(centerlines, "CenterlineId").reshape(len(path), -1)
    points = vtk_to_numpy(centerlines.GetPoints().GetData())
    onedBranchIds = pointArray(oned_model, "BranchId")
    onedPath = pointArray(oned_model, "Path")
    branches = sorted(set(branchIds.tolist()) - {-1})
    time_indices = list(time_indices)

    arrays = {}
    for field, byBranch in results.items():
        if sorted(byBranch) != branches:
            raise ValueError("The results and the centerlines have different branches: the centerlines were "
                             "computed again after the simulation files were created.")
        values = np.zeros((len(path), len(time_indices)))
        outletCount = np.zeros(len(path))
        for branch, segments in byBranch.items():
            onBranch = branchIds == branch
            branchPath = path[onBranch]
            distances, nodeValues = _along_branch(onedPath[onedBranchIds == branch], segments)
            nodeValues = nodeValues[:, time_indices]
            fractions = branchPath / branchPath[-1]
            nodeFractions = distances / distances[-1]
            values[onBranch] = np.column_stack(
                [np.interp(fractions, nodeFractions, nodeValues[:, i]) for i in range(len(time_indices))]
            )

            # The junction upstream of the branch, along the first centerline through the branch.
            if branch == 0:
                continue
            first = np.flatnonzero(onBranch)[0]
            centerline = np.flatnonzero(centerlineIds[first])[0]
            junction = bifurcationIds[first - 1]
            if junction < 0:
                continue
            inJunction = np.flatnonzero((bifurcationIds == junction) & (centerlineIds[:, centerline] != 0))
            if len(inJunction) < 2:
                continue
            junctionPath = np.append(0, np.cumsum(np.linalg.norm(np.diff(points[inJunction], axis=0), axis=1)))
            junctionPath /= junctionPath[-1]
            upstream = byBranch[branchIds[inJunction[0] - 1]]
            startValues = upstream[max(upstream)][-1][time_indices]
            endValues = segments[0][0][time_indices]
            values[inJunction] += np.outer(1 - junctionPath, startValues) + np.outer(junctionPath, endValues)
            outletCount[inJunction] += 1

        inJunctions = outletCount > 0
        values[inJunctions] /= outletCount[inJunctions][:, None]
        for column, time in enumerate(times):
            arrays[f"{field}_{time:.6g}"] = values[:, column]
    return arrays
