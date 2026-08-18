from __future__ import annotations

import json
import unittest
from pathlib import Path

from drone_agent.service import SAFE_ACTIONS


class ManifestTest(unittest.TestCase):
    def test_manifest_actions_match_dispatcher(self) -> None:
        manifest = json.loads(
            (Path(__file__).resolve().parent.parent / "manifest.json").read_text(encoding="utf-8")
        )
        actions = {tool["function"]["x-action"] for tool in manifest["tools"]}
        self.assertEqual(SAFE_ACTIONS, actions)

    def test_manifest_contains_no_flight_control_tools(self) -> None:
        manifest = json.loads(
            (Path(__file__).resolve().parent.parent / "manifest.json").read_text(encoding="utf-8")
        )
        names = {tool["function"]["name"] for tool in manifest["tools"]}
        for forbidden in ("arm", "takeoff", "land", "rtl", "goto", "raw_command"):
            self.assertFalse(any(forbidden in name for name in names))


if __name__ == "__main__":
    unittest.main()
