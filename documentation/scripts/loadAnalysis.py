# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "numpy==2.2.6",
#     "matplotlib==3.10.3",
# ]
# ///
"""Figures, equations and example data for the documentation of the load analysis: the load
application points (loadApplicationPointSetType), the aerodynamic load cases (aeroCaseType,
coefficientsBreakdownType), the flight load cases (loadCaseType, loadSetType) and the load
envelopes (loadEnvelopeType).

Run from the repository root:

    uv run documentation/scripts/loadAnalysis.py

The script writes the figures and equations listed in main() and the example file
examples/loadAnalysis.xml, and prints the excerpts shown in the documentation. The wing, its
spars and ribs and the fuselage are those of wing.py, wingStructure.py and fuselage.py.

The example is computed, not typed in. A vortex lattice method (incompressible, without the
fuselage) gives the forces on the wing and the tailplane, the angle of attack and the elevator
are trimmed for the load factor, and the loads at the load application points follow from the
coefficients of the strips and the masses of the wing. check() verifies the statements of the
documentation with the rounded values that are written to the example file.

Definitions shown (as in the documentation):
  vehicle, wing, segment and component: coefficients refer to the reference values of the model,
      cF = F / (q S),  cM = M / (q S l), moments about the reference point of the model;
  strip and chordwise part: coefficients refer to their own <reference>,
      F = q S_i cF,  M = q S_i l_i cM, moments about their own <geometryPoint> P_i;
  transfer of the moment to another point P:  M_P = M_i + (P_i - P) x F_i;
  nodal loads: all loads (aerodynamic and inertial) of the part of the component that belongs to a
      load application point, reduced to this point;
  cut loads: the sum of all loads on the free side of the cut, reduced to the point of the cut.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.lines import Line2D
from matplotlib.patches import FancyBboxPatch, Polygon

from aeroPerformance import aero_axes
from componentSegment import component_segment_point, edges, element_etas, segment_point, view
from controlSurface import hinge_point, path_xml
from example_xml import indent, transformation_xml, vector, write_cpacs_file
from figure_style import (COLORS, FONT_SIZE, FULL_WIDTH, LINE, arrow, axes_cross, dot, figure_style, label, leader,
                          save_equation, save_figure)
from fuselage import FUSELAGE_UID, circle_profile_xml, fuselage_xml
from structuralProfile import element_xml as structural_element_xml, material_xml, profile_xml
from wing import AIRFOIL_UID, SECTIONS, WING_TRANSLATION, WING_UID, airfoil_xml, wing_xml
from wingStructure import RIBS, rib_etas, rib_line, spar_mid_line, structure_xml

DOCUMENTATION = Path(__file__).resolve().parents[1]
FIGURES = DOCUMENTATION / "figures"
EQUATIONS = DOCUMENTATION / "equations"
EXAMPLE_FILE = DOCUMENTATION.parent / "examples" / "loadAnalysis.xml"

INK = COLORS["ink"]
INK2 = COLORS["inkSecondary"]
MUTED = COLORS["muted"]
NOTE = FONT_SIZE["annotation"]

G = 9.80665

# ------------------------------------------------------------------ example data
# Tailplane: an untapered-dihedral-free trapezoid with an elevator over the full span, in the CPACS
# coordinate system: (chord, x of the leading edge, y) at root and tip, z, and the airfoil of the wing.
TAIL_UID = "Tailplane"
TAIL_Z = 0.75
TAIL_SECTIONS = [("root", 2.4, 23.4, 0.0), ("tip", 1.2, 25.4, 4.6)]
ELEVATOR_UID = "Elevator"
HINGE_XSI = 0.7
ELEVATOR = {"uid": ELEVATOR_UID, "name": "Elevator", "hinges": {"inner": (HINGE_XSI, 0.5), "outer": (HINGE_XSI, 0.5)},
            "steps": [(-1.0, -25.0, None), (0.0, 0.0, None), (1.0, 25.0, None)]}  # control parameter, rotation [deg]
ELEVATOR_RANGE = 25.0

# Strips per segment and chordwise borders of the parts (xsi), the last part of the tailplane is the elevator
SURFACES = {WING_UID: {"strips": (4, 5), "borders": (0.0, 0.1, 0.3, 0.6, 1.0)},
            TAIL_UID: {"strips": (4,), "borders": (0.0, 0.1, 0.35, HINGE_XSI, 1.0)}}
SPAN_PANELS, CHORD_PANELS = 3, 2  # lattice panels per strip and per chordwise part

# Load reference line: midway between the spars; (component segment eta or None, segment, segment eta, xsi)
LOAD_REFERENCE = [("componentSegment", 0.0, 0.40), ("segment1", 1.0, 0.43), ("componentSegment", 1.0, 0.475)]
REL_HEIGHT = 0.5
POINT_SET_UID = "Wing_loadPoints"

# Mass case and masses of one side of the wing [kg]
MASS_UID, MASS = "massCase_MTOM", 38000.0
COG_MAC = 0.25  # center of gravity in mean aerodynamic chords behind the leading edge of the MAC
COG_Z = -0.2
WING_MASS, FUEL_MASS = 2100.0, 3200.0
FUEL_END = 0.8  # the wing tank ends at this component segment eta
CHORD_INERTIA = 0.45  # chordwise position of the wing and fuel masses

# Flight condition: sea level, ISA; the load cases differ in the load factor only
ALTITUDE, MACH, DENSITY, SPEED_OF_SOUND = 0.0, 0.45, 1.225, 340.294
VISCOUS_DRAG = 0.0180
SAFETY_FACTOR = 1.5
CASES = [("levelFlight", "Level flight, 1 g", 1.0), ("pullUp", "Pull-up, 2.5 g", 2.5),
         ("pushOver", "Push-over, -1 g", -1.0)]
ENVELOPE_CASES = ("pullUp", "pushOver")
PART_CASES = ("pullUp",)  # the chordwise parts are written for this case only, which keeps the file small
CONFIGURATION_UID = "clean"

COEFFICIENTS = ("cd", "cs", "cl", "cmd", "cms", "cml")
LOADS = ("fx", "fy", "fz", "mx", "my", "mz")

SPEED = MACH * SPEED_OF_SOUND
Q = 0.5 * DENSITY * SPEED**2


# --------------------------------------------------------------------- geometry
def surface_edges(uid):
    """Leading and trailing edge points of the elements of the right side, in the CPACS coordinate system."""
    if uid == WING_UID:
        return [(le + WING_TRANSLATION, te + WING_TRANSLATION) for le, te in edges()]
    return [(np.array([x, y, TAIL_Z]), np.array([x + chord, y, TAIL_Z])) for _, chord, x, y in TAIL_SECTIONS]


def surface_point(uid, segment, eta, xsi):
    """Point on the chord surface at the segment coordinates (eta, xsi); segments are counted from 1."""
    (le0, te0), (le1, te1) = surface_edges(uid)[segment - 1], surface_edges(uid)[segment]
    return (1 - eta) * ((1 - xsi) * le0 + xsi * te0) + eta * ((1 - xsi) * le1 + xsi * te1)


def reference_values():
    """Reference area (planform through the fuselage), mean aerodynamic chord and its leading edge point."""
    area = moment = x_mac = 0.0
    for (le0, te0), (le1, te1) in zip(surface_edges(WING_UID)[:-1], surface_edges(WING_UID)[1:]):
        for t, w in ((0.5 - np.sqrt(0.15), 5 / 18), (0.5, 8 / 18), (0.5 + np.sqrt(0.15), 5 / 18)):  # Gauss
            le, te = le0 + t * (le1 - le0), te0 + t * (te1 - te0)
            c, dy = np.linalg.norm(te - le), (le1 - le0)[1]
            area += 2 * w * c * dy
            moment += 2 * w * c * c * dy
            x_mac += 2 * w * c * le[0] * dy
    return round(area, 2), round(moment / area, 3), np.array([round(x_mac / area, 3), 0.0, 0.0])


AREA, LENGTH, REFERENCE_POINT = reference_values()
COG = np.array([round(REFERENCE_POINT[0] + COG_MAC * LENGTH, 3), 0.0, COG_Z])


def camber_slope(xc, m=0.02, p=0.4):
    """Slope of the mean line of the NACA 2412 airfoil."""
    return 2 * m / p**2 * (p - xc) if xc < p else 2 * m / (1 - p) ** 2 * (p - xc)


# ---------------------------------------------------------- vortex lattice method
@dataclass
class Panel:
    uid: str
    segment: int
    strip: int
    part: int
    bound: np.ndarray  # inner and outer point of the bound vortex
    control: np.ndarray
    normal: np.ndarray
    hinge: bool


@dataclass
class Strip:
    uid: str
    segment: int
    index: int  # within the segment
    eta: tuple  # segment eta of its borders
    area: float = 0.0
    length: float = 0.0
    point: np.ndarray = None
    parts: list = field(default_factory=list)  # (xsi border, area, length, point)


def trapezoid(uid, segment, eta0, eta1, xsi0, xsi1):
    corners = [surface_point(uid, segment, e, x) for e, x in ((eta0, xsi0), (eta0, xsi1), (eta1, xsi1), (eta1, xsi0))]
    return 0.5 * np.linalg.norm(np.cross(corners[2] - corners[0], corners[3] - corners[1]))


@lru_cache
def lattice():
    """Panels and strips of the right side of the wing and the tailplane."""
    panels, strips = [], []
    for uid, surface in SURFACES.items():
        borders = surface["borders"]
        for segment, n in enumerate(surface["strips"], start=1):
            etas = np.linspace(0.0, 1.0, n + 1)
            for i, (e0, e1) in enumerate(zip(etas[:-1], etas[1:])):
                middle = 0.5 * (e0 + e1)
                strip = Strip(uid, segment, i, (e0, e1), trapezoid(uid, segment, e0, e1, 0, 1),
                              np.linalg.norm(surface_point(uid, segment, middle, 1) - surface_point(uid, segment, middle, 0)),
                              surface_point(uid, segment, middle, 0.25))
                for k, (x0, x1) in enumerate(zip(borders[:-1], borders[1:])):
                    strip.parts.append((x1, trapezoid(uid, segment, e0, e1, x0, x1), strip.length * (x1 - x0),
                                        surface_point(uid, segment, middle, x0 + 0.25 * (x1 - x0))))
                    for j in range(SPAN_PANELS):
                        a, b = e0 + (e1 - e0) * j / SPAN_PANELS, e0 + (e1 - e0) * (j + 1) / SPAN_PANELS
                        for c in range(CHORD_PANELS):
                            xa = x0 + (x1 - x0) * c / CHORD_PANELS
                            dx = (x1 - x0) / CHORD_PANELS
                            m = 0.5 * (a + b)
                            chordwise = surface_point(uid, segment, m, 1) - surface_point(uid, segment, m, 0)
                            spanwise = surface_point(uid, segment, b, xa) - surface_point(uid, segment, a, xa)
                            normal = np.cross(chordwise, spanwise)
                            normal /= np.linalg.norm(normal)
                            slope = camber_slope(xa + 0.75 * dx) if uid == WING_UID else 0.0
                            normal = normal - slope * chordwise / np.linalg.norm(chordwise)
                            panels.append(Panel(uid, segment, i, k, np.array([
                                surface_point(uid, segment, a, xa + 0.25 * dx),
                                surface_point(uid, segment, b, xa + 0.25 * dx)]),
                                surface_point(uid, segment, m, xa + 0.75 * dx), normal / np.linalg.norm(normal),
                                uid == TAIL_UID and x0 >= HINGE_XSI))
                strips.append(strip)
    return panels, strips


def horseshoe(points, a, b, bound=True):
    """Velocity induced at the points by a horseshoe vortex of unit strength: bound from a to b, legs along x."""
    x = np.array([1.0, 0.0, 0.0])

    def leg(p0):  # semi-infinite vortex from p0 to infinity along x
        r = points - p0
        n = np.linalg.norm(r, axis=1)
        cross = np.cross(x, r)
        d = np.maximum((cross**2).sum(1), 1e-9)
        return cross / d[:, None] * (1.0 + r[:, 0] / n)[:, None] / (4 * np.pi)

    v = leg(b) - leg(a)
    if bound:
        r1, r2 = points - a, points - b
        cross = np.cross(r1, r2)
        d = (cross**2).sum(1)
        n1, n2 = np.linalg.norm(r1, axis=1), np.linalg.norm(r2, axis=1)
        factor = np.where(d > 1e-9, ((b - a) * (r1 / n1[:, None] - r2 / n2[:, None])).sum(1) / np.maximum(d, 1e-9), 0.0)
        v += cross * factor[:, None] / (4 * np.pi)
    return v


@lru_cache
def influence():
    """Influence of the panels of the right side with their mirror images at the control and the bound points."""
    panels, _ = lattice()
    control = np.array([p.control for p in panels])
    middle = np.array([p.bound.mean(0) for p in panels])
    mirror = np.array([1.0, -1.0, 1.0])

    def at(points):
        return np.stack([horseshoe(points, *p.bound) + horseshoe(points, p.bound[1] * mirror, p.bound[0] * mirror)
                         for p in panels], axis=1)

    return at(control), at(middle)


def rotate_y(v, angle):
    c, s = np.cos(angle), np.sin(angle)
    return np.array([c * v[0] + s * v[2], v[1], -s * v[0] + c * v[2]])


def panel_forces(alpha, elevator, pitch_rate):
    """Forces on the panels of the right side [N], for the angle of attack and the elevator angle in degrees."""
    panels, _ = lattice()
    at_control, at_bound = influence()
    normals = np.array([rotate_y(p.normal, np.radians(elevator)) if p.hinge else p.normal for p in panels])
    e_d, _, _ = aero_axes(alpha, 0.0)

    def onset(points):  # free stream and the velocity due to the pitch rate about the reference point
        return SPEED * e_d - np.cross([0.0, pitch_rate, 0.0], points - REFERENCE_POINT)

    control = np.array([p.control for p in panels])
    middle = np.array([p.bound.mean(0) for p in panels])
    gamma = np.linalg.solve(np.einsum("ijk,ik->ij", at_control, normals), -(onset(control) * normals).sum(1))
    velocity = onset(middle) + np.einsum("ijk,j->ik", at_bound, gamma)
    return DENSITY * gamma[:, None] * np.cross(velocity, [p.bound[1] - p.bound[0] for p in panels])


@dataclass
class Case:
    uid: str
    name: str
    load_factor: float
    alpha: float
    elevator: float
    pitch_rate: float
    forces: np.ndarray

    @property
    def axes(self):
        return np.array(aero_axes(self.alpha, 0.0))


def viscous_force(alpha):
    return Q * AREA * VISCOUS_DRAG * aero_axes(alpha, 0.0)[0]


@lru_cache
def cases():
    """The trimmed load cases: angle of attack and elevator angle give lift = n m g and no moment about the
    center of gravity. The angles are rounded as in the example file and the forces are computed with them."""
    middle = np.array([p.bound.mean(0) for p in lattice()[0]])
    result = []
    for uid, name, n in CASES:
        pitch_rate = (n - 1.0) * G / SPEED

        def residual(x):
            f = 2 * panel_forces(x[0], x[1], pitch_rate) * [1, 0, 1]
            viscous = viscous_force(x[0])
            fz = f[:, 2].sum() + viscous[2]
            my = np.cross(middle - COG, f)[:, 1].sum() + np.cross(REFERENCE_POINT - COG, viscous)[1]
            return np.array([fz / (MASS * G) - n, my / (MASS * G * LENGTH)])

        x = np.array([2.0 * n, 0.0])
        for _ in range(8):
            r = residual(x)
            jacobian = np.column_stack([(residual(x + d) - r) / 1e-3 for d in np.eye(2) * 1e-3])
            x = x - np.linalg.solve(jacobian, r)
        alpha, elevator = round(x[0], 4), round(x[1] / ELEVATOR_RANGE, 5) * ELEVATOR_RANGE
        result.append(Case(uid, name, n, alpha, elevator, pitch_rate, panel_forces(alpha, elevator, pitch_rate)))
    return result


def case(uid):
    return next(c for c in cases() if c.uid == uid)


# --------------------------------------------------------------------- coefficients
def significant(value, digits=6):
    return float(f"{value:.{digits}g}") + 0.0 if abs(value) > 1e-12 else 0.0


def coefficients(c, force, moment, area, length):
    """Coefficients along and about the aerodynamic axes, rounded as in the example file."""
    return [significant(v) for v in np.concatenate([c.axes @ force / (Q * area), c.axes @ moment / (Q * area * length)])]


def reduced(c, select, point, forces=None):
    """Force and moment about a point of the panels selected by a condition."""
    panels, _ = lattice()
    index = [i for i, p in enumerate(panels) if select(p)]
    f = c.forces[index]
    r = np.array([panels[i].bound.mean(0) for i in index]) - point
    return f.sum(0), np.cross(r, f).sum(0)


SIDES = {"def": np.ones(3), "symm": np.array([1.0, -1.0, 1.0])}


def mirrored(force, moment, side):
    """Force and moment of the mirrored side: the moment is an axial vector."""
    s = SIDES[side]
    return force * s, moment * -s if side == "symm" else moment


def global_coefficients(c, select, sides=("def", "symm")):
    force, moment = reduced(c, select, REFERENCE_POINT)
    both = [mirrored(force, moment, side) for side in sides]
    return coefficients(c, sum(f for f, _ in both), sum(m for _, m in both), AREA, LENGTH)


def strip_coefficients(c, strip, side="def", part=None):
    """Coefficients of a strip or of one of its parts with its own reference values."""
    area, length, point = ((strip.area, strip.length, strip.point) if part is None else strip.parts[part][1:])
    force, moment = reduced(c, lambda p: (p.uid, p.segment, p.strip) == (strip.uid, strip.segment, strip.index)
                            and part in (None, p.part), point)
    return coefficients(c, *mirrored(force, moment, side), area, length)


def strips_of(uid, segment=None):
    return [s for s in lattice()[1] if s.uid == uid and segment in (None, s.segment)]


def strip_loads(c, strip, part=None):
    """Force and moment of a strip from its coefficients: the step from the aeroCase to forces."""
    area, length, _ = ((strip.area, strip.length, strip.point) if part is None else strip.parts[part][1:])
    values = np.array(strip_coefficients(c, strip, part=part))
    return Q * area * values[:3] @ c.axes, Q * area * length * values[3:] @ c.axes


# ----------------------------------------------------- load application points and loads
def reference_line():
    """The load reference points in the CPACS coordinate system."""
    points = []
    for reference, eta, xsi in LOAD_REFERENCE:
        cs_eta = eta if reference == "componentSegment" else float(element_etas()[0][int(reference[-1])]) - 1e-9
        points.append(hinge_point(cs_eta, xsi, REL_HEIGHT) + WING_TRANSLATION)
    return np.array(points)


def on_line(vertices, y):
    return np.array([np.interp(y, vertices[:, 1], vertices[:, k]) for k in range(3)])


def rib_lines():
    lines = []
    for ribs in RIBS.values():
        lines += [rib_line(ribs, eta) for eta in rib_etas(ribs)] if "reference" in ribs else [rib_line(ribs)]
    return sorted((l + WING_TRANSLATION for l in lines), key=lambda l: l[:, 1].mean())


@lru_cache
def load_points():
    """Load application points: the load reference line at the ribs."""
    line, points = reference_line(), []
    for rib in rib_lines():
        for a, b in zip(line[:-1], line[1:]):
            d, e = (b - a)[:2], (rib[1] - rib[0])[:2]
            t, s = np.linalg.solve(np.column_stack([d, -e]), rib[0][:2] - a[:2])
            if -1e-9 <= t <= 1.0 and -0.01 <= s <= 1.01:
                points.append(np.round(a + t * (b - a), 3) + 0.0)
                break
        else:
            raise ValueError("a rib does not cross the load reference line")
    return np.array(points)


@lru_cache
def cut_points():
    """Cut load integration points: on the load reference line midway between two load application points."""
    points = load_points()
    y = 0.5 * (points[1:, 1] + points[:-1, 1])
    return np.array([np.round(on_line(reference_line(), v), 3) + 0.0 for v in y])


def shares(y0, y1):
    """Part of the span from y0 to y1 that belongs to each load application point, and its middle."""
    borders = np.concatenate([[-1.0], cut_points()[:, 1], [100.0]])
    a, b = np.maximum(borders[:-1], y0), np.minimum(borders[1:], y1)
    return np.clip((b - a) / (y1 - y0), 0.0, None), 0.5 * (a + b)


def distribute(pieces):
    """Reduce loads given over pieces of the span to the load application points."""
    points = load_points()
    loads = np.zeros((len(points), 6))
    for y0, y1, inner, outer, force, moment in pieces:  # inner, outer: ends of the line the force acts along
        weights, y = shares(y0, y1)
        for i in np.nonzero(weights)[0]:
            position = inner + (y[i] - y0) / (y1 - y0) * (outer - inner)
            f = weights[i] * force
            loads[i, :3] += f
            loads[i, 3:] += weights[i] * moment + np.cross(position - points[i], f)
    return loads


def strip_line(strip, xsi=0.25):
    return (surface_point(strip.uid, strip.segment, strip.eta[0], xsi),
            surface_point(strip.uid, strip.segment, strip.eta[1], xsi))


def aero_loads(c):
    pieces = []
    for strip in strips_of(WING_UID):
        inner, outer = strip_line(strip)
        pieces.append((inner[1], outer[1], inner, outer, *strip_loads(c, strip)))
    return np.round(distribute(pieces), 1) + 0.0


@lru_cache
def masses():
    """Masses of the wing and of the fuel per piece of the span (one side): distributed with the square of the chord."""
    etas = np.linspace(0.0, 1.0, 101)
    middle = 0.5 * (etas[1:] + etas[:-1])
    inner = [component_segment_point(e, CHORD_INERTIA) + WING_TRANSLATION for e in etas]
    chord = np.array([np.linalg.norm(component_segment_point(e, 1) - component_segment_point(e, 0)) for e in middle])
    dy = np.diff([p[1] for p in inner])
    weight = chord**2 * dy
    fuel = weight * (middle < FUEL_END)
    return inner, WING_MASS * weight / weight.sum() + FUEL_MASS * fuel / fuel.sum()


def inertial_loads(c):
    line, mass = masses()
    zero = np.zeros(3)
    pieces = [(a[1], b[1], a, b, np.array([0.0, 0.0, -c.load_factor * G * m]), zero)
              for a, b, m in zip(line[:-1], line[1:], mass)]
    return np.round(distribute(pieces), 1) + 0.0


def nodal_loads(c):
    return np.round(aero_loads(c) + inertial_loads(c), 1) + 0.0


def cut_loads(c):
    """Sum of the nodal loads outboard of each cut, reduced to the point of the cut."""
    nodal, points, result = nodal_loads(c), load_points(), []
    for i, cut in enumerate(cut_points()):
        f, m = nodal[i + 1:, :3], nodal[i + 1:, 3:]
        result.append(np.concatenate([f.sum(0), m.sum(0) + np.cross(points[i + 1:] - cut, f).sum(0)]))
    return np.round(result, 1) + 0.0


# ------------------------------------------------------------------------ checks
def transferred(c, strips, part=None):
    """Global coefficients of strips from their own coefficients, as the documentation describes it."""
    force, moment = np.zeros(3), np.zeros(3)
    for strip in strips:
        for k in ([None] if part is None else part):
            f, m = strip_loads(c, strip, k)
            point = strip.point if k is None else strip.parts[k][3]
            force += f
            moment += m + np.cross(point - REFERENCE_POINT, f)
    return np.concatenate([c.axes @ force / (Q * AREA), c.axes @ moment / (Q * AREA * LENGTH)])


def check():
    """Consistency of the example, evaluated with the rounded values."""
    report = {}

    def worst(key, value):
        report[key] = max(report.get(key, 0.0), float(np.max(np.abs(value))))

    for c in cases():
        vehicle = np.array(vehicle_coefficients(c))
        total = np.array([VISCOUS_DRAG, 0, 0, 0, 0, 0])
        for uid in SURFACES:
            wing = np.array(global_coefficients(c, lambda p, uid=uid: p.uid == uid))
            total = total + wing
            segments = np.zeros(6)
            for segment in range(1, len(SURFACES[uid]["strips"]) + 1):
                for side in SIDES:
                    given = np.array(global_coefficients(
                        c, lambda p, uid=uid, segment=segment: (p.uid, p.segment) == (uid, segment), (side,)))
                    segments += given
                    if side == "def":
                        strips = strips_of(uid, segment)
                        worst("segment - strips", given - transferred(c, strips))
                        worst("segment - parts", given - transferred(c, strips, range(4)))
            worst("wing - segments", wing - segments)
        worst("vehicle - (wings + viscous drag)", vehicle - total)
        force = Q * AREA * vehicle[:3] @ c.axes
        moment = Q * AREA * LENGTH * vehicle[3:] @ c.axes + np.cross(REFERENCE_POINT - COG, force)
        worst("load factor", force[2] / (MASS * G) - c.load_factor)
        worst("pitching moment about the center of gravity / (m g l)", moment[1] / (MASS * G * LENGTH))
        # sum of the nodal loads = strips of the right wing + inertia of the right wing
        nodal, points = nodal_loads(c), load_points()
        f = sum(strip_loads(c, s)[0] for s in strips_of(WING_UID))
        m = sum(strip_loads(c, s)[1] + np.cross(s.point, strip_loads(c, s)[0]) for s in strips_of(WING_UID))
        line, mass = masses()
        center = 0.5 * (np.array(line[1:]) + np.array(line[:-1]))
        weight = np.outer(mass, [0, 0, -c.load_factor * G])
        f, m = f + weight.sum(0), m + np.cross(center, weight).sum(0)
        worst("nodal forces - (strips + inertia) [N]", nodal[:, :3].sum(0) - f)
        worst("nodal moments - (strips + inertia) [Nm]", (nodal[:, 3:] + np.cross(points, nodal[:, :3])).sum(0) - m)
        # each cut load differs from the next one by the load of the point in between
        cut, at = cut_loads(c), cut_points()
        for i in range(len(at) - 1):
            step = nodal[i + 1, 3:] + np.cross(points[i + 1] - at[i], nodal[i + 1, :3])
            carried = cut[i + 1, 3:] + np.cross(at[i + 1] - at[i], cut[i + 1, :3])
            worst("cut force step [N]", cut[i, :3] - cut[i + 1, :3] - nodal[i + 1, :3])
            worst("cut moment step [Nm]", cut[i, 3:] - carried - step)
        assert abs(c.elevator) <= ELEVATOR_RANGE and nodal.shape == (len(points), 6) and cut.shape == (len(at), 6)
    # with load factors of both signs, the extreme bending moments come from the cases of the envelope
    bending = np.array([[row[3] for row in cut_loads(c)] for c in cases()])
    named = [i for i, c in enumerate(cases()) if c.uid in ENVELOPE_CASES]
    assert set(bending.argmax(0)) | set(bending.argmin(0)) == set(named)
    limits = {"segment - strips": 2e-5, "segment - parts": 2e-5, "wing - segments": 2e-5,
              "vehicle - (wings + viscous drag)": 1e-5, "load factor": 1e-4,
              "pitching moment about the center of gravity / (m g l)": 1e-3, "nodal forces - (strips + inertia) [N]": 3.0,
              "nodal moments - (strips + inertia) [Nm]": 40.0, "cut force step [N]": 0.11, "cut moment step [Nm]": 2.0}
    for key, value in report.items():
        assert value <= limits[key], (key, value)
    return report


def vehicle_coefficients(c):
    values = np.array(global_coefficients(c, lambda p: True))
    values[0] += VISCOUS_DRAG
    return [significant(v) for v in values]


# ------------------------------------------------------------------------ equations
STRIP_LOAD_LINES = [
    r"\mathbf{F}_i = q_\infty\,S_i\left(c_d\,\mathbf{e}_d + c_s\,\mathbf{e}_s + c_l\,\mathbf{e}_l\right)",
    r"\mathbf{M}_i = q_\infty\,S_i\,l_i\left(c_{md}\,\mathbf{e}_d + c_{ms}\,\mathbf{e}_s + c_{ml}\,\mathbf{e}_l\right)",
]
MOMENT_TRANSFER_LINES = [r"\mathbf{M}_P = \mathbf{M}_i + (P_i - P) \times \mathbf{F}_i"]


# -------------------------------------------------------------------------- figures
def figure_load_process():
    """The elements of a load analysis from the aerodynamic coefficients to the sizing load cases."""
    boxes = {  # center, title, text
        "aero": ((1.25, 2.75), "aeroCase", "aerodynamic coefficients\nof the aircraft and its\nstrips in one flight state"),
        "flight": ((4.05, 2.75), "flightLoadCase", "flight condition and the\nresulting loads [N], [Nm]"),
        "envelope": ((6.85, 2.75), "loadEnvelope", "load cases that size\nthe component"),
        "mass": ((1.25, 0.55), "operationalCase", "mass, center of gravity\nand inertia of the aircraft"),
        "points": ((4.05, 0.55), "loadApplicationPointSet", "points on the component\nat which the loads act"),
    }
    width, height = 2.1, 1.1
    mono = {"family": "DejaVu Sans Mono", "fontsize": 7.6}
    with figure_style():
        fig = plt.figure(figsize=(FULL_WIDTH, 3.35))
        ax = fig.add_axes((0, 0, 1, 1))
        ax.set_xlim(0.1, 8.0)
        ax.set_ylim(-0.1, 3.38)
        ax.axis("off")
        for key, ((x, y), title, content) in boxes.items():
            main = key in ("aero", "flight", "envelope")
            color = COLORS["series1"] if main else MUTED
            ax.add_patch(FancyBboxPatch((x - width / 2, y - height / 2), width, height, boxstyle="round,pad=0,rounding_size=0.07",
                                        facecolor=color, alpha=0.10, edgecolor="none"))
            ax.add_patch(FancyBboxPatch((x - width / 2, y - height / 2), width, height, boxstyle="round,pad=0,rounding_size=0.07",
                                        facecolor="none", edgecolor=color, lw=LINE["secondary"]))
            ax.text(x, y + 0.31, title, ha="center", va="center", family="DejaVu Sans Mono", fontsize=8.6, weight="bold")
            ax.text(x, y - 0.14, content, ha="center", va="center", fontsize=8, color=INK2, linespacing=1.35)

        def connect(start, end, name, at, ha="center", va="bottom"):
            arrow(ax, start, end, color=INK, head=9)
            ax.text(*at, name, ha=ha, va=va, **mono)

        half = width / 2
        for a, b, name in (("aero", "flight", "aeroCase\nUID"), ("flight", "envelope", "loadCase\nUIDs")):
            x0, x1 = boxes[a][0][0] + half, boxes[b][0][0] - half
            connect((x0 + 0.04, 2.75), (x1 - 0.04, 2.75), name, (0.5 * (x0 + x1), 2.83))
        low, high = 0.55 + height / 2 + 0.04, 2.75 - height / 2 - 0.04
        connect((1.05, low), (1.05, high), "weightAndBalance\nUID", (1.17, 1.82), "left", "center")
        connect((4.35, low), (4.35, high), "pointSetUID", (4.47, 1.65), "left", "center")
        # the mass case is used by the flight load case as well
        ax.plot([2.05, 2.05, 3.55], [low, 1.42, 1.42], color=INK, lw=LINE["secondary"], solid_joinstyle="round")
        arrow(ax, (3.55, 1.42), (3.55, high), color=INK, head=9)
        ax.text(2.8, 1.36, "weightAndBalanceUID", ha="center", va="top", **mono)
        ax.plot([5.1 + 0.04, 6.85], [0.55, 0.55], color=INK, lw=LINE["secondary"])
        arrow(ax, (6.85, 0.55), (6.85, high), color=INK, head=9)
        ax.text(6.97, 1.65, "pointSetUID", ha="left", va="center", **mono)
        save_figure(fig, FIGURES / "loadProcess.png")


def wing_view(p):
    return view(np.asarray(p) - WING_TRANSLATION)


def polygon(ax, corners, color, alpha, zorder=1, edge="none", lw=0.0):
    ax.add_patch(Polygon(corners, closed=True, facecolor=color, alpha=alpha, edgecolor="none", zorder=zorder))
    if edge != "none":
        ax.add_patch(Polygon(corners, closed=True, facecolor="none", edgecolor=edge, lw=lw, zorder=zorder + 1,
                             joinstyle="round"))


def draw_wing(ax, side=1, fill=0.0, color=None, lw=None):
    outline = [wing_view(le) for le, _ in surface_edges(WING_UID)] + [wing_view(te) for _, te in reversed(surface_edges(WING_UID))]
    outline = np.array(outline) * [side, 1]
    if fill:
        polygon(ax, outline, color, fill, zorder=0.5)
    ax.add_patch(Polygon(outline, closed=True, facecolor="none", edgecolor=color or MUTED, lw=lw or LINE["reference"], zorder=2))


def patch_corners(segment, eta0, eta1, xsi0, xsi1, side=1):
    return np.array([wing_view(surface_point(WING_UID, segment, e, x)) for e, x in
                     ((eta0, xsi0), (eta0, xsi1), (eta1, xsi1), (eta1, xsi0))]) * [side, 1]


def figure_load_application_points():
    """Top view of the wing with spars, ribs, the load reference line and the points on it."""
    from componentSegment import AXES_ORIGIN_OFFSET, legend, make_figure

    line, points, cuts = wing_view(reference_line()), wing_view(load_points()), wing_view(cut_points())
    with figure_style():
        fig, ax = make_figure((-8.0, 1.6))
        draw_wing(ax)
        spar_lines = [np.array([view(p) for p in spar_mid_line(uid)]) for uid in ("frontSpar", "rearSpar")]
        for s in spar_lines:
            ax.plot(*s.T, color=COLORS["series2"], lw=LINE["data"], zorder=3)
        for rib in rib_lines():
            ax.plot(*wing_view(rib).T, color=COLORS["series3"], lw=LINE["secondary"], zorder=2.5)
        # region of one load application point: between the cuts beside it
        k = 9
        front, rear = (np.array([wing_view(edge[i]) for edge in surface_edges(WING_UID)]) for i in (0, 1))
        y0, y1 = cuts[k - 1][0], cuts[k][0]
        corners = [(y, np.interp(y, l[:, 0], l[:, 1])) for l, y in ((front, y0), (rear, y0), (rear, y1), (front, y1))]
        polygon(ax, corners, COLORS["series1"], 0.18, zorder=1)
        ax.plot(*line.T, color=COLORS["series1"], lw=2.0, zorder=4)
        ax.plot(*line.T, ls="none", marker="D", ms=7.5, color=COLORS["series1"], mec=COLORS["surface"], mew=1.0, zorder=5,
                clip_on=False)
        for i, c in enumerate(cuts):
            d = points[i + 1] - points[i]
            n = np.array([-d[1], d[0]]) / np.linalg.norm(d) * 0.2
            ax.plot(*np.array([c - n, c + n]).T, color=INK, lw=LINE["data"], zorder=6)
        for p in points:
            dot(ax, p, size=5)
        ax.annotate("the loads of this region\nare reduced to its point", xy=(0.5 * (y0 + y1), corners[3][1] * 0.5 + corners[0][1] * 0.5),
                    xytext=(9.0, -0.6), fontsize=NOTE, ha="left", va="center", color=INK, arrowprops=leader())
        axes_cross(ax, (AXES_ORIGIN_OFFSET[0] - 0.1, 1.2), [(0, -1), (1, 0)], ["x", "y"], 1.2, [(0, -7), (6, 0)])
        ax.text(*(wing_view(surface_edges(WING_UID)[0][1]) + [0, -0.35]), "root", ha="center", va="top", fontsize=NOTE, color=INK2)
        ax.text(*(wing_view(surface_edges(WING_UID)[2][1]) + [0, -0.35]), "tip", ha="center", va="top", fontsize=NOTE, color=INK2)
        handles = [Line2D([], [], color=COLORS["series1"], lw=2, marker="D", ms=6.5, mec=COLORS["surface"]),
                   Line2D([], [], ls="none", marker="o", ms=5, color=INK),
                   Line2D([], [], ls="none", marker="|", ms=8, mew=1.5, color=INK),
                   Line2D([], [], color=COLORS["series2"], lw=1.5), Line2D([], [], color=COLORS["series3"], lw=1.0)]
        legend(fig, handles, ["load reference line and points", "load application point", "cut load integration point",
                              "spar", "rib"])
        save_figure(fig, FIGURES / "loadApplicationPoints.png")


def figure_aero_case_breakdown():
    """The levels of the breakdown on the wing, with the reference values each level refers to."""
    chosen = (2, 1)  # segment and strip
    strip = next(s for s in strips_of(WING_UID, chosen[0]) if s.index == chosen[1])
    borders = SURFACES[WING_UID]["borders"]
    reference = wing_view(REFERENCE_POINT)
    blue = COLORS["series1"]
    with figure_style():
        fig = plt.figure(figsize=(FULL_WIDTH, 4.3))
        rows = [("wing", "$S$, $l$ and $P$ of the model", (0.0, 0.62)), ("segment", "$S$, $l$ and $P$ of the model", (0.5, 0.62)),
                ("strip", "own $S_i$, $l_i$ and $P_i$", (0.0, 0.0)), ("part", "own $S_i$, $l_i$ and $P_i$", (0.5, 0.0))]
        for name, text, (x0, y0) in rows:
            both = name in ("wing", "segment")
            h = 0.38 if both else 0.59
            ax = fig.add_axes((x0 + 0.01, y0, 0.48, h))
            scale = 0.48 * FULL_WIDTH / (31.0 if both else 16.6)
            ax.set_xlim(*((-15.5, 15.5) if both else (-0.8, 15.8)))
            ax.set_ylim(1.0 / scale * 0.52 - h * 4.3 / scale, 0.52 / scale)
            ax.axis("off")
            ax.text(0.0, 1.0, f"<{name}>", transform=ax.transAxes, ha="left", va="top", family="DejaVu Sans Mono", fontsize=8.6, weight="bold")
            ax.text(0.0, 1.0 - 0.19 / (h * 4.3), text, transform=ax.transAxes, ha="left", va="top", fontsize=8.2, color=INK2)
            draw_wing(ax)
            if both:
                draw_wing(ax, -1)
                if name == "wing":
                    draw_wing(ax, 1, 0.35, blue)
                    draw_wing(ax, -1, 0.35, COLORS["mirrored"])
                    label(ax, wing_view(surface_edges(WING_UID)[1][1]) * [-1, 1], "mirrored side", (24, -13), color=INK2)
                else:
                    polygon(ax, patch_corners(2, 0, 1, 0, 1), blue, 0.35, 1, blue, LINE["secondary"])
                dot(ax, reference, size=5.5)
                label(ax, reference, "$P$", (9, 0))
            else:
                for segment, n in enumerate(SURFACES[WING_UID]["strips"], start=1):
                    for i in range(n + 1):
                        c = patch_corners(segment, i / n, i / n, 0, 1)
                        ax.plot(*c[:2].T, color=COLORS["axis"], lw=LINE["reference"], zorder=1)
                e0, e1 = strip.eta
                if name == "strip":
                    polygon(ax, patch_corners(2, e0, e1, 0, 1), blue, 0.35, 3, blue, LINE["secondary"])
                    point = wing_view(strip.point)
                else:
                    for a, b in zip(borders[:-1], borders[1:]):
                        polygon(ax, patch_corners(2, e0, e1, a, b), blue, 0.35 if a == borders[2] else 0.0, 3, blue,
                                LINE["reference"])
                    point = wing_view(strip.parts[2][3])
                dot(ax, point, size=5.5)
                ax.annotate("$P_i$", xy=point, xytext=(point[0] + 2.6, point[1] + 1.5), fontsize=NOTE, va="center", ha="left",
                            arrowprops=leader())
        save_figure(fig, FIGURES / "aeroCaseBreakdown.png")


def figure_strip_loads():
    """Side view of a strip: force and moment at its reference point, and the same loads at a load application point."""
    from nacaProfile import naca4

    c = case("pullUp")
    strip = next(s for s in strips_of(WING_UID, 2) if s.index == 1)
    middle = 0.5 * sum(strip.eta)
    le, te = surface_point(WING_UID, 2, middle, 0), surface_point(WING_UID, 2, middle, 1)
    chord = np.linalg.norm(te - le)
    ex = np.array([(te - le)[0], (te - le)[2]]) / chord
    ez = np.array([-ex[1], ex[0]])
    x = 0.5 * (1 - np.cos(np.linspace(0, np.pi, 120)))
    (xu, zu), (xl, zl), _, _ = naca4("2412", x, 0.0)
    section = np.concatenate([np.column_stack([xu, zu]), np.column_stack([xl, zl])[::-1]]) * chord
    section = section[:, :1] * ex + section[:, 1:] * ez + [le[0], le[2]]
    point = np.array([strip.point[0], strip.point[2]])
    load = on_line(reference_line(), strip.point[1])[[0, 2]]
    force, moment = strip_loads(c, strip)
    load3 = on_line(reference_line(), strip.point[1])
    moments = (moment[1], (moment + np.cross(strip.point - load3, force))[1])  # about y, positive nose up
    f = force[[0, 2]] / np.linalg.norm(force[[0, 2]])
    e_d, e_l = c.axes[0][[0, 2]], c.axes[2][[0, 2]]
    blue, light = COLORS["series1"], COLORS["series1Light"]
    height, width = 2.35, 3.75
    with figure_style():
        fig = plt.figure(figsize=(FULL_WIDTH, height))
        for k, title in enumerate(("(a) loads of the strip at its point $P_i$",
                                   "(b) the same loads at a load application point $P$")):
            ax = fig.add_axes((0.5 * k + 0.005, 0.0, 0.49, 1.0))
            ax.set_xlim(le[0] - 0.45, le[0] - 0.45 + width)
            ax.set_ylim(le[2] - 0.45, le[2] - 0.45 + width * height / (0.49 * FULL_WIDTH))
            ax.axis("off")
            ax.text(0.0, 0.98, title, transform=ax.transAxes, ha="left", va="top", fontsize=FONT_SIZE["base"])
            ax.add_patch(Polygon(section, closed=True, facecolor=MUTED, alpha=0.13, edgecolor="none"))
            ax.add_patch(Polygon(section, closed=True, facecolor="none", edgecolor=MUTED, lw=LINE["secondary"]))
            at = (point, load)[k]
            if k == 0:  # directions of the drag and lift coefficients, not to scale
                for e, text, length, offset in ((e_d, "$c_d$", 0.85, (9, 1)), (e_l, "$c_l$", 1.15, (10, 0))):
                    arrow(ax, at, at + length * e, color=light, lw=LINE["data"], head=9)
                    label(ax, at + length * e, text, offset)
            else:
                arrow(ax, at, at + 1.15 * f, color=blue, lw=2.0, head=11)
                label(ax, at + 1.15 * f, r"$\mathbf{F}_i$", (11, 0))
            # the moment turns clockwise in this view if it is positive (nose up)
            ends = (155, 35) if moments[k] > 0 else (35, 155)
            angles = np.radians(np.linspace(*ends, 60))
            arc = at + 0.52 * np.column_stack([np.cos(angles), np.sin(angles)])
            ax.plot(*arc[:-4].T, color=COLORS["series2"], lw=LINE["data"], zorder=4)
            arrow(ax, arc[-6], arc[-1], color=COLORS["series2"], lw=LINE["data"], head=9)
            label(ax, at + 0.52 * np.array([np.cos(np.radians(50)), np.sin(np.radians(50))]),
                  (r"$\mathbf{M}_i$", r"$\mathbf{M}_P$")[k], (14, 6))
            if k:
                dot(ax, point, color=MUTED, size=5)
                label(ax, point, "$P_i$", (-11, 0))
            dot(ax, at, size=6)
            label(ax, at, ("$P_i$", "$P$")[k], (-11, 0) if k == 0 else (11, -1))
        save_figure(fig, FIGURES / "aeroCaseStripLoads.png")


def figure_load_sets():
    """Vertical nodal loads of one load case with its contributions, shear force and bending moment of all cases."""
    points, cuts = load_points()[:, 1], cut_points()[:, 1]
    c = case("pullUp")
    aero, inertial, nodal = (loads(c)[:, 2] / 1e3 for loads in (aero_loads, inertial_loads, nodal_loads))
    styles = {"pullUp": (COLORS["series1"], "pull-up, 2.5 g"), "levelFlight": (MUTED, "level flight, 1 g"),
              "pushOver": (COLORS["series2"], "push-over, −1 g")}
    with figure_style():
        fig, axes = plt.subplots(3, 1, figsize=(FULL_WIDTH, 6.6), sharex=True, gridspec_kw={"hspace": 0.42})
        top, shear, bending = axes
        for ax in axes:
            ax.axhline(0, color=COLORS["axis"], lw=LINE["axis"], zorder=0)
            ax.spines["bottom"].set_visible(False)
            ax.tick_params(axis="x", length=0)
            ax.margins(x=0.02)
        light = COLORS["series1Light"]
        top.plot(points, aero, color=light, lw=LINE["secondary"], marker="o", ms=3.5)
        top.plot(points, inertial, color=light, lw=LINE["secondary"], marker="o", ms=3.5)
        top.vlines(points, 0, nodal, color=COLORS["series1"], lw=LINE["data"])
        top.plot(points, nodal, ls="none", color=COLORS["series1"], marker="o", ms=5.5, mec=COLORS["surface"])
        top.set_ylim(-22, 52)
        top.legend([Line2D([], [], color=COLORS["series1"], marker="o", ms=5), Line2D([], [], color=light, marker="o", ms=3.5)],
                   ["nodal load", "its contributions"], loc="upper right", ncol=2, borderaxespad=0.0)
        top.set_title("(a) nodal loads fz of the pull-up [kN]")
        for text, values, i, offset in (("aeroLoads", aero, 4, (0, 9)), ("inertialLoads", inertial, 4, (0, -10))):
            label(top, (points[i], values[i]), text, offset, color=INK2)
        for ax, component, title in ((shear, 2, "(b) cut loads fz [kN]"), (bending, 3, "(c) cut loads mx [kNm]")):
            for uid, (color, text) in styles.items():
                values = cut_loads(case(uid))[:, component] / 1e3
                ax.plot(cuts, values, color=color, marker="|", ms=6, lw=LINE["data"])
                i, dy = {"pullUp": (3, 8), "levelFlight": (1, 8), "pushOver": (3, -9)}[uid]
                label(ax, (cuts[i], values[i]), text, (4, dy), ha="left")
            ax.margins(y=0.12)
            ax.set_title(title)
        bending.set_xlabel("y [m]")
        save_figure(fig, FIGURES / "loadSets.png")


# --------------------------------------------------------------------------- XML
def tag(name, value, digits=6):
    return f"<{name}>{value:.{digits}g}</{name}>"


def coefficients_xml(values, induced=None):
    lines = ["<coefficients>", *(f"    {tag(n, v)}" for n, v in zip(COEFFICIENTS, values, strict=True))]
    if induced is not None:
        lines += ["    <dragContributions>", f"        <cdViscous>{VISCOUS_DRAG:g}</cdViscous>",
                  f"        {tag('cdInduced', induced)}", "    </dragContributions>"]
    return "\n".join([*lines, "</coefficients>"])


def coefficient_reference_xml(area, length, point):
    return "\n".join(["<reference>", f"    <area>{area:.6g}</area>", f"    <length>{length:.6g}</length>",
                      "    <geometryPoint>", *(f"        <{a}>{v:.6g}</{a}>" for a, v in zip("xyz", point + 0.0)),
                      "    </geometryPoint>", "</reference>"])


def part_xml(c, strip, k, side):
    xsi, area, length, point = strip.parts[k]
    return "\n".join(["<part>", f"    <innerBorderToSegmentXsi>{xsi:g}</innerBorderToSegmentXsi>",
                      f"    <outerBorderToSegmentXsi>{xsi:g}</outerBorderToSegmentXsi>",
                      indent(coefficients_xml(strip_coefficients(c, strip, side, k)), 1),
                      indent(coefficient_reference_xml(area, length, point * SIDES[side]), 1), "</part>"])


def strip_xml(c, strip, side, parts=None):
    parts = c.uid in PART_CASES if parts is None else parts
    lines = ["<strip>", f"    <toSegmentEta>{strip.eta[1]:g}</toSegmentEta>",
             indent(coefficients_xml(strip_coefficients(c, strip, side)), 1),
             indent(coefficient_reference_xml(strip.area, strip.length, strip.point * SIDES[side]), 1)]
    if parts:
        lines += ["    <chordwiseParts>", *(indent(part_xml(c, strip, k, side), 2) for k in range(len(strip.parts))),
                  "    </chordwiseParts>"]
    return "\n".join([*lines, "</strip>"])


def segment_coefficients(c, uid, segment, side):
    return global_coefficients(c, lambda p: (p.uid, p.segment) == (uid, segment), (side,))


def segment_xml(c, uid, segment, side):
    return "\n".join(["<segment>", f'    <segmentUID symmetry="{side}">{uid}_segment{segment}</segmentUID>',
                      indent(coefficients_xml(segment_coefficients(c, uid, segment, side)), 1), "    <strips>",
                      *(indent(strip_xml(c, s, side), 2) for s in strips_of(uid, segment)), "    </strips>", "</segment>"])


def wing_breakdown_xml(c, uid):
    segments = range(1, len(SURFACES[uid]["strips"]) + 1)
    return "\n".join(["<wing>", f"    <wingUID>{uid}</wingUID>",
                      indent(coefficients_xml(global_coefficients(c, lambda p: p.uid == uid)), 1), "    <segments>",
                      *(indent(segment_xml(c, uid, s, side), 2) for side in SIDES for s in segments),
                      "    </segments>", "</wing>"])


def remaining_xml():
    return "\n".join([
        "<remainingContributions>", "    <remainingContribution>", "        <name>Viscous drag</name>",
        "        <description>Estimated for the complete aircraft, not covered by the potential flow method</description>",
        "        <type>unspecified</type>", "        <coefficients>", f"            <cd>{VISCOUS_DRAG:g}</cd>",
        "        </coefficients>", "    </remainingContribution>", "</remainingContributions>"])


def control_elements_xml(c):
    return "\n".join(["<configuration>", f"    <configurationDefinitionUID>{CONFIGURATION_UID}</configurationDefinitionUID>",
                      "    <controlElements>", "        <controlElement>",
                      f"            <controlDeviceUID>{ELEVATOR_UID}</controlDeviceUID>",
                      f"            <controlParameter>{c.elevator / ELEVATOR_RANGE:.5g}</controlParameter>",
                      "        </controlElement>", "    </controlElements>", "</configuration>"])


def environment_xml():
    return "<environment>\n    <atmosphericModel>ISA</atmosphericModel>\n</environment>"


def aero_specification_xml(c):
    q_star = c.pitch_rate * LENGTH / SPEED
    return "\n".join(["<specification>", indent(environment_xml(), 1), f"    <altitude>{ALTITUDE:g}</altitude>",
                      f"    <machNumber>{MACH:g}</machNumber>", "    <angleOfSideslip>0</angleOfSideslip>",
                      f"    <angleOfAttack>{c.alpha:.6g}</angleOfAttack>",
                      *([f"    <qStar>{q_star:.4g}</qStar>"] if q_star else []),
                      indent(control_elements_xml(c), 1),
                      f"    <weightAndBalanceUID>{MASS_UID}</weightAndBalanceUID>", "</specification>"])


def vehicle_xml(c):
    values = vehicle_coefficients(c)
    return "\n".join(["<vehicle>", indent(coefficients_xml(values, values[0] - VISCOUS_DRAG), 1),
                      "    <coefficientsBreakdown>", "        <wings>",
                      *(indent(wing_breakdown_xml(c, uid), 3) for uid in SURFACES), "        </wings>",
                      indent(remaining_xml(), 2), "    </coefficientsBreakdown>", "</vehicle>"])


def elevator_coefficients(c, side):
    return global_coefficients(c, lambda p: p.hinge, (side,))


def components_xml(c):
    lines = ["<components>"]
    for side in SIDES:
        lines += ["    <component>", f'        <componentUID symmetry="{side}">{ELEVATOR_UID}</componentUID>',
                  indent(coefficients_xml(elevator_coefficients(c, side)), 2), "    </component>"]
    return "\n".join([*lines, "</components>"])


def aero_case_xml(c):
    return "\n".join([
        f'<aeroCase uID="aeroCase_{c.uid}">', f"    <name>{c.name}</name>", indent(aero_specification_xml(c), 1),
        "    <aeroData>", f"        <angleOfAttack>{c.alpha:.6g}</angleOfAttack>",
        "        <angleOfSideslip>0</angleOfSideslip>", indent(vehicle_xml(c), 2), indent(components_xml(c), 2),
        "    </aeroData>", "</aeroCase>"])


def list_of(values, digits):
    return ";".join(f"{round(float(v), digits) + 0.0:.{digits}f}".rstrip("0").rstrip(".") for v in values)


def load_vectors_xml(loads):
    return "\n".join(f"<{name}>{list_of(loads[:, k], 1)}</{name}>" for k, name in enumerate(LOADS))


def sub_load_xml(name, title, loads):
    return "\n".join([f"<{name}>", f"    <name>{title}</name>", indent(load_vectors_xml(loads), 1), f"</{name}>"])


def flight_specification_xml(c):
    rate = np.degrees(c.pitch_rate)
    return "\n".join([
        "<specification>", indent(environment_xml(), 1), f"    <altitude>{ALTITUDE:g}</altitude>",
        f"    <machNumber>{MACH:g}</machNumber>", f"    <aeroCaseUID>aeroCase_{c.uid}</aeroCaseUID>",
        "    <loadConditions>", f"        <safetyFactor>{SAFETY_FACTOR:g}</safetyFactor>",
        "        <accelerations>", "            <loadFactors>", "                <nX>0</nX>", "                <nY>0</nY>",
        f"                <nZ>{c.load_factor:g}</nZ>", "            </loadFactors>", "            <rotation>",
        *(f"                <{a}>0</{a}>" for a in "xyz"), "            </rotation>", "        </accelerations>",
        "        <rotationRates>", "            <x>0</x>", f"            <y>{rate:.4g}</y>", "            <z>0</z>",
        "        </rotationRates>", "        <sizingType>limitLoad</sizingType>",
        "        <designSpeed>VC</designSpeed>", "    </loadConditions>", indent(control_elements_xml(c), 1),
        f"    <weightAndBalanceUID>{MASS_UID}</weightAndBalanceUID>", "</specification>"])


def load_set_xml(c, kind):
    nodal = kind == "nodalLoads"
    lines = [f'<loadSet uID="{kind}_{c.uid}">', f"    <pointSetUID>{POINT_SET_UID}</pointSetUID>",
             indent(load_vectors_xml(nodal_loads(c) if nodal else cut_loads(c)), 1)]
    if nodal:
        lines += ["    <loadBreakdown>", indent(sub_load_xml("inertialLoads", "Wing structure and fuel", inertial_loads(c)), 2),
                  indent(sub_load_xml("aeroLoads", "Strips of the aerodynamic load case", aero_loads(c)), 2),
                  "    </loadBreakdown>"]
    return "\n".join([*lines, "</loadSet>"])


def flight_load_case_xml(c):
    return "\n".join([
        f'<flightLoadCase uID="{c.uid}">', f"    <name>{c.name}</name>", indent(flight_specification_xml(c), 1),
        "    <loadData>", "        <nodalLoadSets>", indent(load_set_xml(c, "nodalLoads"), 3), "        </nodalLoadSets>",
        "        <cutLoadSets>", indent(load_set_xml(c, "cutLoads"), 3), "        </cutLoadSets>", "    </loadData>",
        "</flightLoadCase>"])


def reference_line_xml():
    lines = ["<loadReferenceLine>"]
    for reference, eta, xsi in LOAD_REFERENCE:
        lines += ["    <loadReferencePoint>", f"        <eta>{eta:g}</eta>", f"        <xsi>{xsi:g}</xsi>",
                  f"        <relHeight>{REL_HEIGHT:g}</relHeight>",
                  f"        <referenceUID>{WING_UID}_{reference}</referenceUID>", "    </loadReferencePoint>"]
    return "\n".join([*lines, "</loadReferenceLine>"])


def points_xml(name, points):
    return "\n".join([f"<{name}>", f"    <pointIDs>{vector(range(1, len(points) + 1))}</pointIDs>",
                      *(f"    <{a}>{list_of(points[:, k], 3)}</{a}>" for k, a in enumerate("xyz")), f"</{name}>"])


def point_set_xml():
    return "\n".join([
        f'<loadApplicationPointSet uID="{POINT_SET_UID}">', f'    <componentUID symmetry="def">{WING_UID}</componentUID>',
        indent(reference_line_xml(), 1), indent(points_xml("loadApplicationPoints", load_points()), 1),
        indent(points_xml("cutLoadIntegrationPoints", cut_points()), 1), "</loadApplicationPointSet>"])


def envelope_xml():
    return "\n".join([
        "<loadEnvelope>", "    <name>Bending of the wing</name>",
        "    <description>Load cases with the largest and the smallest bending moment</description>",
        f"    <pointSetUID>{POINT_SET_UID}</pointSetUID>", "    <loadCaseUIDs>",
        *(f"        <uID>{uid}</uID>" for uid in ENVELOPE_CASES), "    </loadCaseUIDs>", "</loadEnvelope>"])


def block(name, *content):
    return "\n".join([f"<{name}>", *(indent(c, 1) for c in content), f"</{name}>"])


def analyses_xml():
    center = block("coG", *(f"<{a}>{v:g}</{a}>" for a, v in zip("xyz", COG)))
    mass_case = "\n".join([f'<operationalCase uID="{MASS_UID}">', "    <name>Maximum take-off mass</name>",
                           f"    <mass>{MASS:g}</mass>", indent(center, 1), "</operationalCase>"])
    return "\n".join([
        block("global", block("loadApplicationPointSets", point_set_xml())),
        block("loadAnalysis",
              block("loadCases", block("flightLoadCases", *(flight_load_case_xml(c) for c in cases())),
                    block("aeroCases", *(aero_case_xml(c) for c in cases()))),
              block("loadEnvelopes", envelope_xml())),
        block("weightAndBalance", block("operationalCases", mass_case))])


def elevator_xml():
    cs_uid = f"{TAIL_UID}_componentSegment"
    borders = []
    for side, eta in (("inner", 0), ("outer", 1)):
        borders.append(block(f"{side}Border", block("etaLE", f"<eta>{eta}</eta>", f"<referenceUID>{cs_uid}</referenceUID>"),
                             block("xsiLE", f"<xsi>{HINGE_XSI:g}</xsi>", f"<referenceUID>{cs_uid}</referenceUID>")))
    device = "\n".join([f'<trailingEdgeDevice uID="{ELEVATOR_UID}">', "    <name>Elevator</name>",
                        f"    <parentUID>{cs_uid}</parentUID>", indent(block("outerShape", *borders), 1),
                        indent(path_xml(ELEVATOR), 1), "</trailingEdgeDevice>"])
    return block("controlSurfaces", block("trailingEdgeDevices", device))


SYMMETRIC_AIRFOIL_UID = "NACA0010"


def symmetric_airfoil_xml(n=13):
    from nacaProfile import naca4

    x = 0.5 * (1.0 + np.cos(np.linspace(0.0, np.pi, n)))
    (xu, zu), (xl, zl), _, _ = naca4("0010", x, 0.0)
    xs, zs = np.concatenate([xl, xu[::-1][1:]]), np.concatenate([zl, zu[::-1][1:]])
    return "\n".join([f'<wingAirfoil uID="{SYMMETRIC_AIRFOIL_UID}">', "    <name>NACA 0010 with closed trailing edge</name>",
                      "    <pointList>", f"        <x>{list_of(xs, 4)}</x>", f"        <y>{vector([0.0] * len(xs))}</y>",
                      f"        <z>{list_of(zs, 4)}</z>", "    </pointList>", "</wingAirfoil>"])


def tailplane_xml():
    _, _, x0, _ = TAIL_SECTIONS[0]
    sections = []
    for name, chord, x, y in TAIL_SECTIONS:
        element = "\n".join([f'<element uID="{TAIL_UID}_{name}_element">', f"    <name>{name.capitalize()} element</name>",
                             f"    <airfoilUID>{SYMMETRIC_AIRFOIL_UID}</airfoilUID>",
                             indent(transformation_xml(scaling=(chord, 1.0, chord)), 1), "</element>"])
        sections.append("\n".join([f'<section uID="{TAIL_UID}_{name}">', f"    <name>{name.capitalize()} section</name>",
                                   indent(transformation_xml(translation=(x - x0, y, 0.0)), 1),
                                   indent(block("elements", element), 1), "</section>"]))
    ends = [f"<fromElementUID>{TAIL_UID}_root_element</fromElementUID>", f"<toElementUID>{TAIL_UID}_tip_element</toElementUID>"]
    segment = "\n".join([f'<segment uID="{TAIL_UID}_segment1">', "    <name>Segment 1</name>",
                         *(f"    {e}" for e in ends), "</segment>"])
    component = "\n".join([f'<componentSegment uID="{TAIL_UID}_componentSegment">', "    <name>Component segment</name>",
                           *(f"    {e}" for e in ends), indent(elevator_xml(), 1), "</componentSegment>"])
    return "\n".join([
        f'<wing uID="{TAIL_UID}" symmetry="x-z-plane">', "    <name>Tailplane</name>",
        f"    <parentUID>{FUSELAGE_UID}</parentUID>", indent(transformation_xml(translation=(x0, 0.0, TAIL_Z)), 1),
        indent(block("sections", *sections), 1), indent(block("segments", segment), 1),
        indent(block("componentSegments", component), 1), "</wing>"])


def model_reference_xml():
    return "\n".join([f"<area>{AREA:g}</area>", f"<length>{LENGTH:g}</length>", "<point>",
                      *(f"    <{a}>{v:g}</{a}>" for a, v in zip("xyz", REFERENCE_POINT)), "</point>"])


def write_example():
    configuration = "\n".join([f'<configurationDefinition uID="{CONFIGURATION_UID}">', "    <name>Clean configuration</name>",
                               "</configurationDefinition>"])
    write_cpacs_file(
        EXAMPLE_FILE, generator=Path(__file__), name="Load analysis",
        description="Three flight load cases of a short-range airliner: aerodynamic load cases with the coefficients of "
                    "strips, the resulting loads at the load application points of the wing and the load envelope.",
        model_uid="LoadAnalysisAircraft", model_name="Load analysis example",
        components_tag="reference", components=model_reference_xml(),
        profiles_tag="fuselageProfiles", profiles=circle_profile_xml(),
        extra_components=[("configurationDefinitions", configuration), ("fuselages", fuselage_xml()),
                          ("wings", wing_xml(structure=structure_xml()) + "\n" + tailplane_xml()),
                          ("analyses", analyses_xml())],
        extra_profiles=[("wingAirfoils", airfoil_xml() + "\n" + symmetric_airfoil_xml()),
                        ("structuralProfiles", profile_xml())],
        extra_vehicles=[("structuralElements", "<profileBasedStructuralElements>\n"
                         + indent(structural_element_xml(), 1) + "\n</profileBasedStructuralElements>"),
                        ("materials", material_xml())])


# ------------------------------------------------------------------------- excerpts
def shorten(xml, *names):
    """Replace the content of the named elements by '...'."""
    for name in names:
        xml, count = re.subn(rf"^( *)<{name}( [^>]*)?>\n.*?^\1</{name}>",
                             lambda m: f"{m[1]}<{name}{m[2] or ''}>\n{m[1]}    ...\n{m[1]}</{name}>", xml, flags=re.S | re.M)
        assert count, name
    return xml


def excerpts():
    """The XML excerpts shown in the documentation, by type name."""
    c = case("pullUp")
    strip = next(s for s in strips_of(WING_UID, 2) if s.index == 1)
    tail = strips_of(TAIL_UID)[1]
    coefficients_of = lambda uid, segment, side: indent(coefficients_xml(segment_coefficients(c, uid, segment, side)), 2)
    wing = "\n".join([
        "<coefficientsBreakdown>", "    <wings>", "        <wing>", f"            <wingUID>{WING_UID}</wingUID>",
        indent(coefficients_xml(global_coefficients(c, lambda p: p.uid == WING_UID)), 3), "            <segments>",
        "                <segment>", f'                    <segmentUID symmetry="def">{WING_UID}_segment1</segmentUID>',
        indent(coefficients_of(WING_UID, 1, "def"), 3), "                    <strips>", "                        ...",
        "                    </strips>", "                </segment>", "                ...", "            </segments>",
        "        </wing>", "        ...", "    </wings>", indent(remaining_xml(), 1), "</coefficientsBreakdown>"])
    chain = "\n".join([
        "<loadAnalysis>", "    <loadCases>", "        <flightLoadCases>",
        *(line for uid in ("pullUp",) for line in (
            f'            <flightLoadCase uID="{uid}">', f"                <name>{case(uid).name}</name>",
            "                <specification>", "                    ...",
            f"                    <aeroCaseUID>aeroCase_{uid}</aeroCaseUID>", "                    ...",
            "                </specification>", "                <loadData>", "                    ...",
            "                </loadData>", "            </flightLoadCase>")),
        "            ...", "        </flightLoadCases>", "        <aeroCases>", '            <aeroCase uID="aeroCase_pullUp">',
        "                ...", "            </aeroCase>", "            ...", "        </aeroCases>", "    </loadCases>",
        "    <loadEnvelopes>", indent(envelope_xml(), 2), "    </loadEnvelopes>", "</loadAnalysis>"])
    return {
        "loadAnalysisType": chain,
        "loadApplicationPointSetType": point_set_xml(),
        "aeroCaseType": shorten(aero_case_xml(c), "coefficientsBreakdown", "components"),
        "coefficientsBreakdownType": wing,
        "coefficientsBreakdownStripType": strip_xml(c, strip, "def", parts=False),
        "chordwisePartType": "\n".join(["<chordwiseParts>", "    ...", *(indent(part_xml(c, tail, k, "def"), 1) for k in (2, 3)),
                                        "</chordwiseParts>"]),
        "aeroDataComponentsType": components_xml(c),
        "loadCaseType": shorten(flight_load_case_xml(c), "nodalLoadSets", "cutLoadSets"),
        "loadSetType": load_set_xml(c, "nodalLoads"),
        "loadEnvelopeType": envelope_xml(),
    }


def main():
    save_equation(STRIP_LOAD_LINES, EQUATIONS / "stripLoads")
    save_equation(MOMENT_TRANSFER_LINES, EQUATIONS / "momentTransfer")
    figure_load_process()
    figure_load_application_points()
    figure_aero_case_breakdown()
    figure_strip_loads()
    figure_load_sets()
    write_example()
    print(f"Written {EXAMPLE_FILE.relative_to(DOCUMENTATION.parent).as_posix()}")
    print("Reference", AREA, LENGTH, REFERENCE_POINT, "cg", COG, "q", round(Q, 1))
    for c in cases():
        print(f"{c.uid}: alpha {c.alpha}, elevator {c.elevator:.2f} deg, vehicle", vehicle_coefficients(c),
              "root cut", cut_loads(c)[0])
    for key, value in check().items():
        print(f"  {key}: {value:.2g}")
    for name, excerpt in excerpts().items():
        print(f"\n--- {name}\n{excerpt}")


if __name__ == "__main__":
    main()
