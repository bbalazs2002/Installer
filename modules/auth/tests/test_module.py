"""The auth module as the core calls it."""

import argparse
import dataclasses
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from testsupport.fake_database import FakeDatabaseModule
from testsupport.fake_docker import FakeDocker
from testsupport.vault import MemoryVault

from installer.channel import Decision, HeadlessChannel, NeedsHuman, Policy
from installer.docker import ContainerInfo
from installer.envfile import read_env
from installer.errors import InstallerError
from installer.logging_ import Logger, Redactor
from installer.modulecontract import (
    AppRequest,
    DependencyHandle,
    ModuleContext,
    ModuleError,
)
from installer.ui.channel import UiChannel
from installer.ui.scripted import ScriptedUi
from installer.versions import Version
from installer_auth import MODULE
from installer_auth import cli as auth_cli
from installer_auth.config import AuthState, parse_auth_spec
from installer_auth.service import AuthService

from .fake_service import FakeAuthService

NOW = datetime(2027, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
IMAGE = "installer-auth:1.0.0"
SECTION = {"callbackPath": "/auth/callback", "description": "Investment"}


def options(**extra: object) -> argparse.Namespace:
    base = dict(public_url="https://auth.example.com", ui_port=2590, api_port=2591,
                subnet="172.29.90.0/24", admin_email=None, admin_name=None)  # fmt: skip
    base.update(extra)
    return argparse.Namespace(**base)


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.docker = FakeDocker()
        self.docker.archive_images = [IMAGE]
        self.service = FakeAuthService()
        self.docker.exec_handler = self.service
        self.database = FakeDatabaseModule()
        self.ui = ScriptedUi()
        release = self.root / "auth" / "current"
        release.mkdir(parents=True)
        (release / "module.json").write_text(json.dumps({"version": "1.0.0"}))
        (release / "auth-image.tar.gz").write_bytes(b"image")
        self.app_options = argparse.Namespace()

    def ctx(self, *, interactive: bool = False, typed: dict[Decision, str] | None = None,
            name: str = "auth", opts: argparse.Namespace | None = None) -> ModuleContext:  # fmt: skip
        channel = UiChannel(self.ui) if interactive else HeadlessChannel(Policy(typed=typed or {}))
        log = Logger(self.root / "logs", Redactor())
        db_ctx = ModuleContext(
            name="database", state_dir=self.root, docker=self.docker, channel=channel, log=log,
            vault=lambda: MemoryVault(), clock=lambda: NOW, sleep=lambda s: None,
            monotonic=self._clock(), ui=None, options=argparse.Namespace(),
        )  # fmt: skip

        def dependency(dep: str) -> DependencyHandle:
            if dep != "database":
                raise ModuleError(f"not declared: {dep}")
            return DependencyHandle("database", Version.parse("1.0.0"), self.database, db_ctx)

        return ModuleContext(
            name=name, state_dir=self.root, docker=self.docker, channel=channel, log=log,
            vault=lambda: MemoryVault(), clock=lambda: NOW, sleep=lambda s: None,
            monotonic=db_ctx.monotonic, ui=self.ui if interactive else None,
            options=opts if opts is not None else self.app_options, dependencies=dependency,
        )  # fmt: skip

    def _clock(self):  # type: ignore[no-untyped-def]
        ticks = iter(range(0, 10_000))
        return lambda: float(next(ticks))

    def install(self, **extra: object) -> None:
        MODULE.install(self.ctx(), options(**extra))

    @property
    def directory(self) -> Path:
        return self.root / "auth"

    def state(self) -> AuthState:
        state = AuthState.load(self.directory / "auth.json")
        assert state is not None
        return state


class InstallTests(Case):
    def test_a_fresh_install_writes_the_definition_and_starts_the_service(self) -> None:
        self.install()
        state = self.state()
        self.assertEqual(state.public_url, "https://auth.example.com")
        self.assertEqual(state.image, IMAGE)
        self.assertEqual(state.database["network"], "shared-infra")
        self.assertIn("create", self.database.calls)
        env = read_env(self.directory / "service.env")
        self.assertEqual(env["PUBLIC_URL"], "https://auth.example.com")
        self.assertTrue(env["DATABASE_URL"].startswith("postgresql://"))
        self.assertGreaterEqual(len(env["TOTP_KEY"]), 40)
        self.assertIn("172.29.90.1", env["TRUSTED_PROXIES"])
        compose = (self.directory / "docker-compose.yml").read_text()
        for line in (f"image: {IMAGE}", "read_only: true", "no-new-privileges:true",
                     "mem_limit: 256m", '"127.0.0.1:2590:2590"', '"127.0.0.1:2591:2591"',
                     "- auth", "name: shared-infra", "external: true", "subnet: 172.29.90.0/24"):  # fmt: skip
            self.assertIn(line, compose)
        self.assertEqual(self.docker.up_log[-1][0], "installer-auth")
        self.assertNotIn("DATABASE_URL", compose)

    @unittest.skipUnless(os.name == "posix", "file modes are a Linux matter")
    def test_service_env_is_private(self) -> None:
        self.install()
        self.assertEqual((self.directory / "service.env").stat().st_mode & 0o777, 0o600)

    def test_the_first_administrator_gets_a_link(self) -> None:
        self.install(admin_email="me@example.com", admin_name="Me")
        self.assertIn("me@example.com", self.service.users)
        self.assertTrue(self.service.users["me@example.com"]["admin"])

    def test_no_second_administrator_when_users_exist(self) -> None:
        self.service.users["x@example.com"] = {}
        self.install(admin_email="me@example.com")
        self.assertNotIn("me@example.com", self.service.users)

    def test_a_script_must_pass_the_public_address(self) -> None:
        with self.assertRaises(NeedsHuman) as caught:
            self.install(public_url=None)
        self.assertIn("--public-url", caught.exception.question.hint)

    def test_a_person_is_asked_for_the_address(self) -> None:
        self.ui.push("https://login.example.org", "boss@example.org", "Boss")
        MODULE.install(self.ctx(interactive=True), options(public_url=None))
        self.assertEqual(self.state().public_url, "https://login.example.org")
        self.assertIn("boss@example.org", self.service.users)

    def test_the_address_must_be_https(self) -> None:
        with self.assertRaises(ModuleError):
            self.install(public_url="http://auth.example.com")
        self.install(public_url="http://localhost:8080")

    def test_a_port_in_use_is_refused(self) -> None:
        ctx = dataclasses.replace(self.ctx(), port_in_use=lambda p: p == 2591)
        with self.assertRaises(ModuleError) as caught:
            MODULE.install(ctx, options())
        self.assertIn("2591", str(caught.exception))

    def test_an_image_file_without_the_tag_is_refused(self) -> None:
        self.docker.archive_images = ["something:else"]
        with self.assertRaises(ModuleError):
            self.install()

    def test_a_service_that_never_answers_fails_with_a_hint(self) -> None:
        self.service.down = True
        with self.assertRaises(ModuleError) as caught:
            self.install()
        self.assertIn("docker logs installer-auth", str(caught.exception))

    def test_a_reinstall_takes_over_the_database_and_the_key(self) -> None:
        self.install()
        before = read_env(self.directory / "service.env")
        self.database.calls.clear()
        MODULE.remove(self.ctx(), purge=False, final_backup=None)
        self.install()
        self.assertEqual(read_env(self.directory / "service.env")["TOTP_KEY"], before["TOTP_KEY"])
        self.assertNotIn("create", self.database.calls)

    def test_a_damaged_earlier_installation_is_not_taken_over(self) -> None:
        self.install()
        (self.directory / "service.env").write_text("PUBLIC_URL=https://x.example.com\n")
        with self.assertRaises(ModuleError):
            self.install()


class UpdateRemoveTests(Case):
    def test_an_update_backs_up_first_and_switches_the_image(self) -> None:
        self.install()
        self.docker.archive_images = ["installer-auth:1.1.0"]
        (self.directory / "current" / "module.json").write_text(json.dumps({"version": "1.1.0"}))
        MODULE.update(self.ctx(), Version.parse("1.0.0"))
        self.assertTrue(any(c.startswith("backup:1.0.0") for c in self.database.calls))
        self.assertEqual(self.state().image, "installer-auth:1.1.0")
        self.assertIn("installer-auth:1.1.0", (self.directory / "docker-compose.yml").read_text())

    def test_an_update_marks_its_dump_keeps_the_newest_and_spares_the_others(self) -> None:
        self.install()
        backups = self.directory / "backups"
        backups.mkdir(exist_ok=True)
        for name in (
            "investment-0.9.0-20260101T000000Z.auto.dump",
            "investment-0.9.1-20260102T000000Z.auto.dump",
            "investment-0.9.2-20260103T000000Z.auto.dump",
            "investment-0.9.0-20250101T000000Z.dump",  # asked for by a person
        ):
            (backups / name).write_bytes(b"x")
        self.docker.archive_images = ["installer-auth:1.1.0"]
        (self.directory / "current" / "module.json").write_text(json.dumps({"version": "1.1.0"}))
        MODULE.update(self.ctx(), Version.parse("1.0.0"))
        left = sorted(p.name for p in backups.iterdir())
        self.assertIn("investment-0.9.0-20250101T000000Z.dump", left)
        self.assertNotIn("investment-0.9.0-20260101T000000Z.auto.dump", left)
        self.assertNotIn("investment-0.9.1-20260102T000000Z.auto.dump", left)
        self.assertIn("investment-0.9.2-20260103T000000Z.auto.dump", left)
        self.assertEqual(len([n for n in left if n.endswith(".auto.dump")]), 2)

    def test_an_update_removes_the_images_of_the_earlier_releases(self) -> None:
        self.install()
        old = self.state().image
        (self.directory / "releases" / "0.9.0").mkdir(parents=True)
        self.docker.images.update({old, "installer-auth:0.9.0"})
        self.docker.archive_images = ["installer-auth:1.1.0"]
        (self.directory / "current" / "module.json").write_text(json.dumps({"version": "1.1.0"}))
        MODULE.update(self.ctx(), Version.parse("1.0.0"))
        self.assertIn("installer-auth:1.1.0", self.docker.images)
        self.assertNotIn(old, self.docker.images)
        self.assertNotIn("installer-auth:0.9.0", self.docker.images)

    def test_a_dump_asked_for_is_not_marked(self) -> None:
        self.install()
        state = self.state()
        made = AuthService(self.ctx()).dump(state, state.version)
        assert made is not None
        self.assertNotIn(".auto", made.name)

    def test_a_failed_update_puts_the_old_definition_back(self) -> None:
        self.install()
        self.docker.archive_images = ["installer-auth:1.1.0"]
        (self.directory / "current" / "module.json").write_text(json.dumps({"version": "1.1.0"}))
        self.service.down = True
        with self.assertRaises(ModuleError):
            MODULE.update(self.ctx(), Version.parse("1.0.0"))
        self.assertEqual(self.state().image, IMAGE)
        self.assertEqual(self.state().version, "1.0.0")
        self.assertIn(f"image: {IMAGE}", (self.directory / "docker-compose.yml").read_text())

    def test_no_backup_no_update(self) -> None:
        self.install()
        self.database.write_backups = False
        self.database.proceed_without_backup = True
        with self.assertRaises(ModuleError):
            MODULE.update(self.ctx(), Version.parse("1.0.0"))
        self.assertEqual(self.state().image, IMAGE)

    def test_remove_keeps_the_data_unless_purged(self) -> None:
        self.install()
        MODULE.remove(self.ctx(), purge=False, final_backup=None)
        self.assertTrue((self.directory / "auth.json").exists())
        self.assertIn(("compose_down", ("installer-auth", False)), self.docker.calls)
        self.assertNotIn("deprovision:keep=False", self.database.calls)

    def test_purge_removes_the_database_and_the_files(self) -> None:
        self.install()
        final = self.root / "final"
        MODULE.remove(self.ctx(), purge=True, final_backup=final)
        self.assertIn("deprovision:keep=False", self.database.calls)
        self.assertTrue(any(c.startswith("backup:") for c in self.database.calls))
        self.assertTrue(any(final.iterdir()))
        self.assertFalse((self.directory / "auth.json").exists())
        self.assertFalse((self.directory / "service.env").exists())

    def test_warnings_and_impact_are_given(self) -> None:
        ctx = self.ctx()
        self.assertIn("ACCOUNTS", MODULE.purge_warnings(ctx)[0])
        self.assertTrue(MODULE.impact_of_update(ctx))


class StatusTests(Case):
    def test_not_set_up(self) -> None:
        self.assertIn("Not set up", MODULE.status(self.ctx()).summary)

    def test_running_with_counts(self) -> None:
        self.install()
        self.docker.containers["installer-auth"] = ContainerInfo("installer-auth", IMAGE)
        status = MODULE.status(self.ctx())
        self.assertTrue(status.running)
        self.assertIn(("users", "0"), status.details)

    def test_stopped(self) -> None:
        self.install()
        status = MODULE.status(self.ctx())
        self.assertFalse(status.running)

    def test_ready_explains_how_to_start(self) -> None:
        self.install()
        self.service.down = True
        with self.assertRaises(ModuleError) as caught:
            MODULE.ready(self.ctx())
        self.assertIn("installer auth start", str(caught.exception))
        self.service.down = False
        MODULE.ready(self.ctx())


class AppTests(Case):
    def setUp(self) -> None:
        super().setUp()
        self.install()
        self.app_options = argparse.Namespace(auth_public_url="https://invest.example.com")

    def request(self, record: dict | None = None, section: dict | None = None) -> AppRequest:
        ctx = self.ctx(name="auth")
        config = MODULE.parse_config(section or SECTION, "investment")
        return AppRequest(ctx, "investment", config, record)

    def test_parse_config(self) -> None:
        spec = parse_auth_spec(
            {"callbackPath": "/cb", "access": "listed", "env": {"clientId": "MY_ID"}}, "a"
        )
        self.assertEqual(spec.name("clientId"), "MY_ID")
        self.assertEqual(spec.name("publicUrl"), "AUTH_PUBLIC_URL")
        self.assertEqual(spec.secret_env_names, {"AUTH_CLIENT_SECRET"})
        self.assertEqual(spec.editable_env_names, {"AUTH_REDIRECT_URI"})
        self.assertFalse(spec.has_app_data)
        self.assertEqual(len(spec.env_names), 5)
        for bad in ({}, {"callbackPath": "cb"}, {"callbackPath": "/cb", "access": "some"},
                    {"callbackPath": "/cb", "x": 1}, {"callbackPath": "/cb", "env": {"nope": "X"}},
                    {"callbackPath": "/cb", "env": {"clientId": "bad name"}},
                    {"callbackPath": "/cb", "env": {"clientId": "AUTH_PUBLIC_URL"}}):  # fmt: skip
            with self.assertRaises(ModuleError, msg=str(bad)):
                parse_auth_spec(bad, "a")

    def test_provision_registers_a_client_and_gives_five_variables(self) -> None:
        made = MODULE.provision(self.request())
        self.assertEqual(made.env["AUTH_PUBLIC_URL"], "https://auth.example.com")
        self.assertEqual(made.env["AUTH_API_URL"], "http://auth:2591")
        self.assertEqual(made.env["AUTH_CLIENT_ID"], "investment")
        self.assertTrue(made.env["AUTH_CLIENT_SECRET"].startswith("secret-"))
        self.assertEqual(made.env["AUTH_REDIRECT_URI"], "https://invest.example.com/auth/callback")
        self.assertNotIn("secret", json.dumps(made.record))
        client = self.service.clients["investment"]
        self.assertEqual(client["source"], "managed:investment")
        self.assertEqual(MODULE.compose_env(made.record), {"AUTH_NETWORK": "installer-auth"})

    def test_provision_registers_the_signout_address_and_the_branding(self) -> None:
        section = {
            **SECTION,
            "logoutPath": "/signed-out",
            "branding": {
                "tagline": {"en": "Your money", "hu": "A pénzed"},
                "defaultLanguage": "hu",
                "homepage": "https://invest.example.com",
            },
        }
        MODULE.provision(self.request(section=section))
        self.assertEqual(
            self.service.clients["investment"]["logout"], ["https://invest.example.com/signed-out"]
        )
        self.assertEqual(self.service.brands["investment"]["defaultLanguage"], "hu")
        self.assertEqual(self.service.brands["investment"]["tagline"]["hu"], "A pénzed")
        # The look travels on the standard input, never in the arguments.
        self.assertTrue(all("pénzed" not in " ".join(call) for call in self.service.calls))
        # Without a branding section nothing is sent; the sign-out address is still registered.
        MODULE.provision(self.request())
        self.assertEqual(
            self.service.clients["investment"]["logout"], ["https://invest.example.com/"]
        )

    def test_parse_config_of_the_signout_path_and_the_branding(self) -> None:
        spec = parse_auth_spec({"callbackPath": "/cb"}, "a")
        self.assertEqual(spec.logout_path, "/")
        self.assertEqual(dict(spec.branding), {})
        good = parse_auth_spec(
            {
                "callbackPath": "/cb",
                "logoutPath": "/bye",
                "branding": {"homepage": "https://a.example.com"},
            },
            "a",
        )
        self.assertEqual(good.logout_path, "/bye")
        self.assertEqual(good.branding, {"homepage": "https://a.example.com"})
        for bad in (
            {"logoutPath": "bye"},
            {"branding": "x"},
            {"branding": {"colour": "red"}},
            {"branding": {"tagline": {"de": "x"}}},
            {"branding": {"tagline": {"en": "x" * 121}}},
            {"branding": {"tagline": {"en": "two\nlines"}}},
            {"branding": {"defaultLanguage": "fr"}},
            {"branding": {"homepage": "http://a.example.com"}},
        ):
            with self.assertRaises(ModuleError, msg=str(bad)):
                parse_auth_spec({"callbackPath": "/cb", **bad}, "a")

    def test_parse_config_of_the_theme(self) -> None:
        spec = parse_auth_spec(
            {
                "callbackPath": "/cb",
                "branding": {"theme": "auth-theme.tar.gz", "logo": "logo.svg", "base": "none"},
            },
            "a",
        )
        self.assertEqual(spec.asset_names, ("auth-theme.tar.gz",))
        self.assertEqual(dict(spec.branding), {"logo": "logo.svg", "base": "none"})
        self.assertEqual(parse_auth_spec({"callbackPath": "/cb"}, "a").asset_names, ())
        for bad in (
            {"theme": "x.zip"},
            {"theme": "../x.tar.gz"},
            {"theme": 3},
            {"logo": "logo.svg"},  # without an archive
            {"base": "none"},
            {"theme": "t.tar.gz", "logo": "/etc/passwd"},
            {"theme": "t.tar.gz", "logo": "../x.svg"},
            {"theme": "t.tar.gz", "base": "other"},
        ):
            with self.assertRaises(ModuleError, msg=str(bad)):
                parse_auth_spec({"callbackPath": "/cb", "branding": bad}, "a")

    # ---------------------------------------------------------------- the look of a release

    def theme_file(self, files: dict[str, bytes], name: str = "auth-theme.tar.gz") -> Path:
        import io
        import tarfile

        path = self.root / name
        with tarfile.open(path, "w:gz") as tar:
            for entry, content in files.items():
                info = tarfile.TarInfo("./" + entry)
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))
        return path

    def themed(
        self, record: dict | None, files: dict[str, bytes], **branding: object
    ) -> AppRequest:
        section = {
            **SECTION,
            "branding": {"theme": "auth-theme.tar.gz", "logo": "logo.svg", **branding},
        }
        ctx = self.ctx(name="auth")
        config = MODULE.parse_config(section, "investment")
        path = self.theme_file(files)
        return AppRequest(ctx, "investment", config, record, {"auth-theme.tar.gz": path})

    FILES = {"style.css": b"body{}", "logo.svg": b"<svg/>"}

    def test_provision_sets_the_look_from_the_archive(self) -> None:
        made = MODULE.provision(self.themed(None, self.FILES))
        self.assertEqual(sorted(self.service.brand_files["investment"]), ["logo.svg", "style.css"])
        self.assertEqual(self.service.brands["investment"]["logo"], "logo.svg")
        self.assertTrue(made.record["brandSha256"])
        self.assertIn(
            "look", " ".join(MODULE.describe(self.themed(None, self.FILES).config, new=True))
        )

    def test_apply_release_registers_again_without_a_new_secret(self) -> None:
        made = MODULE.provision(self.request())
        self.service.calls.clear()
        outcome = MODULE.apply_release(self.request(record=made.record))
        assert outcome is not None
        upsert = [c for c in self.service.calls if c[:2] == ["client", "upsert"]]
        self.assertEqual(len(upsert), 1)
        self.assertNotIn("--new-secret", upsert[0])
        self.assertIn("https://invest.example.com/", upsert[0])  # the sign-out address
        self.assertEqual(outcome.record["clientId"], "investment")
        self.assertEqual(outcome.env, {})

    def test_apply_release_sends_the_look_once(self) -> None:
        made = MODULE.provision(self.themed(None, self.FILES))
        self.service.stdin_seen.clear()
        same = MODULE.apply_release(self.themed(made.record, self.FILES))
        assert same is not None
        self.assertEqual(self.service.stdin_seen, [])  # nothing changed, nothing sent
        self.assertEqual(same.record["brandSha256"], made.record["brandSha256"])
        newer = MODULE.apply_release(
            self.themed(same.record, {**self.FILES, "style.css": b"body{color:red}"})
        )
        assert newer is not None
        self.assertNotEqual(newer.record["brandSha256"], made.record["brandSha256"])
        self.assertEqual(
            self.service.brand_files["investment"]["style.css"],
            __import__("base64").b64encode(b"body{color:red}").decode(),
        )
        # A changed setting counts as a change as well.
        again = MODULE.apply_release(
            self.themed(newer.record, {**self.FILES, "style.css": b"body{color:red}"}, base="none")
        )
        assert again is not None
        self.assertNotEqual(again.record["brandSha256"], newer.record["brandSha256"])

    def test_a_release_without_a_theme_removes_the_look(self) -> None:
        made = MODULE.provision(self.themed(None, self.FILES))
        outcome = MODULE.apply_release(self.request(record=made.record))
        assert outcome is not None
        self.assertEqual(
            self.service.brands["investment"], {"homepage": "https://invest.example.com"}
        )
        self.assertEqual(self.service.brand_files.get("investment", {}), {})

    def test_the_way_back_defaults_to_the_application_address(self) -> None:
        MODULE.provision(self.request())
        self.assertEqual(
            self.service.brands["investment"], {"homepage": "https://invest.example.com"}
        )
        for given, expected in (
            ("/start", "https://invest.example.com/start"),
            ("https://other.example.com/x", "https://other.example.com/x"),
        ):
            MODULE.provision(self.request(section={**SECTION, "branding": {"homepage": given}}))
            self.assertEqual(self.service.brands["investment"]["homepage"], expected)

    def test_the_homepage_path_is_checked(self) -> None:
        for bad in ("//evil.example.com", "/a/../b", "/a?b=1", "/a b"):
            with self.assertRaises(InstallerError):
                parse_auth_spec({"callbackPath": "/cb", "branding": {"homepage": bad}}, "a")
        self.assertEqual(
            parse_auth_spec(
                {"callbackPath": "/cb", "branding": {"homepage": "/start"}}, "a"
            ).branding,
            {"homepage": "/start"},
        )

    def test_a_refused_look_stops_the_hook_and_changes_nothing(self) -> None:
        made = MODULE.provision(self.themed(None, self.FILES))
        before = dict(self.service.brand_files["investment"])
        with self.assertRaises(ModuleError):
            MODULE.apply_release(self.themed(made.record, {"logo.svg": b"<svg/>"}))  # no style.css
        self.assertEqual(self.service.brand_files["investment"], before)

    def test_apply_release_needs_the_release_file(self) -> None:
        made = MODULE.provision(self.themed(None, self.FILES))
        ctx = self.ctx(name="auth")
        config = self.themed(None, self.FILES).config
        with self.assertRaises(ModuleError):
            MODULE.apply_release(AppRequest(ctx, "investment", config, made.record))

    def test_provision_again_issues_a_new_secret(self) -> None:
        first = MODULE.provision(self.request())
        second = MODULE.provision(self.request(first.record))
        self.assertNotEqual(first.env["AUTH_CLIENT_SECRET"], second.env["AUTH_CLIENT_SECRET"])

    def test_the_application_address_is_needed(self) -> None:
        self.app_options = argparse.Namespace(auth_public_url=None)
        with self.assertRaises(NeedsHuman) as caught:
            MODULE.provision(self.request())
        self.assertIn("--auth-public-url", caught.exception.question.hint)
        self.app_options = argparse.Namespace(auth_public_url="http://invest.example.com")
        with self.assertRaises(ModuleError):
            MODULE.provision(self.request())

    def test_precheck(self) -> None:
        config = MODULE.parse_config(SECTION, "investment")
        self.assertEqual(
            MODULE.precheck(self.ctx(), config),
            ["The auth service is not running (installer auth start)."],
        )
        self.docker.containers["installer-auth"] = ContainerInfo("installer-auth", IMAGE)
        self.assertEqual(MODULE.precheck(self.ctx(), config), [])

    def test_reconfigure_changes_the_callback_address(self) -> None:
        made = MODULE.provision(self.request())
        got = MODULE.reconfigure(
            self.request(made.record),
            {"AUTH_REDIRECT_URI": "https://new.example.com/auth/callback"},
        )
        assert got is not None
        self.assertEqual(got.env, {"AUTH_REDIRECT_URI": "https://new.example.com/auth/callback"})
        self.assertEqual(
            self.service.clients["investment"]["redirect"],
            ["https://new.example.com/auth/callback"],
        )
        self.assertEqual(got.record["redirectUri"], "https://new.example.com/auth/callback")
        self.assertEqual(got.record["appUrl"], "https://new.example.com")
        self.assertEqual(self.service.clients["investment"]["logout"], ["https://new.example.com/"])
        with self.assertRaises(ModuleError):
            MODULE.reconfigure(self.request(made.record), {"AUTH_CLIENT_ID": "x"})
        with self.assertRaises(ModuleError):
            MODULE.reconfigure(
                self.request(made.record), {"AUTH_REDIRECT_URI": "http://evil.example.com/cb"}
            )

    def test_rotate_writes_the_new_secret_into_the_env_file(self) -> None:
        made = MODULE.provision(self.request())
        env_path = self.root / ".env.production"
        env_path.write_text("AUTH_CLIENT_SECRET=old\nOTHER=1\n")
        MODULE.rotate_secrets(self.request(made.record), env_path)
        values = read_env(env_path)
        self.assertNotEqual(values["AUTH_CLIENT_SECRET"], "old")
        self.assertEqual(values["OTHER"], "1")
        self.assertEqual(len(MODULE.rotatable_secrets(self.request().config)), 1)

    def test_deprovision_removes_or_disables(self) -> None:
        made = MODULE.provision(self.request())
        MODULE.deprovision(
            self.request(made.record), keep_data=True, backups_dir=self.root, version="1"
        )
        self.assertTrue(self.service.clients["investment"]["disabled"])
        MODULE.deprovision(
            self.request(made.record), keep_data=False, backups_dir=self.root, version="1"
        )
        self.assertNotIn("investment", self.service.clients)

    def test_installing_the_application_again_after_keeping_the_data(self) -> None:
        made = MODULE.provision(self.request())
        MODULE.deprovision(
            self.request(made.record), keep_data=True, backups_dir=self.root, version="1"
        )
        again = MODULE.provision(self.request())
        self.assertFalse(self.service.clients["investment"]["disabled"])
        self.assertNotEqual(made.env["AUTH_CLIENT_SECRET"], again.env["AUTH_CLIENT_SECRET"])

    def test_describe(self) -> None:
        config = MODULE.parse_config(SECTION, "investment")
        self.assertIn("Register", MODULE.describe(config, new=True)[0])
        self.assertTrue(MODULE.describe(config, new=False))


class CliTests(Case):
    def run_cli(self, *argv: str, typed: dict[Decision, str] | None = None) -> str:
        import contextlib
        import io

        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="module_command", required=True)
        MODULE.register_cli(sub)
        args = parser.parse_args(argv)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = MODULE.run_cli(self.ctx(typed=typed), args)
        self.assertEqual(code, 0)
        return out.getvalue()

    def setUp(self) -> None:
        super().setUp()
        self.install()

    def test_stop_needs_the_typed_word(self) -> None:
        with self.assertRaises(NeedsHuman):
            self.run_cli("stop")
        out = self.run_cli("stop", typed={Decision.CONFIRM_PLAN: "STOP"})
        self.assertIn("stopped", out)
        self.assertIn(("compose_stop", ("installer-auth",)), self.docker.calls)

    def test_the_menu_deletes_an_account_only_after_the_address_is_typed(self) -> None:
        from installer_auth import flows

        self.install()
        self.run_cli("user", "add", "--email", "a@example.com", "--name", "Anna")
        self.ui.push("a@example.com", "wrong@example.com")
        flows._delete_user(self.ctx(interactive=True))
        self.assertIn("a@example.com", self.service.users)
        self.ui.push("a@example.com", "A@Example.com")
        flows._delete_user(self.ctx(interactive=True))
        self.assertNotIn("a@example.com", self.service.users)
        self.assertEqual(self.service.calls[-1], ["user", "delete", "--email", "a@example.com"])

    def test_user_commands(self) -> None:
        out = self.run_cli("user", "add", "--email", "a@example.com", "--name", "Anna", "--admin")
        self.assertIn("https://auth.example.com/setup/a@example.com", out)
        self.assertIn("a@example.com", self.run_cli("user", "list"))
        self.run_cli("user", "unlock", "a@example.com")
        self.assertEqual(self.service.calls[-1], ["user", "unlock", "--email", "a@example.com"])
        self.run_cli("user", "reset", "a@example.com", "--totp")
        self.assertEqual(
            self.service.calls[-1], ["user", "reset", "--email", "a@example.com", "--totp"]
        )

    def test_an_invite_can_belong_to_an_application(self) -> None:
        self.run_cli(
            "client", "add", "tool", "--display", "Tool", "--redirect", "https://t.example.com/cb"
        )
        self.run_cli("user", "add", "--email", "a@example.com", "--name", "Anna", "--app", "tool")
        self.assertEqual(self.service.users["a@example.com"]["app"], "tool")
        self.run_cli("user", "reset", "a@example.com", "--app", "tool")
        self.assertEqual(
            self.service.calls[-1], ["user", "reset", "--email", "a@example.com", "--app", "tool"]
        )

    def test_invitations(self) -> None:
        out = self.run_cli("invite", "add", "tool", "--email", "b@example.com", "--name", "Bela")
        self.assertIn("https://auth.example.com/invite/b@example.com", out)
        self.assertIn("Nothing happens until they accept", out)
        self.assertEqual(
            self.service.calls[-1],
            ["invite", "add", "--client", "tool", "--email", "b@example.com", "--name", "Bela"],
        )
        self.assertIn("b@example.com  pending", self.run_cli("invite", "list", "tool"))
        self.assertEqual(self.service.calls[-1], ["invite", "list", "--client", "tool"])
        self.run_cli("invite", "revoke", "tool", "--email", "b@example.com")
        self.assertEqual(
            self.service.calls[-1],
            ["invite", "revoke", "--client", "tool", "--email", "b@example.com"],
        )
        self.assertIn(
            "/invite/", self.run_cli("invite", "renew", "tool", "--email", "b@example.com")
        )
        self.run_cli("user", "add", "--email", "c@example.com", "--name", "Cili")
        out = self.run_cli("invite", "add", "tool", "--email", "c@example.com")
        self.assertIn("can already use tool", out)
        self.assertNotIn("/invite/", out)

    def test_user_add_says_whether_the_access_was_granted(self) -> None:
        out = self.run_cli(
            "user", "add", "--email", "d@example.com", "--name", "D", "--app", "listed-app"
        )
        self.assertIn("d@example.com may use listed-app", out)
        out = self.run_cli(
            "user", "add", "--email", "e@example.com", "--name", "E", "--app", "open-app"
        )
        self.assertIn("Nothing was granted for open-app", out)

    def test_signout_addresses(self) -> None:
        self.run_cli(
            "client", "add", "tool", "--display", "Tool", "--redirect", "https://t.example.com/cb",
            "--logout-redirect", "https://t.example.com/bye",
            "--logout-redirect", "https://t.example.com/out",
        )  # fmt: skip
        self.assertEqual(
            self.service.clients["tool"]["logout"],
            ["https://t.example.com/bye", "https://t.example.com/out"],
        )
        out = self.run_cli("client", "logout-redirect", "tool", "https://t.example.com/new")
        self.assertIn("https://t.example.com/new", out)
        self.assertEqual(self.service.clients["tool"]["logout"], ["https://t.example.com/new"])
        self.run_cli("client", "logout-redirect", "tool")
        self.assertEqual(self.service.clients["tool"]["logout"], [])

    def test_client_add_prints_the_secret_once(self) -> None:
        out = self.run_cli(
            "client", "add", "tool", "--display", "Tool", "--redirect", "https://t.example.com/cb"
        )
        self.assertIn("secret-", out)
        self.assertIn("tool", self.service.clients)

    def test_client_secret_into_a_file(self) -> None:
        path = self.root / "tool.secret"
        self.service.clients["tool"] = {
            "display": "T",
            "redirect": ["x"],
            "access": "all",
            "source": "external",
            "disabled": False,
        }
        out = self.run_cli("client", "rotate", "tool", "--secret-file", str(path))
        self.assertNotIn("secret-", out)
        self.assertTrue(path.read_text().startswith("secret-"))
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_a_secret_owner_without_root_is_an_error_with_the_command(self) -> None:
        self.service.clients["tool"] = {
            "display": "T",
            "redirect": ["x"],
            "access": "all",
            "source": "external",
            "disabled": False,
        }
        path = self.root / "tool.secret"
        with mock.patch.object(auth_cli, "_is_root", return_value=False):
            with self.assertRaises(ModuleError) as caught:
                self.run_cli(
                    "client", "rotate", "tool", "--secret-file", str(path), "--secret-owner", "www"
                )
        self.assertTrue(path.exists(), "written as the installer user first")
        message = str(caught.exception)
        self.assertIn("root", message)
        self.assertIn(f"sudo chown www {path} && sudo chmod 600 {path}", message)

    def test_config_shows_and_changes_settings(self) -> None:
        self.assertIn("LOGIN_MAX_FAILURES", self.run_cli("config"))
        self.run_cli("config", "IP_LOCKOUT_MINUTES=30", "TOTP_ISSUER=Home")
        env = read_env(self.directory / "service.env")
        self.assertEqual(env["IP_LOCKOUT_MINUTES"], "30")
        self.assertEqual(env["TOTP_ISSUER"], "Home")
        for bad in ("NOPE=1", "LOGIN_MAX_FAILURES=abc", "PUBLIC_URL=http://x.example.com"):
            with self.assertRaises(ModuleError):
                self.run_cli("config", bad)

    def test_rotate_key(self) -> None:
        before = read_env(self.directory / "service.env")["TOTP_KEY"]
        with self.assertRaises(NeedsHuman):
            self.run_cli("rotate-key")
        out = self.run_cli("rotate-key", typed={Decision.CONFIRM_PLAN: "ROTATE"})
        env = read_env(self.directory / "service.env")
        self.assertNotEqual(env["TOTP_KEY"], before)
        self.assertNotIn("TOTP_KEY_PREVIOUS", env)
        self.assertEqual(self.service.rotated, 1)
        self.assertIn("2 of 2", out)

    def test_backup_restore(self) -> None:
        out = self.run_cli("backup")
        self.assertIn("Dump written", out)
        self.assertTrue(self.run_cli("backups").strip())
        with self.assertRaises(ModuleError):
            self.run_cli("restore", "nothing.dump")
        with self.assertRaises(NeedsHuman):
            self.run_cli("restore", "latest")
        self.run_cli("restore", "latest", typed={Decision.CONFIRM_PLAN: "installer_auth"})
        self.assertTrue(any(c.startswith("restore:") for c in self.database.calls))

    def test_status_json(self) -> None:
        data = json.loads(self.run_cli("status", "--json"))
        self.assertIn("summary", data)

    def test_an_error_is_an_installer_error(self) -> None:
        with self.assertRaises(InstallerError):
            self.run_cli("client", "rotate", "nope")
