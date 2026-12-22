"""MAIR-1369: the built-in policy lets SealedSecret ciphertext through, and nothing else of those files."""

import pathlib
import re
import tomllib
import unittest

CONFIG = pathlib.Path(__file__).resolve().parents[1] / "gitleaks.toml"


class SealedSecrets(unittest.TestCase):
    def setUp(self):
        lists = tomllib.loads(CONFIG.read_text())["allowlists"]
        self.rule = next(a for a in lists if "SealedSecret" in a["description"])

    def allowed(self, path, line):
        return (any(re.search(p, path) for p in self.rule["paths"]) and any(re.search(r, line) for r in self.rule["regexes"]))

    def test_only_ciphertext_lines_of_an_instance_secrets_file(self):
        self.assertEqual(self.rule["condition"], "AND")
        sealed = "    DB_PASSWORD: Ag" + "x" * 720 + "=="
        for path in ("envs/prod/secrets.yaml", "deploiment/clusters/mairie360/instances/dev/secrets.yaml"):
            self.assertTrue(self.allowed(path, sealed), path)
            self.assertFalse(self.allowed(path, "    DB_PASSWORD: Ag" + "x" * 40), "a short value is no ciphertext")
            self.assertFalse(self.allowed(path, "    token: " + "x" * 900), path)
        self.assertFalse(self.allowed("envs/prod/versions.yaml", sealed))


if __name__ == "__main__":
    unittest.main()
