"""PDF export of the current Streamlit calculation snapshot. No design solver."""
import io
import math
from xml.sax.saxutils import escape
from pathlib import Path
from numbers import Real
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import BaseDocTemplate, PageTemplate, Frame, NextPageTemplate, Paragraph, Table, TableStyle, Spacer, PageBreak, Image
from reportlab.pdfbase import pdfmetrics
from reportlab.graphics.shapes import Drawing, Rect, Polygon, String, Line
from reportlab.pdfbase.ttfonts import TTFont
from matplotlib import get_data_path


def build_design_note_pdf(ctx):
    """Build a fresh report from this rerun's actual calculated objects only."""
    i=ctx['inputs']; g=ctx['g']; loads=ctx['loads']
    linked=ctx['_uls_linked_inputs']
    for key in ('Design Moment','Shear Force','Flexural R/F','Design Constants'):
        if linked.get(key) is None: raise ValueError(f'Current {key} unavailable; PDF export blocked.')
    for name in ('dead_load','springs','pressures','braking_calcs','uniform_temperature_result','moment_result','shear_result','flexural_result','dc_result','uls_flexural_result','distribution_result','shear_strength','sls','rare_rows','quasi_rows'):
        if ctx.get(name) is None: raise ValueError(f'Current {name} unavailable; PDF export blocked.')
    for mode in ('rise','fall'):
        if mode not in ctx['temperature_panels']: raise ValueError(f'Temperature {mode} unavailable')
    for name,count in [('moment_result',26),('shear_result',16),('flexural_result',16),('uls_flexural_result',16),('distribution_result',10),('shear_strength',16)]:
        if len(ctx[name]['rows'])!=count: raise ValueError(f'Incomplete {name} table')
    if len(ctx['rare_rows'])!=16 or len(ctx['quasi_rows'])!=16: raise ValueError('Incomplete SLS tables')
    fontdir=Path(get_data_path())/'fonts'/'ttf'
    pdfmetrics.registerFont(TTFont('CulvertSans',str(fontdir/'DejaVuSans.ttf')))
    pdfmetrics.registerFont(TTFont('CulvertBold',str(fontdir/'DejaVuSans-Bold.ttf')))
    buf=io.BytesIO(); page=A4; margin=30; width=page[0]-2*margin
    doc=BaseDocTemplate(buf,pagesize=A4,title='Design Note of RCC Box Culvert',author='RCC Box Culvert calculation application')
    story=[]
    normal=ParagraphStyle('normal',fontName='CulvertSans',fontSize=7.5,leading=10,spaceAfter=3)
    heading=ParagraphStyle('heading',fontName='CulvertBold',fontSize=9,leading=12,spaceAfter=5,spaceBefore=3,keepWithNext=True)
    small=ParagraphStyle('small',fontName='CulvertSans',fontSize=8,leading=11,spaceAfter=5)
    def p(t,style=normal): return Paragraph(escape(str(t)).replace('\n','<br/>'),style)
    def text(t): story.append(p(t))
    def title(t,new=False):
        if new and story: story.append(PageBreak())
        story.append(p(t,heading))
    def val(v,fmt=None):
        if v is None: return '—'
        if isinstance(v,Real) and not isinstance(v,bool):
            if not math.isfinite(v): raise ValueError('Non-finite value in calculation report')
            return format(v,fmt or '.5g')
        return str(v)
    def table(rows,columns=None,formats=None,groups=None):
        rows=list(rows)
        if not rows: text('No applicable rows.'); return
        columns=columns or [(k,k) for k in rows[0]]; formats=formats or {}
        n=len(columns); fs=7.2 if n<=10 else 5.8
        cell=ParagraphStyle('cell',fontName='CulvertSans',fontSize=fs,leading=fs+1.2,wordWrap='CJK')
        head=ParagraphStyle('head',parent=cell,fontName='CulvertBold',alignment=1)
        # Give descriptive text columns room, reserve remaining width for numeric values.
        weights=[2.2 if k in ('Member','Component','Section','Location','Face','Face / location','Position','Node No.','Earth Pressure at','Particulars','Calculation','Parameter') else 1.2 if n<=8 else 1 for k,_ in columns]
        widths=[width*w/sum(weights) for w in weights]
        matrix=[]; spans=[]
        if groups:
            for label,lo,hi in groups:
                pass
            group_row=['']*n
            for label,lo,hi in groups:
                group_row[lo]=p(label,head)
                if hi>lo: spans.append(('SPAN',(lo,0),(hi,0)))
            matrix.append(group_row)
        matrix.append([p(label,head) for _,label in columns])
        for row in rows:
            matrix.append([p(val(row[k],formats.get(k)),cell) for k,_ in columns])
        headers=2 if groups else 1
        # Merge contiguous location cells only within the same parent group.
        hierarchy={'Member','Component','Section','Location','Face','Face / location','Position','Surface'}
        for c,(key,_) in enumerate(columns):
            if key not in hierarchy: break
            start=0
            for end in range(1,len(rows)+1):
                if end==len(rows) or any(rows[end][columns[j][0]]!=rows[start][columns[j][0]] for j in range(c+1)):
                    if end-start>1 and rows[start][key] not in ('',None):
                        spans.append(('SPAN',(c,start+headers),(c,end-1+headers)))
                        for r in range(start+1,end): matrix[r+headers][c]=''
                    start=end
        t=Table(matrix,colWidths=widths,repeatRows=headers,hAlign='LEFT')
        t.setStyle(TableStyle([('GRID',(0,0),(-1,-1),.35,colors.black),('BACKGROUND',(0,0),(-1,headers-1),colors.white),('VALIGN',(0,0),(-1,-1),'MIDDLE'),('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3),('TOPPADDING',(0,0),(-1,-1),1.5),('BOTTOMPADDING',(0,0),(-1,-1),1.5),*spans]))
        story.extend([t,Spacer(1,5)])
    def kv(items):
        t=Table([[p(a),p('='),p(val(b)),p(c)] for a,b,c in items],colWidths=[width*.62,width*.035,width*.20,width*.145],hAlign='LEFT')
        t.setStyle(TableStyle([('TOPPADDING',(0,0),(-1,-1),1),('BOTTOMPADDING',(0,0),(-1,-1),1),('VALIGN',(0,0),(-1,-1),'TOP')]))
        story.append(t)
    def image(data):
        if data:
            im=Image(io.BytesIO(data)); scale=min(width/im.imageWidth,170/im.imageHeight); im.drawWidth=im.imageWidth*scale; im.drawHeight=im.imageHeight*scale; story.append(im)
    def cols(*keys): return [(k,k) for k in keys]
    # Page 1: compact portrait layout following the original design note.
    pw=A4[0]-96
    ps=ParagraphStyle('original_first',fontName='CulvertSans',fontSize=7.5,leading=10)
    ph=ParagraphStyle('original_heading',parent=ps,fontName='CulvertBold',spaceAfter=5)
    def first_heading(label):
        story.append(Paragraph('<u>'+escape(label)+'</u>',ph))
    def first_table(matrix,widths,grid=False,spans=()):
        t=Table([[p(v,ps) for v in row] for row in matrix],colWidths=widths,hAlign='LEFT')
        commands=[('VALIGN',(0,0),(-1,-1),'MIDDLE'),('TOPPADDING',(0,0),(-1,-1),1),('BOTTOMPADDING',(0,0),(-1,-1),1),('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3)]
        if grid: commands.append(('GRID',(0,0),(-1,-1),.5,colors.black))
        t.setStyle(TableStyle(commands+list(spans))); story.append(t)
    def f(v,unit=''): return val(v)+(' '+unit if unit else '')
    first_heading('Geometric Parameters')
    left=[('Clear Width of cell',f(i.clear_width_m,'m')),('Total Length Of Structure',f(i.length_m,'m')),('Effective Single Span',f(ctx['effective_span_m'],'m')),('No. of cell',f(i.number_of_cells)),('Total Width',f(i.total_width_m,'m')),('Top Slab Thickness',f(i.top_slab_thickness_m,'m')),('Bot. Slab Thickness',f(i.bottom_slab_thickness_m,'m')),('Height of Earth Cushion',f(i.earth_cushion_m,'m'))]
    right=[('Clear Height of Cell',f(i.clear_height_m,'m')),('C/C Height of structure',f(i.centreline_height_m,'m')),('Side Wall Thickness',f(i.wall_thickness_m,'m')),('Wearing Coat',f(ctx['wearing_coat_mm'],'mm')),('Haunch size',f'{i.haunch_width_m*1000:g} mm x {i.haunch_height_m*1000:g} mm' if i.haunch_count else 'None'),('Int. wall Thickness',f(i.internal_wall_thickness_m,'m')),('MS Railing Width',f(i.ms_railing_width_m,'m')),('','')]
    first_table([[a,'=',b,c,'=' if c else '',d] for (a,b),(c,d) in zip(left,right)],[128,12,72,133,12,130])
    story.append(Spacer(1,5)); first_heading('Basic Parameters')
    basic=[('Angle of internal friction of soil, φ',f(ctx['soil_friction_angle_deg'],'Deg')),('Coefficient of Earth Pressure at Rest',f(ctx['k0'])),('Density of Backfill',f(ctx['soil_density'],'t/m³')),('Density of wearing coarse',f(ctx['wearing_course_density'],'t/m³')),('Density of Concrete',f(ctx['concrete_density_tf_m3'],'t/m³')),('Live Load Surcharge',f(ctx['surcharge_height'],'m')),('Safe Bearing Capacity',f(ctx['safe_bearing_capacity'],'t/m²')),('Modulus of Subgrade Reaction',f(ctx['frame_k'],'t/m³')),('Density of Concrete',f(ctx['concrete_density_tf_m3'],'t/m³')),('Grade of Concrete',i.concrete_grade),('Grade of Steel',i.steel_grade),('Modulus of Elasticity of steel, Es',f(ctx['steel_modulus_reference'],'MPa')),('Modulus of Elasticity of concrete, Ec',f(ctx['concrete_modulus_reference'],'MPa'))]
    first_table([[a,'=',b,('Reference: corresponding to 25mm settlement and pressure - 2.5 times (SBC)' if j==6 else '')] for j,(a,b) in enumerate(basic)],[190,12,100,185],spans=[('SPAN',(3,6),(3,7))])
    story.append(Spacer(1,12)); first_heading('Calculation of dead load and SIDL')
    story.append(p('Dead Load of Box per meter width',ps)); story.append(Spacer(1,5))
    d=ctx['dead_load']; matrix=[['Sl. No.','Member','Nos.','Length (m)','Breadth (m)','Height (m)','Density (t/m³)','Weight (t)','']]
    for j,r in enumerate(d['rows']):
        matrix.append([str([1,2,3,4,4,5,6,7,8][j] if j<9 else j+1),r['Member'],f(r['Nos']),f(r['Length (m)']),f(r['Section area used (m²)'] if r['Method']=='Area' else r['Breadth (m)']),'m²' if r['Method']=='Area' else f(r['Height (m)']),f(r['Density (t/m³)']),format(r['Weight (t)'],'.2f'),''])
    spans=[]
    for label,key,unit in [('Total Weight on structure','total_weight_tf','t'),('Area of base slab','base_slab_area_m2','m²'),('DL Base Pressure','dead_load_base_pressure_tf_m2','t/m²'),('LL Base Pressure (estimated)','live_load_base_pressure_tf_m2','t/m²'),('Total Base Pressure','total_base_pressure_tf_m2','t/m²')]:
        j=len(matrix); matrix.append([label,'','','','','','',format(d[key],'.2f'),unit]); spans.append(('SPAN',(0,j),(6,j)))
    first_table(matrix,[34,77,29,49,52,49,62,62,42],True,spans)
    story.append(p(f"Total Base Pressure {'<' if d['total_base_pressure_tf_m2']<d['safe_bearing_capacity_tf_m2'] else '≥'} {d['safe_bearing_capacity_tf_m2']:g} t/m² (Assumed Base Pressure)",ps))
    story.append(Spacer(1,10)); first_heading('Idealised Structure for Analysis')
    story.append(p('Idealisation has been done at centreline of structure for 1m strip',ps))
    schematic=Drawing(pw,100)
    x,y=20,12; W=330; H=min(78,W*i.centreline_height_m/ctx['effective_span_m'])
    schematic.add(Rect(x,y,W,H,fillColor=None,strokeColor=colors.grey,strokeWidth=.7))
    for j in range(17):
        xx=x+W*j/16
        schematic.add(Polygon([xx,y,xx-3,y-5,xx+3,y-5],fillColor=None,strokeColor=colors.grey,strokeWidth=.5))
    story.append(schematic)
    story.append(NextPageTemplate('remaining'))
    title('Calculation of spring constant',True)
    title('Modulus of subgrade reaction for granular soils, ηₕ')
    table(ctx['spring_soil_rows'],cols('Sl. No.','Soil Type','N (Blows/30 cm)','Dry','Submerged'),
          groups=[('Range of ηₕ (kN/m³ × 10³)',3,4)])
    title('Spring stiffness — 1 m longitudinal strip')
    image(ctx.get('spring_schematic_png'))
    text('Effective tributary width bᵢ = (Lleft + Lright)/2; missing end-node length = 0.')
    text('Tributary area Aᵢ = bᵢ × B; B = 1.00 m. Spring constant Kᵢ = kᵥ × Aᵢ = kᵥ × bᵢ × B.')
    text(f"Active vertical modulus kᵥ = {ctx['springs']['subgrade_reaction_modulus_tf_m3']:,.4f} tf/m³.")
    table(ctx['springs']['rows'],cols('S.No.','Node No.','Eff. Width (m)','Spring constant (t/m)'),{'Eff. Width (m)':'.4f','Spring constant (t/m)':'.2f'})
    for spring_line in ctx['spring_formula_lines']:
        text(spring_line)
    # Keep the enlarged spring calculation together and preserve the existing
    # earth-pressure/braking layout on the following page.
    story.append(PageBreak())

    pr=ctx['pressures']
    # Reference-style wall section; pressure arrow lengths use live schedule.
    ep=Drawing(width,235); rr=pr['rows']
    def el(x1,y1,x2,y2,dash=False,w=.55):
        ep.add(Line(x1,y1,x2,y2,strokeColor=colors.black,strokeWidth=w,strokeDashArray=[2,2] if dash else None))
    def et(x,y,t,anchor='start',bold=False):
        ep.add(String(x,y,t,fontName='CulvertBold' if bold else 'CulvertSans',fontSize=6.5,textAnchor=anchor))
    def ea(x1,y,x2):
        el(x1,y,x2,y); el(x2,y,x2-3,y+1.5); el(x2,y,x2-3,y-1.5)
    x=250; top=215; bot=24; H=top-bot
    total=i.top_slab_thickness_m+i.clear_height_m+i.bottom_slab_thickness_m
    scale=H/total; wall=i.wall_thickness_m*scale
    yt=top-i.top_slab_thickness_m*scale; yb=bot+i.bottom_slab_thickness_m*scale
    hx=i.haunch_width_m*scale if i.haunch_count else 0; hy=i.haunch_height_m*scale if i.haunch_count else 0
    inner=x+wall; end=x+100
    outline=[(end,top),(x,top),(x,bot),(end,bot)]
    inside=[(end,yt),(inner+hx,yt),(inner,yt-hy),(inner,yb+hy),(inner+hx,yb),(end,yb)]
    for path in (outline,inside):
        for aa,bb in zip(path,path[1:]): el(*aa,*bb,w=1.1)
    cl=x+wall/2; ct=(top+yt)/2; cb=(bot+yb)/2
    el(cl,cb,cl,ct,True); el(cl,ct,end,ct,True); el(cl,cb,end,cb,True)
    et(cl-3,(ct+cb)/2,'C/L','end'); et(end-18,ct+3,'C/L'); et(end-18,cb-8,'C/L')
    for yy,label in [(ct,'at C/L of Top Slab'),(yt-hy,'at face of Top Haunch'),((yt+yb)/2,'at mid of Web'),(yb+hy,'at face of Bottom Haunch'),(cb,'at C/L of Bottom Slab')]:
        el(inner,yy,end,yy,True); et(end+3,yy+2,label)
    pressures=[float(r['Earth Pressure (t/m²)']) for r in rr]; pmax=max(pressures+[1e-9]); sur=max(0,float(pr['surcharge_pressure_tf_m2']))
    factor=125/max(pmax+sur,1e-9); sx=x-sur*factor
    # Linear pressure profile interpolated between the schedule endpoints.
    ptop=max(0,pressures[0]); pbot=max(0,pressures[-1]); xt=sx-ptop*factor; xb=sx-pbot*factor
    el(xt,top,xb,bot); el(sx,top,sx,bot); el(xt,top,x,top); el(xb,bot,x,bot)
    for j in range(21):
        q=j/20; yy=top-H*q; xx=xt+(xb-xt)*q
        if xx<sx-.1: ea(xx,yy,sx)
        if sx<x-.1: ea(sx,yy,x)
    et(8,222,f"Surcharge ( {ctx['surcharge_height']:g} m )",bold=True); el(110,224,x-8,224); el(x-8,224,x-8,top)
    et(8,151,'Earth Pressure',bold=True); el(76,153,105,153); el(105,153,(xt+xb)/2,top-H*.45)
    et(width/2,5,'Earth Pressure Diagram','middle',True)
    story.append(ep)
    title('Earth Pressure per meter width'); table(pr['rows'],cols('S.No.','Earth Pressure at','H (m)','Earth Pressure (t/m²)'))
    kv([('LL Surcharge Pressure',pr['surcharge_pressure_tf_m2'],'t/m²'),('Horizontal Pressure on Side Wall Due to Earth Cushion',pr['cushion_pressure_tf_m2'],'t/m²')])
    title('Live Load Surcharge — Three Load Cases')
    text('Pₛ = K₀ × γ × hₛ')
    text(f"Pₛ = {pr['k0']:.4g} × {pr['backfill_density_tf_m3']:.4g} × "
         f"{pr['surcharge_equivalent_height_m']:.4g} = {pr['surcharge_pressure_tf_m2']:.4f} t/m²")
    table(pr['surcharge_cases'],cols('Load Case','Left Wall (t/m²)','Right Wall (t/m²)'),
          {'Left Wall (t/m²)':'.4f','Right Wall (t/m²)':'.4f'})
    image(ctx['surcharge_case_png'])
    # text('Earth pressure acts on both walls; the table lists additional surcharge only. Earth cushion is separate. These diagrams are unfactored and not new structural-analysis load cases.')
    title('Braking Force',True); text('As per Cl. 211.2, IRC 6-2017, braking force shall be 20% for first two lanes plus 5% for lanes in excess of two.')
    for r in ctx['braking_calcs']['cases']:
        title(r['Case']); kv([(r['Main force label'],r['Main force (t)'],'t'),('Force due to class A',r['Class A force (t)'],'t'),('Total horizontal force',r['Total horizontal force (t)'],'t'),('Braking force',r['Braking force (t/m)'],'t/m'),('Moment due to braking',r['Moment due to braking (t-m/m)'],'t-m/m')])
    # Portrait temperature sheets, using the current calculation snapshot.
    story.extend([NextPageTemplate('first'), PageBreak()])
    ts=ParagraphStyle('thermal',fontName='CulvertSans',fontSize=8,leading=11)
    th=ParagraphStyle('thermal_heading',parent=ts,fontName='CulvertBold',spaceAfter=5)
    def tt(label): story.append(p(label,th))
    def tx(label): story.append(p(label,ts))
    def thermal_lines(items):
        matrix=[[p(x,ts) for x in (label,'=' if value else '',value,note)] for label,value,note in items]
        t=Table(matrix,colWidths=[pw*.49,pw*.035,pw*.19,pw*.285],hAlign='LEFT')
        t.setStyle(TableStyle([('VALIGN',(0,0),(-1,-1),'TOP'),('TOPPADDING',(0,0),(-1,-1),1),('BOTTOMPADDING',(0,0),(-1,-1),1),('LEFTPADDING',(0,0),(-1,-1),1),('RIGHTPADDING',(0,0),(-1,-1),2)]))
        story.append(t)
    def thermal_diagram(panel):
        # Draw the source profile as superposed rectangular/triangular zones.
        d=Drawing(pw,160); h=float(panel['slab_thickness_m']); rows={r['Zone']:r for r in panel['rows']}; rise=panel['mode']=='rise'; sign=1 if rise else -1
        x=pw*.53; bot=16; H=125; top=bot+H; mid=bot+H/2; scale=H/h
        def line(x1,y1,x2,y2,dash=False): d.add(Line(x1,y1,x2,y2,strokeColor=colors.black,strokeWidth=.65,strokeDashArray=[2,2] if dash else None))
        def label(xx,yy,t,anchor='start',bold=False): d.add(String(xx,yy,str(t),fontName='CulvertBold' if bold else 'CulvertSans',fontSize=7,textAnchor=anchor))
        def t(n): return float(rows[f'F{n}']['t (m)'])
        def v(n): return float(rows[f'F{n}']['ΔT (°C)'])
        def arrow(n,start,end):
            r=rows[f'F{n}']; yy=top-r['Acting at (m)']*scale if r['Face']=='Top' else bot+r['Acting at (m)']*scale
            line(start,yy,end,yy); line(end,yy,end-sign*5,yy+2.5); line(end,yy,end-sign*5,yy-2.5); label(end+sign*5,yy-2,f'F{n}','start' if rise else 'end',True)
        def dim(a,b,n):
            xx=x-sign*18; line(xx,a,xx,b)
            for yy,ss in [(a,1 if b>a else -1),(b,1 if a>b else -1)]: d.add(Polygon([xx,yy,xx-2.4,yy+ss*5,xx+2.4,yy+ss*5],fillColor=colors.black,strokeColor=None))
            label(xx-sign*5,(a+b)/2-2,f'{t(n):.4g}','end' if rise else 'start')
        line(x,bot,x,top); line(x-145,mid,x+145,mid)
        # Widths follow the current zone temperatures; minimum bottom width keeps the small rise leg legible.
        k=125/max(v(1)+v(2),1e-9); split=x+sign*k*v(1); tip=x+sign*k*(v(1)+v(2)); z=top-t(1)*scale; z2=z-t(3)*scale
        line(x,top,tip,top); line(tip,top,split,z); line(split,z,x,z2); line(x,z,split,z,True); line(split,z,split,top,True)
        label(x+sign*10,top+4,f'{v(1):g}','middle'); label(tip-sign*12,top+4,f'{v(2):g}','middle')
        label(x+(split-x)*.35,top-12,'1'); label(split+(tip-split)*.3,top-12,'2'); label(x+sign*12,z-9,'3')
        arrow(1,x+sign*9,split+sign*35); arrow(2,split+sign*10,tip+sign*10); arrow(3,x+sign*8,split+sign*18)
        dim(top,z,1); dim(z,z2,3)
        if rise:
            end=x+max(25,k*v(4)); zb=bot+t(4)*scale; line(x,zb,end,bot); line(x,bot,end,bot); label(end,bot-10,f'{v(4):g}','middle'); label(x+5,zb-12,'4'); arrow(4,x+8,end+30); dim(zb,bot,4)
        else:
            zb=bot+t(5)*scale; zb2=zb+t(6)*scale; bs=x-sign*0+sign*k*v(5); bt=x+sign*k*(v(4)+v(5)); line(x,bot,bt,bot); line(bt,bot,bs,zb); line(bs,zb,x,zb2); line(bs,bot,bs,zb,True); line(bs,zb,x,zb,True)
            label(bt+8,bot-10,f'{v(4):g}','middle'); label(x-4,bot-10,f'{v(5):g}','middle'); label((bt+bs)/2,bot+3,'4'); label(x-8,bot+3,'5'); label(x-8,zb+7,'6')
            arrow(4,bs-10,bt-25); arrow(5,x-5,bt-5); arrow(6,x-5,bs-35); dim(zb2,zb,6); dim(zb,bot,5)
        story.append(d)
    tt('Temperature Effect')
    tx('Calculation of temperature effect ; As per IRC - 6: 2017 clause 215')
    tt('Effect of temperature gradient')
    tx('                 F = Ec α Δt A')
    thermal_lines([('Ec     Modulus of Elasticity of concrete',f"{ctx['temp_e']:.2E} t/m²",''),('α       Coefficient of thermal Expansion',f"{ctx['temp_alpha']:.2E} /°C",'As per cl. 215.4 of IRC 6:2017'),('Δt      Temperature Difference','',''),('A       Cross section Area where temp. difference is Δt','',''),('h       Average thickness of deck slab',f"{i.top_slab_thickness_m:g} m",'')])
    for mode in ('rise','fall'):
        story.append(Spacer(1,5)); tt('Temperature '+mode.capitalize()); panel=ctx['temperature_panels'][mode]
        thermal_diagram(panel)
        keys=['Zone','ΔT (°C)','b (m)','t (m)','A=b×t (m²)','Force F (t)','Acting at (m)','Eccentricity e (m)']
        labels=['S.No.','Δt','b','t','A = b × t','Force, F (t)','Acting at (m)','Eccentricity e (m)']
        matrix=[[p(l,th) for l in labels]]+[[p(val(r[k],'.2f' if k=='Force F (t)' else '.4g'),ts) for k in keys] for r in panel['rows']]
        t=Table(matrix,colWidths=[pw*z/8.6 for z in [0.8,.8,.7,.8,1,1.1,1.5,1.9]],hAlign='LEFT')
        t.setStyle(TableStyle([('GRID',(0,0),(-1,-1),.55,colors.black),('VALIGN',(0,0),(-1,-1),'MIDDLE'),('TOPPADDING',(0,0),(-1,-1),1),('BOTTOMPADDING',(0,0),(-1,-1),1),('LEFTPADDING',(0,0),(-1,-1),3),('RIGHTPADDING',(0,0),(-1,-1),3)])); story.append(t)
        thermal_lines([('Σ F',f"{panel['total_force_t']:.2f} t",''),('Σ F×e',f"{panel['net_moment_t_m']:.3f} t-m",'')])
        if mode=='rise':
            tx('e = Eccentricity of force from the centroidal axis of force')
            tx('Free curvature moment                 M = EIα ΔT/h')
        thermal_lines([('Equivalent Temp. difference, ΔT',f"{panel['equivalent_delta_t_c']:.3f} °C",'')])
    story.extend([NextPageTemplate('remaining'),PageBreak()]); tt('Effect of uniform temperature'); tx('(As per Clause - 215.2, IRC-6:2017)'); tx('for RCC Structure')
    u=ctx['uniform_temperature_result']
    thermal_lines([(label,f"{value:.2E} {unit}" if unit=='t/m²' else f"{value:.1f} {unit}",note) for label,value,unit,note in [('Maximum shade air temperature',ctx['max_air'],'°C','fig. 15 of IRC 6:2017'),('Minimum shade air temperature',ctx['min_air'],'°C','fig. 16 of IRC 6:2017'),('Modulus of Elasticity of concrete considering creep',ctx['creep_e'],'t/m²','Cl. 7.8 (5): IRC 112:2020'),('Difference between Maximum & Minimum Air temperature',u['shade_air_difference_c'],'°C',''),('Bridge temperature at the time of restraint, Max',ctx['bridge_max'],'°C',''),('Bridge temperature at the time of restraint, Min',ctx['bridge_min'],'°C','As per 215.2 (table 15): IRC 6:2017'),('Load effect due to temperature rise',u['temperature_rise_c'],'°C',''),('Load effect due to temperature fall',u['temperature_fall_c'],'°C','')]])
    tx(f"For the full-modulus reference analysis, temperature rise and fall are reduced by the adopted creep application factor ({u['application_factor']:.4f}) to include the effect of creep.")
    thermal_lines([('Temp. rise for applying in analysis',f"{u['applied_rise_c']:.1f} °C",''),('Temp. fall for applying in analysis',f"{u['applied_fall_c']:.1f} °C",'')])
    title('Design moment due to different load combination'); text('Sign convention\n+ve MZ: Moment causing tension at top of the member (positive local y-axis).\n-ve MZ: Moment causing tension at bottom of the member (negative local y-axis).')
    mcols=[('Member','Location'),('Location','Section'),('Face','Face')]+[(f'{a} {b}',b) for a,bs in [('ULS',('Normal','LL','Factor load')),('Rare',('Normal','LL','Total')),('Quasi',('Normal','LL','Total'))] for b in bs]
    table(ctx['moment_result']['rows'],mcols,{k:'.4f' for k,_ in mcols[3:]},[('Location',0,2),('ULS — Total BM (t-m/m)',3,5),('Rare Combination — Total BM (t-m/m)',6,8),('Quasi-Permanent — Total BM (t-m/m)',9,11)])
    title('Design shear force',True); table(ctx['shear_result']['rows'],[('Member','Location'),('Location','Section'),('Face','Face'),*cols('Normal','LL','Total')],{k:'.4f' for k in ('Normal','LL','Total')},[('Location',0,2),('ULS — Total SF (t/m)',3,5)])
    title('CB Loading Dispersion',True)
    cb = ctx['cb_loading_parameters']
    text('Weight of crash barrier and parapet: ' + cb['Weight of crash barrier and parapet'])
    text('a-distance from nearest support     |     dist (L)- Distance from left support')
    text('b_eff = α a (1 − a/l₀) + b₁')
    kv([(key, cb[key], '') for key in ('b/l₀','b₁','w_c','Impact Factor','x inc.','α')])
    cb_rows = ctx['cb_loading_rows']
    cb_columns = ctx['_cb_columns']
    if len(cb_rows) != 8 or len(cb_columns) != 9:
        raise ValueError('Incomplete CB Loading Dispersion schedule')
    table(cb_rows, cols(*cb_columns), groups=[('LOAD CASE 1',0,8)])
    text('No distribution through the slab in the direction of span (assumed)')
    text('But in case of fill, distribution will be at slope not greater than 1 V : 1/2 H')

    title('Flexural R/F detail of RCC Box',True)
    rf=[('Component','Component'),('Section','Section'),('Position','Location'),('Calculated Inner (mm²/m)','Reinforcement Provided at inner face (mm²/m)'),('Calculated Outer (mm²/m)','Reinforcement Provided at outer face (mm²/m)')]
    for face,count in [('Inner',2),('Outer',3)]:
        for j in range(1,count+1): rf.extend([(f'{face} Bar-{j} (mm)',f'Bar-{j}'),(f'{face} Spacing-{j} (mm)','Spacing')])
    table(ctx['flexural_result']['rows'],rf,{'Calculated Inner (mm²/m)':'.2f','Calculated Outer (mm²/m)':'.2f'},[('',0,4),('Reinforcement Provided at inner face',5,8),('Reinforcement Provided at outer face',9,14)])
    title('Design Constants',True); dc=ctx['dc_result']; v=dc['values']
    kv([(label,v[key],unit) for label,key,unit in [('fy','fy_mpa','MPa'),('fck','fck_mpa','MPa'),('Es','es_gpa','GPa'),('Ecm','ecm_gpa','GPa'),('m','modular_ratio_reference',''),('fctm','fctm_mpa','MPa'),('Top Slab bottom','top_slab_bottom_cover_mm','mm'),('Top Slab','top_slab_top_cover_mm','mm'),('Bottom Slab','bottom_slab_cover_mm','mm'),('Side Slab Outer Face','side_wall_outer_cover_mm','mm'),('Side Slab Inner Face','side_wall_inner_cover_mm','mm')]])
    text('Es: Cl. 6.2.2 IRC 112:2020; Ecm: Table 6.5, IRC 112:2020; m = Es/Ecm'); table(dc['rows'])
    title('Check for strength (ULS : Basic Combination) (Max. Bending Moment)'); text('Xu max/d = 0.0035 / (0.0035 + 0.87 fy/Es)\nR lim = 0.36 fck (Xu max/d) [1 − 0.416 (Xu max/d)]\ndmin = √(Mu / (R lim × b))')
    table(ctx['uls_flexural_result']['rows'],[(k,{'Depth Check':'Check','Steel Check':'Check','d min (mm)':'dmin (mm)','d provided (mm)':'dprovided (mm)','Ast min (mm²/m)':'Astmin (mm²/m)'}.get(k,k)) for k in ['Component','Section','Face','Xu max/d','Xu max (m)','R lim (MPa)','d min (mm)','d provided (mm)','Depth Check','Design Moment (t-m)','Ast Reqd. (mm²/m)','Ast Lim (mm²/m)','Ast min (mm²/m)','Ast provided (mm²/m)','Steel Check']])
    title('Distribution Reinforcement',True); text('Transverse steel — as per Cl. 16.6.1.1(3), IRC 112:2020, at least 20% of tension steel.')
    table(ctx['distribution_result']['rows'],[('Member','S.No.'),('Surface','Surface'),('Position','Location'),('Required As (mm²/m)','Ast Reqd. (mm²/m)'),('Diameter (mm)','Dia'),('Spacing (mm)','Spacing'),('Provided As (mm²/m)','mm²/m'),('Check','Check')],groups=[('Transverse steel',0,3),('Reinf. Provided',4,6),('',7,7)])
    title('Check for strength (ULS : Basic Combination) (Max. Shear force)'); text('Shear resistance without shear reinf. — As per Cl. 10.3.2, IRC 112:2020.'); text('Original design note: top slab designed on the basis of effective width need not be checked for shear (Cl. 305.16 2(ii), as cited in the reference). Applicability requires review.')
    sh=ctx['shear_strength']; table(sh['rows'],[(k,{'ρl = As/(bw d)':'ρl = Asl/bwd'}.get(k,k)) for k in sh['columns']])
    title('Shear reinforcement',True)
    if sh['required_count']:
        st=ctx.get('stirrup_table')
        if st is None: raise ValueError('Current stirrup check unavailable')
        table(st['rows'],[(k,k) for k in st['columns']])
        if st['fail_count']:
            text(f"Shear reinforcement checks not satisfied: {st['fail_count']}")
    else: text('No shear-critical sections in the current schedule.')
    title('Check for stress (SLS : Rare Combination)'); text(f"For Short Term Effect — Modular Ratio, m = {ctx['sls']['materials']['es_gpa']/ctx['sls']['materials']['ecm_gpa']:.2f}")
    text('xu = [−m Ast + √((m Ast)² + 2 b d m Ast)] / b\nIcr = b xu³/3 + m Ast (d − xu)²\nConcrete stress = M xu/Icr; permissible = 0.48 fck\nTensile stress = m M (d − xu)/Icr; permissible = min(0.8 fyk, 300 MPa)')
    table(ctx['rare_rows'],[(k,lab) for k,lab in [('Component','Component'),('Section','Section'),('Face / location','Face / location'),('A_st provided (mm²/m)','Ast provided (mm²)'),('x_u (mm)','xu (in mm)'),('I_cr (m⁴)','2nd MOI, Icr (m⁴)'),('Moment (t·m/m)','Moment (t-m)'),('Concrete stress (t/m²)','Comp. Stress (t/m²)'),('Concrete limit (t/m²)','Permissible'),('Steel stress (t/m²)','Tensile Stress (t/m²)'),('Steel limit (t/m²)','Permissible'),('Check','Check')]])
    title('Check for crack width (SLS : Quasi-Permanent Combination)',True)
    text('As per clause 12.3.4 IRC 112:2020\nSurface crack width, Wk = Sr,max (εsm − εcm)\nSr,max: Maximum crack spacing; εsm: Mean strain in reinforcement; εcm: Mean strain in concrete between cracks.\nεsm − εcm = [σsc − kt (fct,eff/ρp,eff)(1 + αe ρp,eff)]/Es ≥ 0.6 σsc/Es\nσsc: Stress in tension reinforcement assuming cracked section; αe: Modular ratio.\nρp,eff = As/Ac,eff; Ac,eff: lesser of 2.5(h−d), (h−x/3), h/2.\nkt = 0.5; k1 = 0.8 for deformed bar; k2 = 0.5 for bending.\nSr,max = 3.4 c + 0.425 k1 k2 Φ/ρp,eff, where bonded reinforcement spacing ≤ 5(c + Φ/2).\nΦeq = (n1 Φ1² + n2 Φ2²)/(n1 Φ1 + n2 Φ2)')
    table(ctx['quasi_rows'],[(k,lab) for k,lab in [('Component','Component'),('Section','Section'),('Face / location','Face / location'),('A_st (mm²/m)','Ast (mm²)'),('A_c,eff (mm²/m)','Ac,eff (mm²)'),('ρ_p,eff','ρp,eff'),('Φ_eq (mm)','Φeq'),('Clear cover (mm)','Clear Cover (mm)'),('5(c + Φ/2) (mm)','S<= 5 (c+Φ/2)'),('S_r,max (mm)','Sr max (mm)'),('Quasi moment (tf·m/m)','Quasi Permanent Moment (t-m)'),('σ_sc (MPa)','σsc (MPa)'),('ε_sm − ε_cm','εsm − εcm'),('Crack width (mm)','Crack width (mm)')]])
    def footer(c,d):
        c.setFont('CulvertSans',8); c.setFillColor(colors.HexColor('#475569')); c.drawString(margin,16,'RCC Box Culvert'); c.drawRightString(page[0]-margin,16,f'Page {d.page}')
    doc.addPageTemplates([PageTemplate(id='first',pagesize=A4,frames=[Frame(48,30,A4[0]-96,A4[1]-60,leftPadding=0,rightPadding=0,topPadding=0,bottomPadding=0)]),PageTemplate(id='remaining',pagesize=page,frames=[Frame(margin,30,page[0]-2*margin,page[1]-60,leftPadding=0,rightPadding=0,topPadding=0,bottomPadding=0)],onPage=footer)])
    doc.build(story)
    return buf.getvalue()
