"""Write a positioned 3MF and ask the local QIDI Studio CLI to slice and save it."""
import json
import math
import re
import subprocess
import sys
import xml.etree.ElementTree as xml
from zipfile import ZipFile, ZIP_DEFLATED

import numpy as np
from shapely import Polygon, box

CORE = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
CONTENT = ('<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
           '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
           '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
           '<Default Extension="config" ContentType="text/xml"/></Types>')
RELS = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
SETTINGS = {"layer_height", "initial_layer_print_height", "wall_loops", "wall_sequence",
            "line_width", "top_shell_layers", "bottom_shell_layers", "sparse_infill_density",
            "skin_infill_density", "skeleton_infill_density", "sparse_infill_pattern",
            "internal_solid_infill_pattern", "enable_support",
            "support_type", "support_threshold_angle", "support_style", "print_sequence",
            "support_on_build_plate_only", "brim_type", "brim_width", "brim_object_gap"}


def origin(index, count, bed):
    # QIDI Studio's virtual plates are spaced 20% apart and grow towards -Y.
    row, col = divmod(index, math.ceil(math.sqrt(count)))
    return (col * 1.2 * bed[0], -row * 1.2 * bed[1])


def write_layout(path, plates, bed):
    model = xml.Element("model", unit="millimeter", xmlns=CORE)
    xml.SubElement(model, "metadata", name="QIDIStudio:3mfVersion").text = "1"
    resources = xml.SubElement(model, "resources")
    build = xml.SubElement(model, "build")
    config = xml.Element("config")
    for i, plate in enumerate(plates):
        dx, dy = origin(i, len(plates), bed)
        group = xml.SubElement(config, "plate")
        xml.SubElement(group, "metadata", key="plater_id", value=str(i + 1))
        for p in plate:
            number = str(len(resources) + 1)
            obj = xml.SubElement(resources, "object", id=number, name=p.part.name, type="model")
            mesh = xml.SubElement(obj, "mesh")
            vertices = xml.SubElement(mesh, "vertices")
            faces = xml.SubElement(mesh, "triangles")
            points, ids = np.unique(p.triangles().reshape(-1, 3), axis=0, return_inverse=True)
            for x, y, z in points:
                xml.SubElement(vertices, "vertex", x=f"{x:.7f}", y=f"{y:.7f}", z=f"{z:.7f}")
            for a, b, c in ids.reshape(-1, 3):
                xml.SubElement(faces, "triangle", v1=str(a), v2=str(b), v3=str(c))
            xml.SubElement(build, "item", objectid=number, transform=f"1 0 0 0 1 0 0 0 1 {dx} {dy} 0")
            instance = xml.SubElement(group, "model_instance")
            for key, value in (("object_id", number), ("instance_id", "0"), ("identify_id", number)):
                xml.SubElement(instance, "metadata", key=key, value=value)
    with ZipFile(path, "w", ZIP_DEFLATED, compresslevel=3) as archive:
        archive.writestr("[Content_Types].xml", CONTENT)
        archive.writestr("_rels/.rels", RELS)
        archive.writestr("3D/3dmodel.model", xml.tostring(model, encoding="utf-8"))
        archive.writestr("Metadata/model_settings.config", xml.tostring(config))


def preset(folder, name):
    """CLI expects resolved JSON. Preset names often differ from file stems."""
    bank = {}
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        bank[data["name"]] = data
    result = {}
    while name:
        if name not in bank:
            raise ValueError(f"Missing or circular preset {name!r} in {folder}")
        data = bank.pop(name)
        result = {**data, **result}
        name = data.get("inherits")
    result.pop("inherits", None)
    if result.get("instantiation") != "true":
        raise ValueError(f"Choose a concrete preset in {folder}")
    return result


def polygon(strings):
    return Polygon([tuple(map(float, s.split("x"))) for s in strings])


def profiles(root, job, plates):
    folder = root / job["series"]
    machine, process, filament = [preset(folder / k, job[k]) for k in ("machine", "process", "filament")]
    w, d, h = job["bed"]
    if not polygon(machine["printable_area"]).equals(box(0, 0, w, d)) or h > float(machine["printable_height"]):
        raise ValueError("Bed XY must match the machine preset and Z must not exceed its height")
    for data in (process, filament):
        compatible = data.get("compatible_printers")
        if compatible and machine["name"] not in compatible:
            raise ValueError(f"{data['name']} is incompatible with {machine['name']}")
    machine["printer_settings_id"] = machine["name"]
    filament["filament_settings_id"] = [filament["name"]]
    sequence = job["settings"].get("print_sequence", "by layer")
    if sequence not in {"by layer", "by object"}:
        raise ValueError(f"Unsupported print sequence {sequence!r}; choose by layer or by object")
    process.update(job["settings"], print_settings_id=process["name"])
    process["print_sequence"] = sequence
    for data in (machine, process):
        if "machine_start_gcode" in data:
            data["machine_start_gcode"] = normalize_layer_comment(
                data["machine_start_gcode"], job["settings"]["layer_height"])
    areas = machine.get("bed_exclude_area", [])
    if areas and all("," not in item for item in areas):
        areas = [",".join(areas)]
    for area in areas:
        if not area:
            continue
        excluded = polygon(area.split(",")).buffer(0)
        brim = brim_extent(process)
        for plate in plates:
            for p in plate:
                if excluded.intersects(box(p.x-brim, p.y-brim, p.x+p.width+brim, p.y+p.depth+brim)):
                    raise ValueError(f"{p.part.name} intersects machine exclusion. Increase margin")
    return {"machine": machine, "process": process, "filament": filament}


def brim_extent(settings):
    if settings.get("brim_type", "no_brim") == "no_brim":
        return 0
    if settings["brim_type"] != "outer_only":
        raise ValueError("Choose no_brim or outer_only with a fixed brim_width")
    width = float(settings["brim_width"])
    gap = float(settings["brim_object_gap"])
    if not math.isfinite(width + gap) or width <= 0 or gap < 0:
        raise ValueError("Invalid brim settings")
    return width + gap


def normalize_layer_comment(text, layer_height):
    """Keep the informational layer-height comment consistent with the process."""
    if not isinstance(text, str):
        return text
    return re.sub(r"; LAYER_HEIGHT: [0-9.]+", f"; LAYER_HEIGHT: {layer_height}", text)


def finalize_settings(path, job):
    """Make QIDI's saved project and per-object metadata agree with the job.

    The CLI writes the requested values into project_settings.config, but leaves
    different_settings_to_system empty and gives plate objects the stock profile
    layer height. QIDI can therefore fall back to the stock preset in its GUI.
    Rewrite those metadata fields after slicing, before verification/export.
    """
    with ZipFile(path) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    project_name = "Metadata/project_settings.config"
    project = json.loads(files[project_name])
    settings = job["settings"]
    for key, value in settings.items():
        project[key] = value
    overrides = sorted(settings)
    project["different_settings_to_system"] = [";".join(overrides), "", ""]
    if "machine_start_gcode" in project:
        project["machine_start_gcode"] = normalize_layer_comment(
            project["machine_start_gcode"], settings["layer_height"])
    files[project_name] = json.dumps(project, indent=2).encode()

    layer_height = float(settings["layer_height"])
    for name in list(files):
        if not re.fullmatch(r"Metadata/plate_\d+\.json", name):
            continue
        plate = json.loads(files[name])
        for obj in plate.get("bbox_objects", []):
            obj["layer_height"] = layer_height
        if "layer_height" in plate:
            plate["layer_height"] = layer_height
        files[name] = json.dumps(plate, separators=(",", ":")).encode()
    with ZipFile(path, "w", ZIP_DEFLATED, compresslevel=3) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def verify(directory, job, plates):
    result = json.loads((directory / "result.json").read_text())
    sliced = result.get("sliced_plates", [])
    if result.get("return_code") != 0 or len(sliced) != len(plates):
        raise ValueError(f"Incomplete slice: {result.get('error_string')}")
    project = directory / "project.3mf"
    with ZipFile(project) as archive:
        saved = json.loads(archive.read("Metadata/project_settings.config"))
        expected = dict(job["settings"], printer_settings_id=job["machine"],
                        print_settings_id=job["process"], filament_settings_id=[job["filament"]])
        expected.setdefault("print_sequence", "by layer")
        for key, value in expected.items():
            actual = saved.get(key)
            if actual != value and not numeric_match(actual, value):
                raise ValueError(f"QIDI saved {key}={actual!r}, requested {value!r}")
        if "different_settings_to_system" in saved:
            actual_overrides = set(saved["different_settings_to_system"][0].split(";"))
            missing = set(job["settings"]) - actual_overrides
            if missing:
                raise ValueError(f"QIDI override metadata is missing: {sorted(missing)}")
        for i, plate in enumerate(plates):
            info = sliced[i]
            objects = info.get("objects", [])
            if (not archive.getinfo(f"Metadata/plate_{i+1}.gcode").file_size
                    or info["id"] != i+1 or len(objects) != len(plate)):
                raise ValueError(f"Missing objects or slice on plate {i+1}")
            plate_json_name = f"Metadata/plate_{i+1}.json"
            if plate_json_name in archive.namelist():
                plate_data = json.loads(archive.read(plate_json_name))
                for obj in plate_data.get("bbox_objects", []):
                    if not numeric_match(obj.get("layer_height"), job["settings"]["layer_height"]):
                        raise ValueError(
                            f"QIDI plate metadata has layer_height={obj.get('layer_height')!r}, "
                            f"requested {job['settings']['layer_height']!r}")
            dx, dy = origin(i, len(plates), job["bed"])
            remaining = {p.part.name: p for p in plate}
            for obj in objects:
                p = remaining.pop(obj["name"])
                target = [p.x+dx, p.y+dy, 0, p.width, p.depth, p.part.height]
                actual = [obj["bbox"][k] for k in ("x", "y", "z", "width", "depth", "height")]
                if not np.allclose(target, actual, atol=.01, rtol=0):
                    raise ValueError(f"QIDI moved or resized {p.part.name}: {actual} vs {target}")
            grams = sum(f["total_used_g"] for f in info["filaments"])
            print(f"Plate {i+1}: {len(plate)} objects, {grams:.1f} g, {info['total_predication']/60:.0f} min")
            if info.get("warning_message"):
                print("QIDI warning:", info["warning_message"])
    return project


def numeric_match(actual, expected):
    try:
        return math.isclose(float(actual), float(expected), rel_tol=1e-6)
    except (ValueError, TypeError):
        return False


def slice_project(executable, directory, job, plates, presets):
    for key, data in presets.items():
        (directory / f"{key}.json").write_text(json.dumps(data, indent=2))
    # No shell, printer address, upload, or print command. Always choose a fresh
    # outputdir: the macOS binary can otherwise write inside the app bundle.
    cmd = [executable, "--load-settings", "machine.json;process.json",
           "--load-filaments", "filament.json", "--arrange", "0", "--orient", "0",
           "--slice", "0", "--outputdir", directory, "--export-3mf", "project.3mf",
           directory / "layout.3mf"]
    log = directory / "qidi.log"
    with log.open("w") as stream:
        status = subprocess.run(cmd, cwd=directory, stdout=stream, stderr=subprocess.STDOUT)
    if status.returncode:
        report = directory / "result.json"
        reason = json.loads(report.read_text()).get("error_string") if report.exists() else status.returncode
        raise ValueError(f"QIDI Studio failed ({reason}). See {log}")
    with log.open(errors="replace") as stream:
        errors = {line.split("[error]", 1)[1].strip() for line in stream if "[error]" in line}
    for message in sorted(errors)[:5]:
        print("QIDI log:", message)
    finalize_settings(directory / "project.3mf", job)
    return verify(directory, job, plates)


def open_project(executable, path):
    if sys.platform == "darwin" and executable.parent.name == "MacOS":
        subprocess.run(["open", "-a", executable.parents[2], path], check=True)
    else:
        subprocess.Popen([executable, path], cwd=path.parent)
