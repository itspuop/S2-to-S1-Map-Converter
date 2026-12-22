"""Source 2 to Source 1 conversion scaffold.

Important: VMAP is a DMX document, not a list of VMF brushes. This tool deliberately
uses geometry exports (OBJ/glTF) for deterministic geometry conversion rather than
pretending that arbitrary raw VMAP files can be parsed with regular expressions.
"""
from __future__ import annotations
import csv, json, re, shutil, subprocess, time, traceback
from pathlib import Path
from dataclasses import dataclass, asdict
from .dmx_binary import parse_binary_v9, summarize_graph, extract_transform_records, DMXError
from .model_inventory import build_model_instance_inventory, write_model_instance_inventory
from .model_pipeline import process_model_instances, process_geometry_mesh_models, build_prop_entities, extract_smd_material_names
from .vmap_export import export_vmap_to_vmf
from .materials import convert_vmat_references, scan_dmx_material_references, collect_vmat_references, stage_materials_to_game
from .entity_conversion import build_entity_conversion, append_entity_blocks, append_worldspawn_properties
from .entity_substitutions import load_entity_substitutions

@dataclass
class Report:
    source: str
    output: str
    status: str = "started"
    warnings: list[str] = None
    errors: list[str] = None
    counts: dict = None
    def __post_init__(self):
        self.warnings = self.warnings or []
        self.errors = self.errors or []
        self.counts = self.counts or {}

def project_root_for_map(map_path: Path) -> Path:
    """Resolve an addon root when the selected VMAP lives in its conventional maps/ folder."""
    parent = map_path.parent
    if parent.name.lower() == 'maps' and parent.parent.is_dir():
        return parent.parent
    return parent


def project_root_for_input(input_path: Path) -> Path:
    """Resolve the addon root when a user selects the maps/, models/, or materials/ subfolder."""
    if input_path.is_dir() and input_path.name.lower() in {'maps', 'models', 'materials'}:
        parent = input_path.parent
        if (parent / 'materials').is_dir() or (parent / 'models').is_dir() or (parent / 'maps').is_dir():
            return parent
    return project_root_for_map(input_path)


def discover_inputs(path: Path):
    if path.is_file(): return [path]
    # Include editable model sources: the model pipeline supports standalone DMX/FBX,
    # and folder mode must discover them just as the single-file picker does.
    exts={'.vmap','.vmap_c','.dmx','.fbx','.obj','.gltf','.glb','.ply','.stl'}
    return sorted(p for p in path.rglob('*') if p.is_file() and (p.suffix.lower() in exts or p.name.endswith('_c')))

def filter_project_inputs(path: Path, files: list[Path]) -> list[Path]:
    """Avoid processing model sidecars twice when a VMAP drives the project conversion.

    In a project-folder run, referenced DMX/FBX assets are resolved and compiled by
    the VMAP model-instance pipeline. They should only be treated as standalone
    conversion inputs when no editable VMAP is present.
    """
    if path.is_dir() and any(detect_kind(item) == 'editable_vmap' for item in files):
        return [item for item in files if detect_kind(item) != 'model_source']
    return files


def detect_kind(p: Path):
    n=p.name.lower()
    if n.endswith('.vmap_c'): return 'compiled_vmap'
    if p.suffix.lower()=='.vmap': return 'editable_vmap'
    if p.suffix.lower() in ('.obj','.gltf','.glb','.ply','.stl'): return 'geometry_export'
    if p.suffix.lower() in ('.fbx','.dmx'): return 'model_source'
    if n.endswith(('.vmat_c','.vtex_c','.vmdl_c')): return 'compiled_asset'
    return 'unknown'

def _printable_strings(data: bytes, min_len: int = 4) -> list[str]:
    """Recover readable ASCII tokens from binary DMX/VMAP without pretending to decode the graph."""
    return [m.decode('latin1', errors='ignore') for m in re.findall(rb'[\x20-\x7e]{%d,}' % min_len, data)]

def scan_vmap_text(path: Path):
    """Inventory text or binary-DMX VMAP references; not a full geometry parser."""
    data=path.read_bytes()
    strings=_printable_strings(data)
    lower=data[:300].lower()
    encoding_header = strings[0] if strings and strings[0].startswith('<!-- dmx encoding') else ''
    def refs(ext):
        vals=set()
        for token in strings:
            t=token.replace('\\','/')
            # References can be embedded in longer printable strings, so extract paths.
            for match in re.findall(r'(?i)(?:[a-z0-9_ .()\-]+/)*[a-z0-9_ .()\-]+\.'+ext+r'(?=$|[\s\"\x00])', t):
                val=match.strip().strip('"').replace('\\','/')
                if '/' in val or val.lower().endswith('.'+ext): vals.add(val)
        return sorted(vals, key=str.lower)
    result = {
        'file':path.name,
        'bytes':len(data),
        'format_header':encoding_header,
        'encoding':'binary DMX' if b'dmx encoding binary' in lower else ('text DMX' if b'dmx encoding' in lower else 'unknown'),
        'material_references':refs('vmat'),
        'model_references':refs('vmdl'),
        'texture_references':refs('vtex'),
        'note':'String-level reference inventory only.'
    }
    if b'dmx encoding binary 9 format vmap' in lower or b'dmx encoding binary_seqids 9 format vmap' in lower:
        try:
            graph = parse_binary_v9(path)
        except DMXError as parse_error:
            result['dmx_parsed'] = False
            result['dmx_parse_error'] = str(parse_error)
            result['note'] = 'Binary DMX header detected, but the file is incomplete or malformed; references were inventoried from readable strings. Geometry and transforms are not decoded.'
            return result
        summary = summarize_graph(graph)
        transforms = extract_transform_records(graph)
        # Include the VMAP prefix asset list, which is more authoritative than string scanning.
        prefix_refs = []
        for prefix in graph.get('prefix', []):
            values = prefix.get('map_asset_references', [])
            if isinstance(values, list): prefix_refs.extend(x for x in values if isinstance(x, str))
        result.update({
            'dmx_parsed': True,
            'dmx_format': graph['format'],
            'dmx_format_version': graph['format_version'],
            'dmx_element_count': summary['element_count'],
            'dmx_element_type_counts': summary['element_type_counts'],
            'dmx_mesh_type_counts': summary['mesh_type_counts'],
            'dmx_prefix_asset_references': sorted(set(prefix_refs)),
            'dmx_transform_record_count': len(transforms),
            'dmx_transform_records': transforms,
            'dmx_model_references': summary['model_references'],
            'dmx_material_references': summary['material_references'],
            'note':'This inventory stage reports binary DMX nodes and transforms; the separate VMAP export stage emits supported convex brushes.'
        })
        result['model_references'] = sorted(set(result['model_references']) | set(summary['model_references']))
        result['material_references'] = sorted(set(result['material_references']) | set(summary['material_references']))
    return result

def _resolve_reference(project_root: Path, ref: str, kind: str):
    """Resolve common Source 2 virtual paths against an extracted content tree."""
    normalized=ref.replace('\\','/').lstrip('/')
    candidates=[project_root / normalized]
    if normalized.lower().startswith(('materials/','models/','maps/')):
        candidates.append(project_root / normalized)
    # Search case-insensitively by relative path for Windows-authored projects on Linux too.
    target=normalized.lower()
    for f in project_root.rglob('*'):
        if f.is_file() and f.relative_to(project_root).as_posix().lower()==target:
            return str(f)
    for c in candidates:
        if c.is_file(): return str(c)
    return None

def analyze_project(project_root: Path, output_dir: Path, progress_callback=None):
    """Write a practical dependency inventory for editable VMAPs and loose source assets."""
    def progress(message):
        if progress_callback: progress_callback(message)
    progress(f'Scanning project folder: {project_root}')
    maps=sorted(project_root.rglob('*.vmap'))
    progress(f'Found {len(maps)} editable VMAP file(s). Reading resource references…')
    all_maps=[]; models=set(); materials=set(); textures=set()
    for index, p in enumerate(maps, 1):
        progress(f'[{index}/{len(maps)}] Inventorying VMAP: {p.name}')
        inv=scan_vmap_text(p); all_maps.append(inv)
        models.update(inv['model_references']); materials.update(inv['material_references']); textures.update(inv['texture_references'])
    progress(f'Resolving {len(models)} model, {len(materials)} material, and {len(textures)} texture references…')
    model_rows=[]
    for ref in sorted(models, key=str.lower):
        found=_resolve_reference(project_root, ref, 'model')
        model_rows.append({'reference':ref,'resolved_file':found,'exists':bool(found)})
    material_rows=[]
    for ref in sorted(materials, key=str.lower):
        found=_resolve_reference(project_root, ref, 'material')
        material_rows.append({'reference':ref,'resolved_file':found,'exists':bool(found)})
    texture_rows=[]
    for ref in sorted(textures, key=str.lower):
        found=_resolve_reference(project_root, ref, 'texture')
        texture_rows.append({'reference':ref,'resolved_file':found,'exists':bool(found)})
    counts={}
    progress('Counting project asset types…')
    for ext in ['.vmap','.vmdl','.vmat','.vtex','.dmx','.fbx','.png','.tga','.jpg','.jpeg','.bmp','.vtf','.vmdl_c','.vmat_c','.vtex_c']:
        counts[ext]=sum(1 for f in project_root.rglob('*') if f.is_file() and f.name.lower().endswith(ext))
    report={
        'project_root':str(project_root),
        'map_files':[str(p) for p in maps],
        'file_counts':counts,
        'maps':all_maps,
        'referenced_models':model_rows,
        'referenced_materials':material_rows,
        'referenced_textures':texture_rows,
        'summary':{
            'editable_maps':len(maps),
            'unique_model_references':len(models),
            'unique_material_references':len(materials),
            'model_refs_found':sum(r['exists'] for r in model_rows),
            'model_refs_missing':sum(not r['exists'] for r in model_rows),
            'material_refs_found':sum(r['exists'] for r in material_rows),
            'material_refs_missing':sum(not r['exists'] for r in material_rows),
        },
        'limitations':[
            'This report is an inventory only; the separate conversion stage exports supported closed planar convex CMapMesh brushes.',
            'Complex, open, non-planar, non-manifold, and non-convex meshes are skipped for manual model conversion.',
            'Full Source 2 entity semantics, output behavior, shader parity, and coordinate conventions still require Hammer/game validation.',
        ]
    }
    output_dir.mkdir(parents=True,exist_ok=True)
    (output_dir/'project_inventory.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    lines=['S2ToCSS project inventory',f'Project: {project_root}','', 'File counts:']
    lines += [f'  {k}: {v}' for k,v in counts.items() if v]
    lines += ['', 'Reference summary:']
    lines += [f'  Editable VMAPs: {len(maps)}',f'  Unique model references: {len(models)} (found {report["summary"]["model_refs_found"]}, missing {report["summary"]["model_refs_missing"]})',f'  Unique material references: {len(materials)} (found {report["summary"]["material_refs_found"]}, missing {report["summary"]["material_refs_missing"]})','', 'VMAPs:']
    for inv in all_maps:
        lines.append(f'  {inv["file"]}: {inv["bytes"]:,} bytes; {len(inv["model_references"])} model refs; {len(inv["material_references"])} material refs; {inv["format_header"] or inv["encoding"]}')
    lines += ['', 'Limitations:'] + [f'  - {x}' for x in report['limitations']]
    (output_dir/'project_inventory.txt').write_text('\n'.join(lines)+'\n',encoding='utf-8')
    # Human-friendly placement inventory for Hammer model/entity transforms.
    csv_path=output_dir/'vmap_transform_inventory.csv'
    with csv_path.open('w', newline='', encoding='utf-8-sig') as f:
        fields=['map_file','index','class','name','origin_x','origin_y','origin_z','pitch','yaw','roll','scale_x','scale_y','scale_z','mesh_face_count','mesh_vertex_count','mesh_materials','entity_properties_class']
        writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader()
        for inv in all_maps:
            for row in inv.get('dmx_transform_records',[]):
                origin=row.get('origin') or [None,None,None]; angles=row.get('angles') or [None,None,None]; scales=row.get('scales') or [None,None,None]
                origin=(list(origin)+[None]*3)[:3]; angles=(list(angles)+[None]*3)[:3]; scales=(list(scales)+[None]*3)[:3]
                writer.writerow({'map_file':inv['file'],'index':row.get('index'),'class':row.get('class'),'name':row.get('name'),
                    'origin_x':origin[0],'origin_y':origin[1],'origin_z':origin[2],'pitch':angles[0],'yaw':angles[1],'roll':angles[2],
                    'scale_x':scales[0],'scale_y':scales[1],'scale_z':scales[2],'mesh_face_count':row.get('mesh_face_count'),
                    'mesh_vertex_count':row.get('mesh_vertex_count'),'mesh_materials':';'.join(row.get('mesh_materials') or []),
                    'entity_properties_class':row.get('entity_properties_class')})
    report['transform_inventory_csv']=str(csv_path)
    report['summary']['parsed_vmaps']=sum(bool(x.get('dmx_parsed')) for x in all_maps)
    report['summary']['transform_records']=sum(x.get('dmx_transform_record_count',0) for x in all_maps)
    return report

def vmf_header(mapname):
    return f"""// Generated by S2ToCSS Converter. Review before compiling.\nversioninfo\n{{\n "editorversion" "400"\n "editorbuild" "0"\n "mapversion" "1"\n "formatversion" "100"\n "prefab" "0"\n}}\nvisgroups\n{{\n}}\nviewsettings\n{{\n "bSnapToGrid" "1"\n "bShowGrid" "1"\n "bShowLogicalGrid" "0"\n "nGridSpacing" "64"\n "bShow3DGrid" "0"\n}}\nworld\n{{\n "id" "1"\n "mapversion" "1"\n "classname" "worldspawn"\n "detailmaterial" "detail/detailsprites"\n "detailvbsp" "detail.vbsp"\n "maxpropscreenwidth" "-1"\n "skyname" "sky_day01_01"\n}}\n"""

def quote(s): return str(s).replace('\\','/').replace('"','\\"')

def write_world_vmf(out: Path, mapname: str, brushes: list, prop_entities: list):
    # brushes entries are list of 3D polygon faces, each face list of 3 vertices.
    parts=[vmf_header(mapname)]
    bid=2
    for brush in brushes:
        parts.append(f' solid\n {{\n  "id" "{bid}"\n'); bid+=1
        for face in brush:
            if len(face)<3: continue
            a,b,c=face[:3]
            # Source 1 VMF plane syntax: three points in world coordinates.
            parts.append('  side\n  {\n')
            parts.append(f'   "id" "{bid}"\n'); bid+=1
            parts.append('   "plane" "(%g %g %g) (%g %g %g) (%g %g %g)"\n' % (*a,*b,*c))
            parts.append('   "material" "TOOLS/TOOLSNODRAW"\n   "uaxis" "[1 0 0 0] 0.25"\n   "vaxis" "[0 -1 0 0] 0.25"\n   "rotation" "0"\n   "lightmapscale" "16"\n   "smoothing_groups" "0"\n  }\n')
        parts.append(' }\n')
    for e in prop_entities:
        parts.append('entity\n{\n')
        for k,v in e.items(): parts.append(f' "{quote(k)}" "{quote(v)}"\n')
        parts.append('}\n')
    out.write_text(''.join(parts),encoding='utf-8')

def append_vmf_entities(out: Path, prop_entities: list):
    """Append top-level VMF entities after the worldspawn block."""
    with out.open('a', encoding='utf-8', newline='\n') as handle:
        for entity in prop_entities:
            handle.write('entity\n{\n')
            for key, value in entity.items():
                handle.write(f' "{quote(key)}" "{quote(value)}"\n')
            handle.write('}\n')


def mesh_to_vmf(mesh_path: Path, output_dir: Path, report: Report, mode='static_props', max_faces=5000):
    try:
        import trimesh
    except ImportError:
        raise RuntimeError('Mesh import needs trimesh. Run: py -m pip install -r requirements.txt')
    mesh=trimesh.load(mesh_path, force='scene', process=False)
    if isinstance(mesh,trimesh.Scene):
        geoms=list(mesh.geometry.values())
    else: geoms=[mesh]
    if not geoms: raise RuntimeError('No mesh geometry found.')
    out_assets=output_dir/'models'/'s2_import'
    out_assets.mkdir(parents=True,exist_ok=True)
    props=[]; brushes=[]; total_faces=0; model_count=0
    # Export mesh objects as OBJ for manual Blender-to-SMD/DMX conversion. Source 1 cannot load OBJ directly.
    for i,g in enumerate(geoms):
        if not hasattr(g,'faces') or len(g.faces)==0: continue
        total_faces+=len(g.faces)
        safe=f'{mesh_path.stem}_{i:03d}'
        obj_path=out_assets/f'{safe}.obj'
        try: g.export(obj_path)
        except Exception as ex: report.warnings.append(f'OBJ export failed for {safe}: {ex}'); continue
        # Model entity placeholder. Must point to a compiled Source 1 .mdl, not the OBJ.
        props.append({'id':str(10000+i),'classname':'prop_static','origin':'0 0 0','angles':'0 0 0',
                      'model':f'models/s2_import/{safe}.mdl','solid':'6','disableshadows':'0'})
        model_count+=1
    if total_faces>max_faces: report.warnings.append(f'Mesh has {total_faces} faces; consider splitting it into smaller props for performance.')
    if model_count:
        report.warnings.append('Static prop entities are placeholders until each exported OBJ is converted to SMD/DMX and compiled with studiomdl.')
    vmf=output_dir/f'{mesh_path.stem}_converted.vmf'
    write_world_vmf(vmf,mesh_path.stem,brushes,props)
    report.counts.update({'mesh_objects':len(geoms),'triangles_or_faces':total_faces,'static_prop_placeholders':model_count})
    report.status='partial'
    report.warnings.append('Geometry was exported as OBJ and referenced as prop_static; Source 1 models were NOT compiled automatically by this stage.')
    return vmf

def convert_texture_folder(source: Path, output_dir: Path, vtfcmd: str, report: Report):
    """Convert common raster files with VTFCmd if configured, and write simple VMTs."""
    texout=output_dir/'materials'/'s2_import'; texout.mkdir(parents=True,exist_ok=True)
    supported={'.png','.tga','.jpg','.jpeg','.bmp','.tif','.tiff'}
    images=[p for p in source.rglob('*') if p.is_file() and p.suffix.lower() in supported]
    if not images:
        report.warnings.append('No loose raster textures found. Compiled .vtex_c extraction is not implemented; provide loose source images when available.')
        return 0
    if not vtfcmd or not Path(vtfcmd).exists():
        report.warnings.append(f'Found {len(images)} images but VTFCmd is not configured; images copied for later conversion.')
        for p in images:
            dest=texout/p.name; shutil.copy2(p,dest)
            (texout/(p.stem+'.vmt')).write_text(f'"VertexLitGeneric"\n{{\n "$basetexture" "s2_import/{p.stem}"\n}}\n',encoding='utf-8')
        return len(images)
    count=0
    for p in images:
        dest=texout/(p.stem+'.vtf')
        try:
            # VTFCmd versions differ; common CLI supports -file and -output.
            subprocess.run([vtfcmd,'-file',str(p),'-output',str(texout)],check=True,capture_output=True,text=True)
            (texout/(p.stem+'.vmt')).write_text(f'"VertexLitGeneric"\n{{\n "$basetexture" "s2_import/{p.stem}"\n}}\n',encoding='utf-8')
            count+=1
        except Exception as ex: report.errors.append(f'Texture conversion failed for {p}: {ex}')
    return count

def run_conversion(input_path: Path, output_dir: Path, vtfcmd='', report_callback=None, progress_callback=None, toolchain=None):
    def progress(message):
        print('[S2ToCSS] '+message, flush=True)
        if progress_callback: progress_callback(message)
    output_dir.mkdir(parents=True,exist_ok=True)
    report=Report(str(input_path),str(output_dir))
    progress(f'Input: {input_path}')
    progress(f'Output: {output_dir}')
    progress('Discovering supported map, mesh, and asset files…')
    found=filter_project_inputs(input_path, discover_inputs(input_path))
    progress(f'Discovery complete: {len(found)} conversion input(s) found.')
    report.counts['discovered_files']=len(found)
    if input_path.is_dir() and any(input_path.rglob('*.vmap')):
        try:
            project_report = analyze_project(input_path, output_dir, progress_callback=progress)
            report.counts['project_inventory'] = project_report['summary']
        except Exception as analysis_error:
            report.warnings.append(f'Project dependency inventory failed: {analysis_error}')
    if not found:
        report.errors.append('No supported input files found.'); report.status='failed'
    for index, p in enumerate(found, 1):
        kind=detect_kind(p)
        progress(f'Processing file {index}/{len(found)}: {p.name} [{kind}]')
        try:
            if kind=='editable_vmap':
                progress(f'Parsing binary DMX graph and extracting Hammer transforms from {p.name}…')
                inv=scan_vmap_text(p)
                invpath=output_dir/(p.stem+'_inventory.json')
                invpath.write_text(json.dumps(inv,indent=2),encoding='utf-8')
                report.counts.setdefault('vmap_inventory_files', []).append(str(invpath))
                geometry_vmf = None
                geometry_success = False
                material_scan = {}
                materials_root = (Path(toolchain.get('materials_root')).expanduser()
                                  if toolchain and toolchain.get('materials_root') else None)
                if inv.get('dmx_parsed'):
                    try:
                        geometry_vmf = output_dir / (p.stem + '_brushes.vmf')
                        geometry_report = output_dir / (p.stem + '_brushes_report.json')
                        material_map_path = (Path(toolchain.get('material_map')).expanduser()
                                             if toolchain and toolchain.get('material_map') else None)
                        progress('Decoding CMapMesh topology and exporting validated convex VMF brushes…')
                        geometry_result = export_vmap_to_vmf(
                            p, geometry_vmf, geometry_report, materials_root, material_map_path,
                            output_dir / (p.stem + '_mesh_models')
                        )
                        geometry_success = True
                        report.counts.setdefault('vmf_outputs', []).append(str(geometry_vmf))
                        report.counts['cmapmesh_nodes'] = geometry_result.get('cmapmesh_count', 0)
                        report.counts['brushes_exported'] = geometry_result.get('exported_brush_count', 0)
                        report.counts['meshes_skipped'] = geometry_result.get('skipped_mesh_count', 0)
                        material_scan = geometry_result.get('material_scan', {})
                        material_refs = [
                            item.get('vmat_path') for item in material_scan.get('materials', [])
                            if item.get('vmat_path')
                            and not item.get('vmat_path', '').replace(chr(92), '/').lower().endswith((
                                'materials/tools/toolsnodraw.vmat',
                                'materials/tools/toolsinvisible.vmat',
                                'materials/tools/toolsskybox.vmat',
                            ))
                        ]
                        if materials_root and material_refs:
                            progress(f'Converting {len(material_refs)} referenced VMAT material(s) and their textures…')
                            material_search_roots = [
                                Path(item['path']) for item in material_scan.get('texture_roots', [])
                                if item.get('exists') and item.get('path')
                            ]
                            material_result = convert_vmat_references(
                                material_refs, materials_root, output_dir / 'materials' / 's2_import',
                                vtfcmd or (toolchain or {}).get('vtfcmd', ''),
                                search_roots=material_search_roots
                            )
                            material_map = {}
                            for item in material_result.get('results', []):
                                output_vmt = Path(item['output_vmt'])
                                relative = output_vmt.relative_to(output_dir / 'materials' / 's2_import').with_suffix('')
                                generated_name = 's2_import/' + relative.as_posix()
                                source_name = str(item.get('source_vmat_ref', '')).replace(chr(92), '/').lstrip('/')
                                source_names = [source_name, relative.as_posix() + '.vmat',
                                                'materials/' + relative.as_posix() + '.vmat']
                                for key in source_names:
                                    normalized_key = key.replace('\\', '/')
                                    material_map[normalized_key] = generated_name
                                    material_map[normalized_key.lower()] = generated_name
                            # Explicit user mappings take precedence over automatic guesses.
                            if material_map_path and material_map_path.is_file():
                                try:
                                    manual_data = json.loads(material_map_path.read_text(encoding='utf-8-sig'))
                                    manual_data = manual_data.get('material_map', manual_data) if isinstance(manual_data, dict) else {}
                                    if isinstance(manual_data, dict):
                                        for key, value in manual_data.items():
                                            if isinstance(value, str):
                                                normalized_key = str(key).replace(chr(92), '/')
                                                material_map[normalized_key] = value
                                                material_map[normalized_key.lower()] = value
                                except (OSError, json.JSONDecodeError) as exc:
                                    report.warnings.append(f"Could not merge custom material mappings: {exc}")
                            report.counts['vmat_converted'] = material_result.get('converted_count', 0)
                            report.counts['vmat_missing'] = len(material_result.get('missing_vmat', []))
                            report.counts['material_conversion_report'] = str(output_dir / (p.stem + '_material_conversion.json'))
                            (output_dir / (p.stem + '_material_conversion.json')).write_text(
                                json.dumps(material_result, indent=2), encoding='utf-8'
                            )
                            report.warnings.extend(material_result.get('warnings', []))
                            report.warnings.extend(material_result.get('limitations', []))
                            # Re-run the VMAP exporter with generated VMT names so face slots use them.
                            if material_map:
                                progress('Applying generated VMT names to VMF face material assignments…')
                                # The exporter accepts an explicit map file; write the generated map temporarily.
                                generated_map = output_dir / (p.stem + '_generated_material_map.json')
                                generated_map.write_text(json.dumps({'material_map': material_map}, indent=2), encoding='utf-8')
                                geometry_result = export_vmap_to_vmf(
                                    p, geometry_vmf, geometry_report, materials_root, generated_map,
                                    output_dir / (p.stem + '_mesh_models')
                                )
                                generated_map.unlink(missing_ok=True)
                            if toolchain and toolchain.get('game_dir'):
                                game_target = Path(toolchain['game_dir']).expanduser()
                                if game_target.is_dir():
                                    staged = stage_materials_to_game(output_dir / 'materials' / 's2_import', game_target)
                                    report.counts['materials_staged_to_game'] = max(
                                        report.counts.get('materials_staged_to_game', 0), staged
                                    )
                                    report.counts['materials_stage_target'] = str(game_target / 'materials' / 's2_import')
                                else:
                                    report.warnings.append(f"Configured CS:S game directory does not exist: {game_target}")
                        report.counts.setdefault('mesh_reports', []).append(str(geometry_report))
                        skipped_meshes = [
                            item for item in geometry_result.get('meshes', [])
                            if item.get('status') in {'manual_or_unsupported', 'model_candidate'}
                        ]
                        if skipped_meshes:
                            report.warnings.append(
                                f'{len(skipped_meshes)} CMapMesh node(s) were not exported as VMF brushes because they were '
                                'too complex, ambiguous, open, non-planar, non-manifold, or non-convex. Only substantial/large failed meshes are auto-promoted to the model pipeline; small fragments remain listed for manual review. '
                                f'First reason: {skipped_meshes[0].get("reason", "see mesh report")}'
                            )
                        progress(
                            f'Brush export complete: {geometry_result.get("exported_brush_count", 0)} '
                            f'exported, {geometry_result.get("skipped_mesh_count", 0)} skipped.'
                        )
                        mesh_model_result = process_geometry_mesh_models(
                            geometry_result, output_dir, toolchain=toolchain or {}, progress=progress
                        )
                        mesh_model_manifest = output_dir / (p.stem + '_mesh_model_pipeline_manifest.json')
                        mesh_model_manifest.write_text(json.dumps(mesh_model_result, indent=2), encoding='utf-8')
                        report.counts['complex_mesh_model_candidates'] = sum(
                            1 for item in geometry_result.get('meshes', [])
                            if item.get('status') == 'model_candidate'
                        )
                        report.counts['mesh_model_candidates_rejected_by_policy'] = sum(
                            1 for item in geometry_result.get('meshes', [])
                            if item.get('model_conversion_qualification', {}).get('eligible') is False
                        )
                        report.counts['complex_mesh_models_compiled'] = sum(
                            1 for item in mesh_model_result.get('models', []) if item.get('status') == 'compiled'
                        )
                        report.counts['complex_mesh_models_failed'] = sum(
                            1 for item in mesh_model_result.get('models', []) if item.get('status') == 'failed'
                        )
                        report.counts['complex_mesh_model_manifest'] = str(mesh_model_manifest)
                        report.warnings.extend(mesh_model_result.get('warnings', []))
                        report.errors.extend(mesh_model_result.get('errors', []))
                        mesh_prop_entities = build_prop_entities(
                            mesh_model_result.get('prop_entities', []),
                            mesh_model_result.get('compiled_models', {}), report.warnings
                        )
                        if mesh_prop_entities and geometry_vmf.is_file():
                            for mesh_prop_index, mesh_prop in enumerate(mesh_prop_entities):
                                mesh_prop['id'] = str(3000000 + mesh_prop_index)
                            appended_mesh_props = append_entity_blocks(geometry_vmf, mesh_prop_entities)
                            report.counts['complex_mesh_prop_entities'] = appended_mesh_props
                            progress(f'Added {appended_mesh_props} automatically compiled complex-mesh prop(s) to the VMF.')
                    except Exception as mesh_error:
                        report.errors.append(f'{p.name}: native CMapMesh VMF export failed: {mesh_error}')
                if inv.get('dmx_parsed'):
                    model_rows = build_model_instance_inventory(inv)
                    model_json, model_csv = write_model_instance_inventory(model_rows, output_dir, p.stem)
                    report.counts['model_instances_found'] = report.counts.get('model_instances_found', 0) + len(model_rows)
                    report.counts.setdefault('model_instance_inventories', []).extend([str(model_json), str(model_csv)])
                    progress(f'Model inventory complete: {len(model_rows)} model-backed entity instance(s) identified.')
                    model_root = project_root_for_input(input_path) if input_path.is_dir() else project_root_for_map(p)
                    progress('Resolving editable FBX/DMX sources and running the optional Blender/studiomdl model pipeline…')
                    model_result = process_model_instances(
                        model_root, model_rows, output_dir, toolchain=toolchain or {}, progress=progress,
                        manifest_name=p.stem + '_model_pipeline_manifest.json'
                    )
                    report.counts['model_smd_material_paths_normalized'] = sum(
                        len(item.get('blender', {}).get('material_path_changes', []))
                        for item in model_result.get('models', [])
                    )
                    # Model DMX files can reference their own VMATs independently of the map's world meshes.
                    model_material_refs = set()
                    for model_row in model_rows:
                        model_material_refs.update(collect_vmat_references(model_row.get('materialoverride', '')))
                    for entity_record in inv.get('dmx_transform_records', []):
                        model_material_refs.update(collect_vmat_references(entity_record.get('entity_properties', {})))
                    for model_record in model_result.get('models', []):
                        source_file = model_record.get('source_file')
                        if source_file and Path(source_file).suffix.lower() == '.dmx' and Path(source_file).is_file():
                            try:
                                model_material_refs.update(scan_dmx_material_references(Path(source_file)))
                            except Exception as model_material_error:
                                report.warnings.append(
                                    f"Could not scan model material dependencies in {Path(source_file).name}: {model_material_error}"
                                )
                    if materials_root and model_material_refs:
                        model_search_roots = [
                            Path(item['path']) for item in material_scan.get('texture_roots', [])
                            if item.get('exists') and item.get('path')
                        ]
                        model_material_result = convert_vmat_references(
                            sorted(model_material_refs), materials_root,
                            output_dir / 'materials' / 's2_import',
                            vtfcmd or (toolchain or {}).get('vtfcmd', ''),
                            search_roots=model_search_roots,
                            brush_material=False
                        )
                        model_material_report = output_dir / (p.stem + '_model_material_conversion.json')
                        model_material_report.write_text(json.dumps(model_material_result, indent=2), encoding='utf-8')
                        report.counts['model_vmat_referenced'] = len(model_material_refs)
                        report.counts['model_vmat_converted'] = model_material_result.get('converted_count', 0)
                        report.counts['model_vmat_missing'] = len(model_material_result.get('missing_vmat', []))
                        report.counts['model_material_conversion_report'] = str(model_material_report)
                        report.warnings.extend(model_material_result.get('warnings', []))
                        report.warnings.extend(model_material_result.get('limitations', []))
                        if toolchain and toolchain.get('game_dir'):
                            game_target = Path(toolchain['game_dir']).expanduser()
                            if game_target.is_dir():
                                staged = stage_materials_to_game(output_dir / 'materials' / 's2_import', game_target)
                                report.counts['materials_staged_to_game'] = max(
                                    report.counts.get('materials_staged_to_game', 0), staged
                                )
                                report.counts['materials_stage_target'] = str(game_target / 'materials' / 's2_import')
                    missing_smd_materials = []
                    game_material_root = (
                        Path(toolchain['game_dir']).expanduser() / 'materials'
                        if toolchain and toolchain.get('game_dir') else None
                    )
                    for model_record in model_result.get('models', []):
                        smd_file = model_record.get('smd_file')
                        if not smd_file or not Path(smd_file).is_file():
                            continue
                        try:
                            material_names = extract_smd_material_names(smd_file)
                        except Exception as smd_error:
                            report.warnings.append(f"Could not inspect SMD materials in {Path(smd_file).name}: {smd_error}")
                            continue
                        for material_name in material_names:
                            relative = material_name.replace(chr(92), '/').strip().strip('"')
                            if relative.lower().startswith('materials/'):
                                relative = relative[10:]
                            if relative.lower().startswith('s2_import/'):
                                relative = relative[10:]
                            for suffix in ('.vmat_c', '.vmat', '.vmt'):
                                if relative.lower().endswith(suffix):
                                    relative = relative[:-len(suffix)]
                                    break
                            candidates = [output_dir / 'materials' / 's2_import' / (relative + '.vmt')]
                            if game_material_root:
                                candidates.extend([
                                    game_material_root / 's2_import' / (relative + '.vmt'),
                                    game_material_root / (relative + '.vmt'),
                                ])
                            if not any(candidate.is_file() for candidate in candidates):
                                missing_smd_materials.append({
                                    'model': model_record.get('source_model', ''),
                                    'material': material_name,
                                })
                    report.counts['model_smd_materials_missing_vmt'] = len(missing_smd_materials)
                    if missing_smd_materials:
                        report.warnings.append(
                            f"{len(missing_smd_materials)} SMD material name(s) have no matching VMT in the output or configured CS:S materials folder; see the model manifest and conversion report."
                        )
                    report.counts['unique_model_sources'] = len(model_result.get('models', []))
                    report.counts['compiled_model_variants'] = sum(
                        len(item.get('compiled', {})) for item in model_result.get('models', [])
                    )
                    report.warnings.extend(model_result.get('warnings', []))
                    report.errors.extend(model_result.get('errors', []))
                    prop_entities = build_prop_entities(
                        model_rows, model_result.get('compiled_models', {}), report.warnings
                    )
                    if prop_entities:
                        if geometry_success and geometry_vmf is not None and geometry_vmf.is_file():
                            append_entity_blocks(geometry_vmf, prop_entities)
                            report.counts['model_prop_entities'] = report.counts.get('model_prop_entities', 0) + len(prop_entities)
                            progress(f'Appended {len(prop_entities)} compiled model prop entity/ies to {geometry_vmf.name}.')
                        else:
                            model_vmf = output_dir / (p.stem + '_model_entities.vmf')
                            write_world_vmf(model_vmf, p.stem, [], [])
                            append_entity_blocks(model_vmf, prop_entities)
                            report.counts.setdefault('vmf_outputs', []).append(str(model_vmf))
                            report.counts['model_prop_entities'] = report.counts.get('model_prop_entities', 0) + len(prop_entities)
                            report.warnings.append(
                                f'{model_vmf.name} contains converted model entities only because brush export failed.'
                            )
                    else:
                        progress('No compiled model assets were available for VMF entity placement.')
                    csv_path=output_dir/(p.stem+'_transform_inventory.csv')
                    fields=['index','class','name','origin_x','origin_y','origin_z','pitch','yaw','roll','scale_x','scale_y','scale_z','mesh_face_count','mesh_vertex_count','mesh_materials','entity_properties_class']
                    with csv_path.open('w',newline='',encoding='utf-8-sig') as f:
                        writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader()
                        for row in inv.get('dmx_transform_records',[]):
                            origin=(list(row.get('origin') or [])+[None]*3)[:3]; angles=(list(row.get('angles') or [])+[None]*3)[:3]; scales=(list(row.get('scales') or [])+[None]*3)[:3]
                            writer.writerow({'index':row.get('index'),'class':row.get('class'),'name':row.get('name'),'origin_x':origin[0],'origin_y':origin[1],'origin_z':origin[2],
                                'pitch':angles[0],'yaw':angles[1],'roll':angles[2],'scale_x':scales[0],'scale_y':scales[1],'scale_z':scales[2],
                                'mesh_face_count':row.get('mesh_face_count'),'mesh_vertex_count':row.get('mesh_vertex_count'),'mesh_materials':';'.join(row.get('mesh_materials') or []),
                                'entity_properties_class':row.get('entity_properties_class')})
                    report.counts.setdefault('transform_csv_outputs',[]).append(str(csv_path))
                    # Convert non-model Hammer entities and any structured output connections.
                    entity_substitution_map = load_entity_substitutions(project_root_for_map(p))
                    entity_result = build_entity_conversion(inv.get('dmx_transform_records', []), entity_substitution_map)
                    entity_json = output_dir / (p.stem + '_entity_conversion.json')
                    entity_json.write_text(json.dumps(entity_result, indent=2), encoding='utf-8')
                    report.counts['entities_converted'] = entity_result.get('entity_count', 0)
                    substitution_summary = entity_result.get('entity_substitutions', {})
                    report.counts['entity_substitutions'] = substitution_summary.get('count', 0)
                    report.counts['entity_substitution_details'] = substitution_summary.get('by_mapping', {})
                    report.counts['light_conversion_notes'] = len(entity_result.get('light_conversion_notes', []))
                    for light_note in entity_result.get('light_conversion_notes', []):
                        report.warnings.append(f"Light entity {light_note.get('element_index')}: {light_note.get('note')}")
                    report.counts['entity_io_connections'] = entity_result.get('connection_count', 0)
                    report.counts['model_prop_io_connections'] = entity_result.get('model_prop_connection_count', 0)
                    report.counts['entities_skipped'] = len(entity_result.get('skipped_entities', []))
                    report.counts['entity_properties_unmapped'] = len(entity_result.get('unsupported_properties', []))
                    report.counts['entity_io_targets_unresolved'] = len(entity_result.get('unresolved_connections', []))
                    if entity_result.get('unresolved_connections'):
                        report.warnings.append(
                            f"{len(entity_result['unresolved_connections'])} output connection target(s) could not be matched to an inventoried targetname; see {entity_json.name}."
                        )
                    if entity_result.get('unsupported_properties'):
                        report.warnings.append(
                            f"{len(entity_result['unsupported_properties'])} Source 2-prefixed entity property value(s) were not mapped; see {entity_json.name}."
                        )
                    if substitution_summary.get('diagnostics'):
                        report.warnings.append(
                            f"Applied {substitution_summary.get('count', 0)} Source 2-to-Source 1 entity class substitution(s); verify the resulting entities in Hammer."
                        )
                    report.counts['entity_conversion_report'] = str(entity_json)
                    if entity_result.get('skipped_entities'):
                        report.warnings.append(
                            f"{len(entity_result['skipped_entities'])} entity class(es) were not emitted; see {entity_json.name}."
                        )
                    converted_entities = entity_result.get('entities', [])
                    worldspawn_properties = entity_result.get('worldspawn_properties', {})
                    if converted_entities or worldspawn_properties:
                        entity_target = geometry_vmf if geometry_success and geometry_vmf and geometry_vmf.is_file() else output_dir / (p.stem + '_entities.vmf')
                        if entity_target != geometry_vmf and not entity_target.exists():
                            write_world_vmf(entity_target, p.stem, [], [])
                        if worldspawn_properties:
                            merged_world_keys = append_worldspawn_properties(entity_target, worldspawn_properties)
                            report.counts['worldspawn_keyvalues_merged'] = merged_world_keys
                        if converted_entities:
                            appended = append_entity_blocks(entity_target, converted_entities)
                            report.counts['entities_written_to_vmf'] = appended
                        report.counts.setdefault('vmf_outputs', []).append(str(entity_target)) if str(entity_target) not in report.counts.get('vmf_outputs', []) else None
                        progress(f'Wrote {len(converted_entities)} Source 1 entity/entities, {entity_result.get("connection_count", 0)} I/O connection(s), and {len(worldspawn_properties)} worldspawn keyvalue(s).')
                    progress(f'DMX parse complete: {inv.get("dmx_element_count",0)} elements; {inv.get("dmx_transform_record_count",0)} transform records.')
            elif kind=='compiled_vmap':
                report.warnings.append(f'{p.name}: compiled VMAP detected. This converter does not require compiled maps; select the editable .vmap and its associated assets for native parsing.')
            elif kind=='model_source':
                model_ref = p.with_suffix('.vmdl').name
                model_row = {'source_model':model_ref,'source_entity_class':'prop_static','origin':[0,0,0],
                             'angles':[0,0,0],'scales':[1,1,1],'element_index':None}
                model_result = process_model_instances(
                    p.parent, [model_row], output_dir, toolchain=toolchain or {}, progress=progress,
                    manifest_name=p.stem + '_model_pipeline_manifest.json'
                )
                report.warnings.extend(model_result.get('warnings', []))
                report.errors.extend(model_result.get('errors', []))
                report.counts.setdefault('model_pipeline_manifests', []).append(str(output_dir/(p.stem + '_model_pipeline_manifest.json')))
            elif kind=='geometry_export':
                vmf=mesh_to_vmf(p,output_dir,report)
                report.counts.setdefault('vmf_outputs',[]).append(str(vmf))
            elif kind=='compiled_asset':
                report.warnings.append(f'{p.name}: compiled Source 2 asset detected. Native extraction for this compiled asset type is not implemented yet; provide editable/source assets when available.')
        except Exception as ex:
            report.errors.append(f'{p}: {ex}')
    # Loose raster textures can be converted when the user selected a directory.
    project_root = project_root_for_input(input_path)
    configured_materials = (Path(toolchain.get('materials_root')).expanduser()
                            if toolchain and toolchain.get('materials_root') else None)
    default_materials = project_root / 'materials'
    texture_root = configured_materials or (default_materials if default_materials.is_dir() else project_root)
    try:
        progress('Checking the selected addon materials folder and running configured VTF conversion if available…')
        texture_count = convert_texture_folder(texture_root, output_dir, vtfcmd, report)
        if texture_count:
            report.counts['raster_textures_processed'] = texture_count
    except Exception as ex:
        report.errors.append(f'Texture pipeline error: {ex}')
    # Generate QC templates for SMD files the user has placed in the output model source folder.
    smd_root = output_dir / 'models' / 's2_import'
    if smd_root.exists():
        for smd in smd_root.rglob('*.smd'):
            qc = smd.with_suffix('.qc')
            if not qc.exists():
                qc.write_text(f'$modelname \"s2_import/{smd.stem}.mdl\"\n$body \"body\" \"{smd.name}\"\n$staticprop\n$surfaceprop \"default\"\n$cdmaterials \"models/s2_import\"\n$sequence \"idle\" \"{smd.name}\"\n', encoding='utf-8')
        if any(smd_root.rglob('*.smd')):
            report.warnings.append('QC files generated for SMD sources. Configure/run the Counter-Strike: Source studiomdl compiler separately; automatic compilation is not configured in this build.')
    if report.errors: report.status='failed' if not report.counts.get('vmf_outputs') else 'partial'
    elif report.status=='started': report.status='partial' if report.warnings else 'success'
    progress('Writing conversion_report.json and conversion_report.txt…')
    report_path=output_dir/'conversion_report.json'
    report_path.write_text(json.dumps(asdict(report),indent=2),encoding='utf-8')
    (output_dir/'conversion_report.txt').write_text(format_report(report),encoding='utf-8')
    if report_callback: report_callback(format_report(report))
    progress(f'Run complete: status={report.status}, warnings={len(report.warnings)}, errors={len(report.errors)}.')
    return report

def format_report(r):
    lines=[f'S2ToCSS Converter report','Source: '+r.source,'Output: '+r.output,'Status: '+r.status,'','Counts:']
    lines += [f'  {k}: {v}' for k,v in r.counts.items()]
    lines += ['',f'Warnings ({len(r.warnings)}):'] + [f'  - {x}' for x in r.warnings]
    lines += ['',f'Errors ({len(r.errors)}):'] + [f'  - {x}' for x in r.errors]
    return '\n'.join(lines)+'\n'
