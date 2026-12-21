"""Best-effort Source 2 VMAT -> Source 1 VMT conversion.

Source 2 shader graphs are not one-to-one with Source 1. Recognized parameters are
translated explicitly; unsupported inputs are reported instead of guessed.
"""
from __future__ import annotations
import re, shutil, subprocess
from pathlib import Path
from typing import Any

_TOKEN = re.compile(r'<!--[\s\S]*?-->|//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|[{}\[\]=,]|[^\s{}\[\]=,"]+')

def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value

def parse_keyvalues(text: str) -> dict[str, Any]:
    """Parse legacy KeyValues and the assignment/array subset of text KV3 VMATs."""
    tokens = [_unquote(t) for t in _TOKEN.findall(text)
              if not t.startswith("//") and not t.startswith("/*") and not t.startswith("<!--")]
    pos = 0
    def value():
        nonlocal pos
        if pos >= len(tokens): return ""
        token = tokens[pos]
        if token == "{":
            pos += 1
            return mapping("}")
        if token == "[":
            pos += 1
            values = []
            while pos < len(tokens) and tokens[pos] != "]":
                if tokens[pos] == ",": pos += 1; continue
                values.append(value())
            if pos < len(tokens) and tokens[pos] == "]": pos += 1
            return values
        pos += 1
        if token.endswith(":") and pos < len(tokens):
            token += tokens[pos]
            pos += 1
        return token
    def mapping(close: str | None = None):
        nonlocal pos
        result: dict[str, Any] = {}
        while pos < len(tokens):
            if close and tokens[pos] == close:
                pos += 1
                return result
            if tokens[pos] == ",":
                pos += 1
                continue
            key = tokens[pos]
            if key in {"}", "]", "{", "["}:
                raise ValueError(f"Unexpected token {key!r} while parsing VMAT")
            pos += 1
            if pos < len(tokens) and tokens[pos] == "=":
                pos += 1
            child = value()
            if key in result:
                if not isinstance(result[key], list): result[key] = [result[key]]
                result[key].append(child)
            else:
                result[key] = child
        if close:
            raise ValueError(f"Unclosed {close!r} block in VMAT")
        return result
    if tokens and tokens[0] == "{":
        return value()
    return mapping()

_TEXTURE_KEYS = {
    # Native VMAT parameter names.
    "g_tcolor": "$basetexture",
    "g_tnormal": "$bumpmap", "g_tnormalmap": "$bumpmap",
    "g_tselfillummask": "$selfillummask", "g_temissive": "$selfillummask",
    "g_tdetail": "$detail",
    # Names emitted by legacy Source 2 VMAT decompilers for the same inputs.
    "texturecolor": "$basetexture", "texturecolor0": "$basetexture",
    "texturecolortranslucency": "$basetexture",
    "texturenormal": "$bumpmap", "texturedetail": "$detail",
}
_SCALAR_KEYS = {
    "g_flalphatestreference": "$alphatestreference",
    "g_falpha_test_reference": "$alphatestreference",
    "g_flselfillum": "$selfillum", "g_fltranslucent": "$translucent",
    "g_flphong": "$phong", "g_flfresnelreflection": "$envmapfresnel",
}
_BOOL_KEYS = {"g_balphatest": "$alphatest", "g_btranslucent": "$translucent",
              "g_bselfillum": "$selfillum", "g_bphong": "$phong"}

_VECTOR_KEYS = {"g_vcolortint": "$color", "g_venvmaptint": "$envmaptint"}
_FLAG_KEYS = {"f_phong": "$phong", "f_vertex_color": "$vertexcolor",
              "f_vertex_alpha": "$vertexalpha", "f_additive": "$additive"}

def _format_parameter(value: Any) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    return _truth(value)

def _walk(value: Any, prefix: str = ""):
    if isinstance(value, dict):
        for key, child in value.items():
            path = f"{prefix}/{key}" if prefix else key
            yield path, key, child
            yield from _walk(child, path)
    elif isinstance(value, list):
        for child in value: yield from _walk(child, prefix)

def _truth(value: Any) -> str:
    value = str(value).strip().lower()
    return "1" if value in {"1", "true", "yes", "on"} else "0" if value in {"0", "false", "no", "off"} else str(value)

def _texture_reference(value: Any) -> str:
    # VMAT vector/color parameters sometimes arrive as strings. They are values,
    # not asset paths, and must never be sent to the texture resolver.
    if not isinstance(value, str):
        return ""
    path = value.strip().replace("\\", "/").strip('"')
    if not path or path.startswith("[") or path.endswith("]"):
        return ""
    numeric_vector = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:\s+[+-]?(?:\d+(?:\.\d*)?|\.\d+)){0,3}"
    if re.fullmatch(numeric_vector, path):
        return ""
    path = re.sub(r"(?i)^(resource:|file:)", "", path).strip('"')
    if not path or path.startswith("[") or path.endswith("]"):
        return ""
    path = re.sub(r"(?i)^materials/", "", path)
    path = re.sub(r"(?i)\.(vtex|vtex_c|tga|png|jpg|jpeg|psd|vtf)$", "", path)
    return path.strip("/")

def _parameter_records(value: Any):
    if isinstance(value, dict):
        keys = {str(k).lower(): v for k, v in value.items()}
        name = keys.get("m_name", keys.get("name"))
        value_keys = ("m_pvalue", "m_flvalue", "m_nvalue", "m_vvalue",
                      "m_cvalue", "m_bvalue", "m_value", "value")
        selected = next((keys[k] for k in value_keys if k in keys), None)
        if isinstance(name, str) and selected is not None:
            yield name, selected
        for child in value.values():
            yield from _parameter_records(child)
    elif isinstance(value, list):
        for child in value: yield from _parameter_records(child)

def collect_vmat_references(value: Any) -> list[str]:
    """Recursively collect VMAT paths from DMX names and nested attributes."""
    found = set()
    pattern = re.compile(r"(?i)(?:[a-z0-9_ .()\-]+/)*[a-z0-9_ .()\-]+\.vmat(?:_c)?")
    def visit(node):
        if isinstance(node, dict):
            for child in node.values(): visit(child)
        elif isinstance(node, (list, tuple)):
            for child in node: visit(child)
        elif isinstance(node, str):
            normalized = node.replace("\\", "/")
            for match in pattern.findall(normalized):
                found.add(match.strip().strip('"').replace("\\", "/"))
    visit(value)
    return sorted(found, key=str.lower)


def scan_dmx_material_references(dmx_path: Path) -> list[str]:
    """Read model DMX and find VMAT refs in DmeMaterial names or attributes."""
    from .dmx_binary import parse_binary_v9
    graph = parse_binary_v9(Path(dmx_path), include_binary=False)
    refs = set()
    for element in graph.get("elements", []):
        refs.update(collect_vmat_references(element.get("name", "")))
        refs.update(collect_vmat_references(element.get("attributes", {})))
    return sorted(refs, key=str.lower)


def _resolve_vmat(root: Path, ref: str) -> Path | None:
    rel = ref.replace("\\", "/").lstrip("/")
    if rel.lower().startswith("materials/"): rel = rel[10:]
    rel = re.sub(r"(?i)\.vmat(?:_c)?$", ".vmat", rel)
    direct = root / rel
    if direct.is_file(): return direct
    stem = Path(rel).stem.lower()
    matches = [p for p in root.rglob("*.vmat") if p.stem.lower() == stem]
    return sorted(matches, key=lambda p: (len(p.parts), str(p).lower()))[0] if matches else None

def _convert_texture(source_ref: str, source_root: Path, output_root: Path,
                     vtfcmd: str, warnings: list[str], search_roots=None) -> bool:
    rel = _texture_reference(source_ref)
    if not rel: return False
    roots = [source_root] + [Path(p) for p in (search_roots or []) if Path(p) != source_root]
    source = None
    for root in roots:
        candidates = [root / (rel + ext) for ext in (".tga", ".png", ".jpg", ".jpeg", ".psd", ".vtf")]
        source = next((p for p in candidates if p.is_file()), None)
        if source is None:
            candidates = [root / (rel + ext) for ext in (".vtex", ".vtex_c")]
            source = next((p for p in candidates if p.is_file()), None)
        if source is not None: break
    if source is None:
        warnings.append(f"Missing texture source for {source_ref}")
        return False
    target = output_root / (rel + ".vtf")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        return True
    if source.suffix.lower() == ".vtex":
        try:
            vtex_text = source.read_text(encoding="utf-8-sig", errors="replace")
            try:
                vtex_tree = parse_keyvalues(vtex_text)
                image_refs = [str(value) for _, key, value in _walk(vtex_tree)
                              if key.lower() in {"m_filename", "filename"} and isinstance(value, str)]
            except Exception:
                image_refs = []
            # Legacy DME VTEX documents encode typed arrays ("string" before values),
            # which are outside the generic KV3 parser subset; recover filenames directly.
            if not image_refs:
                image_refs = re.findall(
                    r'"m_fileName"\s+"(?:string"\s+)?"([^"]+)"',
                    vtex_text, flags=re.IGNORECASE
                )
            image_source = None
            for image_ref in image_refs:
                image_rel = _texture_reference(image_ref)
                for root in roots:
                    image_candidates = [root / (image_rel + ext) for ext in (".tga", ".png", ".jpg", ".jpeg", ".psd", ".vtf")]
                    image_source = next((p for p in image_candidates if p.is_file()), None)
                    if image_source is not None: break
                if image_source is not None: break
            if image_source is None:
                warnings.append(f"{source.name}: no loose image source was resolved from its VTEX document.")
                return False
            if len(image_refs) > 1:
                warnings.append(f"{source.name}: multiple VTEX input frames/layers were found; only the first resolved image is converted.")
            warnings.append(f"Resolved VTEX source {source.name} to {image_source.name}.")
            source = image_source
        except Exception as exc:
            warnings.append(f"Could not parse VTEX source {source}: {exc}")
            return False
    elif source.suffix.lower() == ".vtex_c":
        warnings.append(f"{source.name}: compiled VTEX extraction is not supported; provide the editable .vtex document or loose raster source.")
        return False
    if source.suffix.lower() == ".vtf":
        if source.resolve() != target.resolve(): shutil.copy2(source, target)
        return True
    if not vtfcmd or not Path(vtfcmd).is_file():
        shutil.copy2(source, target.with_suffix(source.suffix))
        warnings.append(f"VTFCmd not configured; copied loose texture {source.name} without VTF conversion.")
        return False
    try:
        proc = subprocess.run([vtfcmd, "-file", str(source), "-output", str(target.parent)],
                              capture_output=True, text=True, check=False)
        generated = target.parent / (source.stem + ".vtf")
        if proc.returncode != 0 or not generated.is_file():
            failure = (proc.stderr or proc.stdout or "")[-500:]
            # The stock one-pixel default normal is rejected by some VTFCmd builds.
            # Substitute a valid 4x4 flat tangent-space normal only for that known asset.
            if source.name.lower() == "default_normal.tga":
                fallback_source = target.parent / (source.stem + "_4x4_fallback.tga")
                header = bytearray(18)
                header[2] = 2  # uncompressed true-color TGA
                header[12:14] = (4).to_bytes(2, "little")
                header[14:16] = (4).to_bytes(2, "little")
                header[16] = 32
                header[17] = 0x28  # 8-bit alpha, top-left origin
                pixel = bytes((255, 128, 128, 255))  # BGRA: flat +Z normal
                fallback_source.write_bytes(bytes(header) + pixel * 16)
                retry = subprocess.run(
                    [vtfcmd, "-file", str(fallback_source), "-output", str(target.parent)],
                    capture_output=True, text=True, check=False,
                )
                fallback_vtf = target.parent / (fallback_source.stem + ".vtf")
                if retry.returncode == 0 and fallback_vtf.is_file():
                    fallback_vtf.replace(target)
                    warnings.append("Replaced invalid 1x1 default_normal.tga with a generated 4x4 flat-normal fallback for VTF compilation.")
                    fallback_source.unlink(missing_ok=True)
                    return target.is_file()
                retry_failure = (retry.stderr or retry.stdout or "")[-500:]
                warnings.append(f"VTFCmd failed for {source} and its 4x4 fallback: {retry_failure or failure}")
                fallback_source.unlink(missing_ok=True)
                return False
            warnings.append(f"VTFCmd failed for {source}: {failure}")
            return False
        if generated != target and generated.exists(): generated.replace(target)
        return target.is_file()
    except OSError as exc:
        warnings.append(f"Could not run VTFCmd for {source}: {exc}")
        return False

def convert_vmat_file(vmat_path: Path, materials_root: Path, output_root: Path,
                      vtfcmd: str = "", brush_material: bool = True, search_roots=None) -> dict:
    warnings: list[str] = []
    source_text = vmat_path.read_text(encoding="utf-8-sig", errors="replace")
    tree = parse_keyvalues(source_text)
    flat = list(_walk(tree))
    shader = next((str(v) for _, k, v in flat if k.lower() in {"shader", "m_shadername"} and isinstance(v, str)), "unknown")
    shader_low = shader.lower()
    vmt_shader = "LightmappedGeneric" if brush_material else "VertexLitGeneric"
    if any(x in shader_low for x in ("unlit", "postprocess", "particle", "ui")):
        vmt_shader = "UnlitGeneric"
    params: dict[str, str] = {}
    unknown: list[dict] = []
    texture_values = []
    for path, key, value in flat:
        low = key.lower()
        if low in _VECTOR_KEYS:
            params[_VECTOR_KEYS[low]] = _format_parameter(value)
            continue
        if low in _FLAG_KEYS:
            params[_FLAG_KEYS[low]] = _truth(value)
            continue
        if low in {"f_alpha_test", "alpha_test"}:
            params["$alphatest"] = _truth(value)
            continue
        if low in {"f_translucent", "translucent"}:
            params["$translucent"] = _truth(value)
            continue
        if low in {"f_self_illum", "self_illum"}:
            params["$selfillum"] = _truth(value)
            continue
        if low in {"surfaceprop", "m_surfaceproperty", "m_surfacepropname"}:
            params["$surfaceprop"] = str(value)
            continue
        if isinstance(value, (dict, list)): continue
        if low in _TEXTURE_KEYS:
            tex = _texture_reference(value)
            if tex:
                params[_TEXTURE_KEYS[low]] = "s2_import/" + tex
                texture_values.append(value)
        elif low in _SCALAR_KEYS:
            params[_SCALAR_KEYS[low]] = _truth(value)
        elif low in _BOOL_KEYS:
            params[_BOOL_KEYS[low]] = _truth(value)
        elif low in {"shader", "m_shadername", "m_nodename", "m_editorclass"}:
            continue
        elif low.startswith(("g_t", "g_fl", "g_b", "g_v", "g_c", "f_")):
            unknown.append({"key": path, "value": value})
    # Modern text KV3 stores shader inputs as arrays of {m_name, m_pValue/...} records.
    for parameter_name, parameter_value in _parameter_records(tree):
        low = parameter_name.lower()
        if low in _TEXTURE_KEYS:
            tex = _texture_reference(parameter_value)
            if tex:
                params[_TEXTURE_KEYS[low]] = "s2_import/" + tex
                texture_values.append(parameter_value)
        elif low in _SCALAR_KEYS:
            params[_SCALAR_KEYS[low]] = _truth(parameter_value)
        elif low in _BOOL_KEYS:
            params[_BOOL_KEYS[low]] = _truth(parameter_value)
        elif low in _VECTOR_KEYS:
            params[_VECTOR_KEYS[low]] = _format_parameter(parameter_value)
        elif low in _FLAG_KEYS:
            params[_FLAG_KEYS[low]] = _truth(parameter_value)
        elif low in {"f_alpha_test", "alpha_test"}:
            params["$alphatest"] = _truth(parameter_value)
        elif low in {"f_translucent", "translucent"}:
            params["$translucent"] = _truth(parameter_value)
        elif low in {"f_self_illum", "self_illum"}:
            params["$selfillum"] = _truth(parameter_value)
        elif low.startswith(("g_t", "g_fl", "g_b", "g_v", "g_c", "f_")):
            unknown.append({"key": parameter_name, "value": parameter_value})
    if "$basetexture" not in params:
        warnings.append(f"{vmat_path.name}: no recognized base-color texture parameter; VMT may render as a fallback.")
    for texture in dict.fromkeys(texture_values):
        _convert_texture(texture, materials_root, output_root, vtfcmd, warnings, search_roots)
    vmt_path = output_root / vmat_path.relative_to(materials_root).with_suffix(".vmt")
    vmt_path.parent.mkdir(parents=True, exist_ok=True)
    params.setdefault("$surfaceprop", "default")
    lines = [f'"{vmt_shader}"', "{"]
    lines += [f'    "{k}" "{v}"' for k, v in sorted(params.items())]
    lines.append("}")
    vmt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"source_vmat": str(vmat_path), "output_vmt": str(vmt_path),
            "shader_source": shader, "shader_target": vmt_shader,
            "parameters": params, "unknown_parameters": unknown, "warnings": warnings}

def stage_materials_to_game(source_materials_root: Path, game_dir: Path) -> int:
    """Copy generated s2_import materials into the configured CS:S game directory."""
    source_root = Path(source_materials_root)
    game_root = Path(game_dir)
    # The GUI may be given the Steam install root rather than the mod directory.
    # Stage assets beside gameinfo.txt so the game and studiomdl see the same files.
    if not (game_root / "gameinfo.txt").is_file() and (game_root / "cstrike" / "gameinfo.txt").is_file():
        game_root = game_root / "cstrike"
    if not source_root.is_dir() or not game_root.is_dir():
        return 0
    target_root = game_root / "materials" / "s2_import"
    try:
        resolved_source = source_root.resolve()
        resolved_target = target_root.resolve()
        if resolved_source == resolved_target or resolved_source in resolved_target.parents:
            return 0
    except OSError:
        pass
    copied = 0
    for source in source_root.rglob("*"):
        if not source.is_file():
            continue
        destination = target_root / source.relative_to(source_root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied += 1
    return copied


def convert_vmat_references(material_refs: list[str], materials_root: Path,
                            output_materials_root: Path, vtfcmd: str = "", search_roots=None,
                            brush_material: bool = True) -> dict:
    results, missing, warnings = [], [], []
    roots = [materials_root] + [Path(p) for p in (search_roots or []) if Path(p) != materials_root]
    for ref in sorted(set(material_refs), key=str.lower):
        source = None
        source_root = materials_root
        for root in roots:
            source = _resolve_vmat(root, ref)
            if source is not None:
                source_root = root
                break
        if source is None:
            missing.append(ref)
            continue
        try:
            result = convert_vmat_file(source, source_root, output_materials_root, vtfcmd,
                                       brush_material=brush_material, search_roots=roots)
            result["source_vmat_ref"] = ref
            results.append(result)
            warnings.extend(result["warnings"])
        except Exception as exc:
            warnings.append(f"VMAT conversion failed for {ref}: {exc}")
    return {"converted_count": len(results), "missing_vmat": missing,
            "results": results, "warnings": warnings,
            "limitations": ["Source 2 shader graphs are approximated by a Source 1 shader family.",
                            "Unsupported VMAT parameters are reported, not silently translated.",
                            "Compiled .vtex_c extraction and shader-specific procedural features require separate handling."]}
