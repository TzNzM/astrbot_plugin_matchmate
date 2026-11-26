"""Create a deterministic, installable ZIP containing only runtime files."""

import pathlib
import re
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
FILES = [
    "main.py",
    "metadata.yaml",
    "_conf_schema.json",
    "requirements.txt",
    "LICENSE",
    "README.md",
    "README_en.md",
    "CHANGELOG.md",
]


def build(destination=None):
    metadata = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    version = re.search(r"(?m)^version:\s*([\w.+-]+)\s*$", metadata)
    if not version:
        raise ValueError("metadata.yaml does not declare a package version")
    target = destination or ROOT / "dist" / f"astrbot_plugin_matchmate-v{version[1]}.zip"
    target = pathlib.Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    paths = [ROOT / item for item in FILES] + sorted((ROOT / "matchmate").glob("*.py"))
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in paths:
            info = zipfile.ZipInfo(
                path.relative_to(ROOT).as_posix(), date_time=(2026, 11, 26, 0, 0, 0)
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            archive.writestr(info, path.read_bytes())
    if target.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Plugin ZIP exceeds the AstrBot marketplace 16 MiB limit")
    return target


if __name__ == "__main__":
    print(build())
