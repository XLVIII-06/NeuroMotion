"""Build and install the Windows desktop package beside the GUI sources."""

import argparse
from contextlib import ExitStack
from datetime import datetime
from importlib.metadata import version
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from neuromotion.session import file_info, write_json


EXECUTABLE = "NeuroMotion.exe"
PROGRAM_ARCHIVE = "NeuroMotion.pkg"
RUNTIME = "NeuroMotion.runtime"
PACKAGE_ENTRIES = (EXECUTABLE, PROGRAM_ARCHIVE, RUNTIME)


def install_package(package: Path, destination: Path, backup: Path) -> None:
    """Back up the old package and publish the launcher after its dependencies."""
    previous = [name for name in PACKAGE_ENTRIES if (destination / name).exists()]
    if previous:
        backup.mkdir(parents=True)
    try:
        with ExitStack() as rollback:
            for name in previous:
                original = destination / name
                saved = original.rename(backup / name)
                rollback.callback(saved.rename, original)
            for name in reversed(PACKAGE_ENTRIES):
                source = package / name
                installed = source.rename(destination / name)
                rollback.callback(installed.rename, source)
            rollback.pop_all()
    except PermissionError as exc:
        raise RuntimeError("Close NeuroMotion and make sure the GUI folder is writable before rebuilding") from exc


def build_package(root: Path, build: Path, staging: Path, *, skip_smoke_test: bool) -> None:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    log = build / f"build_{stamp}.log"
    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--distpath", str(staging),
               "--workpath", str(build / "work"), str(root / "NeuroMotion.spec")]
    env = {**os.environ, "PYTHONUTF8": "1", "MPLBACKEND": "Agg"}
    print(f"Building the NeuroMotion package; log: {log}", flush=True)
    with log.open("w", encoding="utf-8") as stream:
        result = subprocess.run(command, cwd=root, env=env, stdout=stream, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f"PyInstaller failed; see {log}")
    package = staging / "NeuroMotion"
    exe = package / EXECUTABLE
    if not exe.is_file() or not (package / PROGRAM_ARCHIVE).is_file() or not (package / RUNTIME).is_dir():
        raise RuntimeError(f"Incomplete PyInstaller package; see {log}")
    smoke_reports = []
    if not skip_smoke_test:
        for channels in (2, 4):
            smoke = root / "output" / f"package_smoke_{channels}ch_{stamp}"
            result = subprocess.run([str(exe), "--smoke-test", str(smoke), "--channels", str(channels)],
                                    cwd=build, env=env, timeout=120)
            if result.returncode:
                raise RuntimeError(f"Packaged {channels}-channel smoke test failed: {smoke}; previous package retained")
            smoke_reports.append(str(smoke))
    packages = {name: version(name) for name in ("pyinstaller", "numpy", "pandas", "opencv-python", "scipy", "matplotlib", "pyserial")}
    size = sum(item.stat().st_size for item in package.rglob("*") if item.is_file())
    install_package(package, root, build / "archive" / f"NeuroMotion_{stamp}")
    target = root / EXECUTABLE
    write_json(build / "last_build.json", {"executable": file_info(target), "layout": "onedir",
               "package_entries": PACKAGE_ENTRIES, "package_size_bytes": size, "log": str(log),
               "packages": packages, "built_at": datetime.now().astimezone().isoformat(),
               "smoke_reports": smoke_reports})
    print(f"Installed: {target} ({target.stat().st_size:,} bytes; package: {size:,} bytes)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-smoke-test", action="store_true")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Build the Windows package on Windows")
    import msvcrt

    root = Path(__file__).resolve().parents[1]
    build = root / "build/windows"
    build.mkdir(parents=True, exist_ok=True)
    # Windows releases the lock on close even if the build is interrupted.
    with (build / "build.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError("Another NeuroMotion build is running") from exc
        with TemporaryDirectory(prefix="stage-", dir=build) as staging:
            build_package(root, build, Path(staging), skip_smoke_test=args.skip_smoke_test)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
