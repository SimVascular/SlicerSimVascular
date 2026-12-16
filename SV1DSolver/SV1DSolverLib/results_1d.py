"""Converting svOneDSolver's results with sv_rom_extract_results, copied from SimVascular
(`Python/site-packages/sv_rom_extract_results`).

The converter writes into the output directory: `<name>_<field>.csv` per field (a column per segment),
`<name>.npy`, `<name>.vtp` (the centerlines with the results) when given the centerlines, `<name>.vtu` (the volume
mesh with the results) when also given the volume mesh and its walls, and `extract-results.log`.
"""

from sv_rom_extract_results import extract_results


def convert(results_directory: str, solver_file_name: str, output_directory: str, output_file_name: str,
            data_names, start_time: float, stop_time: float, outlet_segments: bool, units: str,
            centerlines_file: str | None = None, volume_mesh_file: str | None = None,
            walls_mesh_file: str | None = None) -> str:
    """Converts the 1D results in results_directory into output_directory and returns the converter's report.
    units ("mm" or "cm") are the centerlines' and the volume mesh's. walls_mesh_file holds the volume mesh's wall
    faces, each point with the 1-based GlobalNodeID of its volume mesh point. Raises the report when it logged an
    error."""
    params = {
        "model_order": "1",
        "units": units,
        "results_directory": results_directory,
        "solver_file_name": solver_file_name,
        "data_names": ",".join(data_names),
        "time_range": f"{start_time},{stop_time}",
        "outlet_segments" if outlet_segments else "all_segments": "true",
        "output_directory": output_directory,
        "output_file_name": output_file_name,
    }
    if centerlines_file:
        params["centerlines_file"] = centerlines_file
    if volume_mesh_file:
        params["volume_mesh_file"] = volume_mesh_file
        params["walls_mesh_file"] = walls_mesh_file
    report = extract_results.run_from_c(output_directory, **params)
    if "ERROR" in report:
        raise RuntimeError(report)
    return report
