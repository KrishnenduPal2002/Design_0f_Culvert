"""Trial reinforcement and linked demand mappings. Not an approved design method."""
import math
import warnings

# Original Design Note, page 11: comparison assumption only.
SLS_CRACK_COVER_MM = 50.0
from .calculations import (default_flexural_reinforcement_rows, calculate_flexural_reinforcement,
    calculate_uls_flexural_strength, calculate_uls_stirrup_design_table, calculate_uls_shear_strength_table,
    default_uls_stirrup_inputs, _ULS_FLEXURAL_LINKS, calculate_design_constants)
from .uls_design import shear_without_stirrups, flexural_check, reference_table, stirrup_check


def linked_demands(rows, column):
    by_id = {int(r['Excel row']): r for r in rows}
    if len(rows) != 26 or len(by_id) != 26:
        raise ValueError('Expected all 26 unique Design Moment rows')
    out=[]
    # Preserve original full-precision ULS demands separately from rounded display.
    refs = reference_table()['flexure'] if column == 'ULS Factor load' else None
    if refs is not None and len(refs) != 16:
        raise ValueError('Incomplete reference flexural demands')
    for component, section, face, _, _, _, _, ids in _ULS_FLEXURAL_LINKS:
        vals=[float(by_id[i][column]) for i in ids]
        if not all(math.isfinite(x) for x in vals):
            raise ValueError('Nonfinite linked moment')
        signed=max(vals,key=abs)
        if refs is not None:
            magnitude = abs(float(refs[len(out)]['moment_tf_m_per_m']))
            if not math.isfinite(magnitude):
                raise ValueError('Nonfinite reference moment')
            signed = math.copysign(magnitude, signed)
        out.append({'moment_tf_m_per_m':abs(signed),'signed_moment_tf_m_per_m':signed,
                    'mapped_member':component,'station_m':None})
    return out


def calculate_linked_uls_flexural_strength(inputs, *, constants, reinforcement_rows, live_demands):
    """Current linked actions, with Design!I57/M57 workbook unit convention.

    The source uses 10 kN/t (rounded engineering convention), not the exact
    SI tonne-force conversion. Preserve live depths and current bar areas;
    the rounded convention is used only for these workbook-style flexural
    checks. This is a comparison/design convention, not engineering approval.
    """
    result = calculate_uls_flexural_strength(
        inputs, constants=constants, reinforcement_rows=reinforcement_rows,
        live_demands=live_demands,
    )
    materials = calculate_design_constants(inputs, constants)['values']
    for index, row in enumerate(result['rows']):
        if index == 11:
            bar = reinforcement_rows[_ULS_FLEXURAL_LINKS[index][5]]
            radius = max(float(bar.get(f'Inner Bar-{k} (mm)') or 0) for k in (1,2))/2
            depth = float(inputs.wall_thickness_m)*1000 - materials['side_wall_outer_cover_mm'] - radius
            row['d provided (mm)'] = depth
            row['Effective depth basis'] = 'Reference outer cover plus current maximum bar radius at inner midspan'
        checked = flexural_check(
            moment_tf_m_per_m=row['Design Moment (t-m)'],
            effective_depth_mm=row['d provided (mm)'],
            provided_as_mm2_per_m=row['Ast provided (mm²/m)'],
            fck_mpa=materials['fck_mpa'], fy_mpa=materials['fy_mpa'],
            fctm_mpa=materials['fctm_mpa'], steel_modulus_gpa=materials['es_gpa'],
            tonne_force_to_kn=10.0,
        )
        row.update({
            'Xu max/d': checked['xu_max_over_d'],
            'Xu max (m)': checked['xu_max_mm']/1000.0,
            'R lim (MPa)': checked['r_lim_mpa'],
            'Ast Lim (mm²/m)': checked['as_limit_mm2_per_m'],
            'Ast min (mm²/m)': checked['as_min_mm2_per_m'],
            'd min (mm)': checked['d_min_mm'],
            'Ast Reqd. (mm²/m)': checked['as_required_mm2_per_m'],
            'Depth Check': checked['depth_check'],
            'Steel Check': ('OK' if checked['reinforcement_check']=='OK'
                            and checked['reinforcement_type']=='Under-reinforced' else 'NOT OK'),
        })
    result['depth_ok_count'] = sum(r['Depth Check']=='OK' for r in result['rows'])
    result['steel_ok_count'] = sum(r['Steel Check']=='OK' for r in result['rows'])
    result['scope_note'] += ' Workbook-style flexural equations use rounded 10 kN/t; engineer review required.'
    return result


def trial_main_steel(inputs, constants, moments):
    """Reference-first ULS trial selection; optimize changed section inputs.

    Evaluate secondary bars and retain reference maximum spacing. Only mapped tension
    faces are optimized. Serviceability and detailing remain separate checks.
    Fixed reference actions are not a new structural load analysis.
    """
    rows = default_flexural_reinforcement_rows()
    demands = linked_demands(moments, 'ULS Factor load')
    messages = []
    def checks(schedule):
        return calculate_linked_uls_flexural_strength(
            inputs, constants=constants, reinforcement_rows=schedule,
            live_demands=demands)['rows']
    def passes(check):
        return check['Depth Check'] == 'OK' and check['Steel Check'] == 'OK'
    reference = (0.25, 0.275, 0.25, 0.15, 0.15, 4)
    actual = (inputs.top_slab_thickness_m, inputs.bottom_slab_thickness_m,
              inputs.wall_thickness_m, inputs.haunch_width_m,
              inputs.haunch_height_m, inputs.haunch_count)
    materials = calculate_design_constants(inputs, constants)['values']
    optimize = (any(not math.isclose(a, b, abs_tol=1e-9) for a,b in zip(actual, reference))
                or any(not math.isclose(materials[k], v, abs_tol=1e-9) for k,v in {
                    'fck_mpa':35, 'fy_mpa':500, 'fctm_mpa':2.8, 'es_gpa':200,
                    'top_slab_bottom_cover_mm':50, 'top_slab_top_cover_mm':75,
                    'bottom_slab_cover_mm':75, 'side_wall_outer_cover_mm':75,
                    'side_wall_inner_cover_mm':50}.items()))
    for i, link in enumerate(_ULS_FLEXURAL_LINKS):
        face = link[6]
        physical = (link[5],) if i < 6 else (i-i%2, i-i%2+1)
        current = checks(rows)
        if not optimize and passes(current[i]):
            continue
        original_dia = float(rows[physical[0]][f'{face} Bar-1 (mm)'] or 10)
        original_spacing = float(rows[physical[0]][f'{face} Spacing-1 (mm)'] or 180)
        diameters = sorted(set([original_dia] + [d for d in (8,10,12,16,20,25)
                                               if optimize or d > original_dia]))
        options = [(d,s) for d in diameters
                   for s in range(75, 5*math.floor(original_spacing/5)+1, 5)]
        options.append((original_dia, original_spacing))
        # Lowest first-bar area first; retain the reference on equal area.
        options.sort(key=lambda ds: (ds[0]**2/ds[1],
                                     ds != (original_dia,original_spacing),
                                     abs(ds[0]-original_dia)))
        accepted = False
        for dia, spacing in options:
            candidate = [dict(r) for r in rows]
            for j in physical:
                candidate[j][f'{face} Bar-1 (mm)'] = float(dia)
                candidate[j][f'{face} Spacing-1 (mm)'] = float(spacing)
            try:
                verified = checks(candidate)
            except ValueError:
                continue
            if passes(verified[i]) and all(not passes(before) or passes(after)
                                           for before,after in zip(current,verified)):
                rows = candidate
                accepted = True
                break
        if not accepted:
            messages.append(f'Flexural section {i+1} {face}: no passing trial layout; engineer redesign needed')
    # Coordinate search over secondary slots, retaining the original topology
    # unless an additional bar is necessary to recover a failed strength check.
    for i, link in enumerate(_ULS_FLEXURAL_LINKS):
        face = link[6]
        physical = (link[5],) if i < 6 else (i-i%2, i-i%2+1)
        for slot in range(2, 4 if face == 'Outer' else 3):
            current = checks(rows)
            if not optimize and passes(current[i]):
                continue
            dk = f'{face} Bar-{slot} (mm)'
            sk = f'{face} Spacing-{slot} (mm)'
            old_d = float(rows[physical[0]].get(dk) or 0)
            old_s = float(rows[physical[0]].get(sk) or 180)
            if old_d == 0 and passes(current[i]):
                continue
            options = [(d, sp) for d in (8,10,12,16,20,25)
                       for sp in range(75, 5*math.floor(old_s/5)+1, 5)]
            if old_d > 0:
                options.append((old_d, old_s))
            options.sort(key=lambda ds: (ds[0]**2/ds[1], ds != (old_d,old_s)))
            for dia, spacing in options:
                candidate = [dict(r) for r in rows]
                for j in physical:
                    candidate[j][dk] = float(dia)
                    candidate[j][sk] = float(spacing)
                try:
                    verified = checks(candidate)
                except ValueError:
                    continue
                if passes(verified[i]) and all(not passes(b) or passes(a)
                                               for b,a in zip(current,verified)):
                    rows = candidate
                    break
    # Report only unresolved failures after all bar slots have been tried.
    messages = [m for m in messages if 'no passing trial layout' not in m]
    for i, check in enumerate(checks(rows)):
        if not passes(check):
            messages.append(f'Final flexural section {i+1}: strength check NOT OK')
    if optimize:
        messages.append('Trial ULS reinforcement uses fixed reference moments. Confirm actions, SLS and detailing before structural use.')
    return rows, messages


def equivalent_bar_diameter(row, face):
    """Number-weighted equivalent diameter for the current reinforcement face.

    The workbook uses sum(n*phi**2)/sum(n*phi); n = 1000/spacing
    for a one-metre strip. Absent bars contribute nothing. This does not
    verify multilayer detailing or the applicability of the crack-spacing rule.
    """
    numerator = denominator = 0.0
    for k in range(1, 4 if face == 'Outer' else 3):
        dia = float(row.get(f'{face} Bar-{k} (mm)') or 0)
        if dia == 0:
            continue
        spacing = float(row.get(f'{face} Spacing-{k} (mm)') or 0)
        if not math.isfinite(dia) or dia < 0 or not math.isfinite(spacing) or spacing <= 0:
            raise ValueError('Invalid bar diameter or spacing for SLS')
        count = 1000.0 / spacing
        numerator += count * dia**2
        denominator += count * dia
    if denominator <= 0:
        raise ValueError('No tension reinforcement for SLS')
    return numerator / denominator


def service_overrides(moments, uls_rows, bars, constants, *, inputs=None):
    # Fixed SLS demands transcribed from the original design note (display precision).
    rare=(4.787,3.144,-4.648,-5.093,-4.086,5.720,4.431,0.298,3.970,0.228,2.583,1.528,5.542,0.0,4.457,0.0)
    quasi=(1.568,0.763,1.530,1.836,1.161,2.610,1.298,0.0,0.986,0.0,0.88984,0.831,1.886,0.0,1.323,0.0)
    if len(uls_rows)!=16 or len(bars)!=16: raise ValueError('Incomplete reinforcement schedule')
    out={}
    cover_mismatch = False
    for i,link in enumerate(_ULS_FLEXURAL_LINKS):
        component,_,_,_,depth_field,j,face,_=link
        row=bars[j]; u=uls_rows[i]
        dia=max(float(row.get(f'{face} Bar-{k} (mm)') or 0) for k in range(1,4 if face=='Outer' else 3))
        if component=='Top Slab': cover=constants['top_slab_top_cover_mm' if face=='Outer' else 'top_slab_bottom_cover_mm']
        elif component=='Bottom Slab': cover=constants['bottom_slab_cover_mm']
        else: cover=constants['side_wall_outer_cover_mm' if face=='Outer' else 'side_wall_inner_cover_mm']
        # Actual face cover still defines the physical section depth.
        # Only the crack-spacing equation uses the source comparison cover.
        cover_mismatch |= not math.isclose(float(cover), SLS_CRACK_COVER_MM)
        d=float(u['d provided (mm)'])
        h=d+cover+dia/2
        # S12: the workbook's non-earth midspan depth used outer cover.
        # For live SLS use the actual inner-face cover and current wall depth.
        # Single-layer bar-centre approximation; engineer must confirm detailing.
        if i == 11 and inputs is not None:
            if component != 'Side Wall' or face != 'Inner':
                raise ValueError('Unexpected S12 reinforcement mapping')
            h=float(inputs.wall_thickness_m)*1000.0
            # Use the same effective depth as the corrected ULS section.
            d=float(u['d provided (mm)'])
        if not (0 < d < h):
            raise ValueError(f'Invalid SLS section depth at S{i+1:02d}')
        out[f'S{i+1:02d}']={'rare_moment_tf_m_per_m':rare[i],
            'quasi_moment_tf_m_per_m':quasi[i],
            'effective_depth_mm':d,'section_depth_mm':h,
            'provided_as_mm2_per_m':u['Ast provided (mm²/m)'],
            'equivalent_bar_diameter_mm':equivalent_bar_diameter(row, face),'cover_mm':SLS_CRACK_COVER_MM}
    if cover_mismatch:
        warnings.warn(
            'SLS reference comparison uses 50 mm crack cover even where actual design cover differs. '
            'Crack widths may be underestimated; engineer confirmation required before design submission.',
            RuntimeWarning, stacklevel=2)
    return out


def trial_stirrups(strength, fck, fy, theta_deg=21.8, *, diameter_mm=8.0,
                   spacing_mm=225.0, legs=5):
    """Use the reference layout inputs; resistance and detailing are checked live."""
    if not 21.8 <= float(theta_deg) <= 45.0:
        raise ValueError('Trial shear theta must be between 21.8 and 45 degrees')
    layouts = default_uls_stirrup_inputs(strength)
    for layout in layouts:
        layout.update({'Stirrup legs': legs, 'Diameter (mm)': float(diameter_mm),
                       'Spacing (mm)': float(spacing_mm), 'θ (degree)': float(theta_deg)})
    return layouts


def calculate_linked_uls_shear_strength(inputs, *, live_shear_rows, reinforcement_rows, constants):
    """Workbook Design!F117:F136 caps rho_l at 0.02; retain zero axial credit.

    Preserve actual steel area in the schedule. Only the resistance equation
    receives the capped area. No unverified axial compression credit is added.
    """
    # Use the full precision field from the same fixed shear dataset as the UI.
    expected = (259,260,261,264,265,266,*range(269,279))
    if tuple(int(r['Excel row']) for r in live_shear_rows) != expected:
        raise ValueError('Unexpected fixed shear row mapping')
    live_shear_rows = [{**r, 'Total': float(r['Design shear precise'])} for r in live_shear_rows]
    result = calculate_uls_shear_strength_table(inputs, live_shear_rows=live_shear_rows,
        reinforcement_rows=reinforcement_rows, constants=constants)
    fck = calculate_design_constants(inputs, constants)['values']['fck_mpa']
    for row in result['rows']:
        d = float(row['Effective Depth Provided (mm)'])
        area = float(row['Reinforcement (mm²/m)'])
        strength = shear_without_stirrups(design_shear_tf_per_m=row['Design Shear (t/m)'],
            provided_as_mm2_per_m=min(area, 0.02 * 1000 * d),
            effective_depth_mm=d, fck_mpa=fck)
        row.update({'ρl = As/(bw d)': strength['longitudinal_rho'], 'k': strength['k'],
            'Vmin (t/m)': strength['v_min_tf_per_m'], 'VRdc (t/m)': strength['v_rdc_tf_per_m'],
            'VRd w/o shear reinf. (t/m)': strength['resistance_tf_per_m'],
            'Shear Reinf. Requirement': 'Require' if strength['stirrups_required'] else 'Not Require'})
    result['shear_source'] = 'Fixed original design-note shear demands; not a live envelope'
    result['required_count'] = sum(r['Shear Reinf. Requirement']=='Require' for r in result['rows'])
    return result
