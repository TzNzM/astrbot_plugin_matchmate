import importlib.util
import json
import zipfile
from pathlib import Path

import yaml

from matchmate import __version__

ROOT = Path(__file__).resolve().parents[1]


def test_installable_package_only_contains_runtime_files(tmp_path):
    spec = importlib.util.spec_from_file_location("package_tool", ROOT / "tools" / "package.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    path = module.build(tmp_path / "plugin.zip")
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        assert archive.testzip() is None
        assert {
            "main.py",
            "metadata.yaml",
            "_conf_schema.json",
            "requirements.txt",
            "LICENSE",
        } <= set(names)
        assert "matchmate/engine.py" in names
        assert not any(
            name.startswith(("tests/", ".git/", "data/")) or "__pycache__" in name for name in names
        )
        metadata = yaml.safe_load(archive.read("metadata.yaml"))
        assert metadata["name"] == "astrbot_plugin_matchmate"
        assert metadata["repo"] == "https://github.com/TzNzM/astrbot_plugin_matchmate"
        assert metadata["version"] == __version__
        assert len(archive.read("LICENSE")) > 30000
        schema = json.loads(archive.read("_conf_schema.json"))
        assert schema["primary_source"]["default"] == "dqd"
        assert schema["phase_reports"]["default"] is True
        assert schema["report_wait_seconds"]["default"] == 180
        assert schema["report_retry_seconds"]["default"] == 30
        assert "report_followup_seconds" not in schema
        assert schema["delay_seconds"]["default"] == 120
        assert schema["poll_seconds"]["default"] == 90
    assert path.stat().st_size < 16 * 1024 * 1024
