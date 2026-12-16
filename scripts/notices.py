"""Collect wheel license metadata and bundled notices."""
from importlib.metadata import distribution
from pathlib import Path
import shutil
import sys


def collect(destination: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    inventory = []
    for line in (root / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        name = line.split("==", 1)[0]
        package = distribution(name)
        metadata = package.metadata
        entries = []
        for path in package.files or ():
            if ".." in path.parts or not any(part.lower().startswith(("licen", "copying", "notice", "authors")) for part in path.parts):
                continue
            source = package.locate_file(path)
            if source.is_file():
                target = destination / name / path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, target)
                entries.append(path.as_posix())
        license_id = metadata.get("License-Expression") or metadata.get("License", "").partition("\n")[0]
        inventory.append(f"{name} {package.version}\nLicense metadata: {license_id}\nFiles: {', '.join(entries)}")
    (destination / "python-dependencies.txt").write_text("\n\n".join(inventory), encoding="utf-8")
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.is_file():
        shutil.copyfile(python_license, destination / "CPython-LICENSE.txt")


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
