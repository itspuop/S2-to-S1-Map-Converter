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

if __name__=='__main__':
    test_detect(); test_folder_discovery_includes_model_sources(); test_project_input_filter_avoids_duplicate_model_assets(); test_project_root_resolution(); test_project_root_resolution_from_maps_folder(); test_vmf(); test_binary_vmap_inventory(); test_no_viewer_dependency(); print('Smoke tests passed')
