from pathlib import Path
from tempfile import TemporaryDirectory
from s2css.core import detect_kind, write_world_vmf, scan_vmap_text, run_conversion, project_root_for_map, project_root_for_input

def test_detect():
    assert detect_kind(Path('x.vmap')) == 'editable_vmap'
    assert detect_kind(Path('x.vmap_c')) == 'compiled_vmap'
    assert detect_kind(Path('x.glb')) == 'geometry_export'
    assert detect_kind(Path('x.fbx')) == 'model_source'
    assert detect_kind(Path('x.dmx')) == 'model_source'

def test_folder_discovery_includes_model_sources():
    from s2css.core import discover_inputs
    with TemporaryDirectory() as d:
        root = Path(d)
        (root / 'maps').mkdir()
        (root / 'models').mkdir()
        (root / 'maps' / 'surf_test.vmap').write_bytes(b'')
        (root / 'models' / 'prop_tree.dmx').write_bytes(b'')
        (root / 'models' / 'prop_rock.FBX').write_bytes(b'')
        (root / 'models' / 'ignored.txt').write_text('not an input')
        found = {p.name.lower() for p in discover_inputs(root)}
        assert found == {'surf_test.vmap', 'prop_tree.dmx', 'prop_rock.fbx'}

def test_project_input_filter_avoids_duplicate_model_assets():
    from s2css.core import filter_project_inputs
    with TemporaryDirectory() as d:
        root = Path(d)
        map_file = root / 'maps' / 'surf_test.vmap'
        model_file = root / 'models' / 'prop_tree.dmx'
        map_file.parent.mkdir(parents=True)
        model_file.parent.mkdir(parents=True)
        map_file.write_bytes(b'')
        model_file.write_bytes(b'')
        selected = [map_file, model_file]
        assert filter_project_inputs(root, selected) == [map_file]
        assert filter_project_inputs(root / 'models', [model_file]) == [model_file]

def test_project_root_resolution():
    with TemporaryDirectory() as d:
        addon = Path(d) / 'test_addon'
        maps = addon / 'maps'
        maps.mkdir(parents=True)
        vmap = maps / 'surf_test.vmap'
        vmap.write_bytes(b'')
        assert project_root_for_map(vmap) == addon

def test_project_root_resolution_from_maps_folder():
    with TemporaryDirectory() as d:
        addon = Path(d) / 'test_addon'
        maps = addon / 'maps'
        (addon / 'materials').mkdir(parents=True)
        maps.mkdir(parents=True)
        assert project_root_for_input(maps) == addon

def test_vmf():
    with TemporaryDirectory() as d:
        p=Path(d)/'test.vmf'
        write_world_vmf(p,'test',[],[])
        s=p.read_text()
        assert '"classname" "worldspawn"' in s
        assert s.startswith('// Generated')

def test_no_viewer_dependency():
    import inspect
    from s2css import core, gui
    assert 'viewer_cli' not in inspect.signature(core.run_conversion).parameters
    assert 'viewercli' not in inspect.getsource(gui.App)
    assert not hasattr(core, 'run_source2viewer_export')

def test_binary_vmap_inventory():
    with TemporaryDirectory() as d:
        p=Path(d)/'fixture.vmap'
        p.write_bytes(b'<!-- dmx encoding binary 9 format vmap 40 -->\x00models/custom/prop.vmdl\x00materials/custom/wall.vmat\x00')
        inv=scan_vmap_text(p)
        assert inv['encoding']=='binary DMX'
        assert 'models/custom/prop.vmdl' in inv['model_references']
        assert 'materials/custom/wall.vmat' in inv['material_references']
        assert 'not decoded' in inv['note']

def test_smd_scale_baking_and_prop_variant_selection():
    from s2css.model_pipeline import scale_smd_geometry, scale_variant_key, build_prop_entities
    with TemporaryDirectory() as d:
        root = Path(d)
        source = root / "source.smd"
        target = root / "scaled.smd"
        source.write_text("version 1\nnodes\n0 \"root\" -1\nend\nskeleton\ntime 0\n0 0 0 0 0 0 0\nend\ntriangles\nmat.vmt\n0 1 2 3 0 0 1 0.25 0.5\n0 4 5 6 0 1 0 0.5 0.75\n0 7 8 9 1 0 0 1 1\nend\n")
        scale = (2.0, 3.0, 4.0)
        scale_smd_geometry(source, target, scale)
        vertex_rows = [line.split() for line in target.read_text().splitlines() if line.startswith("0 ") and len(line.split()) >= 9]
        assert vertex_rows[0][1:4] == ["2", "6", "12"]
        assert scale_variant_key(scale) == "2_3_4"
        ref = "models/props/test.vmdl"
        compiled = {f"{ref}|scale=2_3_4": {"static": "models/s2_import/test_scaled.mdl"}}
        warnings = []
        entities = build_prop_entities([{"source_model": ref, "source_entity_class": "prop_static", "origin": [10, 20, 30], "angles": [0, 0, 0], "scales": list(scale)}], compiled, warnings)
        assert len(entities) == 1
        assert entities[0]["model"] == "models/s2_import/test_scaled.mdl"
        assert not warnings

if __name__=='__main__':
    test_detect(); test_folder_discovery_includes_model_sources(); test_project_input_filter_avoids_duplicate_model_assets(); test_project_root_resolution(); test_project_root_resolution_from_maps_folder(); test_vmf(); test_binary_vmap_inventory(); test_no_viewer_dependency(); test_smd_scale_baking_and_prop_variant_selection(); print('Smoke tests passed')


