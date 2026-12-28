"""Pack STL files and open a sliced QIDI Studio project for manual review."""
import argparse
from datetime import datetime
import json
import math
from pathlib import Path
import subprocess
from zipfile import BadZipFile

from packing import orient, pack, read_stl
import qidi


def inputs(paths):
    files = []
    for path in paths:
        if path.is_dir():
            files.extend(sorted(f for f in path.iterdir() if f.suffix.lower() == ".stl"))
        elif path.suffix.lower() == ".stl" and path.is_file():
            files.append(path)
        else:
            raise ValueError(f"Expected an STL file or directory: {path}")
    if not files:
        raise ValueError("No STL files found")
    return files


def prepare(files, job):
    w, d, h = job["bed"]
    margin, gap = job["margin"], job["gap"]
    unknown = job["settings"].keys() - qidi.SETTINGS
    if unknown:
        raise ValueError(f"Unsupported process settings: {sorted(unknown)}")
    if any(not isinstance(v, str) for v in job["settings"].values()):
        raise ValueError("Use QIDI strings for process settings")
    settings = job["settings"]
    settings.setdefault("brim_type", "no_brim")
    if settings["brim_type"] == "outer_only":
        settings.setdefault("brim_object_gap", "0.1")
    brim = qidi.brim_extent(settings)
    if (not all(math.isfinite(x) for x in (w, d, h, gap, margin)) or
            min(w - 2*margin, d - 2*margin, h, gap) <= 0 or margin < 0):
        raise ValueError("Need positive usable volume and gap, and a nonnegative margin")
    if brim:
        margin = job["margin"] = max(margin, brim + 1)
        gap = job["gap"] = max(gap, 2 * brim + 1)
    parts, names = [], set()
    for path in files:
        name = path.stem
        index = 1
        while name in names:
            index += 1
            name = f"{path.stem}-{index}"
        names.add(name)
        mode = job["up"].get(path.name, job["up"].get("*", "auto"))
        parts.append(orient(name, read_stl(path), mode, (w-2*margin, d-2*margin, h)))
    return pack(parts, job["bed"], margin, gap)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", nargs="+", type=Path, help="STLs or directories (nonrecursive)")
    parser.add_argument("--config", type=Path, default=Path(__file__).with_name("plus5.json"))
    parser.add_argument("--set", dest="overrides", action="append", default=[], metavar="KEY=VALUE",
                        help="override a process setting, repeat as needed")
    parser.add_argument("--bed", type=float, nargs=3, metavar=("X", "Y", "Z"))
    parser.add_argument("--margin", type=float)
    parser.add_argument("--gap", type=float)
    parser.add_argument("--keep-up", action="store_true", help="keep STL Z up for all inputs")
    parser.add_argument("--out", type=Path, help="new directory, default qidi-jobs/<timestamp>")
    parser.add_argument("--qidi", type=Path, default=Path("/Applications/QIDIStudio.app/Contents/MacOS/QIDIStudio"))
    parser.add_argument("--profiles", type=Path, help="installed profiles directory containing the series folders")
    parser.add_argument("--layout-only", action="store_true", help="skip QIDI and profile checks")
    parser.add_argument("--no-open", action="store_true", help="slice and save without opening the GUI")
    args = parser.parse_args()
    try:
        job = json.loads(args.config.read_text())
        for option in args.overrides:
            key, value = option.split("=", 1)
            job["settings"][key] = value
        for key in ("bed", "margin", "gap"):
            if getattr(args, key) is not None:
                job[key] = getattr(args, key)
        if args.keep_up:
            job["up"] = {"*": "z"}
        files = inputs(args.inputs)
        executable = args.qidi.resolve()
        root = args.profiles or executable.parent.parent / "Resources" / "profiles"
        output = (args.out or Path("qidi-jobs") / datetime.now().strftime("%Y%m%d-%H%M%S-%f")).resolve()
        plates = prepare(files, job)
        print(f"{len(files)} STLs on {len(plates)} plate(s)")
        changed = [p.part.name for plate in plates for p in plate if p.part.up != (0, 0, 1)]
        if changed:
            print(f"Changed build face for {len(changed)}: {', '.join(changed)}")
        if not args.layout_only:
            presets = qidi.profiles(root, job, plates)
        output.mkdir(parents=True, exist_ok=False)
        print(output, flush=True)
        layout = [[dict(name=p.part.name, up=p.part.up, yaw=p.yaw, x=p.x, y=p.y,
                        width=p.width, depth=p.depth, height=p.part.height) for p in plate] for plate in plates]
        (output / "layout.json").write_text(json.dumps(dict(job=job, plates=layout), indent=2))
        qidi.write_layout(output / "layout.3mf", plates, job["bed"])
        if not args.layout_only:
            project = qidi.slice_project(executable, output, job, plates, presets)
            print(f"Saved {project}. Review before manually starting any print.")
            if not args.no_open:
                qidi.open_project(executable, project)
    except (ValueError, KeyError, TypeError, OSError, BadZipFile, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
