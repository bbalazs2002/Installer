"""Releases with several images (schemaVersion 2) and the rule that no image is ever pulled."""

import shutil
import unittest
from typing import Any

from installer.installer import GIB, ReleaseError
from installer.state import load_install_info

from .appsupport import REPO, AppTestCase

CLOUD = "image-compiler.tar.gz"


def two_images() -> dict[str, Any]:
    return {
        "schemaVersion": 2,
        "images": [
            {"name": "investment", "asset": "image.tar.gz"},
            {"name": "investment-compiler", "asset": CLOUD},
        ],
    }


class MultiImageCase(AppTestCase):
    def publish2(self, version: str, **kwargs: Any) -> Any:
        edits = {**two_images(), **kwargs.pop("manifest_edits", {})}
        extra = kwargs.pop("extra_images", {CLOUD: b"compiler-image-bytes" * 500})
        return self.publish(version, manifest_edits=edits, extra_images=extra, **kwargs)

    def install2(self, version: str, **kwargs: Any) -> Any:
        self.publish2(version, **kwargs)
        return self.run_install_published(version)

    def run_install_published(self, version: str) -> Any:
        from installer.installer import InstallJob
        from installer.plan import PlanRequest, build_plan
        from installer.state import inspect_target
        from installer.versions import Version

        release = next(r for r in self.github.list_releases(REPO) if r.tag == f"v{version}")
        installer = self.ctx.installer()
        meta_dir = self.root / f"meta-{version}"
        meta = installer.fetch_metadata(REPO, release, meta_dir)
        plan = build_plan(
            PlanRequest(
                REPO,
                Version.parse(version),
                str(self.target),
                meta.manifest,
                inspect_target(self.target),
                requested_migrations=meta.migrations,
            )
        )
        result = installer.install(InstallJob(REPO, release, meta, plan, self.target, 2570))
        shutil.rmtree(meta_dir, ignore_errors=True)
        return result


class InstallTests(MultiImageCase):
    def test_both_images_are_downloaded_and_loaded(self) -> None:
        self.install2("0.1.0")
        self.assertEqual(self.docker.images, {"investment:0.1.0", "investment-compiler:0.1.0"})
        self.assertEqual(self.docker.names().count("load_image"), 1)  # one archive loads both here
        self.assertIn("compose_up", self.docker.names())
        info = load_install_info(self.target)
        assert info is not None
        self.assertEqual(info.version, "0.1.0")

    def test_the_images_are_not_left_on_disk(self) -> None:
        self.install2("0.1.0")
        left = [p.name for p in (self.target / "releases").rglob("*.tar.gz")]
        self.assertEqual(left, [])

    def test_a_release_without_the_second_asset_is_refused(self) -> None:
        self.publish2("0.1.0", extra_images={})
        with self.assertRaises(ReleaseError) as caught:
            self.run_install_published("0.1.0")
        self.assertIn(CLOUD, str(caught.exception))
        self.assertNotIn("compose_up", self.docker.names())

    def test_the_old_releases_lose_all_their_images(self) -> None:
        for version in ("0.1.0", "0.2.0", "0.3.0", "0.4.0"):  # the manifest keeps 2
            self.install2(version)
        self.assertNotIn("investment:0.1.0", self.docker.images)
        self.assertNotIn("investment-compiler:0.1.0", self.docker.images)
        self.assertIn("investment-compiler:0.2.0", self.docker.images)
        self.assertIn("investment-compiler:0.4.0", self.docker.images)

    def test_the_space_check_adds_up_every_image(self) -> None:
        release = self.publish2("0.1.0")
        installer = self.ctx.installer()
        meta = installer.fetch_metadata(REPO, release, self.root / "meta")
        from installer.plan import PlanKind

        sizes = sum(a.size for a in release.assets if a.name.startswith("image"))
        self.ctx.disk_free = lambda path: GIB + 3 * sizes
        installer = self.ctx.installer()
        ok = installer.preflight(meta, release, self.target, kind=PlanKind.NEW, port=2570)
        self.assertEqual([p for p in ok if "free space" in p], [])
        self.ctx.disk_free = lambda path: GIB + 3 * sizes - 1
        installer = self.ctx.installer()
        short = installer.preflight(meta, release, self.target, kind=PlanKind.NEW, port=2570)
        self.assertTrue(any("free space" in p for p in short))


class RollbackTests(MultiImageCase):
    def test_a_rollback_needs_every_image_of_the_old_release(self) -> None:
        self.install2("0.1.0")
        self.install2("0.2.0")
        installer = self.ctx.installer()
        self.assertEqual(installer.previous_versions(self.target), ["0.1.0"])
        self.docker.images.discard("investment-compiler:0.1.0")
        self.assertEqual(installer.previous_versions(self.target), [])


class NoPullTests(MultiImageCase):
    def config(self, services: dict[str, Any]) -> None:
        self.docker.config_handler = lambda project, compose, env: {
            "name": project,
            "services": services,
            "volumes": {},
        }

    def test_an_image_from_a_registry_is_blocked_before_anything_changes(self) -> None:
        self.config({"app": {"image": "investment:0.1.0"}, "cache": {"image": "redis:7"}})
        self.publish("0.1.0")
        with self.assertRaises(ReleaseError) as caught:
            self.run_install_published_v1("0.1.0")
        message = str(caught.exception)
        self.assertIn("redis:7", message)
        self.assertIn("never downloads", message)
        self.assertNotIn("compose_up", self.docker.names())
        self.assertNotIn("load_image", self.docker.names())
        self.assertIsNone(load_install_info(self.target))

    def run_install_published_v1(self, version: str) -> Any:
        return self.run_install_published(version)

    def test_a_service_without_an_image_is_blocked(self) -> None:
        self.config({"app": {"image": "investment:0.1.0"}, "builder": {"build": {"context": "."}}})
        self.publish("0.1.0")
        # the fake gives an image to a service that has none; an explicit None is "no image"
        self.docker.config_handler = lambda project, compose, env: {
            "services": {"app": {"image": "investment:0.1.0"}, "builder": {"image": ""}},
            "volumes": {},
        }
        with self.assertRaises(ReleaseError) as caught:
            self.run_install_published("0.1.0")
        self.assertIn("builder", str(caught.exception))

    def test_every_shipped_image_may_be_used(self) -> None:
        self.config(
            {
                "app": {"image": "investment:0.1.0"},
                "compiler": {"image": "investment-compiler:0.1.0"},
            }
        )
        self.install2("0.1.0")
        self.assertIsNotNone(load_install_info(self.target))

    def test_an_image_of_another_version_is_blocked(self) -> None:
        self.config(
            {
                "app": {"image": "investment:0.1.0"},
                "compiler": {"image": "investment-compiler:0.0.9"},
            }
        )
        self.publish2("0.1.0")
        with self.assertRaises(ReleaseError) as caught:
            self.run_install_published("0.1.0")
        self.assertIn("investment-compiler:0.0.9", str(caught.exception))


class HelperImageTests(MultiImageCase):
    def test_a_volume_is_backed_up_with_the_image_of_the_service_that_mounts_it(self) -> None:
        self.docker.config_handler = lambda project, compose, env: {
            "services": {
                "app": {"image": f"investment:{self._tag(env)}"},
                "worker": {
                    "image": f"investment-compiler:{self._tag(env)}",
                    "volumes": [{"type": "volume", "source": "cache", "target": "/cache"}],
                },
            },
            "volumes": {"cache": {"name": "investment_cache"}},
        }
        edits = {"volumes": [{"name": "cache", "mountPath": "/cache"}]}
        self.ui.push(True)
        self.install2("0.1.0", manifest_edits=edits)
        self.docker.volume_data["investment_cache"] = {"a": b"1"}
        self.docker.helper_log.clear()
        self.install2("0.2.0", manifest_edits=edits)
        (record,) = self.docker.helper_log
        self.assertEqual(record.image, "investment-compiler:0.1.0")

    @staticmethod
    def _tag(env: Any) -> str:
        from installer.envfile import read_env

        return read_env(env)["APP_VERSION"]


if __name__ == "__main__":
    unittest.main()
