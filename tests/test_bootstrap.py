import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from backend.platform.settings import ROOT
from tools.bootstrap import configure, create_admin


class BootstrapTests(unittest.TestCase):
    def test_unique_database_secrets_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / ".env.example").write_bytes((ROOT / ".env.example").read_bytes())
            configure(folder)
            config = (folder / ".env").read_text("utf-8")
            generated = re.findall(r"(?m)^(?:MYSQL_ROOT|HAZARD_DB)_PASSWORD=(.+)$", config)
            self.assertEqual(len(set(generated)), 2)
            self.assertTrue(all(len(value) > 30 for value in generated))
            with self.assertRaises(FileExistsError):
                configure(folder)
            self.assertEqual(config, (folder / ".env").read_text("utf-8"))

    def test_first_admin_protection(self):
        cur = MagicMock()
        with self.assertRaises(ValueError):
            create_admin(cur, "admin", "short")
        cur.execute.assert_not_called()
        cur.fetchone.return_value = (1,)
        with self.assertRaisesRegex(ValueError, "已有"):
            create_admin(cur, "admin", "temporary-unit-test")
        self.assertEqual(cur.execute.call_count, 1)
