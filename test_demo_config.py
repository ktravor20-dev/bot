import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from demo_config import CredentialError, NAMES, demo_credentials


class ConfigTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.p = Path(folder.name) / ".env"
        self.p.write_text(f"# Demo only\n{NAMES[0]}=dummy\n{NAMES[1]}=secret\n")
        self.p.chmod(0o600)

    @patch.dict(os.environ, {}, clear=True)
    def test_read_project_file_literally(self):
        self.assertEqual(demo_credentials(self.p), ("dummy", "secret"))

    @patch.dict(os.environ, {}, clear=True)
    def test_require_private_file(self):
        self.p.chmod(0o644)
        with self.assertRaisesRegex(CredentialError, "private"):
            demo_credentials(self.p)

    @patch.dict(os.environ, {}, clear=True)
    def test_no_interpolation_or_shell_commands(self):
        self.p.write_text(f"{NAMES[0]}=dummy\n{NAMES[1]}=$(echo nope)\n")
        with self.assertRaises(CredentialError):
            demo_credentials(self.p)

    @patch.dict(os.environ, {NAMES[0]: "env"}, clear=True)
    def test_never_mix_incomplete_environment_with_file(self):
        with self.assertRaisesRegex(CredentialError, "both"):
            demo_credentials(self.p)

    @patch.dict(os.environ, {NAMES[0]: "env", NAMES[1]: "envsecret"}, clear=True)
    def test_complete_environment_overrides_file(self):
        self.assertEqual(demo_credentials(self.p), ("env", "envsecret"))
