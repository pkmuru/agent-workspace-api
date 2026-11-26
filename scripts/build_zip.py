"""Builds the zip to deploy to Azure App Service (Linux, Python 3.12). See README, Deploy.

    uv run scripts/build_zip.py full    # our code and all packages: the first deploy, and
                                        # whenever uv.lock changed
    uv run scripts/build_zip.py app     # our code only, deployed over the last full deploy

The packages are the exact versions in uv.lock, without the dev tools, downloaded for Linux and
Python 3.12 whatever machine builds the zip. The zip never contains .env, tests or .venv.
"""

import argparse
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"

# The Python version, from .python-version. App Service's runtime stack must be the same.
PYTHON_VERSION = (ROOT / ".python-version").read_text().strip()
PLATFORM = "x86_64-manylinux_2_28"  # App Service's Linux machines

# What the app needs at run time, relative to the project folder (the tests' config stays out).
CONFIG_FILES = sorted(path.name for path in ROOT.glob("config*.yaml") if path.name != "config.test.yaml")
APP_FILES = ["app", "sql", "startup.sh", *CONFIG_FILES]

UV = os.environ.get("UV", "uv")  # `uv run` tells us where uv is


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("kind", choices=["full", "app"], help="full: code and packages; app: code only")
    kind = parser.parse_args().kind

    DIST.mkdir(exist_ok=True)
    target = DIST / f"agent-workspace-api-{kind}.zip"
    with (
        tempfile.TemporaryDirectory() as temp,
        zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zip_file,
    ):
        for name in APP_FILES:
            add(zip_file, ROOT / name, ROOT)
        if kind == "full":
            packages = Path(temp) / "packages"
            download_packages(packages)
            add(zip_file, packages, Path(temp))

    size_mb = target.stat().st_size / 1_000_000
    print(f"{target.relative_to(ROOT)}  ({size_mb:.1f} MB)")


def download_packages(folder: Path) -> None:
    """Installs the production packages from uv.lock into `folder`, built for App Service."""
    requirements = folder.parent / "requirements.txt"
    run(UV, "export", "--frozen", "--no-dev", "--no-emit-project", "--quiet", "--output-file", requirements)
    run(
        UV, "pip", "install", "--quiet",
        "--requirements", requirements,
        "--target", folder,
        "--python-version", PYTHON_VERSION,
        "--python-platform", PLATFORM,
        "--only-binary", ":all:",
    )  # fmt: skip


def add(zip_file: zipfile.ZipFile, path: Path, base: Path) -> None:
    """Adds a file, or a folder with everything in it (except Python's caches), to the zip."""
    files = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    for file in files:
        if "__pycache__" not in file.parts:
            zip_file.write(file, file.relative_to(base).as_posix())


def run(*command: str | Path) -> None:
    subprocess.run([str(part) for part in command], check=True, cwd=ROOT)


if __name__ == "__main__":
    main()
