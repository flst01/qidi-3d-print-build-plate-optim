# qidi-3d-print-build-plate-optim
Optimizing the print plate layouts of bulk part 3D prints for my local Qidi printer.

[Download the latest standalone ZIP](https://github.com/flst01/qidi-3d-print-build-plate-optim/releases/latest/download/stlpack.zip) · [Instructions and settings](stlpack/README.md)

From the extracted folder, use a Python environment with NumPy and Shapely.

```sh
python3 -m pip install -r stlpack/requirements.txt
python3 stlpack/pack.py ./parts
```

The example profile targets an X-Plus 5 with a 0.4 mm nozzle and Generic PLA.
Check the machine and material before use. QIDI Studio slices and saves locally.
Review the preview and start each print manually.
