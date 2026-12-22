"""Optional Blender Source Tools -> SMD/QC -> CS:S studiomdl model pipeline.

The module deliberately keeps tool execution optional. It inventories candidate source
assets even when Blender/studiomdl are not configured, and only emits VMF prop entities
for models that were actually compiled.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Iterable

def resolve_blender_executable(configured: str | Path | None = None) -> str:
    """Resolve Blender from an explicit path, environment, PATH, or common installs."""
    import os
    import re
    configured_text = str(configured or "").strip().strip('"')
    if configured_text and Path(configured_text).is_file():
        return str(Path(configured_text).resolve())

    candidates: list[Path] = []
    env_path = os.environ.get("BLENDER_EXECUTABLE", "").strip().strip('"')
    if env_path:
        candidates.append(Path(env_path))
    on_path = shutil.which("blender") or shutil.which("blender.exe")
    if on_path:
        candidates.append(Path(on_path))

    if os.name == "nt":
        roots = []
        for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            value = os.environ.get(variable)
            if value:
                roots.append(Path(value))
        for root in roots:
            candidates.extend(root.glob("Blender Foundation/Blender*/blender.exe"))
            candidates.extend(root.glob("Programs/Blender Foundation/Blender*/blender.exe"))
        try:
            import winreg
            uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                try:
                    with winreg.OpenKey(hive, uninstall) as key:
                        for index in range(winreg.QueryInfoKey(key)[0]):
                            try:
                                subkey_name = winreg.EnumKey(key, index)
                                with winreg.OpenKey(key, subkey_name) as subkey:
                                    display = str(winreg.QueryValueEx(subkey, "DisplayName")[0])
                                    install = str(winreg.QueryValueEx(subkey, "InstallLocation")[0])
                                if "blender" in display.lower() and install:
                                    candidates.extend((Path(install) / "blender.exe",
                                                       Path(install) / "Blender" / "blender.exe"))
                            except OSError:
                                continue
                except OSError:
                    continue
        except ImportError:
            pass
    else:
        candidates.extend(Path(path) for path in (
            "/usr/bin/blender", "/usr/local/bin/blender",
            "/Applications/Blender.app/Contents/MacOS/Blender",
        ))

    valid = []
    seen = set()
    for candidate in candidates:
        try:
            resolved = candidate.expanduser().resolve()
            if resolved.is_file() and str(resolved).casefold() not in seen:
                seen.add(str(resolved).casefold())
                valid.append(resolved)
        except OSError:
            continue
    if not valid:
        return ""

    def version_key(path: Path):
        matches = re.findall(r"\d+(?:\.\d+)*", str(path.parent))
        version = tuple(int(part) for part in matches[-1].split(".")) if matches else ()
        return (version, str(path).casefold())

    return str(max(valid, key=version_key))


SUPPORTED_SOURCE_EXTENSIONS = (".dmx", ".fbx")
SUPPORTED_PROP_CLASSES = {"prop_static", "prop_dynamic", "prop_dynamic_override", "prop_physics", "prop_physics_override", "prop_physics_multiplayer"}


def extract_smd_material_names(smd_path: str | Path) -> list[str]:
    """Read material names from the SMD triangles section."""
    names = []
    in_triangles = False
    for line in Path(smd_path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.lower() == "triangles":
            in_triangles = True
            continue
        if not in_triangles or not stripped:
            continue
        if stripped.lower() == "end":
            break
        if stripped.split()[0].lstrip("+-").isdigit():
            continue
        names.append(stripped.strip('"'))
    return sorted(set(names), key=str.lower)


def safe_name(value: str) -> str:
    cleaned = "".join(c if c.isalnum() or c in "_-" else "_" for c in Path(value.replace("\\", "/")).stem)
    return cleaned.strip("_") or "source_model"


def model_key(source_model: str) -> str:
    normalized = source_model.replace("\\", "/").lower()
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:8]


def find_model_source(project_root: str | Path, source_model: str) -> tuple[Path | None, list[Path]]:
    """Resolve a VMAP .vmdl reference to an editable DMX/FBX with the same relative stem."""
    root = Path(project_root)
    ref = Path(source_model.replace("\\", "/"))
    relative = ref.with_suffix("")
    candidates: list[Path] = []
    for ext in SUPPORTED_SOURCE_EXTENSIONS:
        direct = root / relative.with_suffix(ext)
        if direct.is_file():
            candidates.append(direct)
    if candidates:
        return candidates[0], candidates

    wanted_stem = ref.stem.lower()
    wanted_relative = relative.as_posix().lower()
    matches: list[Path] = []
    try:
        for path in root.rglob("*"):
            if path.is_file() and path.suffix.lower() in SUPPORTED_SOURCE_EXTENSIONS:
                rel = path.relative_to(root).with_suffix("").as_posix().lower()
                stem = path.stem.lower()
                if rel == wanted_relative or stem == wanted_stem or rel.startswith(wanted_relative + "_") or stem.startswith(wanted_stem + "_"):
                    matches.append(path)
    except OSError:
        pass
    def source_rank(path: Path):
        # Prefer renderable geometry over physics/collision/animation sidecars.
        # Within render candidates, prefer LOD0, then an unnumbered source, then
        # higher LODs. DMX remains the tie-breaker over FBX for otherwise equal
        # candidates because it retains Source 2 material assignments more often.
        stem = path.stem.lower()
        tokens = set(stem.replace("-", "_").split("_"))
        non_render = bool(tokens & {
            "physics", "phys", "collision", "collider", "hitbox", "hull",
            "skeleton", "skele", "animation", "anim", "ragdoll",
        })
        lod_tokens = [token for token in tokens if token.startswith("lod") and token[3:].isdigit()]
        if not lod_tokens:
            lod_rank = 1
        else:
            lod_rank = 0 if "lod0" in lod_tokens else 2
        render_hint = 0 if tokens & {"body", "mesh", "render", "model"} else 1
        return (
            1 if non_render else 0,
            lod_rank,
            render_hint,
            0 if path.suffix.lower() == ".dmx" else 1,
            len(stem),
            str(path).lower(),
        )
    matches.sort(key=source_rank)
    return (matches[0] if matches else None), matches


def write_qc(
    qc_path: str | Path,
    model_name: str,
    smd_name: str,
    static_prop: bool,
    collision: bool = True,
) -> Path:
    """Write a conservative QC for a static or dynamic CS:S model."""
    qc = Path(qc_path)
    qc.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        # $modelname is relative to the game's models/ directory; including
        # another models/ prefix creates models/models/s2_import in some SDK builds.
        f'$modelname "s2_import/{model_name}.mdl"',
        f'$body "body" "{smd_name}"',
        '$surfaceprop "default"',
        '$cdmaterials "s2_import"',
    ]
    if static_prop:
        lines.append("$staticprop")
    if collision:
        lines.extend([f'$collisionmodel "{smd_name}"', "{", "    $concave", "}"])
    lines.extend([f'$sequence "idle" "{smd_name}"', ""])
    qc.write_text("\n".join(lines), encoding="utf-8")
    return qc


def _blender_script_path() -> Path:
    return Path(__file__).with_name("blender_export.py")


def _run_logged_process(
    command: list[str],
    log_path: str | Path,
    timeout: int,
    cwd: str | Path,
) -> tuple[subprocess.CompletedProcess, str]:
    """Run an external tool and persist its complete stdout/stderr, including failures."""
    import time

    log_file = Path(log_path)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    header = (
        f"Command: {subprocess.list2cmdline(command)}\n"
        f"Working directory: {cwd}\n"
        f"Timeout: {timeout}s\n"
    )

    def as_text(value) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return str(value)

    try:
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout,
            cwd=str(cwd), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        log = (
            header + f"\nRESULT: TIMEOUT after {elapsed:.1f}s\n"
            + "\n--- STDOUT (partial) ---\n" + as_text(exc.stdout)
            + "\n--- STDERR (partial) ---\n" + as_text(exc.stderr)
        )
        log_file.write_text(log, encoding="utf-8", errors="replace")
        raise RuntimeError(
            f"Process timed out after {timeout}s. Full log: {log_file}\n{log[-8000:]}"
        ) from exc
    except OSError as exc:
        elapsed = time.monotonic() - started
        log = header + f"\nRESULT: FAILED TO START after {elapsed:.1f}s\n{type(exc).__name__}: {exc}\n"
        log_file.write_text(log, encoding="utf-8", errors="replace")
        raise RuntimeError(f"Could not launch process. Full log: {log_file}\n{exc}") from exc

    elapsed = time.monotonic() - started
    log = (
        header + f"\nExit code: {completed.returncode}\nElapsed: {elapsed:.1f}s\n"
        + "\n--- STDOUT ---\n" + (completed.stdout or "")
        + "\n--- STDERR ---\n" + (completed.stderr or "")
    )
    log_file.write_text(log, encoding="utf-8", errors="replace")
    return completed, log


def export_smd_with_blender(
    blender_exe: str | Path,
    source_file: str | Path,
    export_dir: str | Path,
    object_name: str,
    timeout: int = 1800,
) -> tuple[Path, dict]:
    """Run Blender headlessly and export the imported static mesh through Blender Source Tools."""
    blender = Path(blender_exe)
    source = Path(source_file)
    out = Path(export_dir)
    out.mkdir(parents=True, exist_ok=True)
    if not blender.is_file():
        raise FileNotFoundError(f"Blender executable not found: {blender}")
    if not source.is_file():
        raise FileNotFoundError(f"Source model file not found: {source}")
    script = _blender_script_path()
    if not script.is_file():
        raise FileNotFoundError(f"Bundled Blender export script is missing: {script}")
    command = [
        str(blender), "--background", "--factory-startup",
        "--python", str(script), "--",
        str(source.resolve()), str(out.resolve()), safe_name(object_name),
    ]
    log_path = out / "logs" / f"{safe_name(object_name)}_blender.log"
    completed, log = _run_logged_process(command, log_path, timeout, out)
    result_file = out / "blender_export_result.json"
    if completed.returncode != 0:
        raise RuntimeError(
            f"Blender export failed (exit {completed.returncode}). Full log: {log_path}\n{log[-12000:]}"
        )
    if not result_file.is_file():
        raise RuntimeError(
            f"Blender exited without writing its result file. Full log: {log_path}\n{log[-8000:]}"
        )
    result = json.loads(result_file.read_text(encoding="utf-8"))
    if result.get("status") == "failed":
        raise RuntimeError(
            f"Blender script reported failure: {result.get('error', 'unknown error')}. "
            f"Full log: {log_path}\n{result.get('traceback', '')}\n{log[-8000:]}"
        )
    smd = Path(result.get("smd_file", ""))
    if not smd.is_file():
        raise RuntimeError(
            f"Blender reported success but the SMD file is missing: {smd}. "
            f"Full log: {log_path}\n{log[-8000:]}"
        )
    result["log_file"] = str(log_path)
    result["log_tail"] = log[-4000:]
    return smd, result


def resolve_game_directory(game_dir: str | Path | None) -> Path:
    """Resolve a CS:S install root to the actual mod directory containing gameinfo.txt."""
    game = Path(game_dir).expanduser()
    candidates = [game, game / "cstrike", game / "hl2"]
    for candidate in candidates:
        if (candidate / "gameinfo.txt").is_file():
            return candidate
    return game


def compile_qc(
    studiomdl_exe: str | Path,
    game_dir: str | Path,
    qc_file: str | Path,
    output_dir: str | Path,
    timeout: int = 900,
) -> dict:
    """Compile one QC using the user's CS:S studiomdl and stage generated model files."""
    compiler, game, qc = Path(studiomdl_exe), resolve_game_directory(game_dir), Path(qc_file)
    if not compiler.is_file():
        raise FileNotFoundError(f"studiomdl.exe not found: {compiler}")
    if not game.is_dir():
        raise FileNotFoundError(f"CS:S game directory not found: {game}")
    if not (game / "gameinfo.txt").is_file():
        raise FileNotFoundError(
            f"No gameinfo.txt found in {game} or its cstrike/hl2 subfolders. "
            "Select the Counter-Strike Source install folder or its cstrike game folder."
        )
    if not qc.is_file():
        raise FileNotFoundError(f"QC file not found: {qc}")
    command = [str(compiler), "-nop4", "-game", str(game), str(qc)]
    log_path = Path(output_dir) / "logs" / f"{qc.stem}_studiomdl.log"
    completed, log = _run_logged_process(command, log_path, timeout, qc.parent)
    if completed.returncode != 0:
        raise RuntimeError(
            f"studiomdl failed (exit {completed.returncode}) for {qc.name}. "
            f"Full log: {log_path}\n{log[-12000:]}"
        )
    model_name = _qc_model_name(qc)
    staged = Path(output_dir) / "models" / "s2_import"
    staged.mkdir(parents=True, exist_ok=True)

    # The generated QC declares models/s2_import/<name>.mdl. Some Source SDK
    # toolchains resolve that path under the game models directory, creating
    # game/models/models/s2_import instead of the canonical game/models/s2_import.
    compiled_roots = [
        game / "models" / "s2_import",
        game / "models" / "models" / "s2_import",
    ]
    compiled_root = next(
        (root for root in compiled_roots if (root / (model_name + ".mdl")).is_file()),
        compiled_roots[0],
    )
    copied = []
    for artifact in compiled_root.glob(model_name + ".*"):
        target = staged / artifact.name
        shutil.copy2(artifact, target)
        copied.append(str(target))
    mdl = staged / (model_name + ".mdl")
    if not mdl.is_file():
        searched = ", ".join(str(root / (model_name + ".mdl")) for root in compiled_roots)
        raise RuntimeError(
            f"studiomdl returned success but {mdl.name} was not found. "
            f"Checked compiler output paths: {searched}. "
            f"Check the QC $modelname and CS:S game path.\n{log[-8000:]}"
        )
    return {
        "model_file": str(mdl),
        "artifacts": copied,
        "compiler_model_file": str(compiled_root / (model_name + ".mdl")),
        "log_file": str(log_path),
        "log_tail": log[-4000:],
    }


def resolve_studiomdl_executable(configured: str | Path | None, game_dir: str | Path | None) -> str:
    """Use the configured compiler, or detect the standard CS:S sibling bin path."""
    configured_text = str(configured or "").strip()
    if configured_text and Path(configured_text).is_file():
        return str(Path(configured_text))
    if game_dir:
        game = Path(game_dir)
        candidates = [
            game / "bin" / "studiomdl.exe",
            game.parent / "bin" / "studiomdl.exe",
            game.parent.parent / "bin" / "studiomdl.exe",
        ]
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
    return configured_text


def _qc_model_name(qc_path: Path) -> str:
    for line in qc_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.strip().lower().startswith("$modelname"):
            value = line.split('"')[1]
            return Path(value.replace("\\", "/")).stem
    raise ValueError(f"QC has no $modelname directive: {qc_path}")


def normalized_scale(values):
    """Return a finite three-axis scale, defaulting absent values to identity."""
    import math
    raw = list(values or [])
    raw = (raw + [1.0, 1.0, 1.0])[:3]
    try:
        scale = tuple(float(value) for value in raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("scale contains a non-numeric value") from exc
    if not all(math.isfinite(value) for value in scale):
        raise ValueError("scale contains a non-finite value")
    if any(abs(value) < 1e-8 for value in scale):
        raise ValueError("zero scale cannot be represented in a compiled model")
    return scale


def scale_variant_key(scale):
    return "_".join(f"{value:.6g}".replace("-", "m").replace(".", "p") for value in scale)


def scale_smd_geometry(source_smd, target_smd, scale):
    """Bake scale into SMD vertices and preserve triangle facing for mirrored variants."""
    import math
    source, target = Path(source_smd), Path(target_smd)
    sx, sy, sz = scale
    mirrored = (sx * sy * sz) < 0
    lines = source.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    in_triangles = False
    triangle_row = 0
    vertex_line_indices = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.lower() == "triangles":
            in_triangles = True
            continue
        if not in_triangles or not stripped:
            continue
        if stripped.lower() == "end":
            break
        if triangle_row == 0:
            triangle_row = 1
            vertex_line_indices = []
            continue
        parts = stripped.split()
        if len(parts) < 9:
            raise ValueError(f"Malformed SMD vertex row at line {index + 1}")
        try:
            px, py, pz, nx, ny, nz, u, v = [float(value) for value in parts[1:9]]
        except ValueError as exc:
            raise ValueError(f"Non-numeric SMD vertex row at line {index + 1}") from exc
        px, py, pz = px * sx, py * sy, pz * sz
        px, py, pz = (0.0 if abs(value) < 1e-12 else value for value in (px, py, pz))
        nx, ny, nz = nx / sx, ny / sy, nz / sz
        nx, ny, nz = (0.0 if abs(value) < 1e-12 else value for value in (nx, ny, nz))
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        if length > 1e-12:
            nx, ny, nz = nx / length, ny / length, nz / length
        parts[1:9] = [f"{value:.9g}" for value in (px, py, pz, nx, ny, nz, u, v)]
        lines[index] = " ".join(parts)
        vertex_line_indices.append(index)
        triangle_row += 1
        if triangle_row == 4:
            if mirrored:
                # A negative determinant reverses geometric orientation. Swap the
                # final two vertices so the transformed face winding still matches
                # the inverse-transpose transformed normals.
                lines[vertex_line_indices[1]], lines[vertex_line_indices[2]] = (
                    lines[vertex_line_indices[2]], lines[vertex_line_indices[1]]
                )
            triangle_row = 0
            vertex_line_indices = []
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def process_model_instances(
    project_root: str | Path,
    rows: Iterable[dict],
    output_dir: str | Path,
    toolchain: dict | None = None,
    progress: Callable[[str], None] | None = None,
    manifest_name: str = "model_pipeline_manifest.json",
) -> dict:
    """Resolve, export and compile unique referenced models; return model-path mappings."""
    root, out = Path(project_root), Path(output_dir)
    tools = toolchain or {}
    blender = resolve_blender_executable(tools.get("blender", ""))
    game_dir = str(tools.get("game_dir", "")).strip()
    studiomdl = resolve_studiomdl_executable(tools.get("studiomdl", ""), game_dir)
    rows = list(rows)
    result = {"models": [], "compiled_models": {}, "warnings": [], "errors": []}
    usages: dict[str, set[str]] = {}
    scales_by_ref: dict[str, set[tuple[float, float, float]]] = {}
    for row in rows:
        ref = str(row.get("source_model", "")).strip()
        if ref:
            usages.setdefault(ref, set()).add(str(row.get("source_entity_class", "prop_static")).lower())
            try:
                scales_by_ref.setdefault(ref, set()).add(normalized_scale(row.get("scales")))
            except ValueError as exc:
                result["warnings"].append(f"{ref} instance {row.get('element_index')}: {exc}.")

    source_root = out / "models" / "s2_import"
    source_root.mkdir(parents=True, exist_ok=True)

    for index, (ref, classes) in enumerate(sorted(usages.items(), key=lambda item: item[0].lower()), 1):
        if progress:
            progress(f"Model pipeline [{index}/{len(usages)}]: resolving {ref}")
        source, matches = find_model_source(root, ref)
        record = {
            "source_model": ref,
            "source_file": str(source) if source else None,
            "candidate_files": [str(p) for p in matches],
            "usages": sorted(classes),
            "status": "source_missing" if source is None else "source_found",
            "compiled": {},
        }
        if source is None:
            result["warnings"].append(f"No editable .dmx or .fbx source found for {ref}.")
            result["models"].append(record)
            continue
        if len(matches) > 1:
            result["warnings"].append(
                f"Multiple source files match {ref}; using {source.name}. Candidates: "
                + ", ".join(p.name for p in matches)
            )
        if not blender:
            record["status"] = "awaiting_blender_path"
            result["warnings"].append(
                f"Found {source.name} for {ref}, but Blender is not configured; SMD/QC export was skipped."
            )
            result["models"].append(record)
            continue

        base = f"{safe_name(ref)}_{model_key(ref)}"
        try:
            smd, export_info = export_smd_with_blender(blender, source, source_root, base)
            record["smd_file"] = str(smd)
            record["blender"] = export_info
            record["status"] = "smd_exported"
        except Exception as exc:
            record["status"] = "blender_failed"
            record["error"] = str(exc)
            result["errors"].append(f"{ref}: {exc}")
            result["models"].append(record)
            continue

        variants = set()
        if classes & {"prop_static"}:
            variants.add("static")
        if classes & {"prop_dynamic", "prop_dynamic_override", "prop_physics", "prop_physics_override", "prop_physics_multiplayer"}:
            variants.add("dynamic")
        if not variants:
            variants.add("static")

        for scale in sorted(scales_by_ref.get(ref, {(1.0, 1.0, 1.0)})):
            scale_key = scale_variant_key(scale)
            is_unit_scale = all(abs(value - 1.0) <= 1e-5 for value in scale)
            scaled_smd = smd if is_unit_scale else scale_smd_geometry(smd, source_root / f"{base}_scale_{scale_key}.smd", scale)
            scale_record = {"scale": list(scale), "scale_key": scale_key, "smd_file": str(scaled_smd), "compiled": {}}
            for variant in sorted(variants):
                model_name = f"{base}_{variant}" if is_unit_scale else f"{base}_{variant}_scale_{scale_key}"
                qc = write_qc(source_root / f"{model_name}.qc", model_name, scaled_smd.name, static_prop=(variant == "static"), collision=True)
                record.setdefault("qc_files", []).append(str(qc))
                if not studiomdl or not game_dir:
                    result["warnings"].append(f"Exported {scaled_smd.name} and {qc.name}, but studiomdl and/or the CS:S game directory is not configured; compilation was skipped.")
                    continue
                try:
                    compiled = compile_qc(studiomdl, game_dir, qc, out)
                    scale_record["compiled"][variant] = compiled
                    record["compiled"].setdefault(f"{scale_key}:{variant}", compiled)
                    record["status"] = "compiled"
                    result["compiled_models"].setdefault(f"{ref}|scale={scale_key}", {})[variant] = f"models/s2_import/{model_name}.mdl"
                    if is_unit_scale:
                        result["compiled_models"].setdefault(ref, {})[variant] = f"models/s2_import/{model_name}.mdl"
                except Exception as exc:
                    record["status"] = "compile_failed"
                    record.setdefault("errors", []).append(str(exc))
                    result["errors"].append(f"{ref} ({variant}, scale {scale}): {exc}")
            record.setdefault("scale_variants", []).append(scale_record)
        result["models"].append(record)

    out.mkdir(parents=True, exist_ok=True)
    (out / manifest_name).write_text(
        json.dumps(result, indent=2), encoding="utf-8"
    )
    return result



def process_geometry_mesh_models(
    mesh_report: dict,
    output_dir: str | Path,
    toolchain: dict | None = None,
    progress: Callable[[str], None] | None = None,
) -> dict:
    """Turn failed brush candidates into compiled static props using Blender-generated SMD."""
    out = Path(output_dir)
    tools = toolchain or {}
    blender = resolve_blender_executable(tools.get("blender", ""))
    game_dir = str(tools.get("game_dir", "")).strip()
    studiomdl = resolve_studiomdl_executable(tools.get("studiomdl", ""), game_dir)
    source_root = out / "models" / "s2_import"
    source_root.mkdir(parents=True, exist_ok=True)
    result = {"models": [], "compiled_models": {}, "prop_entities": [], "warnings": [], "errors": []}
    for index, mesh in enumerate(mesh_report.get("meshes", []), 1):
        source_text = mesh.get("model_source_json")
        if mesh.get("status") != "model_candidate" or not source_text:
            continue
        source = Path(source_text)
        name = safe_name(mesh.get("model_name") or source.stem)
        record = {"source_mesh_element": mesh.get("cmapmesh_element_index"),
                  "source_file": str(source), "model_name": name, "status": "candidate"}
        if not source.is_file():
            record["status"] = "source_missing"
            result["warnings"].append("Geometry package missing for mesh " + name)
            result["models"].append(record)
            continue
        if not blender:
            record["status"] = "awaiting_blender_path"
            result["warnings"].append("Complex mesh " + name + " is ready for Blender, but Blender is not configured.")
            result["models"].append(record)
            continue
        if progress:
            progress("Blender model conversion [" + str(index) + "]: " + name)
        try:
            smd, export_info = export_smd_with_blender(blender, source, source_root, name)
            record["smd_file"] = str(smd)
            record["blender"] = export_info
            qc = write_qc(source_root / (name + "_static.qc"), name + "_static", smd.name,
                          static_prop=True, collision=True)
            record["qc_file"] = str(qc)
            if not studiomdl or not game_dir:
                record["status"] = "smd_exported"
                result["warnings"].append("Complex mesh " + name + " exported to SMD/QC, but studiomdl or CS:S game directory is not configured.")
            else:
                try:
                    compiled = compile_qc(studiomdl, game_dir, qc, out)
                    record["collision"] = "concave"
                except Exception as collision_error:
                    # Open/non-manifold meshes may still be useful visual props.
                    # Retry without a collision model rather than losing the render mesh.
                    qc = write_qc(source_root / (name + "_static.qc"), name + "_static",
                                  smd.name, static_prop=True, collision=False)
                    compiled = compile_qc(studiomdl, game_dir, qc, out)
                    record["collision"] = "omitted_after_compile_failure"
                    record["collision_warning"] = str(collision_error)
                    result["warnings"].append(
                        "Compiled visual-only model " + name +
                        "; concave collision compilation failed and no collision mesh was included."
                    )
                record["compiled"] = compiled
                record["status"] = "compiled"
                synthetic_ref = "__geometry_mesh__/" + name
                result["compiled_models"][synthetic_ref] = {"static": "models/s2_import/" + name + "_static.mdl"}
                result["prop_entities"].append({
                    "source_model": synthetic_ref, "source_entity_class": "prop_static",
                    "origin": mesh.get("model_origin") or [0, 0, 0], "angles": [0, 0, 0], "scales": [1, 1, 1],
                    "element_index": mesh.get("cmapmesh_element_index"),
                    "targetname": "s2_mesh_" + str(mesh.get("cmapmesh_element_index")),
                })
        except Exception as exc:
            record["status"] = "failed"
            record["error"] = str(exc)
            result["errors"].append("Complex mesh " + name + ": " + str(exc))
        result["models"].append(record)
    return result


def build_prop_entities(rows: Iterable[dict], compiled_models: dict, warnings: list[str] | None = None) -> list[dict]:
    """Create VMF prop entities only for compiled models and usable placement records.

    VMAP position and angle values are passed through unchanged for this initial
    integration. A real-map Hammer comparison is still required to certify axis
    conventions and rotation order.
    """
    warnings = warnings if warnings is not None else []
    entities = []
    for row in rows:
        ref = str(row.get("source_model", ""))
        classname = str(row.get("source_entity_class", "prop_static")).lower()
        if classname not in SUPPORTED_PROP_CLASSES:
            classname = "prop_static"
        variant = "static" if classname == "prop_static" else "dynamic"
        try:
            scale = normalized_scale(row.get("scales"))
        except ValueError as exc:
            warnings.append(f"Skipped {ref} instance {row.get('element_index')}: {exc}.")
            continue
        scale_key = scale_variant_key(scale)
        model = compiled_models.get(f"{ref}|scale={scale_key}", {}).get(variant)
        if not model and all(abs(value - 1.0) <= 1e-5 for value in scale):
            model = compiled_models.get(ref, {}).get(variant)
        if not model:
            if any(abs(value - 1.0) > 1e-5 for value in scale):
                warnings.append(
                    f"Skipped {ref} instance {row.get('element_index')}: no compiled model variant "
                    f"exists for scale {list(scale)}."
                )
            continue
        origin = row.get("origin") or []
        angles = row.get("angles") or []
        scales = row.get("scales") or []
        if len(origin) < 3 or len(angles) < 3 or any(v is None for v in origin[:3] + angles[:3]):
            warnings.append(f"Skipped {ref} instance {row.get('element_index')}: missing origin or angles.")
            continue
        try:
            xyz = [float(v) for v in origin[:3]]
            pyr = [float(v) for v in angles[:3]]
        except (TypeError, ValueError):
            warnings.append(f"Skipped {ref} instance {row.get('element_index')}: non-numeric transform.")
            continue
        entity = {
            "id": str(100000 + len(entities)),
            "classname": classname,
            "origin": " ".join(f"{v:.6g}" for v in xyz),
            "angles": " ".join(f"{v:.6g}" for v in pyr),
            "model": model,
            "solid": str(row.get("solid") if row.get("solid") not in (None, "") else "6"),
            "disableshadows": ("1" if row.get("disableshadows") is True else "0" if row.get("disableshadows") is False else str(row.get("disableshadows") or "0")),
        }
        skin = row.get("skin")
        if skin not in (None, ""):
            try:
                entity["skin"] = str(int(skin))
            except (TypeError, ValueError):
                warnings.append(f"Ignored non-numeric skin value {skin!r} on {ref} instance {row.get('element_index')}.")
        rendercolor = row.get("rendercolor")
        if rendercolor not in (None, ""):
            if isinstance(rendercolor, (list, tuple)):
                channels = [str(value) for value in rendercolor]
            else:
                channels = str(rendercolor).replace(",", " ").replace("[", " ").replace("]", " ").split()
            if len(channels) >= 3:
                entity["rendercolor"] = " ".join(channels[:3])
        # Preserve common Source 1 prop keyvalues that are otherwise lost when
        # the Source 2 entity is replaced by a compiled CS:S model instance.
        for key in ("targetname", "parentname", "spawnflags", "renderamt",
                    "rendermode", "renderfx", "rendertocubemaps", "materialoverride"):
            value = row.get(key)
            if isinstance(value, bool):
                entity[key] = "1" if value else "0"
            elif isinstance(value, (str, int, float)) and str(value).strip():
                rendered = str(value)
                if key == "materialoverride" and ".vmat" in rendered.lower():
                    material_path = rendered.replace(chr(92), "/").lstrip("/")
                    if material_path.lower().startswith("materials/"):
                        material_path = material_path[10:]
                    for suffix in (".vmat_c", ".vmat", ".vmt"):
                        if material_path.lower().endswith(suffix):
                            material_path = material_path[:-len(suffix)]
                            break
                    if not material_path.lower().startswith("s2_import/"):
                        material_path = "s2_import/" + material_path
                    rendered = material_path
                entity[key] = rendered
        # Model props can be I/O targets too. Preserve their structured outputs
        # and let the shared VMF entity writer serialize the connections block.
        props = row.get("entity_properties")
        node_attrs = row.get("entity_node_attributes")
        if isinstance(props, dict) or isinstance(node_attrs, dict):
            from .entity_conversion import _find_connections, _connection_fields
            connection_source = {"entity_properties": props or {}, "entity_node_attributes": node_attrs or {}}
            connections = []
            for connection in _find_connections(connection_source):
                parsed = _connection_fields(connection)
                if parsed: connections.append(parsed)
            if connections:
                entity["__connections__"] = connections
        entities.append(entity)
    return entities
