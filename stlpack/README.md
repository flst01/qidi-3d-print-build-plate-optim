# STL to QIDI Studio

Copy this directory into another project. Give it one batch of STLs that share a
printer, filament and process. It chooses build faces, packs one or more plates,
slices locally, saves a single editable `project.3mf` and opens it in QIDI Studio.
**You start each print manually.** The script has no printer connection, upload
step or print command.

## Run

Use Python 3.10+ with NumPy and Shapely. From the directory containing `stlpack/`
on a Mac with QIDI Studio installed, run

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r stlpack/requirements.txt
.venv/bin/python stlpack/pack.py ./parts
```

If your Python already has the dependencies, run the last command with that
interpreter. The program accepts folders (one level deep), individual files
and repeated paths for extra copies. Paths with spaces need quotes.

```sh
.venv/bin/python stlpack/pack.py housing.stl gear.stl gear.stl \
    --config stlpack/plus5.json --bed 320 320 300 --margin 16 --gap 6.5 \
    --set wall_loops=4 --set sparse_infill_density=18%
```

Each run creates a fresh `qidi-jobs/<timestamp>/` under the current directory.
Use `--out path/to/new-directory` to choose another location. Open **project.3mf**
to revisit the sliced job. The directory also contains the input layout, resolved
presets, QIDI's local G-code files, `qidi.log` and `result.json` with estimates
and warnings. `layout.json` records per-plate coordinates in mm, the source
up vector and yaw in degrees in the leveled frame.

- `--no-open` saves the sliced project without launching the GUI.
- `--layout-only` creates just `layout.json` and `layout.3mf`. This offline
  mode skips printer profile checks and slicing. The layout has no print presets.
- `--keep-up` keeps the supplied Z axis for all parts. In-plane rotation and
  lowering to the bed still apply.
- `--qidi` selects the local executable. `--profiles` selects the directory
  containing installed preset families. Tested on macOS with QIDI Studio
  02.07.02.73 and its bundled X 5 Series presets. Other builds can differ in
  CLI switches, preset inheritance, virtual plate spacing or report format.

## Job settings

Copy [plus5.json](plus5.json) for each printer/material combination. Defaults
are X-Plus 5, 0.4 mm nozzle, Generic PLA, 0.20 mm Standard, 0.42 mm line width,
three walls, five top and bottom layers, 15% infill, supports and brim off.
Choose presets for the actual printer and filament before use. The tool reads
the `name` fields of the installed machine, process and filament JSON files,
including their inherited settings. On macOS look under
`/Applications/QIDIStudio.app/Contents/Resources/profiles/<series>/`.

- `bed` is the physical X, Y, Z size in mm. XY must match the zero-origin
  rectangular printer preset and Z may be reduced. Use `margin` to reserve a
  border, e.g. 10 mm on a 320 mm bed leaves 300 mm. `gap` is minimum object
  separation. The program checks machine exclusion areas before slicing.
- `settings` takes QIDI process keys and **string** values. Repeated `--set`
  arguments take priority. See `SETTINGS` in [qidi.py](qidi.py) for the list.
  For a 2 mm brim use `--set brim_type=outer_only --set brim_width=2`.
  Spacing and margins expand when necessary to allow for each fixed brim
  and leave 1 mm clearance. For automatic supports use `--set enable_support=1`.
  Check actual supports, skirts and purge paths in Preview. They can extend
  beyond the packed model rectangles. Increase margin or gap as needed.
- `up` maps filenames including extension to the source axis that should
  point **up**. For example, `{"*":"auto","gear.stl":"z","case.stl":"-y"}`
  keeps the gear upright and rotates the case so its original negative Y
  points up. Choices are `auto`, `axes`, `x`, `-x`, `y`, `-y`, `z`, `-z`.
  The wildcard is the default for unlisted parts.

## How it chooses a layout

1. Read binary or ASCII STL in millimetres. Each file becomes one object.
   Supply closed, consistently wound meshes. There is no scaling or repair.
2. With `up="auto"`, score the six axis directions and up to 16 substantial
   planar face directions, including tilted faces. With `up="axes"`, first
   rank only the axis directions; if none has a flat bed-contact facet, use
   the same oblique fallback as `auto`. Favour broad bed contact, a projected
   centre of mass inside the contact hull, fewer downward faces steeper
   than 45° from vertical and a lower build. Use the best fitting candidate.
   This assumes uniform density and treats bridges as overhangs. The score
   cannot infer cosmetic surfaces, load direction or intended tolerances.
3. Try yaw angles every 5° and the minimum-area rectangle axes. Compare four
   part orders and three MaxRects placement rules. Prefer fewer plates, then
   a lower sum of plate heights, then smaller occupied bounding rectangles.
   Rectangles conservatively leave holes and concavities unused. This heuristic
   does not guarantee minimum print time, filament use or plate count.
4. Centre each plate and check transformed bounds, height and spacing. Run the
   local slicer in by-layer mode with its auto-orient and arrange disabled.
   Check the saved profile IDs and requested settings, embedded plate G-code,
   object counts and reported positions and sizes (0.01 mm tolerance).
   If a check fails, inspect the run directory before using any partial output.

Review the first layers, bridges, supports and slicer warnings before choosing
Print. The tested QIDI build logged `Invalid T command (TIMELAPSE_TAKE_FRAME)`
with its stock preset even on successful slices. The script surfaces log
errors and leaves machine macros unchanged. No physical prints were tested.

Run `python -m unittest -v` inside this directory for offline tests.
