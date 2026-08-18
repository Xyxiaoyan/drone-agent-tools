import json
import unittest
from pathlib import Path

from scripts.sync_plugin_runtime import RUNTIME_FILES

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = REPO_ROOT / "plugins" / "drone-agent-tools"


class CodexPluginTests(unittest.TestCase):
    def test_plugin_manifest_and_marketplace(self) -> None:
        manifest = json.loads(
            (PLUGIN_ROOT / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
        )
        marketplace = json.loads(
            (REPO_ROOT / ".agents" / "plugins" / "marketplace.json").read_text(
                encoding="utf-8"
            )
        )

        self.assertEqual(manifest["name"], "drone-agent-tools")
        self.assertTrue(manifest["version"].startswith("2.1.0"))
        self.assertEqual(manifest["mcpServers"], "./.mcp.json")
        self.assertEqual(marketplace["name"], "drone-agent-tools")
        self.assertEqual(
            marketplace["plugins"][0]["policy"]["installation"],
            "INSTALLED_BY_DEFAULT",
        )

    def test_mcp_write_tools_require_runtime_prompt(self) -> None:
        config = json.loads((PLUGIN_ROOT / ".mcp.json").read_text(encoding="utf-8"))
        server = config["mcpServers"]["drone_diagnostics"]
        self.assertEqual(server["cwd"], ".")
        self.assertEqual(server["tools"]["apply_parameter_changes"]["approval_mode"], "prompt")
        self.assertEqual(
            server["tools"]["rollback_parameter_changes"]["approval_mode"], "prompt"
        )

    def test_bundled_runtime_matches_main_package(self) -> None:
        for relative_path in RUNTIME_FILES:
            with self.subTest(path=relative_path.as_posix()):
                source = (REPO_ROOT / relative_path).read_bytes()
                bundled = (PLUGIN_ROOT / "runtime" / relative_path).read_bytes()
                self.assertEqual(bundled, source)


if __name__ == "__main__":
    unittest.main()
