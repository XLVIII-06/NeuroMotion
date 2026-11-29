# Build into a staging directory before installing next to the source tree.
from pathlib import Path

root = Path(SPECPATH)
a = Analysis(
    [str(root / "NeuroMotion.pyw")],
    pathex=[str(root)],
    binaries=[],
    datas=[(str(root / "config.sync-template.json"), "."),
           (str(root / "config.full-example.json"), "."),
           (str(root / "calibration/board_spec.json"), "calibration")],
    hiddenimports=["serial.tools.list_ports", "serial.tools.list_ports_windows"],
    hooksconfig={"matplotlib": {"backends": ["Agg"]}},
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "IPython", "notebook", "jupyter", "pyarrow",
              "pytest", "torch", "tensorflow", "numpy.tests", "pandas.tests", "scipy.tests"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    name="NeuroMotion",
    exclude_binaries=True,
    append_pkg=False,
    contents_directory="NeuroMotion.runtime",
    debug=False,
    strip=False,
    upx=False,
    console=False,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="NeuroMotion")
