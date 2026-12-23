"""Streamlit UI for the RCC box culvert geometry prototype.

Place this file at the project root beside the existing ``src`` directory.
Run: py -3.14 -m streamlit run app.py
"""
from __future__ import annotations

import io
import hashlib
import math
import tempfile
from dataclasses import replace
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import streamlit as st

from src.inputs import CulvertInputs
from src.general_arrangement import GADInputs, make_sheet1_pdf, sheet1_preview_png, export_sheet1_dxf
from src.detailed_sections import Sheet2Inputs, make_sheet2_pdf, sheet2_preview_png, export_sheet2_dxf
from src.calculations import (
    calculate_preview, default_dead_load_sidl_rows, calculate_dead_load_sidl,
    default_spring_constant_rows, calculate_spring_constants,
    calculate_earth_pressure_table, calculate_braking_force_table,
    default_temperature_gradient_rows, calculate_temperature_gradient, calculate_uniform_temperature,
    default_design_moment_rows, calculate_design_moment_combinations,
    fixed_design_moment_result, fixed_design_shear_result,
    default_design_shear_rows, calculate_design_shear_combinations,
    default_flexural_reinforcement_rows, calculate_flexural_reinforcement,
    default_design_constants, calculate_design_constants,
    calculate_uls_flexural_strength, calculate_moving_vehicle_uls_envelope,
    default_distribution_reinforcement_rows, calculate_distribution_reinforcement,
    calculate_uls_shear_strength_table,
    calculate_live_frame_shear_demands,
    default_uls_stirrup_inputs, calculate_uls_stirrup_design_table,
)
from src.drawings import (draw_culvert, draw_load_schematic, export_schematic_dxf,
                         draw_vehicle_loading, export_vehicle_reference_dxf)
from src.reports import to_csv_bytes, to_json_bytes
from src.earth_pressure import EarthPressureInputs, TF_TO_KN
from src.traffic_loads import BrakingInputs
from src.vehicle_loading import (VehicleLoadingInputs, vehicle_preset)
from src.load_combinations import CombinationInputs
from src.structural_analysis import is_original_geometry
from src.drawings import draw_frame_solver_results
from src.frame_solver import FrameOptions, ThermalLoad, run_frame_analysis, _build_mesh
from src.thermal_moving_envelope import calculate_thermal_moving_envelope
from src.live_static_normals import calculate_connected_normal_moments, calculate_connected_static_actions
from src.live_vehicle_ll_check import calculate_four_vehicle_ll
from src.linked_reinforcement import linked_demands, trial_main_steel, service_overrides, trial_stirrups, calculate_linked_uls_flexural_strength, calculate_linked_uls_shear_strength
from src.calculations import calculate_live_frame_flexural_demands
# The workbook reference benchmark is optional if only app.py was copied.
# The complete installation still includes src/reference_fem.py and
# data/reference_staad_model.json.
try:
    from src.reference_fem import solve_reference_case, run_reference_static_benchmark
except ModuleNotFoundError as exc:
    if exc.name not in ("src.reference_fem", "reference_fem"):
        raise
    solve_reference_case = None
    run_reference_static_benchmark = None
from src.sls_design import calculate_sls_design, sls_demands_csv_template, parse_sls_demands_csv, steel_details_from_uls, reference_table as sls_reference_table
from src.bbs import calculate_bbs, reference_bars, calculate_live_bbs, bbs_shape_name
from src.boq import (calculate_boq, reference_boq_items, boq_excel_style_schedule,
                     boq_display_rows, boq_schedule_csv)
from src.quantity_exports import (bbs_template_csv, boq_template_csv, bbs_result_csv,
                                  boq_result_csv, parse_bbs_csv, parse_boq_csv)
from src.quantity_charts import bbs_weight_chart, boq_concrete_chart
from src.reinforcement_drawings import (
    build_reinforcement_review, figures_for_review, figure_png_bytes,
    make_review_pdf, export_reinforcement_dxf,
)




# IS 2911 (Part 1/Sec 1):2010, Annex C, Table 3 (as supplied by the engineer).
# These are lateral PILE soil-modulus ranges, not verified vertical culvert
# foundation moduli. Keep the reference lookup separate from the actual k_v.
_SPRING_SOIL_RANGES = {
    "Very loose sand": ("0–4", None, {"Dry": (0.0, 0.4), "Submerged": (0.0, 0.2)}),
    "Loose sand": ("4–10", (4.0, 10.0), {"Dry": (0.4, 2.5), "Submerged": (0.2, 1.4)}),
    "Medium sand": ("10–35", (10.0, 35.0), {"Dry": (2.5, 7.5), "Submerged": (1.4, 5.0)}),
    "Dense sand": ("> 35", None, {"Dry": (7.5, 20.0), "Submerged": (5.0, 12.0)}),
}


def _spring_soil_reference_rows():
    rows = []
    for j, (soil, (n_range, _, ranges)) in zip(("i)", "ii)", "iii)", "iv)"), _SPRING_SOIL_RANGES.items()):
        def range_text(condition):
            low, high = ranges[condition]
            return f"< {high:.1f}" if low == 0.0 else f"{low:.1f}–{high:.1f}"
        rows.append({"Sl. No.": j, "Soil Type": soil, "N (Blows/30 cm)": n_range,
                     "Dry": range_text("Dry"), "Submerged": range_text("Submerged")})
    return rows


def _spring_reference_eta(soil, condition, *, n=None, manual=None):
    """Return eta_h in thousands of kN/m³; never select a vertical k_v."""
    _, n_bounds, ranges = _SPRING_SOIL_RANGES[soil]
    low, high = ranges[condition]
    if n_bounds is not None:
        n1, n2 = n_bounds
        if n is None or not math.isfinite(n) or not n1 <= n <= n2:
            raise ValueError("SPT N is outside the selected soil range.")
        return low + (n - n1) / (n2 - n1) * (high - low)
    if manual is None or not math.isfinite(manual) or not (
        0 < manual < high if low == 0 else low <= manual <= high
    ):
        raise ValueError("Select a positive reference modulus within the listed range.")
    return float(manual)


def _spring_tributary_schematic():
    """Illustration of the tributary-area rule, not a drawing of actual mesh spacing."""
    fig, ax = plt.subplots(figsize=(7.0, 2.25))
    # Frame centreline and representative vertical nodal spring symbols.
    ax.plot([0, 4, 4, 0, 0], [0, 0, 1.55, 1.55, 0], color="black", lw=1.3)
    for x in range(5):
        ax.plot(x, 0, "o", color="black", ms=3.5)
        ax.plot([x, x, x-.075, x+.075, x-.075, x+.075, x, x],
                [0, -.08, -.16, -.24, -.32, -.40, -.48, -.56], color="black", lw=.9)
        ax.plot([x-.19, x+.19], [-.56, -.56], color="black", lw=.9)
        for dx in (-.14, -.04, .06):
            ax.plot([x+dx, x+dx-.08], [-.56, -.64], color="black", lw=.65)
    # Central node b_i includes half of each adjacent element.
    ax.axvspan(1.5, 2.5, ymin=.23, ymax=.44, color="#dce7ef", alpha=.9, zorder=-1)
    for x in (1.5, 2.5):
        ax.plot([x, x], [-.78, .04], ls="--", color="#506779", lw=.7)
    ax.annotate("", xy=(2.5, -.77), xytext=(1.5, -.77),
                arrowprops={"arrowstyle": "<->", "color": "#30495c", "lw": .85})
    ax.text(2, -.88, r"$b_i$", ha="center", va="top", fontsize=10)
    for a, b, label in ((1, 2, r"$L_{i-1,i}$"), (2, 3, r"$L_{i,i+1}$")):
        ax.annotate("", xy=(b, .25), xytext=(a, .25),
                    arrowprops={"arrowstyle": "<->", "color": "#30495c", "lw": .85})
        ax.text((a+b)/2, .30, label, ha="center", va="bottom", fontsize=9)
    ax.text(2, 1.06, "Idealised RCC box centreline", ha="center", fontsize=10)
    ax.text(2, .77, "1 m longitudinal strip (out of section)", ha="center", fontsize=9)
    ax.text(4.3, -.3, "Vertical soil\nsprings", fontsize=9, va="center")
    ax.set_xlim(-.35, 5.35); ax.set_ylim(-1.18, 1.72); ax.axis("off")
    fig.tight_layout(pad=.4)
    return fig


def calculate_reference_scaled_ll_base_pressure(inputs, vehicle_inputs) -> float:
    """Estimate LL base pressure (tf/m²), anchored to the source's 0.50 value.

    Original calibration: 3.0 m clear width, 0.25 m walls, 12 m length,
    and the Class 70R(W) preset. Preserves 0.500 on *that* case, while
    recalculating for the active axle-load total and base footprint.

    Important: this is a calibrated proxy, NOT a validated foundation
    reaction calculation, code-compliant bearing envelope, or vehicle
    dispersion/contact-pressure model. Do not use for design approval.
    """
    reference_area_m2 = (3.0 + 2.0 * 0.25) * 12.0
    reference_axle_total_tf = sum(vehicle_preset('70rw').wheel_loads_tf)
    current_axle_total_tf = sum(vehicle_inputs.wheel_loads_tf)
    current_base_area_m2 = (
        inputs.clear_width_m + 2.0 * inputs.wall_thickness_m
    ) * inputs.length_m
    values = (reference_axle_total_tf, current_axle_total_tf, current_base_area_m2)
    if not all(math.isfinite(x) for x in values):
        raise ValueError('Base area and vehicle loads must be finite')
    if reference_axle_total_tf <= 0 or current_base_area_m2 <= 0 or current_axle_total_tf < 0:
        raise ValueError('Invalid base area or axle-load total for LL base pressure')
    reference_equivalent_live_load_tf = 0.50 * reference_area_m2
    return (reference_equivalent_live_load_tf
            * current_axle_total_tf / reference_axle_total_tf
            / current_base_area_m2)

st.set_page_config(page_title="RCC Box Culvert | ULS, SLS, BBS & BOQ", page_icon="🏗️", layout="wide", initial_sidebar_state="expanded")

@st.cache_data(show_spinner=False, max_entries=10)
def _cached_moving_uls_envelope(inputs, earth, braking, vehicle, combo, options, step_m, thermal):
    """Cached moving ULS scan including exact active thermal action per position."""
    if thermal is not None and thermal.temperature_factor > 0 and (
        abs(thermal.uniform_delta_c) > 1e-12 or abs(thermal.top_minus_bottom_c) > 1e-12
    ):
        return calculate_thermal_moving_envelope(
            inputs, earth=earth, braking=braking, vehicle=vehicle,
            combo=combo, options=options, step_m=step_m, thermal=thermal,
        )
    return calculate_moving_vehicle_uls_envelope(
        inputs, earth=earth, braking=braking, vehicle=vehicle, combo=combo,
        options=options, step_m=step_m,
    )



def _sls_rare_stress_schedule(sls: dict) -> list[dict]:
    """Format *computed* SLS rare-combination stresses as the 16-row Excel-style schedule.

    The source workbook expresses stresses in t/m² and uses a 100× conversion
    from MPa, rather than exact SI tonne-force conversion.  Preserve that
    reference convention here for side-by-side comparisons; use the unscaled
    MPa results to decide PASS/REVIEW. No original row result is hard-coded.
    """
    # Two "Section" descriptors from the reference table are kept as separate
    # data columns instead of merging cells (which st.dataframe cannot do).
    locations = {
        "S01": ("Top Slab", "End Supp.", "Wall face"),
        "S02": ("Top Slab", "End Supp.", "Haunch end"),
        "S03": ("Top Slab", "Mid Span", ""),
        "S04": ("Bottom Slab", "End Supp.", "Wall face"),
        "S05": ("Bottom Slab", "End Supp.", "Haunch end"),
        "S06": ("Bottom Slab", "Mid Span", ""),
        "S07": ("Side Wall", "Side wall top Supp.", "Earth face"),
        "S08": ("Side Wall", "Side wall top Supp.", "Non-Earth face"),
        "S09": ("Side Wall", "Side wall top Supp. haunch end", "Earth face"),
        "S10": ("Side Wall", "Side wall top Supp. haunch end", "Non-Earth face"),
        "S11": ("Side Wall", "Mid Span", "Earth face"),
        "S12": ("Side Wall", "Mid Span", "Non-Earth face"),
        "S13": ("Side Wall", "Side wall bottom Supp.", "Earth face"),
        "S14": ("Side Wall", "Side wall bottom Supp.", "Non-Earth face"),
        "S15": ("Side Wall", "Side wall bottom Supp. haunch end", "Earth face"),
        "S16": ("Side Wall", "Side wall bottom Supp. haunch end", "Non-Earth face"),
    }
    sections = {s["section_id"]: s for s in sls["sections"]}
    if set(sections) != set(locations) or len(sls["sections"]) != len(locations):
        raise ValueError("SLS rare-combination schedule requires all 16 known sections")

    records = []
    for sid, (component, section, face) in locations.items():
        row = sections[sid]
        # Each value comes from calculate_sls_design() using the current
        # SLS editor inputs and material properties (including zero moments).
        records.append({
            "Component": component,
            "Section": section,
            "Face / location": face,
            "A_st provided (mm²/m)": round(row["provided_as_mm2_per_m"], 2),
            "x_u (mm)": round(row["neutral_axis_mm"], 2),
            "I_cr (m⁴)": round(row["cracked_inertia_m4"], 8),
            "Moment (t·m/m)": round(row["rare_moment_tf_m_per_m"], 3),
            "Concrete stress (t/m²)": round(row["concrete_stress_mpa"] * 100, 1),
            "Concrete limit (t/m²)": round(row["concrete_limit_mpa"] * 100, 1),
            "Steel stress (t/m²)": round(row["steel_stress_mpa"] * 100, 2),
            "Steel limit (t/m²)": round(row["steel_limit_mpa"] * 100, 1),
            "Check": "OK" if row["stress_status"] == "PASS" else "REVIEW",
        })
    return records


def _sls_quasi_crack_schedule(sls: dict) -> list[dict]:
    """Format live SLS crack-width results as the original 16-section worksheet.

    Each displayed engineering value is derived from calculate_sls_design().
    No crack widths, strains, stress results or moments are hard-coded.
    The bonded-reinforcement spacing expression shown in the worksheet is a
    geometric *reference value*, not evidence of the actual bar spacing.
    """
    # Reuse the existing, tested 16-section ordering and descriptive labels.
    locations = _sls_rare_stress_schedule(sls)
    sections = {section['section_id']: section for section in sls['sections']}
    ids = [f'S{number:02d}' for number in range(1, 17)]
    if len(sections) != 16 or set(sections) != set(ids) or len(locations) != 16:
        raise ValueError('Quasi-permanent SLS crack schedule requires all 16 sections')

    rows = []
    for desc, sid in zip(locations, ids):
        section = sections[sid]
        cover = float(section['cover_mm'])
        diameter = float(section['equivalent_bar_diameter_mm'])
        rows.append({
            'Component': desc['Component'],
            'Section': desc['Section'],
            'Face / location': desc['Face / location'],
            'A_st (mm²/m)': round(section['provided_as_mm2_per_m'], 2),
            'A_c,eff (mm²/m)': round(section['effective_tension_area_mm2_per_m'], 0),
            'ρ_p,eff': round(section['effective_reinforcement_ratio'], 5),
            'Φ_eq (mm)': round(diameter, 2),
            'Clear cover (mm)': round(cover, 2),
            '5(c + Φ/2) (mm)': round(5.0 * (cover + diameter / 2.0), 2),
            'S_r,max (mm)': round(section['maximum_crack_spacing_mm'], 2),
            'Quasi moment (tf·m/m)': round(section['quasi_moment_tf_m_per_m'], 5),
            'σ_sc (MPa)': round(section['quasi_steel_stress_mpa'], 1),
            'ε_sm − ε_cm': round(section['mean_strain_difference'], 6),
            'Crack width (mm)': round(section['crack_width_mm'], 3),
        })
    return rows

st.markdown("""
<style>
.block-container {padding-top: 1.6rem; padding-bottom: 2.5rem; max-width: 1450px;}
[data-testid="stMetric"] {background: rgba(128,128,128,.07); border: 1px solid rgba(128,128,128,.15); border-radius: 12px; padding: 14px 18px;}
[data-testid="stMetricLabel"] {font-weight: 600;}
</style>
""", unsafe_allow_html=True)

st.title("🏗️ RCC Box Culvert — Loads, ULS, SLS, BBS & BOQ")
st.caption("Single-cell box culvert · editable geometry · four optional triangular internal haunches")
pass  # removed Streamlit reminder banner

# Stage 1 — editable, *linked* geometry fields. Each edit updates its
# dependent dimensions before the next Streamlit render. The supported
# structural analysis itself is still a single-cell model.
_S1_DEFAULTS = {
    "s1_clear_width": 3.0,
    "s1_clear_height": 3.0,
    "s1_side_wall": 0.25,
    "s1_top_slab": 0.25,
    "s1_bottom_slab": 0.275,
    "s1_cells": 1,
    "s1_internal_wall": 0.0,
}
for _key, _default in _S1_DEFAULTS.items():
    if _key not in st.session_state:
        st.session_state[_key] = _default

# This application solves one cell only. An interior dividing wall does not
# exist for a single-cell box. Clear stale values entered in earlier sessions
# before the sidebar widget is instantiated; otherwise the unsupported-model
# guard below stops the entire page after displaying only three metrics.
st.session_state["s1_internal_wall"] = 0.0


def _s1_sync_geometry():
    w = float(st.session_state["s1_clear_width"])
    h = float(st.session_state["s1_clear_height"])
    wall = float(st.session_state["s1_side_wall"])
    top = float(st.session_state["s1_top_slab"])
    bottom = float(st.session_state["s1_bottom_slab"])
    cells = int(st.session_state["s1_cells"])
    inner = float(st.session_state["s1_internal_wall"])
    st.session_state["s1_effective_span"] = (
        w + wall if cells == 1 else w + (wall + inner) / 2.0
    )
    st.session_state["s1_cc_height"] = h + (top + bottom) / 2.0
    st.session_state["s1_total_width"] = (
        cells * w + 2.0 * wall + (cells - 1) * inner
    )


# Clear opening and thicknesses are authoritative inputs. Derived dimensions
# are refreshed before their read-only widgets are instantiated on every rerun.
st.session_state["s1_cells"] = 1
_s1_sync_geometry()

_cb_columns = ('Load No.', 'CB Load', 'dist (L)', 'a', 'b_eff1', 'b₁',
               'Eff width (b_eff+b₁)', 'Final Eff width for axle', 'Load per unit width')

def calculate_cb_dispersion(width, wall, length, haunch, fill, wearing_mm, impact, barrier_load, density, *, ratio_override=None, b1_override=None, wc_override=None, increment_override=None, alpha_override=None):
    span = width + wall
    ratio = length / span
    wc = wearing_mm / 1000 + fill
    b1 = 0.5 + wc
    increment = (width - 2 * haunch) / 11
    ratio = ratio if ratio_override is None else ratio_override
    wc = wc if wc_override is None else wc_override
    b1 = (0.5 + wc) if b1_override is None else b1_override
    increment = increment if increment_override is None else increment_override
    if b1 <= 0 or wc < 0:
        raise ValueError("CB dispersion requires positive b₁ and nonnegative w_c")
    if increment <= 0:
        raise ValueError("CB dispersion requires positive clear width between haunches")
    # Original CB Dispersion N13:O33 interpolation; cap at end values.
    points = [(0.1,0.4),(0.2,0.8),(0.3,1.16),(0.4,1.44),(0.5,1.68),(0.6,1.84),(0.7,1.96),(0.8,2.08),(0.9,2.16),(1,2.24),(1.1,2.28),(1.2,2.36),(1.3,2.4),(1.4,2.48),(1.5,2.48),(1.6,2.52),(1.7,2.56),(1.8,2.6),(1.9,2.6),(20,2.6)]
    if ratio < points[0][0] or ratio > points[-1][0]:
        raise ValueError("CB width/span ratio outside source interpolation range")
    alpha = next(y0+(ratio-x0)*(y1-y0)/(x1-x0) for (x0,y0),(x1,y1) in zip(points,points[1:]) if x0 <= ratio <= x1)
    alpha = alpha if alpha_override is None else alpha_override
    if alpha <= 0:
        raise ValueError("CB dispersion requires positive alpha")
    load = barrier_load + 0.5 * fill * density
    params = {'Weight of crash barrier and parapet': f'{load:.2f} t/m', 'b/l₀':f'{ratio:.3f}', 'b₁':f'{b1:.2f} m', 'w_c':f'{wc:.3f}'.rstrip('0').rstrip('.'), 'Impact Factor':f'{impact:g}', 'x inc.':f'{increment:.4f}', 'α':f'{alpha:.3f}'}
    positions = [wall/4, wall/2+haunch/2]
    positions += [positions[1]+haunch/2+increment]
    for _ in range(4): positions.append(positions[-1]+increment)
    positions.append(positions[-1]+increment/2)
    from decimal import Decimal, ROUND_HALF_UP
    def fmt(x, digits):
        return str(Decimal(str(round(x, 12))).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP))
    rows = []
    for i,x in enumerate(positions,1):
        if not 0 <= x <= span:
            raise ValueError("CB load station outside effective span")
        a = min(x,span-x)
        beff = alpha*a*(1-a/span)/2
        h = beff+b1
        # T14 and T15 both 0.25 m in source; b1 >= 0.5.
        final = 2*h if h/2 < 0.25 and h < 0.25 else (0.25+h if h/2 < 0.25 and h > 0.25 else 0.5+h/2)
        rows.append(dict(zip(_cb_columns,(str(i),f'{load:.3f}',fmt(x,3),fmt(a,2),f'{beff:.3f}' if i<=6 else f'{beff:.2f}',f'{b1:.2f}',f'{h:.2f}',f'{final:.4f}' if i<=6 else f'{final:.3f}',f'{load*impact/h:.2f}'))))
    return params, rows

with st.sidebar:
    st.header("Design inputs")
    st.caption("All dimensions are in metres unless otherwise stated.")
    # Stage 1: Keep existing working input variables while grouping all
    # design-note parameters under its two original headings.
    st.subheader("Stage 1 — Geometric Parameters")
    st.markdown("**Clear opening and structure**")
    width = st.number_input("Clear width of cell (m)", min_value=0.01, step=0.05,
                            format="%.3f", key="s1_clear_width", on_change=_s1_sync_geometry)
    height = st.number_input("Clear height of cell (m)", min_value=0.01, step=0.05,
                             format="%.3f", key="s1_clear_height", on_change=_s1_sync_geometry)
    length = st.number_input("Total length of structure (m)", min_value=0.01,
                             value=12.00, step=0.25, format="%.3f")
    number_of_cells = st.number_input("Number of cells", min_value=1, max_value=1,
                                     step=1, key="s1_cells", disabled=True,
                                     help="Fixed at 1: this is a single-cell box culvert.")

    st.markdown("**Concrete thicknesses**")
    wall = st.number_input("Side wall thickness (m)", min_value=0.01, step=0.025,
                           format="%.3f", key="s1_side_wall", on_change=_s1_sync_geometry)
    top = st.number_input("Top slab thickness (m)", min_value=0.01, step=0.025,
                          format="%.3f", key="s1_top_slab", on_change=_s1_sync_geometry)
    bottom = st.number_input("Bottom slab thickness (m)", min_value=0.01, step=0.025,
                             format="%.3f", key="s1_bottom_slab", on_change=_s1_sync_geometry)
    internal_wall_thickness_m = st.number_input(
        "Internal wall thickness (m)", min_value=0.0, step=0.025,
        format="%.3f", key="s1_internal_wall", disabled=True,
        help="Not applicable: this app currently supports one cell, with no internal wall. "
             "Edit Side wall thickness to change either of the two exterior walls.")

    effective_span_m = st.number_input(
        "Effective single span (m)", min_value=0.01, step=0.05, format="%.3f",
        key="s1_effective_span", disabled=True,
        help="Calculated centreline span: clear width + side wall thickness.")
    cc_height_m = st.number_input(
        "C/C height of structure (m)", min_value=0.01, step=0.05, format="%.4f",
        key="s1_cc_height", disabled=True,
        help="Calculated from clear height and half the sum of slab thicknesses.")
    total_width_m = st.number_input(
        "Total width (m)", min_value=0.01, step=0.05, format="%.3f",
        key="s1_total_width", disabled=True,
        help="Calculated from clear width and both side wall thicknesses.")

    st.markdown("**Haunches and other geometric parameters**")
    use_haunches = st.checkbox("Include four corner haunches", value=True)
    haunch_width = st.number_input("Haunch horizontal size (mm)", min_value=1, value=150, step=10)
    haunch_height = st.number_input("Haunch vertical size (mm)", min_value=1, value=150, step=10)
    fill = st.number_input("Height of earth cushion (m)", min_value=0.0, value=0.30, step=0.05, format="%.3f")
    wearing_coat_mm = st.number_input("Wearing coat thickness (mm) — reference", min_value=0,
                                      value=50, step=5,
                                      help="Reference thickness from design note; vehicle-specific dispersion settings remain editable separately.")
    ms_railing_width_m = st.number_input("MS railing width (m) — reference", min_value=0.0,
                                         value=0.50, step=0.05, format="%.3f")

    st.subheader("Stage 1 — Basic Parameters")
    soil_friction_angle_deg = st.number_input("Angle of internal friction of soil φ (°) — reference",
                                             min_value=0.0, max_value=90.0, value=30.0, step=1.0)
    k0 = st.number_input("Earth pressure coefficient K₀", min_value=0.0, max_value=1.0,
                         value=0.50, step=0.05, format="%.3f")
    soil_density = st.number_input("Density of backfill (tf/m³)", min_value=0.01,
                                   value=2.0, step=0.1, format="%.3f")
    wearing_course_density = st.number_input("Density of wearing course (tf/m³) — reference",
                                              min_value=0.01, value=2.2, step=0.1, format="%.3f")
    concrete_density_tf_m3 = st.number_input("Density of concrete (t/m³) — reference", min_value=0.01,
                    value=2.50, step=0.1, format="%.2f")
    gamma = st.number_input("Concrete unit weight (kN/m³)", min_value=0.01, value=25.0,
                            step=0.5, format="%.2f",
                            help="The design note also lists density of concrete as 2.50 t/m³; the existing model uses 25 kN/m³ by default.")
    surcharge_height = st.number_input("Live-load surcharge equivalent height (m)", min_value=0.0,
                                       value=1.20, step=0.1, format="%.3f")
    safe_bearing_capacity = st.number_input("Safe bearing capacity (tf/m²) — reference",
                                            min_value=0.0, value=10.0, step=0.5, format="%.2f")
    frame_k = st.number_input(
        "Modulus of subgrade reaction (tf/m³)", min_value=1.0,
        value=1000.0, step=100.0, format="%.4f", key="stage1_foundation_modulus",
        help="Engineer-approved vertical subgrade modulus for the culvert base. "
             "See Calculations → Spring Constant for the granular-soil reference table.")
    # Free-text entry lets engineers type decimal or scientific notation,
    # exactly as shown in the design note (e.g. 2.0E+05 and 3.2E+04).
    steel_modulus_text = st.text_input(
        "Modulus of Elasticity of steel, Es (kN/m²)",
        value="2.0E+05", key="stage1_steel_modulus_text")
    concrete_modulus_text = st.text_input(
        "Modulus of Elasticity of concrete, Ec (kN/m²)",
        value="3.2E+04", key="stage1_concrete_modulus_text")

    def parse_modulus_value(raw_value: str, field_name: str) -> float:
        try:
            parsed = float(raw_value.strip().replace(",", ""))
        except (TypeError, ValueError):
            st.error(f"{field_name} must be a number, for example 2.0E+05.")
            st.stop()
        if not math.isfinite(parsed) or parsed <= 0:
            st.error(f"{field_name} must be a positive, finite number.")
            st.stop()
        return parsed

    steel_modulus_reference = parse_modulus_value(steel_modulus_text, "Steel modulus Es")
    concrete_modulus_reference = parse_modulus_value(concrete_modulus_text, "Concrete modulus Ec")
    st.caption("Reference-only inputs are displayed from the design note but do not alter structural results. "
               "The source's Es/Ec units require confirmation.")

    st.subheader("Temperature Parameters")
    temp_e = st.number_input('Concrete modulus Ec (t/m²)', min_value=1.0,
                             value=3230000.0, step=1000.0, format='%.2e',
                             key='temperature_modulus_tf_m2')
    temp_alpha = st.number_input('Thermal expansion coefficient α (1/°C)',
                                 min_value=0.0000001, value=0.000012,
                                 step=0.0000001, format='%.7f',
                                 key='temperature_alpha_per_c')

    st.caption("Uniform temperature parameters")
    max_air=st.number_input('Maximum shade air temperature (°C)',
        value=42.2, step=0.1, format='%.2f', key='temp_air_max')
    min_air=st.number_input('Minimum shade air temperature (°C)',
        value=2.0, step=0.1, format='%.2f', key='temp_air_min')
    creep_e=st.number_input('Concrete modulus considering creep (t/m²)',
        value=1620000.0, min_value=1.0, step=1000.0,
        format='%.2e', key='temp_creep_E')
    bridge_max=st.number_input('Bridge temperature at restraint — Maximum (°C)',
        value=32.1, step=0.1, format='%.2f', key='temp_restraint_max')
    bridge_min=st.number_input('Bridge temperature at restraint — Minimum (°C)',
        value=12.1, step=0.1, format='%.2f', key='temp_restraint_min')

    st.subheader("Stage 3 — Braking-force reference")
    force_70rw = st.number_input("Class 70R(W) contribution (tf)", min_value=0.0, value=6.8, step=0.1)
    force_40t = st.number_input("Class 40T contribution (tf)", min_value=0.0, value=8.0, step=0.1)
    force_a = st.number_input("Class A contribution (tf)", min_value=0.0, value=1.14, step=0.01)
    lever_arm = st.number_input("Assumed moment lever arm (m) — illustration only", min_value=0.0, value=1.325, step=0.025, format="%.3f")
    st.subheader("Stage 3 — Vehicle loading patterns")
    case_names = {
        '70rw': 'Class 70R(W) — wheeled (Excel reference)',
        '40t': 'Class 40T — bogie: two 20 tf loads',
        '70rt': 'Class 70R(T) — tracked (5 equivalent stations)',
        'sv385': '385T — special multi-axle vehicle (SV)',
        'custom': 'Custom Pattern — engineer-supplied (retained)',
    }
    vehicle_code = st.selectbox(
        'Vehicle loading type', list(case_names), format_func=lambda k: case_names[k],
        key='selected_vehicle_type',
    )
    preset_inputs = vehicle_preset(vehicle_code)
    st.caption('Each pattern has independent editable loads, spacings, contact width and impact settings. '
               'Defaults are extracted from the source Excel Input worksheet.')
    wheel_csv = st.text_area(
        'Equivalent load stations / wheel / axle loads (tf), comma-separated',
        value=', '.join(f'{v:g}' for v in preset_inputs.wheel_loads_tf),
        height=80, key=f'wheel_values_{vehicle_code}',
    )
    spacing_csv = st.text_area(
        'Consecutive longitudinal spacing (m), comma-separated',
        value=', '.join(f'{v:g}' for v in preset_inputs.axle_spacings_m),
        height=72, key=f'wheel_distances_{vehicle_code}',
    )
    if vehicle_code == '70rt':
        pass  # removed Streamlit reminder banner
    elif vehicle_code == 'sv385':
        pass  # removed Streamlit reminder banner
    elif vehicle_code == '40t':
        st.caption('Workbook: 40T BOGIE, two 20 tf loads at 1.22 m spacing; not a tracked load.')
    elif vehicle_code == 'custom':
        pass  # removed Streamlit reminder banner
    lead_axle = st.number_input(
        'Leading station / first axle position x (m)', min_value=0.0,
        value=preset_inputs.lead_axle_position_m, step=0.05, format='%.3f',
        key=f'lead_x_{vehicle_code}',
    )
    tyre_width = st.number_input(
        'Reference transverse contact width (m)', min_value=0.01,
        value=preset_inputs.tyre_transverse_width_m, step=0.01,
        key=f'tyre_width_{vehicle_code}',
    )
    wearing = st.number_input(
        'Wearing coat for spread (m)', min_value=0.0,
        value=preset_inputs.wearing_coat_m, step=0.01,
        key=f'wearing_{vehicle_code}',
    )
    spread_slope = st.number_input(
        'Spread per side per unit fill depth', min_value=0.01,
        value=preset_inputs.fill_spread_each_side_per_m, step=0.1,
        key=f'spread_{vehicle_code}',
    )
    available_edge = st.number_input(
        'Reference edge availability (m)', min_value=0.01,
        value=preset_inputs.avail_edge_width_m, step=0.01,
        key=f'edge_avail_{vehicle_code}',
    )
    available_centre = st.number_input(
        'Reference centre availability (m)', min_value=0.01,
        value=preset_inputs.avail_centre_width_m, step=0.01,
        key=f'centre_avail_{vehicle_code}',
        help='Used for wheeled, bogie, tracked and custom reference dispersion.',
    )
    sv_gap1, sv_gap2 = preset_inputs.sv_gap1_m, preset_inputs.sv_gap2_m
    if vehicle_code == 'sv385':
        sv_gap1 = st.number_input(
            'SV transverse gap 1 — Excel U1375 (m)', min_value=0.01,
            value=preset_inputs.sv_gap1_m, step=0.01, key='sv_gap1',
        )
        sv_gap2 = st.number_input(
            'SV transverse gap 2 — Excel U1376 (m)', min_value=0.01,
            value=preset_inputs.sv_gap2_m, step=0.01, key='sv_gap2',
        )
        override_impact = False
        manual_impact = 1.0
        st.caption('Special Vehicle: impact factor fixed at 1.0 in this reference model. '
                   'IRC:6 special-vehicle rules require separate engineering verification.')
    else:
        override_impact = st.checkbox(
            'Override spreadsheet impact factor — engineer supplied',
            value=False, key=f'impact_override_{vehicle_code}',
        )
        manual_impact = st.number_input(
            'Manual impact multiplier', min_value=1.0,
            value=1.25, step=0.05, disabled=not override_impact,
            key=f'manual_impact_{vehicle_code}',
        )
    st.subheader("Design Constants")
    st.markdown("**Material properties**")
    # Use one grade selection for the design constants, CulvertInputs and SLS.
    dc_fy = st.selectbox("fᵧ — yield strength (MPa)", [500.0, 415.0, 550.0],
                         format_func=lambda v: f"{v:.2f} (Fe{v:g})", key="design_input_fy")
    dc_fck = st.selectbox("fck — concrete strength (MPa)", [35.0, 25.0, 30.0, 40.0, 45.0],
                          format_func=lambda v: f"{v:.2f} (M{v:g})", key="design_input_fck")
    steel_grade = f"Fe{dc_fy:g}"
    concrete_grade = f"M{dc_fck:g}"
    dc_es = st.number_input("Eₛ — steel modulus (GPa)", min_value=0.01,
                            value=200.0, step=1.0, key="design_input_es")
    dc_ecm = st.number_input("Ecm — concrete modulus (GPa)", min_value=1.0,
                             max_value=100.0, value=32.0, step=1.0, key="design_input_ecm",
                             help="Shared by the FEM model, Design Constants and SLS checks.")
    frame_e = dc_ecm
    st.markdown("**Clear Cover**")
    dc_top_bottom = st.number_input("Top Slab bottom cover (mm)", min_value=0.0,
                                    value=50.0, step=5.0, key="design_input_top_bottom")
    dc_top_top = st.number_input("Top Slab top cover (mm)", min_value=0.0,
                                 value=75.0, step=5.0, key="design_input_top_top")
    dc_bottom = st.number_input("Bottom Slab cover (mm)", min_value=0.0,
                                value=75.0, step=5.0, key="design_input_bottom")
    dc_wall_outer = st.number_input("Side Wall Outer Face cover (mm)", min_value=0.0,
                                    value=75.0, step=5.0, key="design_input_wall_outer")
    dc_wall_inner = st.number_input("Side Wall Inner Face cover (mm)", min_value=0.0,
                                    value=50.0, step=5.0, key="design_input_wall_inner")
    st.markdown("**Source reference constants**")
    dc_m = st.number_input("m — source modular ratio", min_value=0.01, value=6.19,
                           step=0.01, format="%.2f", key="design_input_m",
                           help="Reference comparison only. Active SLS modular ratio is Es/Ecm.")
    dc_fctm = st.number_input("fctm — mean tensile strength (MPa)", min_value=0.01,
                              value=2.8, step=0.1, key="design_input_fctm",
                              help="Used by ULS design checks. The current SLS module derives its tensile strength from concrete grade.")
    dc_extra = st.number_input("Extra depth at haunch start (m) — source", min_value=0.0,
                               value=0.05 if use_haunches else 0.0, step=0.005,
                               format="%.3f", key=f"design_input_extra_{bool(use_haunches)}")
    st.subheader("Shear Reinforcement Parameters")
    dc_stirrup_dia = st.number_input("Stirrup diameter (mm)", min_value=1.0, value=8.0, step=1.0, key="design_input_stirrup_dia")
    dc_stirrup_spacing = st.number_input("Stirrup spacing (mm)", min_value=1.0, value=225.0, step=5.0, key="design_input_stirrup_spacing")
    dc_stirrup_legs = st.number_input("Number of stirrup legs", min_value=1, value=5, step=1, key="design_input_stirrup_legs")
    dc_theta = st.number_input("θ — shear strut angle (degree)", min_value=21.8,
                               max_value=45.0, value=21.8, step=0.1,
                               key="design_input_shear_theta",
                               help="Trial angle; engineer must confirm the applicable code and detailing.")
    # This mapping is built before all calculations, including trial steel.
    design_values = {
        "fy_mpa": dc_fy, "fck_mpa": dc_fck, "es_gpa": dc_es, "ecm_gpa": dc_ecm,
        "stirrup_diameter_mm": dc_stirrup_dia, "stirrup_spacing_mm": dc_stirrup_spacing,
        "stirrup_legs": dc_stirrup_legs,
        "modular_ratio_reference": dc_m, "fctm_mpa": dc_fctm, "shear_theta_deg": dc_theta,
        "top_slab_bottom_cover_mm": dc_top_bottom, "top_slab_top_cover_mm": dc_top_top,
        "bottom_slab_cover_mm": dc_bottom, "side_wall_outer_cover_mm": dc_wall_outer,
        "side_wall_inner_cover_mm": dc_wall_inner, "haunch_start_extra_depth_m": dc_extra,
    }
    st.subheader("CB Loading Dispersion Parameters")
    cb_ratio = st.number_input("b/l₀", min_value=0.1, max_value=20.0, value=12.0/3.25, step=0.001, format="%.3f", key="cb_ratio_override")
    cb_b1 = st.number_input("b₁ (m)", min_value=0.001, value=0.85, step=0.01, format="%.3f", key="cb_b1_override")
    cb_wc = st.number_input("w_c (m)", min_value=0.0, value=0.35, step=0.01, format="%.3f", key="cb_wc_override")
    cb_impact = st.number_input("CB Impact Factor", min_value=0.0, value=1.0, step=0.05)
    cb_increment = st.number_input("x inc. (m)", min_value=0.0001, value=2.7/11, step=0.0001, format="%.4f", key="cb_increment_override")
    cb_alpha = st.number_input("α", min_value=0.001, value=2.6, step=0.01, format="%.3f", key="cb_alpha_override")
    cb_barrier_load = st.number_input("Crash barrier base load (t/m)", min_value=0.0, value=1.0, step=0.05)
    st.caption("Independent overrides: b/l₀ and w_c are reported inputs; α and b₁ directly control their downstream formulas. Review consistency with geometry and source relationships.")
    if abs(cb_b1 - (0.5 + cb_wc)) > 0.0005:
        st.warning("CB inputs: b₁ differs from 0.5 + w_c; the entered b₁ is used.")
    try:
        cb_loading_parameters, cb_loading_rows = calculate_cb_dispersion(width, wall, length, haunch_height/1000 if use_haunches else 0.0, fill, wearing_coat_mm, cb_impact, cb_barrier_load, concrete_density_tf_m3, ratio_override=cb_ratio, b1_override=cb_b1, wc_override=cb_wc, increment_override=cb_increment, alpha_override=cb_alpha)
    except ValueError as exc:
        st.error(str(exc))
        st.stop()

    st.subheader("Stage 3 — User-defined load factors")
    st.caption("No factors below are certified IRC ULS/SLS values. Enter an engineer-reviewed factor set.")
    combo_name = st.text_input("Factor set name",value="User-configured illustration (NOT approved)")
    f_dead = st.number_input("Concrete self-weight factor",value=1.0,min_value=0.0,step=.05)
    f_soil = st.number_input("Earth pressure factor",value=1.0,min_value=0.0,step=.05)
    f_surcharge = st.number_input("Surcharge pressure factor",value=1.0,min_value=0.0,step=.05)
    f_cushion = st.number_input("Earth cushion factor",value=1.0,min_value=0.0,step=.05)
    f_vehicle = st.number_input("Axle strip-load factor",value=1.0,min_value=0.0,step=.05)
    f_braking = st.number_input("Braking-force factor",value=1.0,min_value=0.0,step=.05)
    st.subheader("Stage 4B — Experimental 2D frame solver")
    enable_frame = st.checkbox("Run in-app FEM structural model", value=True,
                               help="Computes *modelled* member actions and foundation reactions; not approved engineering results.")
    frame_mesh = st.slider("Frame divisions per slab/wall", 2, 24, 8)
    scan_vehicle_uls = st.checkbox(
        'Scan axle positions for ULS flexural moment envelope', value=True,
        help='Default ON: analyze multiple axle positions and retain the governing '
             'signed moment for each reinforcement face. This is a sampled experimental '
             'envelope, not a validated IRC moving-load combination.',
    )
    moving_uls_step = st.select_slider(
        'Automatic moving-vehicle scan spacing (m)',
        options=[0.05, 0.10, 0.15, 0.25, 0.50], value=0.15,
        disabled=not scan_vehicle_uls,
        help='Finer spacing solves more vehicle positions. Candidate section '
             'crossings are included independently of this spacing.',
    )
    frame_contact = st.checkbox("Compression-only springs (experimental contact iteration)", value=False)
    frame_braking_case = st.selectbox("Braking load in FEM model", ["Class 70R(W) + A", "Class 40T + A"])
    braking_direction = st.selectbox("Braking global horizontal direction", ["Right (+x)", "Left (-x)"])
    st.caption("Support scheme: one horizontal anchor at bottom-left; vertical Winkler springs along bottom slab. "
               "These are engineering assumptions, not verified STAAD supports.")
    st.subheader("Drawing options")
    braking_case_for_drawing = st.selectbox("Load schematic braking case", ["Class 70R(W) + A", "Class 40T + A"])


inputs = CulvertInputs(
    clear_width_m=width,
    clear_height_m=height,
    length_m=length,
    wall_thickness_m=wall,
    top_slab_thickness_m=top,
    bottom_slab_thickness_m=bottom,
    earth_cushion_m=fill,
    concrete_unit_weight_kn_m3=gamma,
    concrete_grade=concrete_grade,
    steel_grade=steel_grade,
    haunch_width_m=haunch_width / 1000.0,
    haunch_height_m=haunch_height / 1000.0,
    haunch_count=4 if use_haunches else 0,
    number_of_cells=int(number_of_cells),
    internal_wall_thickness_m=internal_wall_thickness_m,
    wearing_coat_thickness_m=wearing_coat_mm / 1000.0,
    ms_railing_width_m=ms_railing_width_m,
    soil_friction_angle_deg=soil_friction_angle_deg,
    earth_pressure_coefficient_k0=k0,
    backfill_density_tf_m3=soil_density,
    wearing_course_density_tf_m3=wearing_course_density,
    concrete_density_tf_m3=concrete_density_tf_m3,
    surcharge_equivalent_height_m=surcharge_height,
    safe_bearing_capacity_tf_m2=safe_bearing_capacity,
    subgrade_reaction_modulus_tf_m3=frame_k,
    steel_modulus_source_value=steel_modulus_reference,
    concrete_modulus_source_value=concrete_modulus_reference,
)

# All five geometry controls above are editable. Do not run the single-cell
# structural solver, ULS/SLS, BOQ or drawings on an unsupported multi-cell model.
if not inputs.supports_single_cell_model:
    pass  # removed Streamlit reminder banner
    _p1, _p2, _p3 = st.columns(3)
    _p1.metric("Cells", f"{inputs.number_of_cells}")
    _p2.metric("Reference total width", f"{inputs.total_width_m:.3f} m")
    _p3.metric("C/C height", f"{inputs.centreline_height_m:.4f} m")
    st.stop()

# Prepare the Stage 2 and 3 inputs ONCE, and send the same parameters through
# src/calculations.py. This ensures the UI, JSON and CSV all agree.
plot_earth_inputs = EarthPressureInputs(
    k0=k0, backfill_density_t_m3=soil_density,
    surcharge_equivalent_height_m=surcharge_height,
    earth_cushion_m=fill,
)
plot_braking_inputs = BrakingInputs(
    length_m=length, class_70rw_force_tf=force_70rw,
    class_40t_force_tf=force_40t, class_a_force_tf=force_a,
    assumed_lever_arm_m=lever_arm,
)

def parse_csv_floats(value: str) -> tuple[float,...]:
    return tuple(float(x.strip()) for x in value.split(",") if x.strip())

try:
    vehicle_inputs = VehicleLoadingInputs(
        wheel_loads_tf=parse_csv_floats(wheel_csv),
        axle_spacings_m=parse_csv_floats(spacing_csv),
        lead_axle_position_m=lead_axle,
        tyre_transverse_width_m=tyre_width, wearing_coat_m=wearing,
        fill_spread_each_side_per_m=spread_slope,
        avail_edge_width_m=available_edge, avail_centre_width_m=available_centre,
        impact_override=manual_impact if override_impact else None,
        case_name=case_names[vehicle_code],
        loading_type=vehicle_code,
        sv_gap1_m=sv_gap1,
        sv_gap2_m=sv_gap2,
    )
    combo_inputs = CombinationInputs(
        name=combo_name, concrete_dead_factor=f_dead,
        soil_factor=f_soil, surcharge_factor=f_surcharge,
        cushion_factor=f_cushion, vehicle_factor=f_vehicle,
        braking_factor=f_braking,
    )
    frame_options = FrameOptions(
        concrete_elastic_modulus_gpa=frame_e,
        foundation_modulus_tf_m3=frame_k,
        mesh_divisions_per_member=int(frame_mesh),
        compression_only_springs=frame_contact,
        braking_case='Class 40T + A' if vehicle_code == '40t' else frame_braking_case,
        braking_direction=1 if braking_direction.startswith("Right") else -1,
    )
    result = calculate_preview(
        inputs, plot_earth_inputs, plot_braking_inputs,
        vehicle_inputs, combo_inputs,
        structural_records=None,  # External STAAD/CSV imports intentionally disabled.
        frame_options=frame_options,
        run_frame=enable_frame and vehicle_code in ('70rw', '40t', 'custom'),
    )
except (ValueError, TypeError) as exc:
    st.error(f"Invalid input: {exc}")
    pass  # removed Streamlit reminder banner
    st.stop()

if enable_frame and vehicle_code in ('70rt', 'sv385'):
    pass  # removed Streamlit reminder banner

g = result["geometry"]
loads = result["preliminary_self_weight"]
earth_results = result["earth_pressure"]
braking_results = result["braking_forces"]
vehicle_results = result["vehicle_axle_loading"]
combo_results = result["load_combinations"]
frame_results = result.get("frame_solver")
# Compatibility with older src/loads.py versions that omit this breakdown key.
# This is the haunch portion of total self-weight, not an additional load.
haunch_self_weight_kn = loads.get(
    "haunch_self_weight_kn",
    g["haunch_volume_m3"] * inputs.concrete_unit_weight_kn_m3,
)

def figure_to_png(figure):
    with io.BytesIO() as buffer:
        figure.savefig(buffer, format="png", dpi=170,
                       bbox_inches="tight", facecolor="white")
        return buffer.getvalue()

try:
    fig = draw_culvert(inputs)
    png_bytes = figure_to_png(fig)
    plt.close(fig)
except Exception as exc:
    png_bytes = None
    st.error(f"Geometry drawing generation failed: {exc}")

try:
    load_fig = draw_load_schematic(
        inputs, earth_inputs=plot_earth_inputs,
        braking_inputs=plot_braking_inputs,
        braking_case=braking_case_for_drawing,
    )
    load_png_bytes = figure_to_png(load_fig)
    plt.close(load_fig)
except Exception as exc:
    load_png_bytes = None
    st.error(f"Load schematic generation failed: {exc}")

try:
    vehicle_fig = draw_vehicle_loading(inputs, vehicle_results, combo_results)
    vehicle_png_bytes = figure_to_png(vehicle_fig)
    plt.close(vehicle_fig)
except Exception as exc:
    vehicle_png_bytes = None
    st.error(f"Vehicle axle schematic failed: {exc}")

frame_png_bytes = None
if frame_results:
    try:
        fem_fig = draw_frame_solver_results(inputs, frame_results)
        frame_png_bytes = figure_to_png(fem_fig)
        plt.close(fem_fig)
    except Exception as exc:
        st.error(f"Frame result plot generation failed: {exc}")

st.subheader("Live design summary")
m1, m2, m3, m4 = st.columns(4)
m1.metric("External width", f"{g['external_width_m']:.3f} m")
m2.metric("External height", f"{g['external_height_m']:.3f} m")
m3.metric("Concrete volume", f"{g['concrete_volume_m3']:.3f} m³")
m4.metric("Self-weight (unfactored)", f"{loads['concrete_self_weight_kn']:,.2f} kN")

tab_drawing, tab_calcs, tab_earth, tab_traffic, tab_vehicle, tab_combo, tab_solver, tab_bbs, tab_boq, tab_rebar, tab_download = st.tabs([
    "📐 Drawing", "🧮 Calculations", "🌍 Earth pressure", "🚛 Braking forces",
    "🚚 Vehicle axles & dispersion", "🧾 Factor sets", "🧱 In-app frame solver",
    "🪛 BBS steel schedule", "📦 BOQ quantities", "📐 Reinforcement drawings", "Download"
])

with tab_drawing:
    st.subheader("Culvert drawings — geometry and load diagrams")
    st.caption("Two separate, automatically updated schematics. PNG downloads preserve all dimensions and labels.")
    geom_tab, load_tab, axle_tab, fem_tab, gad_tab, details_tab = st.tabs([
        "📐 Geometry & dimensions", "🌍 Earth pressure & braking", "🚚 Vehicle axle reference", "🧱 Solved frame", "📄 GAD Sheet 1", "📄 Detailed Sections Sheet 2"
    ])
    with geom_tab:
        st.markdown("**Dimensioned cross-section**")
        if png_bytes is not None:
            st.image(png_bytes, use_container_width=True,
                     caption="Clear/external dimensions, slab thicknesses, and optional corner haunches")
            st.download_button("Download geometry drawing (PNG)", data=png_bytes,
                               file_name="culvert_dimensioned_section.png", mime="image/png",
                               key="geometry_png_download")
        else:
            st.error("Geometry drawing could not be generated. See the error message above.")
        pass  # removed Streamlit reminder banner
        st.caption("Dimensions are schematic; reinforcement, haunch-area reconciliation and construction details remain unverified.")
    with load_tab:
        st.markdown("**Stage 2–3: earth-pressure and braking-reference diagram**")
        if load_png_bytes is not None:
            st.image(load_png_bytes, use_container_width=True,
                     caption="Orange: depth-dependent soil pressure · Blue: uniform surcharge · Braking reference shown separately")
            st.download_button("Download load reference drawing (PNG)", data=load_png_bytes,
                               file_name="culvert_earth_pressure_braking.png", mime="image/png",
                               key="loads_png_download")
        else:
            st.error("Load diagram could not be generated. See the error message above.")
        pass  # removed Streamlit reminder banner

    with axle_tab:
        st.markdown("**Stage 3: wheel loads with impact and spreadsheet effective-width dispersion**")
        if vehicle_png_bytes:
            st.image(vehicle_png_bytes, use_container_width=True)
            st.download_button("Download vehicle-loading schematic PNG",data=vehicle_png_bytes,
                               file_name="culvert_vehicle_axle_reference.png",mime="image/png",
                               key="vehicle_diagram_download")
        pass  # removed Streamlit reminder banner

    with fem_tab:
        st.markdown("**Stage 4B: independent Python frame model and *member-end* result magnitudes**")
        if frame_png_bytes:
            st.image(frame_png_bytes, use_container_width=True,
                     caption="Finite-element model and amplified displacement; NOT a verified STAAD drawing")
            st.download_button("Download solved-frame PNG", frame_png_bytes,
                               file_name="culvert_frame_solver.png", mime="image/png", key="fem_draw_png")
        else:
            pass  # removed Streamlit reminder banner
        pass  # removed Streamlit reminder banner

    with gad_tab:
        st.subheader("General Arrangement Drawing — Sheet 1")
        st.caption("Rebuilt from the layout of your original Sheet 1: Section A-A, plan, key plan, notes, design data and A2 title block. "
                   "The box geometry is dynamic; wing walls, site levels, aprons and other site geometry remain reference values unless edited.")
        pass  # removed Streamlit reminder banner
        ca,cb,cc=st.columns([1,1,1])
        chain=ca.text_input("Drawing chainage",value="36+925",key="gad_chainage")
        apron_l=cb.number_input("D/S apron length (m)",value=6.0,min_value=0.1,step=0.5,key="gad_apron_left")
        apron_r=cc.number_input("U/S apron length (m)",value=3.0,min_value=0.1,step=0.5,key="gad_apron_right")
        with st.expander("Site reference dimensions and levels — confirm with your sir before changing"):
            a1,a2,a3,a4=st.columns(4)
            wing_l=a1.number_input("Wing-wall I length (m)",value=4.924,min_value=.1,step=.1,key="gad_wing1")
            wing_r=a2.number_input("Wing-wall II length (m)",value=4.900,min_value=.1,step=.1,key="gad_wing2")
            frl1=a3.number_input("FRL1 (m)",value=32.214,step=.01,key="gad_frl1")
            frl2=a4.number_input("FRL2 (m)",value=32.351,step=.01,key="gad_frl2")
            b1,b2,b3,b4=st.columns(4)
            frl3=b1.number_input("FRL3 (m)",value=32.214,step=.01,key="gad_frl3")
            gl=b2.number_input("Ground level (m)",value=29.219,step=.01,key="gad_gl")
            il1=b3.number_input("IL1 (m)",value=28.790,step=.01,key="gad_il1")
            il2=b4.number_input("IL2 (m)",value=28.802,step=.01,key="gad_il2")
        try:
            gad_inputs = GADInputs(chainage=chain, left_apron_m=apron_l,
                                   right_apron_m=apron_r,
                                   wingwall_left_length_m=wing_l,
                                   wingwall_right_length_m=wing_r,
                                   frl1_m=frl1,frl2_m=frl2,frl3_m=frl3,
                                   ground_level_m=gl,
                                   invert_level_left_m=il1,
                                   invert_level_right_m=il2)
            gad_pdf=make_sheet1_pdf(inputs,gad_inputs)
            gad_png=sheet1_preview_png(inputs,gad_inputs,dpi=115)
            st.image(gad_png,use_container_width=True)
            d1,d2=st.columns(2)
            with d1:
                st.download_button("Download Sheet 1 PDF",gad_pdf,file_name="GAD_Sheet1_Review.pdf",
                                   mime="application/pdf",key="gad_sheet1_pdf")
            with d2:
                st.download_button("Download Sheet 1 PNG",gad_png,file_name="GAD_Sheet1_Review.png",
                                   mime="image/png",key="gad_sheet1_png")
            pass  # removed Streamlit reminder banner
        except Exception as error:
            st.error(f"GAD Sheet 1 generation failed: {error}")


    with details_tab:
        st.subheader("General Arrangement - Sheet 2: Detailed Sections")
        st.caption("Reconstructed from the second page of the original General Arrangement Drawing: "
                   "Section B-B, Section C-C, Curtain Walls Type I/II, Shear Key X, and the U-type wing wall reference.")
        pass  # removed Streamlit reminder banner
        ds1,ds2,ds3=st.columns(3)
        sheet2_chain=ds1.text_input("Sheet 2 chainage",value="36+925",key="sheet2_chainage")
        sheet2_pcc=ds2.number_input("PCC bedding thickness (mm)",min_value=25,max_value=200,
                                   value=75,step=5,key="sheet2_pcc")
        sheet2_slope=ds3.number_input("Reference embankment slope (H:1V)",min_value=1.0,
                                     max_value=4.0,value=2.0,step=.25,key="sheet2_slope")
        with st.expander("Other reference details (verify against approved drawing)"):
            d1,d2,d3=st.columns(3)
            geo_gsm=d1.number_input("Non-woven geotextile (GSM)",value=150,min_value=50,max_value=500,
                                    step=25,key="sheet2_geotextile")
            key_gap=d2.number_input("Shear-key interface gap (mm)",min_value=5,max_value=80,value=20,
                                     step=5,key="sheet2_gap")
            key_toe=d3.number_input("Shear-key toe width (mm)",min_value=100,max_value=800,value=300,
                                     step=25,key="sheet2_toe")
        try:
            detailed=Sheet2Inputs(chainage=sheet2_chain, pcc_bedding_mm=int(sheet2_pcc),
                                  earth_fill_slope_h_to_v=float(sheet2_slope),
                                  geo_textile_gsm=int(geo_gsm), shear_key_gap_mm=int(key_gap),
                                  shear_key_toe_mm=int(key_toe))
            d2_pdf=make_sheet2_pdf(inputs,detailed)
            d2_png=sheet2_preview_png(inputs,detailed,dpi=115)
            st.image(d2_png,use_container_width=True)
            f1,f2=st.columns(2)
            with f1:
                st.download_button("Download Sheet 2 PDF",d2_pdf,"GAD_Sheet2_Review.pdf",
                                   "application/pdf",key="sheet2_pdf")
            with f2:
                st.download_button("Download Sheet 2 PNG",d2_png,"GAD_Sheet2_Review.png",
                                   "image/png",key="sheet2_png")
            pass  # removed Streamlit reminder banner
        except Exception as error:
            st.error(f"Detailed Section Sheet 2 generation failed: {error}")

def draw_surcharge_case_diagrams(inputs: CulvertInputs, pressures: dict):
    """Combined earth-pressure and live-load surcharge schematics for all three cases."""
    from matplotlib.patches import Patch

    cases = pressures['surcharge_cases']
    total_width = inputs.clear_width_m + 2.0 * inputs.wall_thickness_m
    total_height = (inputs.clear_height_m + inputs.top_slab_thickness_m
                    + inputs.bottom_slab_thickness_m)
    if total_width <= 0 or total_height <= 0:
        raise ValueError("Culvert dimensions must be positive.")
    # Normalized cross-section; current wall/slab/haunch proportions.
    wall = inputs.wall_thickness_m / total_width
    top = inputs.top_slab_thickness_m / total_height
    bottom = inputs.bottom_slab_thickness_m / total_height
    hx = inputs.haunch_width_m / total_width if inputs.haunch_count else 0.0
    hy = inputs.haunch_height_m / total_height if inputs.haunch_count else 0.0
    inner_top, inner_bottom = 1.0 - top, bottom

    # Match the existing reference calculation datum (top face H = 0).
    # Soil weight appears on both walls; q_s is separate, selected per case.
    # Earth cushion and other loads are kept separate as in the original table.
    earth_bottom = max(0.0, float(pressures['pressure_gradient_tf_m3']) * total_height)
    max_surcharge = max(float(pressures['surcharge_pressure_tf_m2']), 0.0)
    pressure_scale = 0.58 / max(earth_bottom + max_surcharge, 1e-9)
    fig, axes = plt.subplots(1, 3, figsize=(12.0, 3.35), facecolor='white')
    for ax, case in zip(axes, cases):
        ax.set_facecolor('white')
        ax.plot([0,1,1,0,0], [0,0,1,1,0], color='black', lw=1.4)
        opening = [
            (wall+hx,inner_bottom), (1-wall-hx,inner_bottom),
            (1-wall,inner_bottom+hy), (1-wall,inner_top-hy),
            (1-wall-hx,inner_top), (wall+hx,inner_top),
            (wall,inner_top-hy), (wall,inner_bottom+hy), (wall+hx,inner_bottom),
        ]
        ax.plot(*zip(*opening), color='black', lw=1.1)
        left, right = float(case['Left Wall (t/m²)']), float(case['Right Wall (t/m²)'])
        for xwall, sign, pressure in [(0.0,-1.0,left),(1.0,1.0,right)]:
            # Uniform rectangular surcharge is adjacent to the wall; the
            # triangular earth-pressure wedge is outside it (on BOTH walls).
            boundary = xwall + sign * pressure * pressure_scale
            tip = boundary + sign * earth_bottom * pressure_scale
            if earth_bottom > 0:
                ax.fill([boundary, tip, boundary], [1,0,0],
                        facecolor='white', edgecolor='#333333', linewidth=.8, zorder=1)
            if pressure > 0:
                ax.fill_betweenx([0,1], xwall, boundary, color='#d3d3d3', zorder=1)
                ax.plot([xwall,boundary,boundary,xwall], [0,0,1,1], color='black', lw=.75, zorder=2)
            for y in [.10,.26,.42,.58,.74,.90]:
                earth_outer = boundary + sign * earth_bottom * (1-y) * pressure_scale
                if abs(earth_outer-boundary) > .015:
                    ax.annotate('', xy=(boundary,y), xytext=(earth_outer,y),
                                arrowprops=dict(arrowstyle='->', lw=.75, color='black',
                                                shrinkA=0, shrinkB=0, mutation_scale=7), zorder=3)
                if abs(boundary-xwall) > .015:
                    ax.annotate('', xy=(xwall,y), xytext=(boundary,y),
                                arrowprops=dict(arrowstyle='->', lw=.75, color='black',
                                                shrinkA=0, shrinkB=0, mutation_scale=7), zorder=3)
        ax.set_title(f"{case['Load Case']} surcharge", fontsize=10.5, fontweight='bold', pad=7)
        ax.text(.5,-.10,f"LL surcharge: L {left:.4g} | R {right:.4g} t/m²",
                ha='center', va='top', fontsize=8.8, color='black')
        ax.set_xlim(-.63,1.63); ax.set_ylim(-.22,1.07)
        ax.set_aspect('equal'); ax.axis('off')
    fig.legend(handles=[
        Patch(facecolor='white',edgecolor='#333333',label='Earth pressure (both walls)'),
        Patch(facecolor='#d3d3d3',edgecolor='#333333',label='Live load surcharge'),
    ], loc='lower center', ncol=2, frameon=False, fontsize=9)
    fig.tight_layout(rect=[0,.095,1,1], pad=.5, w_pad=.7)
    return fig


def draw_earth_pressure_design_note(inputs: CulvertInputs, pressures: dict):
    """Draw a labelled earth-pressure cross-section inspired by the source note.

    Illustration only: arrows show schematic pressures rather than verified
    structural load application positions or directions.
    """
    fig, ax = plt.subplots(figsize=(11.5, 6.8), facecolor='white')
    ax.set_facecolor('white')
    top = inputs.top_slab_thickness_m
    bottom = inputs.bottom_slab_thickness_m
    clear_h = inputs.clear_height_m
    wall = inputs.wall_thickness_m
    total_h = top + clear_h + bottom
    h = inputs.haunch_height_m if inputs.haunch_count else 0.0
    b = inputs.haunch_width_m if inputs.haunch_count else 0.0

    # Keep geometric thicknesses and the schematic clear part visible at any
    # reasonable input dimensions, without altering the actual calculations.
    d = max(total_h, 1.0)
    projection = max(0.8, 0.18 * d)
    x_wall = 0.0
    x_inside = wall
    box_w = max(projection, 2.5 * wall)
    x_right = x_inside + box_w

    # Box perimeter (top and bottom slabs, side wall), black as in source.
    ax.plot([x_wall, x_right], [0, 0], color='#171717', lw=2.0)
    ax.plot([x_wall, x_wall], [0, total_h], color='#171717', lw=2.0)
    ax.plot([x_wall, x_right], [total_h, total_h], color='#171717', lw=2.0)
    ax.plot([x_inside, x_inside], [top + h, top + clear_h - h], color='#171717', lw=2.0)
    ax.plot([x_inside + b, x_right], [top, top], color='#171717', lw=2.0)
    ax.plot([x_inside + b, x_inside], [top, top + h], color='#171717', lw=2.0)
    ax.plot([x_inside, x_inside + b], [top + clear_h - h, top + clear_h], color='#171717', lw=2.0)
    ax.plot([x_inside + b, x_right], [top + clear_h, top + clear_h], color='#171717', lw=2.0)
    ax.plot([x_inside, x_inside], [top, top + h], color='#171717', lw=0.9, ls=':')
    ax.plot([x_inside, x_inside], [top + clear_h - h, top + clear_h], color='#171717', lw=0.9, ls=':')

    # Soil pressure: triangular arrow lengths scale with the current soil
    # pressure magnitude. All loads are schematic (not a member load map).
    gradient = pressures['pressure_gradient_tf_m3']
    maximum_pressure = gradient * pressures['max_depth_m']
    wedge_width = min(2.45, 1.9 * maximum_pressure / 3.3875) if maximum_pressure > 0 else 0.0
    if wedge_width > 0:
        ax.plot([x_wall, -wedge_width], [0, total_h], color='#7d7d7d', lw=1.3)
        ax.plot([-wedge_width, x_wall], [total_h, total_h], color='#7d7d7d', lw=1.3)
        ax.plot([x_wall, x_wall], [0, total_h], color='#777', lw=0.7)
        for idx in range(1, 18):
            yy = total_h * idx / 18.0
            xx = -wedge_width * yy / total_h
            if abs(xx) > 0.08:
                ax.annotate('', xy=(x_wall - 0.03, yy), xytext=(xx, yy),
                            arrowprops=dict(arrowstyle='-|>', color='#8a8a8a', lw=0.65, mutation_scale=7))

    # Equivalent surcharge is a separate, uniform pressure (if positive).
    surcharge_x = -0.48
    if pressures['surcharge_pressure_tf_m2'] > 0:
        ax.plot([surcharge_x, surcharge_x], [0, total_h], color='#444', lw=0.9)
        for yy in [total_h * j / 12.0 for j in range(1,12)]:
            ax.annotate('', xy=(x_wall - 0.08, yy), xytext=(surcharge_x, yy),
                        arrowprops=dict(arrowstyle='-|>', color='#373737', lw=0.85, mutation_scale=6))
    ax.annotate(f"Surcharge ({pressures['surcharge_equivalent_height_m']:.2f} m)",
                xy=(surcharge_x + 0.08, 0), xytext=(-2.15, -0.43),
                arrowprops=dict(arrowstyle='->', color='#333', lw=0.9),
                ha='center', va='center', color='#333', fontsize=9)
    ax.annotate('Earth Pressure', xy=(-wedge_width * 0.5, total_h * 0.53),
                xytext=(-2.65, total_h * 0.35),
                arrowprops=dict(arrowstyle='->', lw=0.9, color='#333'),
                ha='center', va='center', fontsize=9, color='#333')

    # Reference levels and label callouts at right.
    xpos = x_right + 0.06
    label_x = x_right + 0.85
    entries = pressures['rows']
    minimum_spread = max(total_h * .085, 0.18)
    text_ys = []
    for row in entries:
        y = row['H (m)']
        if text_ys and y - text_ys[-1] < minimum_spread:
            y = text_ys[-1] + minimum_spread
        text_ys.append(y)
    for row, y_label in zip(entries, text_ys):
        y_actual = row['H (m)']
        ax.plot([xpos, label_x - 0.17], [y_actual, y_label],
                color='#777', lw=0.8, ls=(0, (3, 2)))
        ax.text(label_x, y_label, row['Earth Pressure at'], va='center',
                ha='left', fontsize=8.2, color='#333')
    ax.text(x_inside + 0.05, total_h * 0.51, 'C/L', color='#444', fontsize=8)
    ax.text(x_inside + 0.2, top/2, 'C/L', color='#444', fontsize=7.5)
    ax.text(x_inside + 0.2, top + clear_h + bottom/2, 'C/L', color='#444', fontsize=7.5)

    max_label = max(text_ys, default=total_h)
    ax.set_xlim(-3.1, label_x + 2.55)
    ax.set_ylim(max(max_label, total_h) + 0.4, -0.7)
    ax.axis('off')
    ax.set_title('Earth Pressure Diagram', y=-0.055, fontsize=12, weight='bold', color='#222')
    fig.tight_layout()
    return fig



def draw_temperature_gradient_diagram(temperature_result: dict):
    """Live Python sketch of thermal-rise/fall profile and force regions.

    This is an explanatory redraw of the source's slab cross section,
    not a STAAD member-load application drawing.
    """
    mode = temperature_result['mode']
    r = {entry['Zone']: entry for entry in temperature_result['rows']}
    h = temperature_result['slab_thickness_m']
    fig, ax = plt.subplots(figsize=(10.2, 4.6))
    fig.patch.set_facecolor('white')
    ax.set_facecolor('white')
    def thick(zone): return r[zone]['t (m)']
    def tval(zone): return r[zone]['ΔT (°C)']

    if mode == 'rise':
        tupper = max(thick('F1'), thick('F2'))
        # Positive profile, with superposed rectangular and triangular bands.
        profile = [(0, tval('F1') + tval('F2')),
                   (tupper, tval('F3')),
                   (tupper + thick('F3'), 0),
                   (h - thick('F4'), 0), (h, tval('F4'))]
        sign = 1.0
        title = 'Temperature Rise — Gradient Diagram'
        max_temp = max(1.0, tval('F1') + tval('F2'))
        zones = [('F2', thick('F2')*0.22), ('F1', thick('F1')*0.73),
                 ('F3', tupper + thick('F3')*.45),
                 ('F4', h-thick('F4')*.48)]
    else:
        tupper = max(thick('F1'), thick('F2'))
        tbottom = max(thick('F4'), thick('F5'))
        profile = [(0, tval('F1')+tval('F2')),
                   (tupper, tval('F3')),
                   (tupper + thick('F3'), 0),
                   (h-tbottom-thick('F6'), 0),
                   (h-tbottom, tval('F5')),
                   (h, tval('F4')+tval('F5'))]
        sign = -1.0
        title = 'Temperature Fall — Gradient Diagram'
        max_temp = max(1.0, tval('F1')+tval('F2'), tval('F4')+tval('F5'))
        zones = [('F2', thick('F2')*.22), ('F1', thick('F1')*.73),
                 ('F3', tupper + thick('F3')*.42),
                 ('F6', h-tbottom-thick('F6')*.56),
                 ('F4', h-thick('F4')*.22), ('F5', h-thick('F5')*.73)]

    scale = 3.4 / max_temp
    depths, profile_temperatures = zip(*profile)
    x = [sign * d * scale for d in profile_temperatures]
    ax.plot(x, depths, lw=2.1, color='#182b45', zorder=5)
    ax.plot([0, 0], [0, h], lw=2.0, color='#101010')
    ax.plot([-4.4, 4.4], [h, h], lw=0.75, color='#444')
    ax.hlines([0], -0.35, 0.35, lw=1.0, colors='#333')

    for row in temperature_result['rows']:
        y = row['Acting at (m)'] if row['Face']=='Top' else h-row['Acting at (m)']
        ax.plot([0, sign*0.28], [y,y], ls=':', lw=.8, color='#999')
    for name, y in zones:
        # Arrow direction matches warm (+) or cool (-) side of reference sketch.
        arrow_start = 0.12*sign
        arrow_end = 0.83*sign
        ax.annotate('', xy=(arrow_end, y), xytext=(arrow_start, y),
                    arrowprops=dict(arrowstyle='->', lw=1.1, color='#b44c29'), zorder=8)
        ax.text(arrow_end + sign*.16, y, name, fontsize=9.5,
                ha='left' if sign > 0 else 'right', va='center', weight='bold', color='#b44c29')

    ydim = [-.007, h+.008]
    # Dimension markers use actual thicknesses, scaling with the input slab h.
    offset_x = 3.95 if sign > 0 else -3.95
    ax.annotate('', xy=(offset_x, ydim[0]), xytext=(offset_x, ydim[1]),
                arrowprops=dict(arrowstyle='<->', color='#555', lw=.8))
    ax.text(offset_x + sign*.11, h/2, f'h = {h:.3f} m', rotation=90,
            ha='center', va='center', color='#444', fontsize=8.6)
    ax.text(0.1, -.022, 'Top face', fontsize=9.2, color='#444')
    ax.text(0.1, h+.024, 'Bottom face', fontsize=9.2, color='#444')
    label_x = sign*3.0
    label_ha = 'left' if sign > 0 else 'right'
    ax.text(label_x, -.022,
            f"Top ΔT = {sum(tval(z) for z in ['F1','F2']):.2f} °C",
            fontsize=9, ha=label_ha, color='#182b45')
    for name in (['F3','F4'] if mode=='rise' else ['F3','F4','F6']):
        row = r[name]
        y = row['Acting at (m)'] if row['Face']=='Top' else h-row['Acting at (m)']
        ax.text(sign*2.4, y, f"{name}: {row['ΔT (°C)']:g} °C",
                ha=label_ha, va='center', fontsize=8.2, color='#222')
    ax.text(0, h+.066, 'Slab centreline at h/2', fontsize=9, ha='center', color='#777')
    ax.hlines(h/2, -0.6, 0.6, ls=':', lw=.8, colors='#888')
    ax.set_xlim(-4.75, 4.75)
    ax.set_ylim(h+.09, -.065)
    ax.set_title(title, fontsize=13, weight='bold', pad=11)
    ax.axis('off')
    fig.tight_layout()
    return fig


_report_messages = []
_report_temp_images = {}
_report_earth_png = None

def _report_notice(renderer, message, *args, **kwargs):
    _report_messages.append(str(message))
    return renderer(message, *args, **kwargs)

with tab_calcs:
    st.subheader("Calculations")
    # Future calculation sub-sections can be added to this list.
    geometry_quantity_tab, dead_load_tab, spring_constant_tab, earth_pressure_calc_tab, braking_force_calc_tab, temperature_calc_tab, design_moment_calc_tab, cb_loading_calc_tab, flexural_reinforcement_calc_tab, design_constants_calc_tab, uls_flexural_strength_calc_tab, distribution_reinforcement_calc_tab, uls_shear_strength_calc_tab, sls_calc_tab = st.tabs([
        "Geometry & Quantity", "Dead Load and SIDL", "Spring Constant", "Earth Pressure", "Braking Force", "Temperature", "Design moment due to different load combination", "CB Loading Dispersion", "Flexural R/F detail of RCC Box", "Design Constants", "ULS Flexural Strength Check", "Distribution Reinforcement", "ULS Shear Strength Check", "SLS Checks"
    ])
    with geometry_quantity_tab:
        st.subheader("Geometry and quantity calculations")
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**External dimensions**")
            st.latex(r"W_{ext}=W_{clear}+2t_{wall}")
            st.write(f"{width:.3f} + 2 × {wall:.3f} = **{g['external_width_m']:.3f} m**")
            st.latex(r"H_{ext}=H_{clear}+t_{top}+t_{bottom}")
            st.write(f"{height:.3f} + {top:.3f} + {bottom:.3f} = **{g['external_height_m']:.3f} m**")
            st.markdown("**Concrete volume**")
            st.latex(r"V_{box}=(W_{ext}H_{ext}-W_{clear}H_{clear})L")
            st.write(f"Rectangular box volume: **{g['box_volume_without_haunches_m3']:.3f} m³**")
            st.latex(r"V_{haunch}=n\left(\frac{a b}{2}\right)L")
            st.write(f"Haunch volume: **{g['haunch_volume_m3']:.3f} m³**")
            st.write(f"Total concrete volume: **{g['concrete_volume_m3']:.3f} m³**")
        with c2:
            st.markdown("**Concrete volume breakdown**")
            rows = [
                {"Component": "Top slab", "Volume (m³)": g["top_slab_volume_m3"]},
                {"Component": "Bottom slab", "Volume (m³)": g["bottom_slab_volume_m3"]},
                {"Component": "Side walls", "Volume (m³)": g["walls_volume_m3"]},
                {"Component": "Internal haunches", "Volume (m³)": g["haunch_volume_m3"]},
            ]
            st.dataframe(rows, use_container_width=True, hide_index=True)
            st.markdown("**Preliminary self-weight**")
            st.latex(r"W_{concrete}=V_{concrete}\gamma_{concrete}")
            st.write(f"{g['concrete_volume_m3']:.3f} × {gamma:.2f} = **{loads['concrete_self_weight_kn']:,.2f} kN**")
            st.write(f"Haunch contribution (already included): **{haunch_self_weight_kn:,.2f} kN**")
            _report_messages.append(str("Self-weight is for the full specified length, not per metre. No load factors are applied."))


    with dead_load_tab:
        st.subheader("Dead Load and SIDL")
        _report_messages.append(str("Dead Load of Box — dimensions and densities are recomputed from the existing Design Inputs. Reference-only assumptions are retained where not defined by those inputs."))

        # Automatically populate the existing 9-row, 8-column schedule from
        # the ORIGINAL sidebar Design Inputs; no additional design fields.
        # This retains the same member order, column order and reference
        # assumptions as the current app. The calculation output below is
        # recomputed on every Streamlit rerun.
        base_rows = default_dead_load_sidl_rows(inputs)
        editor_rows = [
            {**r, 'Area (m²)': r['Area (m²)'] if r['Area (m²)'] is not None else 0.0}
            for r in base_rows
        ]
        st.dataframe(
            editor_rows, hide_index=True, use_container_width=True, height=390,
            column_config={
                'Member': st.column_config.TextColumn('Member', width='medium'),
                'Nos': st.column_config.NumberColumn('Nos', format='%d'),
                'Length (m)': st.column_config.NumberColumn('Length (m)', format='%.3f'),
                'Breadth (m)': st.column_config.NumberColumn('Breadth (m)', format='%.3f'),
                'Height (m)': st.column_config.NumberColumn('Height (m)', format='%.3f'),
                'Density (t/m³)': st.column_config.NumberColumn('Density (t/m³)', format='%.3f'),
                'Method': st.column_config.TextColumn('Method'),
                'Area (m²)': st.column_config.NumberColumn('Area (m²)', format='%.3f'),
            },
        )
        edited_rows = base_rows

        # Calibrated *reference-case* live-load bearing-pressure estimate.
        # The source design supplies 0.50 tf/m², but does not supply an
        # independently validated LL reaction-to-bearing-pressure procedure.
        # Convert that datum to an equivalent live-load resultant over the
        # original footprint, then scale it with the selected axle-load total
        # and divide by the *current* base area. This is NOT a design-code
        # bearing-pressure or moving-vehicle FEM reaction envelope.
        ll_base_pressure = calculate_reference_scaled_ll_base_pressure(
            inputs, vehicle_inputs,
        )
        base_area_edit = None  # Always recomputed from the current geometry.
        _report_messages.append(str('LL base pressure: reference-calibrated estimate from the current '
            'vehicle axle-load total and base slab area. The original 1×3×3, '
            '12 m, Class 70R(W) case yields 0.500 t/m². This is not a '
            'validated traffic bearing-pressure envelope.'))
        try:
            dead_load = calculate_dead_load_sidl(
                inputs, edited_rows,
                live_load_base_pressure_tf_m2=ll_base_pressure,
                base_area_m2=base_area_edit,
            )
            st.markdown('**Calculated member weights**')
            weights = [
                {'Sl. No.': i, 'Member': row['Member'],
                 'Section area used (m²)': round(row['Section area used (m²)'], 4),
                 'Weight (t)': round(row['Weight (t)'], 4)}
                for i, row in enumerate(dead_load['rows'], start=1)
            ]
            st.dataframe(weights, hide_index=True, use_container_width=True)
            st.markdown('**Base pressure summary**')
            summary_rows = [
                {'Calculation': 'Total weight on structure', 'Value': dead_load['total_weight_tf'], 'Unit': 't'},
                {'Calculation': 'Area of base slab', 'Value': dead_load['base_slab_area_m2'], 'Unit': 'm²'},
                {'Calculation': 'DL Base Pressure', 'Value': dead_load['dead_load_base_pressure_tf_m2'], 'Unit': 't/m²'},
                {'Calculation': 'LL Base Pressure', 'Value': dead_load['live_load_base_pressure_tf_m2'], 'Unit': 't/m²'},
                {'Calculation': 'Total Base Pressure', 'Value': dead_load['total_base_pressure_tf_m2'], 'Unit': 't/m²'},
                {'Calculation': 'Safe Bearing Capacity', 'Value': dead_load['safe_bearing_capacity_tf_m2'], 'Unit': 't/m²'},
            ]
            st.dataframe(
                [{**r, 'Value': round(r['Value'], 3)} for r in summary_rows],
                hide_index=True, use_container_width=True,
            )
            if dead_load['base_pressure_within_capacity']:
                _report_messages.append(str('**Reference comparison:** Total base pressure is below the entered safe bearing capacity.'))
            else:
                _report_notice(st.error, 'Total base pressure exceeds the entered safe bearing capacity.')
            _report_messages.append(str('Reference discrepancy: the Crash Barrier and Haunch rows use the reference Area (m²) '
                       'column. Changing their displayed breadth/height alone will not change their weights.'))
        except (ValueError, TypeError) as exc:
            _report_notice(st.error, f'Cannot calculate Dead Load and SIDL: {exc}')


    with spring_constant_tab:
        st.subheader('Spring Constant')
        st.markdown("**Modulus of subgrade reaction for granular soils, ηₕ (lateral pile reference)**")
        st.caption("IS 2911 (Part 1/Sec 1):2010, Annex C, Table 3, Clause C-2.1. "
                   "Dry and submerged ranges are in × 10³ kN/m³.")
        spring_soil_rows = _spring_soil_reference_rows()
        st.dataframe(spring_soil_rows, hide_index=True, use_container_width=True)

        with st.expander("Soil reference lookup", expanded=False):
            _soil_col, _water_col, _n_col = st.columns(3)
            with _soil_col:
                _spring_soil = st.selectbox("Soil type", list(_SPRING_SOIL_RANGES), index=2, key="spring_reference_soil")
            with _water_col:
                _spring_water = st.selectbox("Soil condition", ["Dry", "Submerged"], key="spring_reference_condition")
            _, _n_bounds, _soil_ranges = _SPRING_SOIL_RANGES[_spring_soil]
            _eta_low, _eta_high = _soil_ranges[_spring_water]
            _spring_n = None
            _spring_manual = None
            with _n_col:
                if _n_bounds is not None:
                    _n1, _n2 = _n_bounds
                    _spring_n = st.number_input("SPT N (blows/30 cm)", min_value=_n1, max_value=_n2,
                                                value=_n1, step=1.0, key="spring_n_" + _spring_soil)
                else:
                    _min_eta = 0.0 if _eta_low == 0 else _eta_low
                    _spring_manual = st.number_input(
                        "Selected ηₕ (×10³ kN/m³)", min_value=_min_eta, max_value=_eta_high,
                        value=(_eta_low + _eta_high) / 2, step=0.01, format="%.3f",
                        key="spring_eta_" + _spring_soil + "_" + _spring_water,
                        help="Enter a measured or engineer-selected value; very loose sand must be strictly below the upper limit.")
            try:
                _eta_table = _spring_reference_eta(_spring_soil, _spring_water, n=_spring_n, manual=_spring_manual)
                _eta_kn = _eta_table * 1000.0
                _eta_tf = _eta_kn / TF_TO_KN
                st.metric("Reference lateral ηₕ (tf/m³)", f"{_eta_tf:,.4f}")
            except ValueError as exc:
                st.warning(str(exc))

        st.markdown("**Calculation of spring constant (1 m longitudinal strip)**")
        _spring_figure = _spring_tributary_schematic()
        spring_schematic_png = figure_to_png(_spring_figure)
        st.pyplot(_spring_figure, use_container_width=True)
        plt.close(_spring_figure)
        _report_messages.append(str('Spring constant = current subgrade modulus × tributary width from '
                   'the active bottom-slab FEM mesh (1 m longitudinal strip).'))
        # This is the SAME centreline mesh and the SAME half-adjacent-element
        # tributary rule used by src.frame_solver.run_frame_analysis().
        # Keep the source's four-row display as a representative schedule; the
        # actual FEM applies springs to ALL bottom-slab nodes, not just these four.
        _mesh_nodes, _mesh_elements, _mesh_groups, _base_nodes, _span, _rise = _build_mesh(
            inputs, frame_options
        )
        _base_stations = [float(x) for _, x in _base_nodes]
        if len(_base_stations) < 4:
            raise ValueError('FEM bottom-slab mesh must contain at least four support nodes')
        _tributaries = [
            (0.5 * (_base_stations[i] - _base_stations[i-1]) if i else 0.0)
            + (0.5 * (_base_stations[i+1] - _base_stations[i])
               if i + 1 < len(_base_stations) else 0.0)
            for i in range(len(_base_stations))
        ]
        if any(w < 0 for w in _tributaries) or not math.isclose(
            sum(_tributaries), _span, rel_tol=1e-9, abs_tol=1e-9
        ):
            raise ValueError('Derived spring tributaries do not cover the bottom-slab centreline')
        spring_inputs = [
            {**row, 'Eff. Width (m)': _tributaries[i]}
            for i, row in enumerate(default_spring_constant_rows())
        ]
        st.dataframe(
            spring_inputs, hide_index=True, use_container_width=True,
            column_config={
                'S.No.': st.column_config.NumberColumn('S.No.', format='%d'),
                'Node No.': st.column_config.TextColumn('Node No.', width='large'),
                'Eff. Width (m)': st.column_config.NumberColumn('Eff. Width (m)', format='%.4f'),
            },
        )
        try:
            springs = calculate_spring_constants(inputs, spring_inputs)
            st.markdown('**Calculated spring constants**')
            st.dataframe(
                [{**row,
                  'Eff. Width (m)': round(row['Eff. Width (m)'], 4),
                  'Spring constant (t/m)': round(row['Spring constant (t/m)'], 2)}
                 for row in springs['rows']],
                hide_index=True, use_container_width=True,
                column_config={
                    'S.No.': st.column_config.NumberColumn('S.No.', format='%d'),
                    'Node No.': st.column_config.TextColumn('Node No.', width='large'),
                    'Eff. Width (m)': st.column_config.NumberColumn('Eff. Width (m)', format='%.4f'),
                    'Spring constant (t/m)': st.column_config.NumberColumn('Spring constant (t/m)', format='%.2f'),
                },
            )
            # Full-precision inputs are used for each substitution, and only displayed
            # values are rounded; the four-row report format is unchanged.
            spring_formula_lines = []
            for _j, _r in enumerate(springs['rows']):
                _left = _base_stations[_j] - _base_stations[_j-1] if _j else 0.0
                _right = (_base_stations[_j+1] - _base_stations[_j]
                          if _j + 1 < len(_base_stations) else 0.0)
                _no = _r['S.No.']
                spring_formula_lines.append(
                    f"b{_no} = ({_left:.6g} + {_right:.6g}) / 2 = {_r['Eff. Width (m)']:.4f} m; "
                    f"K{_no} = {springs['subgrade_reaction_modulus_tf_m3']:.6g} × "
                    f"{_r['Eff. Width (m)']:.6g} × {springs['strip_width_m']:g} = "
                    f"{_r['Spring constant (t/m)']:.2f} tf/m"
                )
            st.markdown("**Substitution for each node**")
            for _spring_line in spring_formula_lines:
                st.write(_spring_line)
            _report_messages.append(str(f"Subgrade modulus: {springs['subgrade_reaction_modulus_tf_m3']:.2f} t/m³ · "
                       'Spring constant = Modulus × Effective width × 1 m strip.'))
            _report_messages.append(str(f'Four displayed rows represent the first four bottom-slab mesh nodes; '
                       f'the FEM uses all {len(_base_nodes)} bottom-slab springs. '
                       f'Full mesh tributary width = {sum(_tributaries):.4f} m '
                       f'(centreline span {_span:.4f} m). '
                       'Changing mesh refinement may change individual row widths, '
                       'while total tributary width remains equal to the centreline span.'))
        except (ValueError, TypeError) as exc:
            _report_notice(st.error, f'Cannot calculate Spring Constant: {exc}')

    with earth_pressure_calc_tab:
        st.subheader('Earth Pressure')
        st.markdown('**Earth Pressure per meter width**')
        try:
            pressures = result['earth_pressure_reference']
            # Schematic redraws with slab, wall, haunch, and pressure inputs.
            pressure_figure = draw_earth_pressure_design_note(inputs, pressures)
            st.pyplot(pressure_figure, use_container_width=True)
            _report_earth_png = figure_to_png(pressure_figure)
            plt.close(pressure_figure)

            st.markdown('**Earth pressure at different locations**')
            st.dataframe(
                [{**row,
                  'H (m)': round(row['H (m)'], 4),
                  'Earth Pressure (t/m²)': round(row['Earth Pressure (t/m²)'], 4)}
                 for row in pressures['rows']],
                hide_index=True, use_container_width=True,
                column_config={
                    'S.No.': st.column_config.NumberColumn('S.No.', format='%d'),
                    'Earth Pressure at': st.column_config.TextColumn('Earth Pressure at', width='large'),
                    'H (m)': st.column_config.NumberColumn('H (m)', format='%.4f'),
                    'Earth Pressure (t/m²)': st.column_config.NumberColumn('Earth Pressure (t/m²)', format='%.4f'),
                },
            )
            p1, p2 = st.columns(2)
            with p1:
                st.metric('LL Surcharge Pressure', f"{pressures['surcharge_pressure_tf_m2']:.3f} t/m²")
                st.caption(f"Equivalent surcharge height: {pressures['surcharge_equivalent_height_m']:.3f} m")
            with p2:
                st.metric('Horizontal pressure due to Earth Cushion',
                          f"{pressures['cushion_pressure_tf_m2']:.3f} t/m²")
                st.caption(f"Earth cushion height: {pressures['earth_cushion_m']:.3f} m")
            _report_messages.append(str('Earth pressure = K₀ × backfill density × depth H. '
                       'Surcharge and cushion pressures are shown separately, not added to each station pressure.'))

            st.markdown("**Live Load Surcharge — Three Load Cases**")
            st.latex(r"P_s = K_0 \times \gamma \times h_s")
            st.write(f"Pₛ = {pressures['k0']:.4g} × {pressures['backfill_density_tf_m3']:.4g} × "
                     f"{pressures['surcharge_equivalent_height_m']:.4g} = "
                     f"**{pressures['surcharge_pressure_tf_m2']:.4f} t/m²**")
            st.dataframe(pressures['surcharge_cases'], hide_index=True, use_container_width=True,
                         column_config={
                             'Load Case': st.column_config.TextColumn('Load Case'),
                             'Left Wall (t/m²)': st.column_config.NumberColumn('Left Wall (t/m²)', format='%.4f'),
                             'Right Wall (t/m²)': st.column_config.NumberColumn('Right Wall (t/m²)', format='%.4f'),
                         })
            _surcharge_figure = draw_surcharge_case_diagrams(inputs, pressures)
            surcharge_case_png = figure_to_png(_surcharge_figure)
            st.pyplot(_surcharge_figure, use_container_width=True)
            plt.close(_surcharge_figure)
            st.caption("Combined earth pressure and surcharge diagrams (unfactored). The table above lists only "
                       "additional surcharge. Earth cushion remains separate; the three cases have not been "
                       "connected to the structural analysis.")
        except (ValueError, TypeError) as exc:
            _report_notice(st.error, f'Cannot calculate Earth Pressure: {exc}')


    with braking_force_calc_tab:
        st.subheader('Braking Force')
        _report_messages.append(str('As per Clause 211.2, IRC 6:2017, the design note states 20% for the first two lanes '
                   'and 5% for each lane in excess of two.'))
        try:
            braking_calcs = result['braking_force_reference']
            for braking_case in braking_calcs['cases']:
                st.markdown(f"**{braking_case['Case']}**")
                st.dataframe([
                    {'Particulars': braking_case['Main force label'],
                     'Value': f"{braking_case['Main force (t)']:.2f}", 'Unit': 't'},
                    {'Particulars': 'Force due to Class A',
                     'Value': f"{braking_case['Class A force (t)']:.2f}", 'Unit': 't'},
                    {'Particulars': 'Total horizontal force',
                     'Value': f"{braking_case['Total horizontal force (t)']:.2f}", 'Unit': 't'},
                    {'Particulars': 'Braking force',
                     'Value': f"{braking_case['Braking force (t/m)']:.2f}", 'Unit': 't/m'},
                    {'Particulars': 'Moment due to braking',
                     'Value': f"{braking_case['Moment due to braking (t-m/m)']:.3f}", 'Unit': 't-m/m'},
                ], hide_index=True, use_container_width=True,
                    column_config={
                        'Particulars': st.column_config.TextColumn('Particulars', width='large'),
                        'Value': st.column_config.TextColumn('Value', width='small'),
                        'Unit': st.column_config.TextColumn('Unit', width='small'),
                    })
            _report_messages.append(str('The results update using the Stage 3 braking contributions and culvert length in the '
                       'Design Inputs sidebar. The moment uses the entered reference lever arm '
                       f"({braking_calcs['lever_arm_m']:.3f} m). Values are design-note arithmetic, "
                       'not verified structural load combinations.'))
        except (ValueError, TypeError, KeyError) as exc:
            _report_notice(st.error, f'Cannot calculate Braking Force: {exc}')


with cb_loading_calc_tab:
    st.subheader('CB Loading Dispersion')
    st.write('Weight of crash barrier and parapet: ' + cb_loading_parameters['Weight of crash barrier and parapet'])
    st.write('a-distance from nearest support     |     dist (L)- Distance from left support')
    st.latex(r'b_{eff} = \alpha a\left(1-\frac{a}{l_0}\right)+b_1')
    cb_left, cb_middle, cb_right = st.columns(3)
    with cb_left:
        st.write('b/l₀ = ' + cb_loading_parameters['b/l₀'])
        st.write('b₁ = ' + cb_loading_parameters['b₁'])
    with cb_middle:
        st.write('w_c = ' + cb_loading_parameters['w_c'])
    with cb_right:
        st.write('Impact Factor = ' + cb_loading_parameters['Impact Factor'])
        st.write('x inc. = ' + cb_loading_parameters['x inc.'])
        st.write('α = ' + cb_loading_parameters['α'])
    st.markdown('**LOAD CASE 1**')
    cb_table, cb_notes = st.columns([5, 1.5])
    with cb_table:
        st.dataframe(cb_loading_rows, hide_index=True, use_container_width=True)
    with cb_notes:
        st.markdown('**No distribution through the slab in the direction of span (assumed)**')
        st.markdown('**But in case of fill, distribution will be at slope not greater than 1 V : 1/2 H**')


with temperature_calc_tab:
    st.subheader('Temperature')
    _report_messages.append(str('Temperature effects as shown in the supplied design note — IRC 6:2017 Clause 215.'))
    st.latex(r'F = E_c \alpha \Delta T \times A \times \text{profile factor}')

    _report_messages.append(str(f'Average slab thickness h = {inputs.top_slab_thickness_m:.3f} m (Stage 1 Top Slab Thickness). '
               'Profile factor = 1 for rectangular and 0.5 for triangular regions.'))

    temperature_panels = {}
    uniform_temperature_result = None
    rise_tab, fall_tab, uniform_tab = st.tabs(['Temperature Rise', 'Temperature Fall', 'Uniform Temperature'])

    def _temperature_gradient_panel(mode: str):
        st.markdown('**Effect of temperature gradient**')
        st.markdown(f'**Temperature {mode.capitalize()}**')
        base = default_temperature_gradient_rows(mode)
        editable = [
            {'Zone': item['Zone'], 'ΔT (°C)': item['ΔT (°C)'],
             'b (m)': item['b (m)'], 't (m)': item['t (m)'],
             'Profile': item['Profile'], 'Face': item['Face']}
            for item in base
        ]
        # Existing design inputs select the geometry. The source temperature
        # profile remains a stated reference assumption, not an editable result.
        ratio = inputs.top_slab_thickness_m / 0.25
        edited = [{**item, 't (m)': item['t (m)'] * ratio} for item in editable]
        st.dataframe(
            edited, hide_index=True, use_container_width=True,
            column_config={
                'Zone': st.column_config.TextColumn('S.No.', width='small'),
                'ΔT (°C)': st.column_config.NumberColumn('ΔT (°C)', format='%.3f'),
                'b (m)': st.column_config.NumberColumn('b (m)', format='%.4f'),
                't (m)': st.column_config.NumberColumn('t (m)', format='%.4f'),
            },
        )
        try:
            temp_rows=[]
            for row, original in zip(edited, base):
                temp_rows.append({**row, 'Position': original['Position']})
            panel = calculate_temperature_gradient(
                inputs, mode, rows=temp_rows,
                elastic_modulus_tf_m2=temp_e, thermal_expansion_per_c=temp_alpha,
            )
            figure = draw_temperature_gradient_diagram(panel)
            st.pyplot(figure, use_container_width=True)
            _report_temp_images[mode] = figure_to_png(figure)
            plt.close(figure)
            st.markdown('**Calculated force table**')
            display=[]
            for row in panel['rows']:
                display.append({
                    'S.No.': row['Zone'], 'ΔT (°C)': round(row['ΔT (°C)'],3),
                    'b (m)': round(row['b (m)'],4), 't (m)': round(row['t (m)'],4),
                    'A=b×t (m²)': round(row['A=b×t (m²)'],5),
                    'Force F (t)': round(row['Force F (t)'],2),
                    'Acting at (m)': round(row['Acting at (m)'],4),
                    'Eccentricity e (m)': round(row['Eccentricity e (m)'],4),
                })
            st.dataframe(display, hide_index=True, use_container_width=True)
            st.markdown('**Calculated summary**')
            c1,c2,c3=st.columns(3)
            c1.metric('Σ F',f"{panel['total_force_t']:.2f} t")
            c2.metric('Σ F×e',f"{panel['net_moment_t_m']:.3f} t·m")
            c3.metric('Equivalent ΔT',f"{panel['equivalent_delta_t_c']:.3f} °C")
            ref=panel['reference']
            _report_messages.append(str(f"Screenshot reference: Σ F = {ref['total_force_t']:.2f} t, "
                       f"Σ F×e = {ref['net_moment_t_m']:.3f} t·m, "
                       f"Equivalent ΔT = {ref['equivalent_delta_t_c']:.3f} °C. "
                       'Small differences can arise from rounded source modulus and intermediate values.'))
            st.latex(r'M = E_c I \alpha \frac{\Delta T_{eq}}{h}')
            temperature_panels[mode] = panel
        except (ValueError, TypeError, KeyError) as ex:
            _report_notice(st.error, f'Cannot calculate temperature {mode}: {ex}')

    with rise_tab:
        _temperature_gradient_panel('rise')
    with fall_tab:
        _temperature_gradient_panel('fall')
    with uniform_tab:
        st.markdown('**Effect of uniform temperature — IRC 6:2017 Clause 215.2**')
        try:
            uniform=calculate_uniform_temperature(
                maximum_air_c=max_air, minimum_air_c=min_air,
                restraint_bridge_max_c=bridge_max, restraint_bridge_min_c=bridge_min,
                creep_concrete_modulus_tf_m2=creep_e, elastic_modulus_tf_m2=temp_e,
            )
            items = [
                ('Difference between maximum and minimum shade air temperature',uniform['shade_air_difference_c'],'°C'),
                ('Load effect due to temperature rise',uniform['temperature_rise_c'],'°C'),
                ('Load effect due to temperature fall',uniform['temperature_fall_c'],'°C'),
                ('Temperature rise for applying in STAAD',uniform['applied_rise_c'],'°C'),
                ('Temperature fall for applying in STAAD',uniform['applied_fall_c'],'°C'),
            ]
            st.dataframe([{'Particulars':x, 'Value':round(v,1), 'Unit':u} for x,v,u in items],
                         use_container_width=True,hide_index=True)
            uniform_temperature_result = uniform
            _report_messages.append(str(f"Creep reduction = Ec,creep / Ec = {uniform['application_factor']:.4f}. "
                       'The design note describes this as approximately half. '
                       'Thermal equivalent member loads are now applied in the experimental Python FEM.'))
        except (ValueError,TypeError) as ex:
            _report_notice(st.error, f'Cannot calculate uniform temperature: {ex}')


    active_thermal = ThermalLoad()  # overwritten by the selected live temperature case
    # All three temperature cases are solved with the same FEM geometry and
    # structural restraints as the main analysis; no printed STAAD forces are
    # substituted for a computed frame response.
    st.markdown('**Thermal actions in Python FEM — calculated from above tables**')
    temp_case = st.selectbox('Thermal analysis case',
        ['None', 'Uniform rise', 'Uniform fall', 'Gradient rise', 'Gradient fall'],
        key='temperature_fem_case')
    thermal_factor = st.number_input('Thermal load combination factor (engineer-reviewed)',
        min_value=0.0, value=1.0, step=0.05, format='%.2f',
        key='temperature_fem_factor')
    try:
        thermal_cases = {'None': (0.0, 0.0)}
        if uniform_temperature_result is not None:
            thermal_cases['Uniform rise'] = (float(uniform_temperature_result['applied_rise_c']), 0.0)
            thermal_cases['Uniform fall'] = (-float(uniform_temperature_result['applied_fall_c']), 0.0)
        if 'rise' in temperature_panels:
            thermal_cases['Gradient rise'] = (0.0, float(temperature_panels['rise']['equivalent_delta_t_c']))
        if 'fall' in temperature_panels:
            thermal_cases['Gradient fall'] = (0.0, -float(temperature_panels['fall']['equivalent_delta_t_c']))
        if temp_case not in thermal_cases:
            _report_notice(st.warning, 'Temperature case has no valid input results yet.')
        else:
            selected_uniform, selected_gradient = thermal_cases[temp_case]
            active_thermal = ThermalLoad(
                uniform_delta_c=selected_uniform,
                top_minus_bottom_c=selected_gradient,
                expansion_coefficient_per_c=temp_alpha,
                temperature_factor=thermal_factor)
            # Primary analysis uses all current Stage 3 load factors. Results
            # are available for downstream frame-connected checks, but they
            # are not automatically a design-code-approved ULS/SLS envelope.
            if enable_frame:
                frame_results = run_frame_analysis(
                    inputs, earth=plot_earth_inputs, braking=plot_braking_inputs,
                    vehicle=vehicle_inputs, combo=combo_inputs,
                    options=frame_options, thermal=active_thermal)
                result['frame_solver'] = frame_results
                _report_messages.append(str('Thermal load is included in the active FEM analysis. '
                           'The moving-vehicle ULS scan also solves the selected thermal action '
                           'at each axle position when enabled.'))
                with st.expander('Thermal FEM member actions (experimental)', expanded=True):
                    st.dataframe(frame_results['member_action_summary'],
                                 hide_index=True, use_container_width=True)
                    _report_messages.append(str('Thermal load is a consistent initial-strain action; '
                               'net thermal external force is zero but restrained member forces need not be. '
                               'Confirm gradient direction, material coefficients and combination factors with the engineer.'))
            else:
                st.info('Enable the in-app FEM model in Design Inputs to apply temperature loading.')
    except (ValueError, TypeError, KeyError) as ex:
        _report_notice(st.error, f'Cannot apply temperature effects to FEM: {ex}')



# Shared results from the three earlier tabs for the linked ULS display.
# Streamlit executes every tab on each rerun. Keep source readiness explicit:
# locals() inside a generator expression refers to the generator's own scope
# and therefore cannot detect variables assigned by the other tabs.
_uls_linked_inputs = {
    'Design Moment': None,
    'Shear Force': None,
    'Flexural R/F': None,
    'Design Constants': None,
}
_uls_linked_errors = {}

with design_moment_calc_tab:
    st.subheader('Design moment due to different load combination')
    st.caption('Fixed reference design actions — not recalculated when inputs change.')
    moment_result = fixed_design_moment_result()
    original_moments = moment_result['rows']
    _uls_linked_inputs['Design Moment'] = moment_result['rows']
    moment_columns = ['Member', 'Location', 'Face', 'ULS Normal', 'ULS LL',
                      'ULS Factor load', 'Rare Normal', 'Rare LL', 'Rare Total',
                      'Quasi Normal', 'Quasi LL', 'Quasi Total']
    st.dataframe([{col: row[col] for col in moment_columns} for row in moment_result['rows']],
                 hide_index=True, use_container_width=True, height=520)
    st.divider()
    st.markdown('### ULS Shear Force (t/m)')
    shear_result = fixed_design_shear_result()
    original_shears = shear_result['rows']
    _uls_linked_inputs['Shear Force'] = shear_result['rows']
    st.dataframe([{col: row[col] for col in ('Member', 'Location', 'Face', 'Normal', 'LL', 'Total')}
                  for row in shear_result['rows']], hide_index=True, use_container_width=True, height=500)


with flexural_reinforcement_calc_tab:
    st.subheader('Flexural R/F detail of RCC Box')
    _report_messages.append(str('Trial bar spacing follows the current ULS moments. Reference bar sizes and minimum trial spacing are retained; engineer review is required.'))
    st.latex(r'A_{s,\,face}=\sum_i\frac{\pi\,\phi_i^2}{4}\frac{1000}{s_i}\quad(\mathrm{mm}^2/\mathrm{m})')

    if 'flexural_rf_editor_version' not in st.session_state:
        st.session_state['flexural_rf_editor_version'] = 0
    if st.button('Reset Flexural R/F', key='flexural_rf_reset'):
        st.session_state['flexural_rf_editor_version'] += 1

    flexural_defaults = default_flexural_reinforcement_rows()
    _trial_steel_ok = False
    try:
        if _uls_linked_inputs['Design Moment'] is None:
            raise ValueError('Fixed moment demands unavailable')
        flexural_defaults, trial_notes = trial_main_steel(inputs, design_values, _uls_linked_inputs['Design Moment'])
        _trial_steel_ok = True
        for note in trial_notes:
            _report_notice(st.warning, note)
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        _report_notice(st.error, 'Trial reinforcement unavailable: ' + str(exc))
    flexural_columns = {
        'Component': st.column_config.TextColumn('Component', width='medium'),
        'Section': st.column_config.TextColumn('Section', width='medium'),
        'Position': st.column_config.TextColumn('Location / Face', width='medium'),
        'Reference Inner (mm²/m)': st.column_config.NumberColumn('Inner provided — editable (mm²/m)', format='%.2f', min_value=0.0),
        'Reference Outer (mm²/m)': st.column_config.NumberColumn('Outer provided — editable (mm²/m)', format='%.2f', min_value=0.0),
    }
    for face, count in [('Inner', 2), ('Outer', 3)]:
        for number in range(1, count + 1):
            flexural_columns[f'{face} Bar-{number} (mm)'] = st.column_config.NumberColumn(
                f'{face} Bar-{number} (mm)', format='%.0f')
            flexural_columns[f'{face} Spacing-{number} (mm)'] = st.column_config.NumberColumn(
                f'{face} Spacing-{number} (mm)', format='%.0f')
    flexural_inputs = st.data_editor(
        flexural_defaults,
        key=f"flexural_rf_editor_{st.session_state['flexural_rf_editor_version']}_" + hashlib.sha256(repr(flexural_defaults).encode()).hexdigest()[:12],
        hide_index=True, use_container_width=True, num_rows='fixed', height=600,
        disabled=list(flexural_columns),
        column_config=flexural_columns,
    )
    if hasattr(flexural_inputs, 'to_dict'):
        flexural_inputs = flexural_inputs.to_dict('records')
    try:
        if _trial_steel_ok:
            flexural_inputs = flexural_defaults
        flexural_result = calculate_flexural_reinforcement(flexural_inputs)
        _uls_linked_inputs['Flexural R/F'] = flexural_inputs if _trial_steel_ok else None
        st.markdown('**Calculated flexural reinforcement provided at inner and outer faces**')
        result_cols = ['Component', 'Section', 'Position',
                       'Reference Inner (mm²/m)', 'Calculated Inner (mm²/m)',
                       'Reference Outer (mm²/m)', 'Calculated Outer (mm²/m)']
        st.dataframe(
            [{col: row[col] for col in result_cols} for row in flexural_result['rows']],
            hide_index=True, use_container_width=True, height=590,
            column_config={
                **{name: st.column_config.NumberColumn(name, format='%.2f')
                   for name in result_cols if '(mm²/m)' in name},
            },
        )
        if flexural_result['all_match_source']:
            _report_messages.append(str('**Reference comparison:** all 16 rows match the supplied two-decimal areas.'))
        else:
            _report_messages.append(str('**Reference comparison:** some edited bar areas differ from the source schedule.'))
        _report_messages.append(str('Blank bar entries mean no additional bar; a shown 0 mm bar contributes zero area. '
                   'The source also displays an “MS Railing Width” note without reinforcement values; '
                   'it is not included as a steel schedule row. '
                   'Calculated areas feed the linked ULS Flexural Strength Check; '
                   'matching the source alone does not verify required steel, anchorage, '
                   'code compliance or the separate ULS design, BBS and detailing drawings.'))
    except (ValueError, TypeError) as exc:
        _uls_linked_inputs['Flexural R/F'] = None
        _uls_linked_errors['Flexural R/F'] = str(exc)
        _report_notice(st.error, f'Cannot calculate Flexural R/F: {exc}')


with design_constants_calc_tab:
    st.subheader('Design Constants')
    _report_messages.append(str('Reference values from the supplied RCC Box design note. '
               'The material constants are separate from the Stage 1 source-modulus '
               'fields because their source units have not been reconciled.'))
    try:
        dc_result = calculate_design_constants(inputs, design_values)
        _uls_linked_inputs['Design Constants'] = design_values
        _report_messages.append('Design Constants are user-entered. Source modular ratio is comparison-only; SLS derives its tensile strength from concrete grade, and retains the separate 50 mm crack-width cover comparison assumption.')
        st.write(f"**m (source):** {dc_result['values']['modular_ratio_reference']:.2f}  |  "
                 f"**Eₛ / Ecm from displayed values:** "
                 f"{dc_result['modular_ratio_from_displayed_moduli']:.2f}")
        st.markdown('**Section depth and effective depth**')
        st.dataframe(
            dc_result['rows'], hide_index=True, use_container_width=True,
            column_config={
                col: st.column_config.NumberColumn(col, format='%.3f')
                for col in dc_result['rows'][0] if col != 'Section'
            },
        )
        _report_messages.append(str('Effective depths use the design-note reference offsets: '
                   'clear cover plus an assumed half-bar diameter (10 or 12 mm bars). '
                   'For Side Wall (Non-Earth face), the centre reference uses the '
                   'outer-face cover plus a 5 mm bar radius. The screenshot shows '
                   '50 mm additional depth at the haunch start; this differs from '
                   'the geometric 150 mm haunch and remains an editable reference assumption.'))
        if abs(dc_result['values']['modular_ratio_reference'] -
               dc_result['modular_ratio_from_displayed_moduli']) > 0.005:
            _report_messages.append(str(f"Reference modular ratio {dc_result['values']['modular_ratio_reference']:.2f} differs from current Es/Ecm {dc_result['modular_ratio_from_displayed_moduli']:.2f}. The reference modular ratio is used for SLS comparison."))
        pass  # obsolete explanatory caption removed
    except (ValueError, TypeError) as exc:
        _uls_linked_inputs['Design Constants'] = None
        _uls_linked_errors['Design Constants'] = str(exc)
        _report_notice(st.error, f'Cannot calculate Design Constants: {exc}')



# Linked ULS flexural reference check, placed after Design Constants and
# before Distribution Reinforcement. No solver/ULS design state is modified.
uls_moving_envelope = None  # reused by ULS shear in this same Streamlit rerun
uls_flexural_result = None  # only same-run computed ULS values may feed distribution
with uls_flexural_strength_calc_tab:
    st.subheader('ULS Flexural Strength Check')
    st.markdown('**Check for strength (ULS : Basic Combination) (Max. Bending Moment)**')
    st.latex(r'\frac{x_{u,\max}}{d}=\frac{0.0035}{0.0035+0.87 f_y/E_s}')
    st.latex(r'R_{\lim}=0.36 f_{ck}\left(\frac{x_{u,\max}}{d}\right)\left[1-0.416\left(\frac{x_{u,\max}}{d}\right)\right]')
    st.latex(r'd_{\min}=1000\sqrt{\frac{|M_u|}{100 R_{\lim}}}\quad(\mathrm{mm},\ M_u\mathrm{\ in\ t\cdot m/m})')
    try:
        required_sources = ('Design Constants', 'Flexural R/F', 'Design Moment')
        unavailable_sources = [name for name in required_sources if _uls_linked_inputs[name] is None]
        if unavailable_sources:
            _report_notice(st.error, 'Current linked inputs unavailable: ' + ', '.join(unavailable_sources))
        else:
            uls_flexural_result = calculate_linked_uls_flexural_strength(
                inputs, constants=_uls_linked_inputs['Design Constants'],
                reinforcement_rows=_uls_linked_inputs['Flexural R/F'],
                live_demands=linked_demands(_uls_linked_inputs['Design Moment'], 'ULS Factor load'),
            )
            _report_messages.append(str('Uses the fixed reference Design Moment totals and the workbook’s rounded 10 kN/t flexural convention. Trial capacity checks require engineer review.'))
            display_columns = [
                'Component', 'Section', 'Face', 'Xu max/d', 'Xu max (m)',
                'R lim (MPa)', 'd min (mm)', 'd provided (mm)',
                'Depth Check', 'Design Moment (t-m)', 'Ast Reqd. (mm²/m)',
                'Ast Lim (mm²/m)', 'Ast min (mm²/m)',
                'Ast provided (mm²/m)', 'Steel Check',
            ]
            number_formats = {
                'Xu max/d': '%.3f', 'Xu max (m)': '%.3f',
                'R lim (MPa)': '%.3f', 'd min (mm)': '%.2f',
                'd provided (mm)': '%.0f', 'Design Moment (t-m)': '%.3f',
                'Ast Reqd. (mm²/m)': '%.2f', 'Ast Lim (mm²/m)': '%.3f',
                'Ast min (mm²/m)': '%.3f', 'Ast provided (mm²/m)': '%.2f',
            }
            st.dataframe(
                [{column: row[column] for column in display_columns}
                 for row in uls_flexural_result['rows']],
                hide_index=True, use_container_width=True, height=630,
                column_config={
                    **{column: st.column_config.NumberColumn(column, format=fmt)
                       for column, fmt in number_formats.items()},
                    'Depth Check': st.column_config.TextColumn('Check (depth)'),
                    'Steel Check': st.column_config.TextColumn('Check (steel)'),
                    'Section': st.column_config.TextColumn('Section', width='medium'),
                    'Face': st.column_config.TextColumn('Face', width='small'),
                },
            )
            st.write(f"**Depth:** {uls_flexural_result['depth_ok_count']}/"
                     f"{uls_flexural_result['row_count']} OK  |  "
                     f"**Reinforcement:** {uls_flexural_result['steel_ok_count']}/"
                     f"{uls_flexural_result['row_count']} OK")
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        _report_notice(st.error, f'Cannot calculate ULS Flexural Strength Check: {exc}')



def _automatic_distribution_rows(uls_rows):
    """Derive the existing 10 transverse-steel rows from the 16 ULS flexural demands.

    Index mappings reproduce the source design's top/bottom edge/mid and
    wall earth/inner face choices, including the maximum of all five
    checks on each wall face (Design!E101/E102). They are fixed section IDENTITIES, not
    fixed engineering loads or required steel.
    """
    if not isinstance(uls_rows, (list, tuple)) or len(uls_rows) != 16:
        raise ValueError('Automatic distribution requires all 16 ULS flexural rows')
    # Top edges/midpoints, bottom edges/midpoints, wall earth/inner.
    source_indices = ((0,), (2,), (0,), (2,), (4,), (5,), (4,), (5,),
                      (6, 8, 10, 12, 14), (7, 9, 11, 13, 15))
    baseline = default_distribution_reinforcement_rows()
    if len(baseline) != len(source_indices):
        raise ValueError('Distribution table layout changed; expected 10 rows')
    rows = []
    for row_number, (template, uls_index) in enumerate(zip(baseline, source_indices), 1):
        demands = [uls_rows[index].get('Ast Reqd. (mm²/m)') for index in uls_index]
        if any(d is None or not isinstance(d, (float, int)) or isinstance(d, bool)
               or not math.isfinite(d) or d < 0 for d in demands):
            raise ValueError(
                f'Distribution row {row_number}: linked ULS required steel is unavailable; '
                'a reference value must not be substituted'
            )
        required = 0.20 * max(demands)
        diameter = float(template['Diameter (mm)'])
        spacing = float(template['Spacing (mm)'])
        if diameter <= 0 or spacing <= 0:
            raise ValueError('Reference detailing template is invalid')
        bar_area = math.pi * diameter**2 / 4.0
        if required > bar_area * 1000 / spacing + 1e-9:
            # Preserve the workbook's nominal bar diameter and maximum
            # reference spacing, but reduce spacing on 5-mm increments when
            # required steel increases. 50 mm is only a prototype stop
            # condition; full clear-spacing/detailing limits need review.
            spacing = 5.0 * math.floor((bar_area * 1000 / required + 1e-9) / 5.0)
            if spacing < 50.0:
                raise ValueError(
                    f'Distribution row {row_number}: 8-mm bar spacing would be below 50 mm; '
                    'automatic detailing needs an approved alternative diameter/arrangement'
                )
        rows.append({
            **template,
            'Required As (mm²/m)': required,
            'Diameter (mm)': diameter,
            'Spacing (mm)': spacing,
        })
    return rows

_bbs_distribution = None
with distribution_reinforcement_calc_tab:
    st.subheader('Distribution Reinforcement')
    st.markdown('**Transverse steel**')
    _report_messages.append(str('Automatic from calculated ULS flexural demand: 20% of required main steel. '
               'Reference: IRC:112-2020, Clause 16.6.1.1(3), subject to engineer verification.'))
    st.latex(r'A_{s,\,provided}=\frac{\pi\,\phi^2}{4}\times\frac{1000}{s}\quad (\mathrm{mm}^2/\mathrm{m})')

    try:
        if uls_flexural_result is None:
            raise ValueError('Live ULS flexural demands are unavailable; distribution demand cannot be computed')
        distribution_inputs = _automatic_distribution_rows(uls_flexural_result['rows'])
        st.dataframe(
            distribution_inputs, hide_index=True, use_container_width=True, height=420,
            column_config={
                'Member': st.column_config.TextColumn('S.No. / Member', width='medium'),
                'Surface': st.column_config.TextColumn('Surface', width='small'),
                'Position': st.column_config.TextColumn('Location', width='small'),
                'Required As (mm²/m)': st.column_config.NumberColumn('Aₛₜ Reqd. (mm²/m)', format='%.3f'),
                'Diameter (mm)': st.column_config.NumberColumn('Dia (mm)', format='%.1f'),
                'Spacing (mm)': st.column_config.NumberColumn('Spacing (mm)', format='%.1f'),
            },
        )
        distribution_result = calculate_distribution_reinforcement(distribution_inputs)
        st.markdown('**Calculated Distribution Reinforcement — Steel Provided and Check**')
        st.dataframe(
            distribution_result['rows'],
            hide_index=True, use_container_width=True, height=430,
            column_config={
                'Member': st.column_config.TextColumn('S.No. / Member', width='medium'),
                'Surface': st.column_config.TextColumn('Surface', width='small'),
                'Position': st.column_config.TextColumn('Location', width='small'),
                'Required As (mm²/m)': st.column_config.NumberColumn('Aₛₜ Reqd. (mm²/m)', format='%.3f'),
                'Diameter (mm)': st.column_config.NumberColumn('Dia (mm)', format='%.1f'),
                'Spacing (mm)': st.column_config.NumberColumn('Spacing (mm)', format='%.1f'),
                'Provided As (mm²/m)': st.column_config.NumberColumn('Reinf. Provided (mm²/m)', format='%.3f'),
                'Check': st.column_config.TextColumn('Check', width='small'),
            },
        )
        _bbs_distribution = distribution_result['rows']
        passed = distribution_result['pass_count']
        st.write(f'**Checks:** {passed} OK / {distribution_result["row_count"]} rows')
        _report_messages.append(str('Required transverse steel is automatically 20% of the linked 16-row ULS '
                   'required main steel at the corresponding sections. Reference 8-mm bars and '
                   'nominal spacings are retained, with spacing reduced on 5-mm increments when '
                   'necessary. This does not replace structural verification of ULS demands, '
                   'bar development, spacing limits or full IRC detailing.'))
    except (ValueError, TypeError) as exc:
        _report_notice(st.error, f'Cannot calculate Distribution Reinforcement: {exc}')


# Reference-equivalent ULS shear-strength check, immediately after
# Distribution Reinforcement in the Calculations tab order.
_bbs_shear = None
_bbs_stirrups = []
_bbs_shear_failed = False
with uls_shear_strength_calc_tab:
    st.subheader('ULS Shear Strength Check')
    st.markdown('**Check for strength (ULS : Basic Combination) (Max. Shear force)**')
    st.markdown('**Shear resistance without shear reinforcement**')
    _report_messages.append(str('Reference method: IRC:112-2020, Cl. 10.3.2 and Cl. 305.16.2(ii) Note. '
               'The original sheet notes that the top slab was designed on an effective-width basis. '
               'The strength expressions and section assumptions still require engineering review.'))
    try:
        required = ('Design Constants', 'Flexural R/F', 'Shear Force')
        missing = [name for name in required if _uls_linked_inputs.get(name) is None]
        if missing:
            _report_notice(st.error, 'The shear check needs valid inputs from: '+', '.join(missing))
        else:
            shear_strength = calculate_linked_uls_shear_strength(
                inputs, live_shear_rows=_uls_linked_inputs['Shear Force'],
                reinforcement_rows=_uls_linked_inputs['Flexural R/F'],
                constants=_uls_linked_inputs['Design Constants'],
            )
            if len(shear_strength['rows']) != 16 or len(shear_strength['columns']) != 12:
                raise ValueError('The original shear table requires 16 rows and 12 columns')
            _report_messages.append(str('Uses the current Design Shear totals and linked steel; reference effective-depth assumptions require review.'))
            numeric_columns = {
                'Reinforcement (mm²/m)': '%.2f',
                'Effective Depth Provided (mm)': '%.0f',
                'ρl = As/(bw d)': '%.5f',
                'k': '%.3f',
                'Vmin (t/m)': '%.3f',
                'VRdc (t/m)': '%.3f',
                'VRd w/o shear reinf. (t/m)': '%.3f',
                'Design Shear (t/m)': '%.3f',
            }
            st.dataframe(
                [{column: row[column] for column in shear_strength['columns']}
                 for row in shear_strength['rows']],
                hide_index=True, use_container_width=True, height=675,
                column_config={
                    **{col: st.column_config.NumberColumn(col, format=fmt)
                       for col, fmt in numeric_columns.items()},
                    'Component': st.column_config.TextColumn('Component', width='small'),
                    'Section': st.column_config.TextColumn('Section', width='medium'),
                    'Face': st.column_config.TextColumn('Face', width='medium'),
                    'Shear Reinf. Requirement': st.column_config.TextColumn(
                        'Shear Reinf. Requirement', width='medium'),
                },
            )

            # Shear reinforcement design immediately follows the preceding
            # "without stirrups" shear-strength schedule. No static Excel
            # stirrup results are presented as if they were live design results.
            dc_shear=calculate_design_constants(inputs,_uls_linked_inputs['Design Constants'])
            stirrup_defaults=trial_stirrups(shear_strength,dc_shear['values']['fck_mpa'],dc_shear['values']['fy_mpa'], dc_shear['values']['shear_theta_deg'], diameter_mm=dc_shear['values']['stirrup_diameter_mm'], spacing_mm=dc_shear['values']['stirrup_spacing_mm'], legs=int(dc_shear['values']['stirrup_legs']))
            if not stirrup_defaults:
                _bbs_shear = shear_strength
                st.info('No shear-critical sections in the current 16-row schedule. '
                        'No stirrups are automatically designed by this table.')
            else:
                dc_shear=calculate_design_constants(inputs,_uls_linked_inputs['Design Constants'])
                stirrup_table=calculate_uls_stirrup_design_table(
                    shear_strength,stirrup_inputs=stirrup_defaults,
                    fck_mpa=dc_shear['values']['fck_mpa'],
                    fy_mpa=dc_shear['values']['fy_mpa'],
                )
                _bbs_shear = shear_strength
                _bbs_stirrups = stirrup_defaults
                _bbs_shear_failed = bool(stirrup_table['fail_count'])
                if stirrup_table['fail_count']:
                    _report_messages.append(f"{stirrup_table['fail_count']} trial stirrup layout(s) fail capacity, minimum steel or spacing checks; engineer redesign required.")
                st.markdown('**Check for strength (ULS: Basic Combination) — Shear with reinforcement**')
                st.caption("Original strength and reinforcement ratio check: " + ", ".join(r['Reference check'] for r in stirrup_table['checks']))
                if _bbs_shear_failed:
                    st.caption("Shear reinforcement detailing: NOT OK — engineer review required.")
                format_cols={
                    'Design Shear (t/m)':'%.3f','Φ (mm)':'%.0f','Spacing (mm)':'%.1f',
                    'Asw (mm²)':'%.3f','σcp':'%.0f','αcw':'%.0f',
                    'ν1':'%.4f','θ (degree)':'%.1f','VRd,max (t/m)':'%.3f',
                    'VRd,min (t/m)':'%.3f','VRd,s (t/m)':'%.3f',
                    'ρw = Asw/(s bw sinα)':'%.6f','ρw,min':'%.6f',
                    's max (mm)':'%.1f',
                }
                st.dataframe(
                    [{field:r[field] for field in stirrup_table['columns']}
                     for r in stirrup_table['rows']],
                    hide_index=True,use_container_width=True,
                    height=min(440,90+len(stirrup_table['rows'])*38),
                    column_config={
                        **{col:st.column_config.NumberColumn(col,format=fmt)
                           for col,fmt in format_cols.items()},
                        'Component':st.column_config.TextColumn('Component',width='small'),
                        'Section':st.column_config.TextColumn('Section',width='medium'),
                    },
                )

    except (ValueError, TypeError, KeyError, IndexError) as exc:
        _report_notice(st.error, f'Cannot calculate ULS Shear Strength Check: {exc}')


with tab_earth:
    st.subheader("Stage 2 — Earth pressure and surcharge")
    _report_messages.append(str("Reference: Design Note Of Box Culvert 1x3x3, page 2. Pressure unit tf/m² means metric tonne-force per square metre. 1 tf/m² = 9.80665 kPa."))
    try:
        # Read the central calculation result; do not recalculate here.
        st.latex(r"p_{soil}(z)=K_0\gamma_{soil}z")
        st.latex(r"p_{surcharge}=K_0\gamma_{soil}h_{eq}")
        st.latex(r"p_{cushion}=K_0\gamma_{soil}h_{fill}")
        pass  # removed Streamlit reminder banner
        sample = earth_results["pressure_at_bottom_slab_centreline"]
        c1, c2, c3 = st.columns(3)
        c1.metric("Soil pressure at reference bottom", f"{sample['earth_pressure_t_m2']:.3f} tf/m²")
        c2.metric("Uniform live-load surcharge", f"{sample['surcharge_pressure_t_m2']:.3f} tf/m²")
        c3.metric("Cushion pressure (separate)", f"{sample['cushion_pressure_t_m2']:.3f} tf/m²")
        profile = earth_results["pressure_profile"]
        depths = [row["depth_m"] for row in profile]
        soil_pressures = [row["earth_pressure_t_m2"] for row in profile]
        combined_pressures = [row["soil_plus_surcharge_t_m2"] for row in profile]
        pressure_fig, pressure_ax = plt.subplots(figsize=(8, 5))
        pressure_ax.plot(soil_pressures, depths, label="Earth pressure")
        pressure_ax.plot(combined_pressures, depths, label="Earth + live-load surcharge (illustrative)")
        pressure_ax.invert_yaxis()
        pressure_ax.set_xlabel("Lateral pressure (tf/m²)")
        pressure_ax.set_ylabel("Depth below top slab upper surface (m)")
        pressure_ax.grid(alpha=0.25)
        pressure_ax.legend()
        st.pyplot(pressure_fig, clear_figure=True)
        st.subheader("Compare with design note — page 2")
        st.dataframe(earth_results["design_note_reference_comparison"], hide_index=True, use_container_width=True)
        _report_messages.append(str("Reference pressures only match when K₀=0.5 and soil density=2.0 tf/m³. Locations are the original design-note depths, not recalculated for modified geometry."))
        pass  # removed Streamlit reminder banner
    except ValueError as exc:
        st.error(f"Earth pressure inputs are invalid: {exc}")

with tab_traffic:
    st.subheader("Stage 3 — Traffic braking-force summary")
    _report_messages.append(str("Design note, page 2: Class 70R(W) + A and Class 40T + A braking-force summaries. Units are metric tonne-force (tf)."))
    pass  # removed Streamlit reminder banner
    cases = braking_results["cases"]
    st.latex(r"F_{total}=F_{vehicle}+F_{Class\ A}")
    st.latex(r"q_{braking}=F_{total}/L")
    st.dataframe(cases, use_container_width=True, hide_index=True)
    pass  # removed Streamlit reminder banner
    st.bar_chart({row["Case"]: row["Per-metre force (tf/m)"] for row in cases})
    st.download_button("Download braking-force comparison CSV",
                       data=("Case,Total force (tf),Per-metre force (tf/m),Reference total (tf),Reference per-metre (tf/m)\n" +
                             "".join(f"{r['Case']},{r['Total force (tf)']:.6f},{r['Per-metre force (tf/m)']:.6f},{r['Note total (tf)']:.3f},{r['Note per metre (tf/m)']:.3f}\n" for r in cases)),
                       file_name="braking_force_comparison.csv", mime="text/csv")

with tab_vehicle:
    st.subheader("Stage 3 — Wheel loads, impact and effective-width dispersion")
    _report_messages.append(str('Selected: ' + case_names[vehicle_code] + '. Workbook Input sections: '
               '70R(W) rows 19+, 40T row 586+, 70R(T) row 961+, 385T row 1375+; '
               'Custom remains editable. Values are workbook-reference only.'))
    a,b,c,d=st.columns(4)
    a.metric("Effective span", f"{vehicle_results['effective_span_m']:.3f} m")
    b.metric("Impact factor", f"{vehicle_results['impact_factor']:.3f}")
    c.metric("Alpha (effective width)", f"{vehicle_results['alpha']:.3f}")
    d.metric('Active load stations', f"{vehicle_results['active_axle_count']}")
    st.metric('Gross reference vehicle load', f"{vehicle_results['vehicle_gross_pattern_load_tf']:.1f} tf")
    st.latex(r"b_1=b_{tyre}+2s(t_{wearing}+h_{fill})")
    st.latex(r"b_{eff}=\alpha a(1-a/l_0)")
    st.latex(r"q_{strip}=P_{wheel}I/b_{final}")
    st.dataframe(vehicle_results['axles'],use_container_width=True,hide_index=True)
    _report_messages.append(str("Inactive wheels are outside the selected effective span. These are individual spreadsheet strip-load intensities, not verified beam/plate reactions or design effects."))
    workbook_checks = {
        '70rw': '70R(W), x=0.25 m: first station ≈ 5.195599 tf/m',
        '40t': '40T, x=0.25 m: first station ≈ 6.112469 tf/m',
        '70rt': '70R(T), x=0.25 m: first equivalent station ≈ 4.278729 tf/m',
        'sv385': '385T, x=1.0 m: first trailer axle ≈ 3.272727 tf/m',
        'custom': 'Custom Pattern: no verified Excel reference output',
    }
    pass  # removed Streamlit reminder banner
    pass  # removed Streamlit reminder banner
    with st.expander("Position screening sweep — reference only",expanded=True):
        screening = result['vehicle_position_screening']
        st.write(f"**{screening['positions_checked']}** sampled leading-wheel positions at **{screening['position_step_m']:.2f} m** intervals")
        st.metric("Largest sampled sum of strip-load intensities",
                  f"{screening['peak_sampled_sum_strip_intensities_tf_m']:.3f} tf/m")
        st.caption(f"Lead wheel position for this screening indicator: {screening['peak_sampled_position_m']:.3f} m")
        st.line_chart(screening['samples'], x='lead_position_m',
                      y='sum_strip_intensities_tf_m')
        pass  # removed Streamlit reminder banner
    pass  # removed Streamlit reminder banner

with tab_combo:
    st.subheader("Stage 3 — User-defined component load factor set")
    pass  # removed Streamlit reminder banner
    st.dataframe(combo_results['components'],use_container_width=True,hide_index=True)
    _report_messages.append(str("Dead load: kN/m along culvert length; earth/surcharge/cushion: tf/m² lateral pressure; axle: tf/m effective strip; braking: tf/m horizontal force. These are not all interchangeable loads."))
    st.write("Factor set:", combo_results['name'])

with tab_solver:
    st.subheader("Stage 4B — Modelled member forces & combined load effects")
    _report_messages.append(str("Independent experimental 2D Euler-Bernoulli frame solver, for a 1 m culvert strip. "
               "Not STAAD, not externally benchmarked, and not an IRC-compliant design check."))
    if frame_results is None:
        pass  # removed Streamlit reminder banner
    else:
        st.success(f"Frame equations solved: {frame_results['node_count']} nodes, "
                   f"{frame_results['element_count']} elements, "
                   f"{frame_results['foundation_active_springs']} active base springs.")
        k1,k2,k3,k4 = st.columns(4)
        k1.metric("Max model node translation", f"{frame_results['max_nodal_displacement_mm']:.4f} mm")
        k2.metric("Base vertical spring reaction", f"{frame_results['total_foundation_reaction_kn_per_m']:.3f} kN / strip")
        k3.metric("Force residual Fx", f"{frame_results['equilibrium_residual_fx_kn_per_m']:.2e} kN")
        k4.metric("Force residual Fy", f"{frame_results['equilibrium_residual_fy_kn_per_m']:.2e} kN")
        st.markdown("**1. Applied load components — physically assembled on frame members**")
        st.dataframe(frame_results["load_components"], hide_index=True, use_container_width=True)
        pass  # removed Streamlit reminder banner
        st.markdown("**2. Combined member action peaks (within modeled elements)**")
        st.dataframe(frame_results["member_action_summary"], hide_index=True, use_container_width=True)
        _report_messages.append(str("Maximum absolute section moment and shear are recovered through each finite element, "
                   "including internal wheel loads; the reported station is measured along the member in metres. "
                   "These are for the selected factored load case, not verified ULS/SLS moving-load envelopes. "
                   "No structural adequacy pass/fail is established."))
        st.caption(f"Global moment equilibrium residual: "
                   f"{frame_results['equilibrium_residual_moment_knm_per_m']:.2e} kN·m per 1 m strip")
        if frame_png_bytes:
            st.image(frame_png_bytes, use_container_width=True)
            st.download_button("Download FEM model figure (PNG)", frame_png_bytes,
                               file_name="frame_model_results.png", mime="image/png", key="fem_png_tab")
        a1,a2,a3 = st.tabs(["Member end force table", "Foundation reactions", "Model assumptions"])
        with a1:
            st.dataframe(frame_results["member_end_actions"], hide_index=True, use_container_width=True)
        with a2:
            st.dataframe(frame_results["foundation_spring_reactions"], hide_index=True, use_container_width=True)
            st.write("Horizontal anchor reaction (kN/strip):",
                     round(frame_results["bottom_left_horizontal_anchor_reaction_kn_per_m"], 5))
            st.write("Total applied vertical load (kN/strip):",
                     round(frame_results["total_applied_fy_kn_per_m"], 5))
        with a3:
            st.json(frame_results["options"])
            for assumption in frame_results["limitations"]:
                st.write("•", assumption)
        pass  # removed Streamlit reminder banner

    if solve_reference_case is not None:
        st.divider()
        st.subheader("Workbook-matched static ULS benchmark — Python (cases 1001–1006)")
        _report_messages.append(str("Recomputes the exact 41-node, 41-member reference mesh, KFY spring supports, "
                   "source member loads 501–507 (including SIDL and wearing course), and "
                   "left/right surcharge case combinations. No STAAD software is needed. "
                   "The values below are for the ORIGINAL workbook geometry and loads only: "
                   "they do not follow edits to the Stage 1/3 inputs. Vehicle-generated "
                   "traffic envelopes and approved IRC design remain outside this benchmark."))
        if not is_original_geometry(inputs):
            st.warning("Current geometry differs from the original workbook. The benchmark "
                       "below still uses the original 3×3 reference model, not your modified inputs.")
        workbook_case = st.selectbox(
            "Original workbook static ULS combination",
            ["1001", "1002", "1003", "1004", "1005", "1006"],
            index=3, key="reference_uls_case",
        )
        try:
            reference_solved = solve_reference_case(workbook_case)
            st.write("**Independent recomputed member-end forces (tf and tf·m)**")
            st.dataframe(reference_solved['member_end_actions'], hide_index=True,
                         use_container_width=True, height=400)
            st.caption("Global balance residuals (tf / tf·m): "
                       f"Fx = {reference_solved['balance_fx_tf']:.2e}; "
                       f"Fy = {reference_solved['balance_fy_tf']:.2e}; "
                       f"Mz = {reference_solved['balance_moment_tfm']:.2e}. "
                       "Equilibrium is necessary, not sufficient, for structural validity.")
            benchmark_row = next((row for row in reference_solved['member_end_actions']
                                  if row['member'] == 101 and row['end'] == 'start'), None)
            if benchmark_row and workbook_case == "1004":
                st.caption(f"Member 101 at node 1, 1004: Python Mz = "
                           f"{benchmark_row['Mz_tfm']:.4f} tf·m; "
                           "workbook Output(ULS) = −6.310 tf·m (rounded).")
        except (ValueError, OSError, KeyError) as exc:
            st.error(f"Cannot run original-workbook static benchmark: {exc}")

    else:
        st.info("The optional workbook static benchmark is not installed. Add `src/reference_fem.py` and `data/reference_staad_model.json` to enable it.")

# Separate Stage 5 ULS design-checks tab removed from the interface.
# Core src.uls_design calculations remain available to the project.

with sls_calc_tab:
    pass  # removed Streamlit reminder banner
    sls_source_mode = "Live linked Design Moment"
    source_name = "Fixed original design-note SLS moments and linked reinforcement"
    try:
        if _uls_linked_inputs['Design Moment'] is None or uls_flexural_result is None:
            raise ValueError('Live design moments or linked reinforcement unavailable')
        demand_overrides = service_overrides(_uls_linked_inputs['Design Moment'], uls_flexural_result['rows'],
            _uls_linked_inputs['Flexural R/F'], _uls_linked_inputs['Design Constants'], inputs=inputs)
    except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
        _report_notice(st.error, 'Cannot calculate linked SLS: ' + str(exc))
        st.stop()
    # Use the current design steel modulus and the active FEM concrete modulus.
    # The Stage 1 source-unit text fields are reference-only, not material controls.
    sls_es = float(_uls_linked_inputs['Design Constants']['es_gpa'])
    sls_ratio = float(_uls_linked_inputs['Design Constants']['modular_ratio_reference'])
    sls_ecm = sls_es / sls_ratio
    _report_messages.append(str(f'SLS uses Es = {sls_es:g} GPa from Design Constants and Ecm = {sls_ecm:g} GPa derived from the reference modular ratio for SLS comparison; engineer confirmation required.'))
    _report_messages.append(str('Quasi crack-width comparison uses 50 mm cover as requested, even where design cover is 75 mm. Crack widths may be underestimated; not approved for construction. S12 uses the linked ULS effective depth; verify detailing.'))
    sls_kt = 0.5
    sls_k1 = 0.8
    sls_k2 = 0.5
    use_crack_limit = False  # No engineer-approved limit supplied.
    sls_crack_limit = None

    share_with_uls = True

    sls_options = {
        "es_gpa": sls_es, "ecm_gpa": sls_ecm,
        "k_t": sls_kt, "k_1": sls_k1, "k_2": sls_k2,
        "permissible_crack_width_mm": sls_crack_limit if use_crack_limit else None,
    }
    try:
        expected_ids = {f'S{i:02d}' for i in range(1, 17)}
        if set(demand_overrides) != expected_ids or any(len(v) != 7 for v in demand_overrides.values()):
            raise ValueError('Incomplete live SLS inputs; reference fallback blocked')
        _report_messages.append(str(f"Live SLS — current side wall: {inputs.wall_thickness_m * 1000:.1f} mm. Both tables use the same current calculation."))
        sls = calculate_sls_design(inputs, demand_overrides, demand_source=source_name, **sls_options)
        changes = 0
        sls["input_mode"] = sls_source_mode
        sls["editable_values_changed"] = changes
        result["sls_design"] = sls
        result["limitations"] = [v for v in result["limitations"] if not v.startswith("Stage 6 SLS demand source:")]
        result["limitations"].append(f"Stage 6 SLS demand source: {source_name}. No certified verification of SLS loads or crack limit.")
    except (ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        _report_notice(st.error, f"Invalid SLS input: {exc}")
        st.stop()

    rare_view, crack_view = st.tabs(["Rare-combination stresses", "Quasi-permanent crack widths"])
    with rare_view:
        st.markdown('### SLS Rare Combination — Concrete and Steel Stress Check')
        st.markdown(f"**Modular ratio, m = {sls['materials']['es_gpa'] / sls['materials']['ecm_gpa']:.2f}**")
        rare_rows = _sls_rare_stress_schedule(sls)
        st.dataframe(
            rare_rows, hide_index=True, use_container_width=True, height=665,
            column_config={
                "A_st provided (mm²/m)": st.column_config.NumberColumn("A_st provided (mm²/m)", format="%.2f"),
                "x_u (mm)": st.column_config.NumberColumn("x_u (mm)", format="%.2f"),
                "I_cr (m⁴)": st.column_config.NumberColumn("I_cr (m⁴)", format="%.5f"),
                "Moment (t·m/m)": st.column_config.NumberColumn("Moment (t·m/m)", format="%.3f"),
                "Concrete stress (t/m²)": st.column_config.NumberColumn("Concrete stress (t/m²)", format="%.1f"),
                "Concrete limit (t/m²)": st.column_config.NumberColumn("Concrete permissible (t/m²)", format="%.1f"),
                "Steel stress (t/m²)": st.column_config.NumberColumn("Tensile stress (t/m²)", format="%.2f"),
                "Steel limit (t/m²)": st.column_config.NumberColumn("Tensile permissible (t/m²)", format="%.1f"),
            },
        )
    with crack_view:
        st.markdown('### SLS Quasi-Permanent Combination — Crack Width Check')
        with st.expander('Crack-width equations (IRC:112 worksheet reference)', expanded=False):
            st.latex(r'w_k = s_{r,\max}(\varepsilon_{sm}-\varepsilon_{cm})')
            st.latex(r'\rho_{p,\mathrm{eff}} = \frac{A_s}{A_{c,\mathrm{eff}}}')
            st.latex(r'A_{c,\mathrm{eff}}=b \min\left[2.5(h-d),\frac{h-x}{3},\frac{h}{2}\right]')
            st.latex(r's_{r,\max}=3.4c+\frac{0.425k_1k_2\phi_{eq}}{\rho_{p,\mathrm{eff}}}')
            _report_messages.append(str('Using the selected concrete/steel, cracked section, cover and bond assumptions.'))
        pass  # obsolete explanatory caption removed
        quasi_rows = _sls_quasi_crack_schedule(sls)
        st.dataframe(
            quasi_rows, hide_index=True, use_container_width=True, height=665,
            column_config={
                'A_st (mm²/m)': st.column_config.NumberColumn('A_st (mm²/m)', format='%.2f'),
                'A_c,eff (mm²/m)': st.column_config.NumberColumn('A_c,eff (mm²/m)', format='%.0f'),
                'ρ_p,eff': st.column_config.NumberColumn('ρ_p,eff', format='%.5f'),
                'Φ_eq (mm)': st.column_config.NumberColumn('Φ_eq (mm)', format='%.2f'),
                'Clear cover (mm)': st.column_config.NumberColumn('Clear cover (mm)', format='%.1f'),
                '5(c + Φ/2) (mm)': st.column_config.NumberColumn('5(c + Φ/2) (mm)', format='%.2f'),
                'S_r,max (mm)': st.column_config.NumberColumn('S_r,max (mm)', format='%.2f'),
                'Quasi moment (tf·m/m)': st.column_config.NumberColumn('Quasi moment (tf·m/m)', format='%.5f'),
                'σ_sc (MPa)': st.column_config.NumberColumn('σ_sc (MPa)', format='%.1f'),
                'ε_sm − ε_cm': st.column_config.NumberColumn('ε_sm − ε_cm', format='%.6f'),
                'Crack width (mm)': st.column_config.NumberColumn('Crack width (mm)', format='%.3f'),
            },
        )
        if use_crack_limit:
            status_rows = [{
                'Component': r['Component'], 'Section': r['Section'],
                'Face / location': r['Face / location'],
                'Crack width (mm)': r['Crack width (mm)'],
                'Permissible width (mm)': sls['permissible_crack_width_mm'],
                'Check': sls['sections'][i]['crack_status'],
            } for i, r in enumerate(quasi_rows)]
            st.markdown('**Crack-width acceptance check**')
            st.dataframe(status_rows, hide_index=True, use_container_width=True)

# Stage 7: quantity worksheets are not structural design checks. They use
# reference cut lengths/counts and general BOQ quantities unless edited by sir.
def _bbs_shape_image(mark):
    """Small reference sketch, not a scaled or approved bending detail."""
    import base64
    from PIL import Image, ImageDraw
    image = Image.new('RGB', (160, 52), 'white')
    pen = ImageDraw.Draw(image)
    name = bbs_shape_name(mark)
    if name in ('U', 'Inverted U'):
        a, b = (12, 36) if name == 'U' else (36, 12)
        pen.line([(28,a),(28,b),(132,b),(132,a)],fill='black',width=2)
        pen.text((5,20),'M1',fill='black')
        pen.text((69,18),'M2',fill='black')
        pen.text((138,20),'M3',fill='black')
    elif name == 'L':
        pen.line([(48,38),(48,12),(112,12)],fill='black',width=2)
        pen.text((22,20),'M1',fill='black'); pen.text((72,16),'M2',fill='black')
    elif name.startswith('Straight'):
        pen.line([(24,23),(136,23)],fill='black',width=2)
        pen.text((70,29),'M2',fill='black')
    elif name.startswith('Haunch'):
        pen.line([(30,40),(58,40),(105,9),(105,2)],fill='black',width=2)
        pen.text((29,24),'M1',fill='black'); pen.text((84,29),'M2',fill='black'); pen.text((111,4),'M3',fill='black')
    else:
        pen.text((16,19),'Shape unverified',fill='black')
    buf=io.BytesIO(); image.save(buf,format='PNG')
    return 'data:image/png;base64,'+base64.b64encode(buf.getvalue()).decode('ascii')


def _bbs_display_rows(lines):
    return [{'Sl No':i, 'Bar mark':r['mark'],
             'Dia (mm)':r['diameter_mm'], 'Spacing (mm)':r['spacing_mm'],
             'M1 (mm)':r['m1_mm'], 'M2 (mm)':r['m2_mm'], 'M3 (mm)':r['m3_mm'],
             'Cut length (mm)':r['cut_length_mm'], 'Bar count':r['bar_count'],
             'Total length (m)':r['length_total_m'], 'Wt./R m (kg/m)':r['unit_weight_kg_m'],
             'Wt. (kg)':r['weight_kg'], 'Member':r['member']}
            for i,r in enumerate(lines,1)]


with tab_bbs:
    st.subheader("Stage 7 — Bar Bending Schedule (BBS)")
    bbs_col1,bbs_col2=st.columns(2)
    with bbs_col1:
        allowance=st.number_input("Additional lap/bend allowance (%) — reference 5%", min_value=0.0,
                                  max_value=100.0, value=5.0, step=0.5, key="bbs_allowance_pct")
    try:
        if _uls_linked_inputs.get('Flexural R/F') is None or _bbs_distribution is None:
            raise ValueError('Current flexural or distribution reinforcement unavailable')
        bbs_result=calculate_live_bbs(inputs, design_values,
            _uls_linked_inputs['Flexural R/F'], _bbs_distribution,
            _bbs_shear, _bbs_stirrups, allowance)
        if _bbs_shear_failed:
            for line in bbs_result['lines']:
                if line['mark']=='bs6':
                    line['status'] += '; live shear check NOT OK'
        result['live_bbs']=bbs_result
    except (ValueError,TypeError,KeyError,ArithmeticError,IndexError) as exc:
        bbs_result=None
        st.error(f"Cannot calculate live BBS: {exc}")
    with bbs_col2:
        st.download_button("Download editable BBS template (CSV)",
                           bbs_template_csv(bbs_result['lines']) if bbs_result else b'',
                           file_name="bbs_input_template.csv",mime="text/csv",key="bbs_template",
                           disabled=bbs_result is None or not bbs_result['quantity_coverage_complete'])
    bbs_upload=st.file_uploader("Optional: import saved BBS template",type=["csv"],key="bbs_upload")
    if bbs_result is not None:
        if bbs_upload is not None:
            try:
                saved=parse_bbs_csv(bbs_upload.getvalue())
                live={r['id']:r for r in bbs_result['lines']}
                if not bbs_result['quantity_coverage_complete']:
                    raise ValueError('Current calculated schedule is incomplete')
                for row in saved:
                    for field in ('diameter_mm','spacing_mm','cut_length_mm','bar_count'):
                        x,y=row[field],live[row['id']][field]
                        if x is None or y is None:
                            same=x is None and y is None
                        else:
                            same=math.isclose(float(x),float(y),rel_tol=1e-9,abs_tol=1e-7)
                        if not same:
                            raise ValueError('Saved CSV differs from current calculations; live values retained')
            except (ValueError,TypeError,KeyError) as exc:
                st.error(f"BBS CSV rejected: {exc}")
        edit_bbs=_bbs_display_rows(bbs_result['lines'])
        st.data_editor(edit_bbs,disabled=True,use_container_width=True,hide_index=True,
                       num_rows='fixed',key='stage7_bbs_editor',height=425,
                       column_config={'Wt./R m (kg/m)':st.column_config.NumberColumn(format='%.4f'),
                                      'Wt. (kg)':st.column_config.NumberColumn(format='%.3f'),
                                      'Total length (m)':st.column_config.NumberColumn(format='%.3f')})
        if bbs_result['quantity_coverage_complete']:
            # Preserve the existing downstream hand-off only for a complete quantity estimate.
            result['bbs']=bbs_result
            result['boq']=calculate_boq(inputs,bbs_result)
            result['reinforcement_review']=build_reinforcement_review(inputs,bbs_result)
        bm1,bm2,bm3=st.columns(3)
        complete=bbs_result['quantity_coverage_complete']
        # Display calculated subtotal even when some bar marks are unresolved.
        # Do not use a partial subtotal as a complete downstream BOQ quantity.
        net = bbs_result['net_steel_kg'] if complete else bbs_result['partial_net_steel_kg']
        extra = net * allowance / 100.0
        gross_t = (net + extra) / 1000.0
        suffix = '' if complete else ' (partial)'
        bm1.metric('Scheduled steel (before allowance)' + suffix, f'{net:,.2f} kg')
        bm2.metric('Allowance' + suffix, f'{extra:,.2f} kg')
        bm3.metric('Scheduled steel (total)' + suffix, f'{gross_t:.3f} t')
        st.dataframe([{'Bar mark':x['mark'],'Member':x['member'],
                       'Weight (kg)':round(x['weight_kg'],3) if x['weight_kg'] is not None else None,
                       'Status':x['status']} for x in bbs_result['lines']],use_container_width=True,
                     hide_index=True,height=380)
        plot=bbs_weight_chart(bbs_result)
        st.pyplot(plot)
        plt.close(plot)
        st.download_button('Download calculated BBS (CSV)',bbs_result_csv(bbs_result),
                           file_name='bbs_calculated_trial.csv',mime='text/csv',key='bbs_result')

with tab_boq:
    st.subheader("Stage 7 — Bill of Quantities (BOQ)")
    try:
        schedule = boq_excel_style_schedule(inputs)
        live_bbs = result.get('live_bbs')
        complete_bbs = live_bbs if live_bbs and live_bbs.get('quantity_coverage_complete') else None
        boq_result = calculate_boq(inputs, complete_bbs)
        boq_result['concrete_schedule'] = schedule
        result['boq'] = boq_result
        st.dataframe(
            boq_display_rows(schedule),
            hide_index=True, use_container_width=True,
            height=35 * (len(schedule['rows']) + 1) + 3,
            column_config={
                'Item Description': st.column_config.TextColumn(width='large'),
                'Nos': st.column_config.NumberColumn(format='%d'),
                'Length (m)': st.column_config.NumberColumn(format='%.3f'),
                'Width (m)': st.column_config.NumberColumn(format='%.3f'),
                'Depth/Height (m)': st.column_config.NumberColumn(format='%.3f'),
                'AREA (Sqm.)': st.column_config.NumberColumn(format='%.3f'),
                'Quantity': st.column_config.NumberColumn(format='%.2f'),
            },
        )
        st.download_button('Download calculated BOQ (CSV)', boq_schedule_csv(schedule),
                           file_name='boq_concrete.csv', mime='text/csv', key='boq_result')
    except (ValueError, TypeError, KeyError) as exc:
        st.error(f"Cannot calculate BOQ: {exc}")

with tab_rebar:
    st.subheader("Stage 8 — Reinforcement drawing review sheets")
    drawing_names = ["Box reinforcement section", "Top and bottom slab plans",
                     "Side wall elevations", "Bar mark and shape schedule", "Corner and lap reference details"]
    drawing_view = st.selectbox("Select reinforcement view", drawing_names, key="stage8_view")
    try:
        import src.reinforcement_drawings as rd
        live_data = rd.live_drawing_data(inputs, result.get('live_bbs'), design_values)
        figures = rd.live_figures(inputs, live_data)
        try:
            drawing_png = figure_png_bytes(figures[drawing_view])
        finally:
            for figure in figures.values():
                plt.close(figure)
        st.image(drawing_png, use_container_width=True,
                 caption=f"{drawing_view}: schematic review, not to scale")
        st.download_button("Download selected view (PNG)", data=drawing_png,
                           file_name="reinforcement_"+drawing_view.lower().replace(" ","_")+".png",
                           mime="image/png", key="stage8_selected_png")
        pdf_data = rd.live_review_pdf(inputs, live_data)
        st.download_button("Download 5-sheet review drawing (PDF)", data=pdf_data,
                           file_name="culvert_reinforcement_review_5_sheets.pdf",
                           mime="application/pdf", key="stage8_review_pdf")
    except Exception as exc:
        st.error(f"Could not generate reinforcement drawing: {exc}")


# The PDF is regenerated from this rerun, not from saved/reference PDF bytes.
with tab_download:
    st.subheader("Download")
    try:
        from src.design_note_report import build_design_note_pdf
        design_note_pdf = build_design_note_pdf(globals())
        st.download_button("Download Design Note (PDF)", data=design_note_pdf,
                           file_name="Design_Note_RCC_Box_Culvert.pdf", mime="application/pdf",
                           key="live_calculation_design_note_pdf", on_click="ignore")
    except Exception as exc:
        st.error(f"Design Note PDF unavailable: {exc}")


