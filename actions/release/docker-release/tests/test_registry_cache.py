"""MAIR-1488: the layer cache of the dev build lives in GHCR, not in the GitHub Actions quota."""
import importlib.util
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[4]
ACTION = ROOT / "actions" / "release" / "docker-release" / "action.yml"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RegistryCacheTest(unittest.TestCase):
    def build_steps(self):
        steps = yaml.safe_load(ACTION.read_text(encoding="utf-8"))["runs"]["steps"]
        found = [s for s in steps if str(s.get("uses", "")).startswith("docker/build-push-action")]
        self.assertEqual(len(found), 2, "the primary and the secondary dev builds")
        return found

    def test_the_cache_is_written_to_the_registry_and_never_blocks_a_release(self):
        for step in self.build_steps():
            cache_to = step["with"]["cache-to"]
            self.assertIn("type=registry", cache_to)
            self.assertIn(":buildcache", cache_to)
            self.assertIn("ignore-error=true", cache_to)
            self.assertNotIn("type=gha", cache_to, "the 10 GB Actions quota is not for image layers")

    def test_the_cache_is_read_from_the_registry(self):
        for step in self.build_steps():
            self.assertRegex(step["with"]["cache-from"], r"type=registry,ref=.+:buildcache")

    def test_each_image_has_its_own_cache_tag(self):
        primary, secondary = self.build_steps()
        self.assertIn("primary_image", primary["with"]["cache-to"])
        self.assertIn("extra_image", secondary["with"]["cache-to"])


class CacheTagIsInvisibleTest(unittest.TestCase):
    """`buildcache` sits in the package of the image: nothing that reads its tags may take it."""

    def test_prerelease_parsers_ignore_it(self):
        prerelease = load(ROOT / "actions" / "lib" / "prerelease.py", "prerelease")
        self.assertIsNone(prerelease.parse_prerelease("buildcache"))

    def test_prune_prerelease_tags_never_selects_it(self):
        prune = load(ROOT / "actions" / "release" / "prune-prerelease-tags" / "prune.py", "prune_tags")
        self.assertEqual(prune.obsolete(["buildcache", "dev", "staging", "latest"], "1.2.3"), [])


if __name__ == "__main__":
    unittest.main()
