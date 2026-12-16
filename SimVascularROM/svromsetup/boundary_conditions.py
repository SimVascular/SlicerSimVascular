"""What happens at each cap: a flow coming in, or a resistance (with or without a compliance) out.

A reduced-order model is a network of vessels, and the network is closed by one condition per
cap. Three kinds cover what a vascular model takes, and each is what svZeroDSolver calls it:

- **Inflow**, a prescribed flow entering the model -- a waveform, or a steady flow, which is a
  waveform that does not change. Positive is *into* the model. A Fontan has several: the venae
  cavae, the hepatic veins and the azygous all enter, and the pulmonary arteries all leave.
- **RCR**, a proximal resistance, a compliance and a distal resistance, draining to a distal
  pressure: the Windkessel that stands in for the vascular bed beyond an outlet.
- **Resistance**, a resistance alone, draining to zero pressure: what an outlet into a
  low-impedance bed -- the lungs, in a Fontan -- is usually given. It has no distal pressure,
  because svMultiPhysics' Resistance condition has none (it is `P = R Q`), and the same
  conditions are written for the 0D and the 3D solver: an outlet that needs a pressure to drain
  to is an RCR.
- **Coronary**, SimVascular's coronary outlet (Kim et al. 2010): resistances Ra, Ra-micro and Rv
  and compliances Ca and Cim, with the intramyocardial pressure Pim squeezing the vessels over the
  cycle. Written for svOneDSolver, as SimVascular's `cort.dat`.

Units are cgs throughout, as both solvers take them: flow in mL/s, resistance in dyn·s/cm⁵,
compliance in cm⁵/dyn, pressure in dyn/cm². Nothing here converts; the panel says so beside
the table, which is where a value in mmHg would be typed.

Every condition is kept per face *name*, not per face id, by the files the solvers read: those
are SimVascular's `rcrt.dat` and `resistance.dat`, both keyed by face name, and the reader here
takes them from a SimVascular project as they are.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Mapping

# The kinds, as the panel lists them and as they are saved.
INFLOW = "Inflow"
RCR_KIND = "RCR"
RESISTANCE_KIND = "Resistance"
CORONARY_KIND = "Coronary"
KINDS = (INFLOW, RCR_KIND, RESISTANCE_KIND, CORONARY_KIND)

# What one mmHg is in dyn/cm², for the panel to report pressures in the unit they are read in.
MMHG = 1333.22

_SEPARATORS = re.compile(r"[,;\s]+")


class BoundaryConditionError(ValueError):
    """Raised when a condition cannot be read, or the set of them cannot close the model."""


@dataclass(frozen=True)
class Inflow:
    """A flow entering the model at a cap, over one cardiac cycle.

    The cycle is the waveform's own last time: both solvers repeat a waveform over it, so a
    steady flow is two points, at 0 and at the period, carrying the same value.
    """

    time: tuple
    flow: tuple
    source: str = field(default="", compare=False)
    """The name of the file the waveform was read from, if it was one: what the table shows for
    it, so that the condition on a cap says which file it is. Its name alone, never its folder: the
    condition is saved with the scene, and a path can carry a patient's name or ID wherever the
    scene goes. Not compared -- the same numbers are the same inflow wherever they came from -- and
    not needed to run it, since the numbers are kept with the scene: a file moved or deleted since
    leaves the condition as it was."""
    negated: bool = field(default=False, compare=False)
    """Whether the flows are the file's multiplied by -1: what the table's Invert box shows, so that
    the box says which way round a waveform is used, and opening the file is not taken to say it.
    Not compared, as the source is not: the numbers are the inflow."""
    kind = INFLOW

    def __post_init__(self):
        if len(self.time) != len(self.flow):
            raise BoundaryConditionError("An inflow needs as many flows as times.")
        if len(self.time) < 2:
            raise BoundaryConditionError(
                "An inflow needs two points at least: the waveform is repeated over its last "
                "time, so one point has no period to repeat over.")
        if any(later <= earlier for earlier, later in zip(self.time, self.time[1:])):
            raise BoundaryConditionError("An inflow's times have to increase.")
        if self.time[0] != 0.0:
            raise BoundaryConditionError(
                "An inflow has to start at time 0: the cycle is taken as running from 0 to "
                "its last time.")

    @classmethod
    def steady(cls, flow: float, period: float = 1.0) -> "Inflow":
        return cls((0.0, float(period)), (float(flow), float(flow)))

    @property
    def period(self) -> float:
        return float(self.time[-1])

    @property
    def is_steady(self) -> bool:
        return len(set(self.flow)) == 1

    @property
    def mean(self) -> float:
        """The cycle-averaged flow, by the trapezoidal rule over the waveform's own points."""
        total = sum((t1 - t0) * (q0 + q1) / 2.0 for t0, t1, q0, q1 in
                    zip(self.time, self.time[1:], self.flow, self.flow[1:]))
        return total / self.period

    def flipped(self) -> "Inflow":
        return Inflow(self.time, tuple(-q for q in self.flow), self.source, not self.negated)


@dataclass(frozen=True)
class RCR:
    Rp: float
    C: float
    Rd: float
    Pd: float = 0.0
    kind = RCR_KIND


@dataclass(frozen=True)
class Resistance:
    R: float
    kind = RESISTANCE_KIND


@dataclass(frozen=True)
class Coronary:
    """A coronary outlet: Ra, Ca, Ra-micro (`Ram`), Cim and Rv, and the intramyocardial pressure
    `pressure` at `time`, as read from its file. `pim_period` respreads the pressure's times over
    that period (0 keeps the file's own), and `pim_scaling` multiplies its values."""

    Ra: float
    Ca: float
    Ram: float
    Cim: float
    Rv: float
    pim_period: float
    pim_scaling: float
    time: tuple
    pressure: tuple
    source: str = field(default="", compare=False)
    """The name of the file the pressure was read from, as an inflow's `source`."""
    kind = CORONARY_KIND

    def __post_init__(self):
        # The solver recovers these values from the constants written for them, dividing by each.
        if any(value <= 0 for value in (self.Ra, self.Ca, self.Ram, self.Cim, self.Rv)):
            raise BoundaryConditionError("A coronary's Ra, Ca, Ra-micro, Cim and Rv have to be positive.")
        if len(self.time) != len(self.pressure) or len(self.time) < 2:
            raise BoundaryConditionError("A coronary needs two intramyocardial pressure points at least.")


# -- as typed in the table ----------------------------------------------------
# What each kind's values are, in the order they are typed. The panel shows these as the cell's
# hint, so the order is the one thing to get right and is said once, here.
VALUE_ORDER = {
    INFLOW: ("Q",),
    RCR_KIND: ("Rp", "C", "Rd", "Pd"),
    RESISTANCE_KIND: ("R",),
    CORONARY_KIND: ("Ra", "Ca", "Ra-micro", "Cim", "Rv", "Pim period", "Pim scaling"),
}


def to_text(condition) -> str:
    """The condition as the table shows it, which is also what parses back to it.

    A waveform is the exception: it is loaded from a file rather than typed, so it is shown as
    the file it came from, and typing a number over that replaces it with a steady flow. Only a
    waveform that came from nowhere -- made in code, or saved before its file was kept -- is
    described instead.
    """
    if condition is None:
        return ""
    if isinstance(condition, Inflow):
        if condition.source:
            return condition.source
        if condition.is_steady:
            return _number(condition.flow[0])
        return (f"waveform, {len(condition.time)} points over {_number(condition.period)} s, "
                f"mean {_number(condition.mean)}")
    if isinstance(condition, RCR):
        return ", ".join(_number(value) for value in (condition.Rp, condition.C, condition.Rd,
                                                      condition.Pd))
    if isinstance(condition, Resistance):
        return _number(condition.R)
    if isinstance(condition, Coronary):
        values = (condition.Ra, condition.Ca, condition.Ram, condition.Cim, condition.Rv)
        return ", ".join(_number(value) for value in values) + f", Pim {condition.source or 'waveform'}"
    raise BoundaryConditionError(f"Not a boundary condition: {condition!r}")


def from_text(kind: str, text: str, previous=None, period: float = 1.0):
    """A condition of `kind` out of what was typed, or None for an empty cell.

    `previous` is what the cell held before. It is what keeps a loaded waveform when its
    description is left as it was -- the table hands back the cell's text whether or not it was
    edited -- and `period` is what a steady inflow is spread over, so that it can sit beside
    waveforms of the other inflows without its period disagreeing with theirs.
    """
    text = (text or "").strip()
    if not text:
        return None
    if previous is not None and getattr(previous, "kind", None) == kind and text == to_text(previous):
        return previous
    if kind == CORONARY_KIND:
        raise BoundaryConditionError("A coronary needs its intramyocardial pressure loaded from a file.")
    try:
        values = [float(value) for value in _SEPARATORS.split(text) if value]
    except ValueError:
        raise BoundaryConditionError(
            f"Could not read {text!r} as numbers. {kind} takes "
            f"{', '.join(VALUE_ORDER[kind])}, in that order.") from None
    names = VALUE_ORDER[kind]
    # Every value but an RCR's distal pressure has to be there; that one is 0 when left out.
    required = len(names) - 1 if kind == RCR_KIND else len(names)
    if not required <= len(values) <= len(names):
        raise BoundaryConditionError(
            f"{kind} takes {', '.join(names)}"
            + (f" ({names[-1]} may be left out, and is then 0)" if kind == RCR_KIND else "")
            + f"; {len(values)} value(s) were given.")
    if any(not math.isfinite(value) for value in values):
        raise BoundaryConditionError("Every value has to be a finite number.")
    if kind == INFLOW:
        return Inflow.steady(values[0], period)
    if kind == RCR_KIND:
        return RCR(*values)
    return Resistance(*values)


def _number(value: float) -> str:
    return f"{value:.6g}"


# -- as typed in the table's boxes, one to a value --------------------------------
# The values a condition can be given without: an RCR's distal pressure, which is then 0, and a
# coronary's Pim period and scaling, which then leave the pressure as its file has it.
OPTIONAL_VALUES = {RCR_KIND: ("Pd",), CORONARY_KIND: ("Pim period", "Pim scaling")}


class FieldError(BoundaryConditionError):
    """A value that cannot be read, and which of its condition's values it is: so that the box it
    was typed in, and not the whole condition, can be shown wrong."""

    def __init__(self, name: str, message: str):
        super().__init__(message)
        self.name = name


def fields_of(condition) -> list:
    """A condition's values as the table's boxes show them, in `VALUE_ORDER`'s order.

    Written to round-trip rather than to six figures, as `to_text` writes them: a box is read back
    whenever another of the same condition's is edited, so a value shown short would be replaced
    by its own rounding without anyone having typed it. A waveform has no box to show it in -- a
    steady flow typed in its Q replaces it -- and is left for the table to describe.
    """
    if condition is None:
        return []
    if isinstance(condition, Inflow):
        return [_field(condition.flow[0]) if condition.is_steady and not condition.source else ""]
    if isinstance(condition, RCR):
        return [_field(value) for value in (condition.Rp, condition.C, condition.Rd, condition.Pd)]
    if isinstance(condition, Resistance):
        return [_field(condition.R)]
    if isinstance(condition, Coronary):
        values = (condition.Ra, condition.Ca, condition.Ram, condition.Cim, condition.Rv)
        return ([_field(value) for value in values]
                + [_field(condition.pim_period) if condition.pim_period else "", _field(condition.pim_scaling)])
    raise BoundaryConditionError(f"Not a boundary condition: {condition!r}")


def missing_fields(kind: str, fields) -> list:
    """The values `kind` needs that are left empty in `fields`, by name."""
    fields = list(fields) + [""] * (len(VALUE_ORDER[kind]) - len(fields))
    return [name for name, text in zip(VALUE_ORDER[kind], fields)
            if not (text or "").strip() and name not in OPTIONAL_VALUES.get(kind, ())]


def from_fields(kind: str, fields, period: float = 1.0, pressure=None):
    """A condition of `kind` from its values typed one to a box, in `VALUE_ORDER`'s order; None
    while a value it needs is left empty, for the table to say which.

    One box to a value rather than one cell for them all, so that the order is the boxes' labels'
    and no longer something to remember, and a value that cannot be read is shown as the one
    value it is, by a `FieldError` naming it. `period` is what a steady inflow is spread over, as
    for `from_text`. `pressure` is a coronary's intramyocardial pressure, `(time, pressure, source)`.
    """
    names = VALUE_ORDER[kind]
    fields = [(text or "").strip() for text in fields] + [""] * (len(names) - len(fields))
    values = []
    for name, text in zip(names, fields):
        if not text:
            values.append(None)
            continue
        try:
            value = float(text)
        except ValueError:
            raise FieldError(name, f"{name}: could not read {text!r} as a number.") from None
        if not math.isfinite(value):
            raise FieldError(name, f"{name} has to be a finite number.")
        values.append(value)
    if missing_fields(kind, fields):
        return None
    if kind == INFLOW:
        return Inflow.steady(values[0], period)
    if kind == RCR_KIND:
        Rp, C, Rd, Pd = values
        return RCR(Rp, C, Rd, 0.0 if Pd is None else Pd)
    if kind == CORONARY_KIND:
        if pressure is None:
            raise BoundaryConditionError("A coronary needs its intramyocardial pressure loaded from a file.")
        *resistances, pim_period, pim_scaling = values
        return Coronary(*resistances, pim_period or 0.0, 1.0 if pim_scaling is None else pim_scaling,
                        tuple(pressure[0]), tuple(pressure[1]), pressure[2])
    return Resistance(values[0])


def _field(value: float) -> str:
    """A value as a box shows it: the shortest text that reads back as the same number."""
    text = repr(float(value))
    return text[:-2] if text.endswith(".0") else text


# -- kept on the mesh -----------------------------------------------------------
def to_json(conditions: Mapping[int, object]) -> str:
    """`{"<face id>": {...}}`, sorted, so a scene saved twice untouched is the same bytes twice."""
    stored = {}
    for face_id, condition in sorted(conditions.items()):
        if condition is None:
            continue
        if isinstance(condition, Inflow):
            entry = {"type": INFLOW, "t": list(condition.time), "Q": list(condition.flow)}
            if condition.source:
                entry["file"] = file_name(condition.source)
            if condition.negated:
                entry["negated"] = True
        elif isinstance(condition, RCR):
            entry = {"type": RCR_KIND, "Rp": condition.Rp, "C": condition.C, "Rd": condition.Rd,
                     "Pd": condition.Pd}
        elif isinstance(condition, Resistance):
            entry = {"type": RESISTANCE_KIND, "R": condition.R}
        elif isinstance(condition, Coronary):
            entry = {"type": CORONARY_KIND, "Ra": condition.Ra, "Ca": condition.Ca, "Ram": condition.Ram,
                     "Cim": condition.Cim, "Rv": condition.Rv, "period": condition.pim_period,
                     "scaling": condition.pim_scaling, "t": list(condition.time), "Pim": list(condition.pressure)}
            if condition.source:
                entry["file"] = file_name(condition.source)
        else:
            raise BoundaryConditionError(f"Not a boundary condition: {condition!r}")
        stored[str(face_id)] = entry
    return json.dumps(stored, separators=(",", ":"))


def from_json(text: str) -> dict:
    """The conditions back, by face id. An entry that cannot be read is dropped, not raised:
    a face left without a condition is something the panel shows, and a scene that will not
    open over one bad value is not."""
    if not text:
        return {}
    try:
        stored = json.loads(text)
    except ValueError:
        return {}
    conditions = {}
    for face_id, entry in stored.items():
        try:
            kind = entry["type"]
            if kind == INFLOW:
                condition = Inflow(tuple(float(t) for t in entry["t"]),
                                   tuple(float(q) for q in entry["Q"]), file_name(entry.get("file", "")),
                                   bool(entry.get("negated", False)))
            elif kind == RCR_KIND:
                condition = RCR(float(entry["Rp"]), float(entry["C"]), float(entry["Rd"]),
                                float(entry.get("Pd", 0.0)))
            elif kind == RESISTANCE_KIND:
                condition = Resistance(float(entry["R"]))
            elif kind == CORONARY_KIND:
                condition = Coronary(*(float(entry[name]) for name in ("Ra", "Ca", "Ram", "Cim", "Rv", "period", "scaling")),
                                     tuple(float(t) for t in entry["t"]), tuple(float(p) for p in entry["Pim"]),
                                     file_name(entry.get("file", "")))
            else:
                continue
            conditions[int(face_id)] = condition
        except (KeyError, TypeError, ValueError):
            continue
    return conditions


# -- whether they close the model ------------------------------------------------
def problems(conditions: Mapping[int, object], cap_names: Mapping[int, str],
             inlet_face_id: int | None, *, source_required: bool = True) -> list:
    """What stops these conditions from closing the model, in words; empty when nothing does.

    Each is something the package or the solver would otherwise find later and say less
    clearly, or not say at all:

    - a cap with no condition, which the package refuses by name, after centerlines;
    - an inlet that is not an inflow -- centerlines start at the inlet, and the package
      prescribes its flow there, so anything else typed against it would be dropped;
    - no outlet at all. With every cap prescribing flow, nothing sets the pressure, and the
      solver's system is singular; it fails to converge rather than saying why;
    - inflows over different periods, which the package refuses: the cycle is the inlet's.

    `source_required` is False for a 3D model, which has no centerlines and so no source; the
    other three hold of it as they do of a 0D one.
    """
    found = []
    missing = [name for face_id, name in sorted(cap_names.items())
               if conditions.get(face_id) is None]
    if missing:
        found.append(f"{len(missing)} cap(s) have no boundary condition: {', '.join(missing)}.")
    if not source_required:
        pass
    elif inlet_face_id is None:
        found.append("Choose the source the centerlines start from.")
    elif inlet_face_id in cap_names and not isinstance(conditions.get(inlet_face_id), Inflow):
        found.append(f"The source, {cap_names[inlet_face_id]}, has to be an inflow: the centerlines "
                     "start there and its flow is what is prescribed on them.")
    given = {face_id: condition for face_id, condition in conditions.items()
             if face_id in cap_names and condition is not None}
    if given and not any(isinstance(condition, (RCR, Resistance, Coronary)) for condition in given.values()):
        found.append("At least one cap has to be an RCR, a resistance or a coronary: with flow "
                     "prescribed everywhere, nothing sets the pressure.")
    periods = sorted({condition.period for condition in given.values()
                      if isinstance(condition, Inflow) and not condition.is_steady})
    if len(periods) > 1:
        found.append("The inflow waveforms cover different periods ("
                     + ", ".join(f"{period:g} s" for period in periods)
                     + "); they have to cover the same cardiac cycle.")
    return found


def cycle_period(conditions) -> float:
    """The cardiac cycle: the period of the first waveform among them, or 1 s if all are steady.

    A steady inflow has no period of its own, so it takes this one. That is what lets a steady
    azygous flow sit beside a pulsatile hepatic one without the two disagreeing.
    """
    for condition in conditions:
        if isinstance(condition, Inflow) and not condition.is_steady:
            return condition.period
    return 1.0


def with_period(condition, period: float):
    """A steady inflow respread over `period`; anything else as it is."""
    if isinstance(condition, Inflow) and condition.is_steady and condition.period != period:
        return Inflow.steady(condition.flow[0], period)
    return condition


# -- SimVascular's files ---------------------------------------------------------
def read_flow_file(path) -> Inflow:
    """A waveform from a `.flow` file: time and flow per line, space- or comma-separated.

    As written, sign and all. A file made for svMultiPhysics opens with two integers, the number
    of time points in the file and the number of Fourier modes its flow is interpolated with
    (`256 16`), which are skipped; and gives an inflow as *negative* -- its flow is measured along
    the outward normal -- where the reduced-order solvers take it as positive. Which one a file is
    cannot be read off the file, so the caller says so: the panels draw it and leave it to their
    Invert box, and `as_inflow` guesses from the mean for a script that has to.

    The rows are `read_flow_columns`', so that a script and a panel's table read a file alike, and
    the header is told from a row as that says. Not by taking any line whose time is a whole
    number for it: that drops every row whose time is written without a decimal point -- `0 4`,
    `1 4`, as this package's own `write_flow_file` writes them -- and leaves a waveform that no
    longer starts at 0.
    """
    times, flows = read_flow_columns(path)
    return Inflow(tuple(times), tuple(flows), file_name(path))


def file_name(path) -> str:
    """A file's name without its folder, whichever system's separators it was written with: the
    folder a waveform came from is not kept, and a scene saved before this kept whole paths, some
    of them Windows'."""
    return PureWindowsPath(str(path)).name if path else ""


def read_flow_columns(path):
    """A `.flow` file's two columns, time and flow, as the numbers it holds: for a table to show,
    not a waveform to solve, so nothing is asked of them -- the times need not start at 0 or
    increase, as `read_flow_file`'s must.

    `#` lines are skipped, and so is svMultiPhysics' header, the number of points and of Fourier
    coefficients (`256 16`), which would otherwise stand first in the table as 256 s of 16 mL/s.
    Taken as the header only when it is two whole numbers and the first counts the rows after it:
    a waveform's own first row is at time 0. A row that is not two numbers is refused by its line.
    """
    rows, first = [], None
    for number, line in enumerate(Path(path).read_text(errors="replace").splitlines(), start=1):
        fields = [value for value in _SEPARATORS.split(line.strip()) if value]
        if not fields or fields[0].startswith("#"):
            continue
        try:
            rows.append((float(fields[0]), float(fields[1])))
        except (IndexError, ValueError):
            raise BoundaryConditionError(
                f"{path}, line {number}: expected a time and a flow, found {line.strip()!r}.") from None
        if first is None:
            first = fields
    if (first is not None and len(first) == 2 and all(re.fullmatch(r"\+?\d+", value) for value in first)
            and int(first[0]) == len(rows) - 1):
        rows = rows[1:]
    return [time for time, _flow in rows], [flow for _time, flow in rows]


def as_inflow(waveform: Inflow):
    """The waveform as an inflow, positive in, and whether it had to be turned round to be one.

    A waveform whose mean is negative is taken to be one written for svMultiPhysics, where
    inflow is negative, rather than a flow out of the model: an outlet prescribing flow is
    not something the panels offer. Returned with a flag rather than flipped quietly, so that a
    caller can say it did. Not what the panels do: they draw the waveform under their table and
    leave turning it round to the user's Invert box, since a waveform that is mostly backflow has
    a negative mean too.
    """
    if waveform.mean < 0:
        return waveform.flipped(), True
    return waveform, False


def write_flow_file(path, inflow: Inflow) -> Path:
    path = Path(path)
    path.write_text("".join(f"{t:.10g} {q:.10g}\n" for t, q in zip(inflow.time, inflow.flow)))
    return path


def read_rcrt(path) -> dict:
    """`{face name: RCR}` from a SimVascular `rcrt.dat`.

    The file opens with the number of distal pressure points, and each face's block repeats it:
    the face name, Rp, C, Rd, then that many time / distal pressure pairs. Only a constant
    distal pressure is read, because that is what the 0D writer takes; a varying one is refused
    by name rather than averaged.
    """
    lines = [line.strip() for line in Path(path).read_text().splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        return {}
    keyword = lines[0]
    found = {}
    index = 1
    while index < len(lines):
        if lines[index] != keyword:
            raise BoundaryConditionError(
                f"{path}: expected a block starting with {keyword!r}, found {lines[index]!r}.")
        try:
            name = lines[index + 1]
            rp, c, rd = (float(value) for value in lines[index + 2:index + 5])
            count = int(keyword)
            pressures = [float(lines[index + 5 + point].split()[1]) for point in range(count)]
        except (IndexError, ValueError):
            raise BoundaryConditionError(f"{path}: the block starting at line {index + 1} is "
                                         "not a face name, Rp, C, Rd and its pressures.") from None
        if len(set(pressures)) > 1:
            raise BoundaryConditionError(f"{path}: {name} has a distal pressure that varies in "
                                         "time, which the 0D writer cannot take.")
        found[name] = RCR(rp, c, rd, pressures[0] if pressures else 0.0)
        index += 5 + count
    return found


def write_rcrt(path, conditions: Mapping[str, RCR]) -> Path:
    """SimVascular's `rcrt.dat`, with the distal pressure held over the cycle 0 to 1.

    The pressure's times do not matter to the 0D writer, which takes the pressure and checks
    that both are the same; 0 and 1 are what SimVascular itself writes.
    """
    path = Path(path)
    blocks = ["2"]
    for name, rcr in conditions.items():
        blocks += ["2", name, f"{rcr.Rp:.10g}", f"{rcr.C:.10g}", f"{rcr.Rd:.10g}",
                   f"0.0 {rcr.Pd:.10g}", f"1.0 {rcr.Pd:.10g}"]
    path.write_text("\n".join(blocks) + "\n")
    return path


def write_cort(path, conditions: Mapping[str, Coronary]) -> Path:
    """SimVascular's `cort.dat`: per face, the constants of its coronary model's equation, then its
    intramyocardial pressure, respread over its period and scaled.

    Ported from SimVascular's `sv4guiROMSimulationUtils::CreateCORTFileContent`, with dQ/dt and
    dP/dt at the start of 0 and 100. Every block opens with the file's first line, the most
    pressure points of any face, since svromutils finds the blocks by that line. Values are written
    in full: svromutils recovers the resistances and compliances from the constants and refuses
    them if they disagree.
    """
    path = Path(path)
    count = str(max(len(coronary.time) for coronary in conditions.values()))
    lines = [count]
    for name, c in conditions.items():
        q0 = c.Ra + c.Ram + c.Rv
        q1 = c.Ra * c.Ca * (c.Ram + c.Rv) + c.Cim * (c.Ra + c.Ram) * c.Rv
        q2 = c.Ca * c.Cim * c.Ra * c.Ram * c.Rv
        p1 = c.Ram * c.Ca + c.Rv * (c.Ca + c.Cim)
        p2 = c.Ca * c.Cim * c.Ram * c.Rv
        b1 = c.Cim * c.Rv
        lines += [count, name] + [f"{value:.17g}" for value in (q0, q1, q2, 1.0, p1, p2, 0.0, b1, 0.0, 0.0, 100.0)]
        time_factor = c.pim_period / c.time[-1] if c.pim_period > 0 else 1.0
        scaling = c.pim_scaling or 1.0
        lines += [f"{time_factor * t:.17g} {scaling * p:.17g}" for t, p in zip(c.time, c.pressure)]
    path.write_text("\n".join(lines) + "\n")
    return path


def read_resistance(path) -> dict:
    """`{face name: Resistance}` from a SimVascular `resistance.dat`: name, R, and a Pd of 0.

    SimVascular's file can carry a distal pressure as a third column, and a resistance here has
    none (see the module docstring). One of 0 is the same condition and is read; any other is
    refused by name rather than dropped, which would lower that outlet's pressure by it.
    """
    found = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), start=1):
        values = line.split()
        if not values:
            continue
        try:
            if len(values) not in (2, 3):
                raise ValueError
            numbers = [float(value) for value in values[1:]]
        except ValueError:
            raise BoundaryConditionError(f"{path}, line {number}: expected a face name and a "
                                         f"resistance, found {line.strip()!r}.") from None
        if len(numbers) == 2 and numbers[1] != 0.0:
            raise BoundaryConditionError(
                f"{path}: {values[0]} has a distal pressure of {numbers[1]:g}, and a resistance "
                "here has none. Give that outlet an RCR instead.")
        found[values[0]] = Resistance(numbers[0])
    return found


def write_resistance(path, conditions: Mapping[str, Resistance]) -> Path:
    path = Path(path)
    path.write_text("".join(f"{name} {resistance.R:.10g}\n"
                            for name, resistance in conditions.items()))
    return path
