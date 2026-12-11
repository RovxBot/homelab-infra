import unittest

from scripts.ci.image_reference import pinned_release, release_tag


class ReleaseReferenceTests(unittest.TestCase):
    def test_patch_tags_allow_distinct_digests(self):
        for patch in (0, 1, 12):
            self.assertEqual(pinned_release(
                f'example/app:0.21.{patch}@sha256:' + str(patch % 10) * 64,
                repository='example/app', minimum=(0, 21, 0), release_line=(0, 21)), (0, 21, patch))

    def test_gatus_support_boundary_allows_later_compatible_releases(self):
        for tag in ('v5.34.0', 'v5.34.1', 'v5.35.0'):
            release_tag(tag, minimum=(5, 34, 0), release_line=(5,))
        for tag in ('v5.33.9', 'v6.0.0', 'latest', 'v5.34.1-rc1'):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                release_tag(tag, minimum=(5, 34, 0), release_line=(5,))
