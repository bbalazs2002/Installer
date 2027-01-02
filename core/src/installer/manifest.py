"""Parsing and validation of ``deploy.json`` (schemaVersion 1 to 3). Pure logic, no I/O."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any

from .errors import InstallerError
from .validators import (
    MODULE_NAME_RE,
    is_app_name,
    is_asset_name,
    is_container_path,
    is_env_name,
    is_relative_data_path,
    is_service_name,
    is_volume_name,
)

SUPPORTED_SCHEMA_VERSION = 3  # 3: the database section became modules.database
DEFAULT_IMAGE_ASSET = "image.tar.gz"
DEFAULT_MAIN_SERVICE = "app"
SERVICE_HEALTH_MODES = ("docker", "none")
_RESERVED_ASSETS = frozenset({"deploy.json", "SHA256SUMS"})
DEFAULT_KEEP = 3
DEFAULT_BACKUPS_KEEP = 2  # automatic (pre-update) backups kept per series
MAX_IMAGES = 8
GROUPS = ("basic", "advanced")
BASE_PATH_ENV = "BASE_PATH"  # the variable the ``{basePath}`` placeholder of proxy.snippet reads

_ROOT_KEYS = {
    "schemaVersion", "name", "displayName", "image", "compose", "port", "health",
    "database", "modules", "migrations", "env", "proxy", "postInstall", "keep", "volumes", "backups",
    "images", "services", "mainService",
}  # fmt: skip
_V2_ONLY_KEYS = ("images", "services", "mainService")
_IMAGE_KEYS = {"name", "asset"}
_SERVICE_KEYS = {"health", "timeoutSeconds", "optional"}
_VOLUME_KEYS = {"name", "description", "mountPath", "kind", "hostPath", "backup"}
VOLUME_KINDS = ("named", "bind")
_ENV_KEYS = {
    "name", "description", "default", "fixed", "required", "secret", "generate",
    "validate", "minLength", "rotationWarning", "group",
}  # fmt: skip


class ManifestError(InstallerError):
    """The ``deploy.json`` is invalid or unsupported. The message is user-facing."""


@dataclass(frozen=True)
class EnvVar:
    name: str
    description: str = ""
    default: str | None = None
    fixed: str | None = None
    required: bool = False
    secret: bool = False
    generate_bytes: int | None = None
    validate: str | None = None
    min_length: int | None = None
    rotation_warning: str | None = None
    group: str = "basic"


@dataclass(frozen=True)
class ImageSpec:
    """One image of the release: its name and the release asset that carries it."""

    name: str
    asset: str = DEFAULT_IMAGE_ASSET


@dataclass(frozen=True)
class ServiceSpec:
    """What deploy.json says about one compose service (schemaVersion 2).

    ``health`` is ``docker`` (the compose healthcheck), ``none``, or ``None`` for "decide from
    the compose file": ``docker`` if the service has a healthcheck, else ``none``.
    """

    name: str
    health: str | None = None
    timeout_seconds: int | None = None
    optional: bool = False


@dataclass(frozen=True)
class ModuleUse:
    """An application's request for a module: ``modules.<name>`` of ``deploy.json``.

    The core checks only the shape; the module checks the contents (``Module.parse_config``).
    """

    name: str
    section: dict[str, Any]


@dataclass(frozen=True)
class VolumeSpec:
    """A data volume of the application (lives outside the image).

    ``named`` is a Docker named volume of the compose project; ``bind`` is a directory below
    the installer-managed data directory (``${DATA_DIR}/<host_path>``).
    """

    name: str
    mount_path: str
    description: str = ""
    kind: str = "named"
    host_path: str | None = None
    backup: bool = True

    @property
    def is_bind(self) -> bool:
        return self.kind == "bind"


@dataclass(frozen=True)
class Manifest:
    schema_version: int
    name: str
    display_name: str
    image_name: str
    compose_file: str
    project_name: str
    port_default: int
    port_env: str
    health_path: str
    health_timeout_seconds: int
    health_version_field: str
    # The modules the application needs (``required: true`` sections only).
    modules: tuple[ModuleUse, ...] = ()
    # What each module made of its section (``Module.parse_config``); filled in by
    # :func:`with_module_configs` once the modules are available.
    module_configs: dict[str, Any] = field(default_factory=dict, compare=False)
    migrations_asset: str | None = None
    env: tuple[EnvVar, ...] = ()
    proxy_note: str = ""
    proxy_snippet: str = ""
    post_install: tuple[str, ...] = ()
    keep: int = DEFAULT_KEEP
    backups_keep: int = DEFAULT_BACKUPS_KEEP
    volumes: tuple[VolumeSpec, ...] = ()
    # Every image of the release; ``image_name`` is the name of the first one.
    images: tuple[ImageSpec, ...] = ()
    main_service: str = DEFAULT_MAIN_SERVICE
    services: tuple[ServiceSpec, ...] = ()
    # Non-fatal findings (e.g. unknown keys), already user-facing.
    warnings: tuple[str, ...] = field(default=(), compare=False)

    def proxy_snippet_for(self, port: int, base_path: str | None = None) -> str:
        """The Apache snippet with ``{port}`` (and ``{basePath}``) substituted.

        Plain replacement, so braces elsewhere in the snippet stay safe. ``{basePath}`` is
        replaced only when a value is given (the ``BASE_PATH`` the installation uses).
        """
        text = self.proxy_snippet.replace("{port}", str(port))
        if base_path is not None:
            text = text.replace("{basePath}", base_path)
        return text

    def image_refs(self, tag: str) -> tuple[str, ...]:
        """``name:tag`` of every image of the release."""
        names = [i.name for i in self.images] or [self.image_name]
        return tuple(f"{name}:{tag}" for name in names)

    def service_by_name(self, name: str) -> ServiceSpec | None:
        return next((s for s in self.services if s.name == name), None)

    def env_by_name(self, name: str) -> EnvVar | None:
        for item in self.env:
            if item.name == name:
                return item
        return None


class _Reader:
    """Typed access to JSON values that reports precise paths and collects warnings."""

    def __init__(self, warnings: list[str]) -> None:
        self.warnings = warnings

    @staticmethod
    def obj(value: Any, path: str) -> dict[str, Any]:
        if not isinstance(value, dict):
            raise ManifestError(f"The field {path} must be an object.")
        return value

    def known(self, data: dict[str, Any], allowed: set[str], path: str) -> None:
        for key in data:
            if key not in allowed:
                where = f"{path}.{key}" if path else key
                self.warnings.append(f"Unknown key in deploy.json: {where} (ignored)")

    @staticmethod
    def required(data: dict[str, Any], key: str, path: str) -> Any:
        if key not in data:
            where = f"{path}.{key}" if path else key
            raise ManifestError(f"Required field missing in deploy.json: {where}")
        return data[key]

    @staticmethod
    def string(value: Any, path: str, *, allow_empty: bool = True) -> str:
        if not isinstance(value, str):
            raise ManifestError(f"The field {path} must be a string.")
        if not allow_empty and not value:
            raise ManifestError(f"The field {path} must not be empty.")
        return value

    @staticmethod
    def integer(value: Any, path: str, *, minimum: int, maximum: int | None = None) -> int:
        # bool is a subclass of int; reject it explicitly.
        if isinstance(value, bool) or not isinstance(value, int):
            raise ManifestError(f"The field {path} must be an integer.")
        if value < minimum or (maximum is not None and value > maximum):
            limit = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
            raise ManifestError(f"The value of {path} is invalid (must be {limit}).")
        return value

    @staticmethod
    def boolean(value: Any, path: str) -> bool:
        if not isinstance(value, bool):
            raise ManifestError(f"The field {path} must be true or false.")
        return value


def _parse_env_item(reader: _Reader, raw: Any, index: int) -> EnvVar:
    path = f"env[{index}]"
    data = reader.obj(raw, path)
    reader.known(data, _ENV_KEYS, path)
    name = reader.string(reader.required(data, "name", path), f"{path}.name", allow_empty=False)
    if not is_env_name(name):
        raise ManifestError(f"Invalid environment variable name: {name!r}")
    path = f"env[{name}]"

    description = reader.string(data.get("description", ""), f"{path}.description")
    default = data.get("default")
    fixed = data.get("fixed")
    if default is not None:
        default = reader.string(default, f"{path}.default")
    if fixed is not None:
        fixed = reader.string(fixed, f"{path}.fixed")
    if default is not None and fixed is not None:
        raise ManifestError(f"{path} cannot have both default and fixed.")

    required = reader.boolean(data.get("required", False), f"{path}.required")
    secret = reader.boolean(data.get("secret", False), f"{path}.secret")
    if secret and fixed is not None:
        raise ManifestError(f"{path} is secret and cannot have a fixed value.")

    generate_bytes: int | None = None
    if "generate" in data:
        generate = reader.obj(data["generate"], f"{path}.generate")
        reader.known(generate, {"bytes"}, f"{path}.generate")
        generate_bytes = reader.integer(
            reader.required(generate, "bytes", f"{path}.generate"),
            f"{path}.generate.bytes",
            minimum=1,
            maximum=1024,
        )
        if not secret:
            raise ManifestError(f"{path}: generate can only be used with a secret element.")

    validate = data.get("validate")
    if validate is not None:
        validate = reader.string(validate, f"{path}.validate", allow_empty=False)
        try:
            compiled = re.compile(validate)
        except re.error as exc:
            raise ManifestError(
                f"{path}.validate is not a valid regular expression: {exc}"
            ) from exc
        for label, candidate in (("default", default), ("fixed", fixed)):
            if candidate is not None and compiled.fullmatch(candidate) is None:
                raise ManifestError(f"{path}.{label} does not match its own validate pattern.")

    min_length: int | None = None
    if "minLength" in data:
        min_length = reader.integer(data["minLength"], f"{path}.minLength", minimum=0)

    rotation_warning = data.get("rotationWarning")
    if rotation_warning is not None:
        rotation_warning = reader.string(rotation_warning, f"{path}.rotationWarning")
        if not secret:
            reader.warnings.append(
                f"{path}.rotationWarning only applies to secret elements (ignored)"
            )
            rotation_warning = None

    group = reader.string(data.get("group", "basic"), f"{path}.group")
    if group not in GROUPS:
        raise ManifestError(f"{path}.group must be 'basic' or 'advanced', not {group!r}.")

    return EnvVar(
        name=name,
        description=description,
        default=default,
        fixed=fixed,
        required=required,
        secret=secret,
        generate_bytes=generate_bytes,
        validate=validate,
        min_length=min_length,
        rotation_warning=rotation_warning,
        group=group,
    )


def _parse_modules(reader: _Reader, root: dict[str, Any], version: int) -> tuple[ModuleUse, ...]:
    sections: dict[str, Any] = {}
    if "modules" in root:
        if version < 3:
            raise ManifestError("The modules section needs schemaVersion 3.")
        sections = dict(reader.obj(root["modules"], "modules"))
    if "database" in root:
        if version >= 3:
            raise ManifestError("The database section moved to modules.database (schemaVersion 3).")
        # Releases of schemaVersion 2 (installed ones included) keep working: the database
        # section is the section of the database module.
        sections["database"] = root["database"]
    uses: list[ModuleUse] = []
    for name, raw in sections.items():
        if not MODULE_NAME_RE.match(str(name)):
            raise ManifestError(f"Invalid module name in modules: {name!r}")
        section = reader.obj(raw, f"modules.{name}")
        if reader.boolean(section.get("required", False), f"modules.{name}.required"):
            uses.append(ModuleUse(str(name), dict(section)))
    return tuple(uses)


def _parse_volume(reader: _Reader, raw: Any, index: int) -> VolumeSpec:
    path = f"volumes[{index}]"
    data = reader.obj(raw, path)
    reader.known(data, _VOLUME_KEYS, path)
    name = reader.string(reader.required(data, "name", path), f"{path}.name", allow_empty=False)
    if not is_volume_name(name):
        raise ManifestError(
            f"Invalid volume name: {name!r} (lowercase letters, digits and underscores, "
            "starting with a letter, at most 32 characters)."
        )
    path = f"volumes[{name}]"
    mount_path = reader.string(
        reader.required(data, "mountPath", path), f"{path}.mountPath", allow_empty=False
    )
    if not is_container_path(mount_path):
        raise ManifestError(
            f"{path}.mountPath must be an absolute path inside the container: {mount_path!r}"
        )
    kind = reader.string(data.get("kind", "named"), f"{path}.kind")
    if kind not in VOLUME_KINDS:
        raise ManifestError(f"{path}.kind must be 'named' or 'bind', not {kind!r}.")
    host_path: str | None = None
    if kind == "bind":
        host_path = reader.string(
            reader.required(data, "hostPath", path), f"{path}.hostPath", allow_empty=False
        )
        if not is_relative_data_path(host_path):
            raise ManifestError(
                f"{path}.hostPath must be a relative path below the data directory "
                f"(plain names separated by /, no ..): {host_path!r}"
            )
    elif "hostPath" in data:
        raise ManifestError(f"{path}.hostPath only applies to kind 'bind'.")
    return VolumeSpec(
        name=name,
        mount_path=mount_path,
        description=reader.string(data.get("description", ""), f"{path}.description"),
        kind=kind,
        host_path=host_path,
        backup=reader.boolean(data.get("backup", True), f"{path}.backup"),
    )


def _parse_volumes(reader: _Reader, root: dict[str, Any]) -> tuple[VolumeSpec, ...]:
    raw = root.get("volumes", [])
    if not isinstance(raw, list):
        raise ManifestError("The volumes field must be a list.")
    volumes = tuple(_parse_volume(reader, item, i) for i, item in enumerate(raw))
    names: set[str] = set()
    mounts: set[str] = set()
    hosts: set[str] = set()
    for volume in volumes:
        if volume.name in names:
            raise ManifestError(f"The volume {volume.name} appears twice in the volumes list.")
        if volume.mount_path.rstrip("/") in mounts:
            raise ManifestError(f"Two volumes use the same mountPath: {volume.mount_path}")
        if volume.host_path is not None and volume.host_path in hosts:
            raise ManifestError(f"Two volumes use the same hostPath: {volume.host_path}")
        names.add(volume.name)
        mounts.add(volume.mount_path.rstrip("/"))
        if volume.host_path is not None:
            hosts.add(volume.host_path)
    return volumes


def _parse_images(reader: _Reader, root: dict[str, Any], version: int) -> tuple[ImageSpec, ...]:
    for key in _V2_ONLY_KEYS:
        if version < 2 and key in root:
            raise ManifestError(f"{key} needs schemaVersion 2 in deploy.json.")
    single: str | None = None
    if "image" in root:
        image = reader.obj(root["image"], "image")
        reader.known(image, {"name"}, "image")
        single = reader.string(
            reader.required(image, "name", "image"), "image.name", allow_empty=False
        )
        if not is_app_name(single):
            raise ManifestError(f"Invalid image.name: {single!r}")
    if version < 2:
        if single is None:
            raise ManifestError("Missing required field: image")
        return (ImageSpec(single, DEFAULT_IMAGE_ASSET),)

    raw = root.get("images")
    if not isinstance(raw, list) or not raw:
        raise ManifestError("images must be a non-empty list in a schemaVersion 2 deploy.json.")
    if len(raw) > MAX_IMAGES:
        raise ManifestError(f"A release can have at most {MAX_IMAGES} images.")
    images: list[ImageSpec] = []
    for i, item in enumerate(raw):
        path = f"images[{i}]"
        body = reader.obj(item, path)
        reader.known(body, _IMAGE_KEYS, path)
        name = reader.string(reader.required(body, "name", path), f"{path}.name", allow_empty=False)
        if not is_app_name(name):
            raise ManifestError(f"Invalid {path}.name: {name!r}")
        asset = reader.string(
            body.get("asset", DEFAULT_IMAGE_ASSET), f"{path}.asset", allow_empty=False
        )
        if not is_asset_name(asset) or not asset.endswith(".tar.gz"):
            raise ManifestError(
                f"Invalid {path}.asset (a plain file name ending in .tar.gz): {asset!r}"
            )
        if asset in _RESERVED_ASSETS:
            raise ManifestError(f"{path}.asset cannot be {asset}.")
        images.append(ImageSpec(name, asset))
    names = [i.name for i in images]
    assets = [i.asset for i in images]
    if len(set(names)) != len(names):
        raise ManifestError("Two images have the same name.")
    if len(set(assets)) != len(assets):
        raise ManifestError("Two images use the same asset.")
    if single is not None and single != images[0].name:
        raise ManifestError("image.name must be the name of the first entry of images.")
    return tuple(images)


def _parse_services(
    reader: _Reader, root: dict[str, Any], version: int
) -> tuple[str, tuple[ServiceSpec, ...]]:
    main = reader.string(
        root.get("mainService", DEFAULT_MAIN_SERVICE), "mainService", allow_empty=False
    )
    if not is_service_name(main):
        raise ManifestError(f"Invalid mainService: {main!r}")
    raw = root.get("services", {})
    if not isinstance(raw, dict):
        raise ManifestError("The services field must be an object.")
    services: list[ServiceSpec] = []
    for name, item in raw.items():
        path = f"services.{name}"
        if not is_service_name(name):
            raise ManifestError(f"Invalid service name: {name!r}")
        body = reader.obj(item, path)
        reader.known(body, _SERVICE_KEYS, path)
        health: str | None = None
        if "health" in body:
            health = reader.string(body["health"], f"{path}.health", allow_empty=False)
            if health not in SERVICE_HEALTH_MODES:
                raise ManifestError(
                    f"{path}.health must be one of: {', '.join(SERVICE_HEALTH_MODES)}."
                )
        timeout = (
            reader.integer(
                body["timeoutSeconds"], f"{path}.timeoutSeconds", minimum=1, maximum=3600
            )
            if "timeoutSeconds" in body
            else None
        )
        optional = reader.boolean(body.get("optional", False), f"{path}.optional")
        if name == main and (optional or health is not None):
            raise ManifestError(
                f"{path}: the main service is checked through the top-level health field "
                "and cannot be optional."
            )
        services.append(ServiceSpec(name, health, timeout, optional))
    return main, tuple(services)


def parse_manifest(data: Any) -> Manifest:
    """Validate a decoded ``deploy.json`` and return a :class:`Manifest`."""
    warnings: list[str] = []
    reader = _Reader(warnings)
    root = reader.obj(data, "deploy.json")

    version = reader.integer(reader.required(root, "schemaVersion", ""), "schemaVersion", minimum=1)
    if version > SUPPORTED_SCHEMA_VERSION:
        raise ManifestError(
            f"The schemaVersion of deploy.json ({version}) is newer than this installer "
            f"supports ({SUPPORTED_SCHEMA_VERSION}). Update the installer."
        )

    reader.known(root, _ROOT_KEYS, "")

    name = reader.string(reader.required(root, "name", ""), "name", allow_empty=False)
    if not is_app_name(name):
        raise ManifestError(
            f"Invalid application name: {name!r} (lowercase letters, digits, hyphens)."
        )
    display_name = reader.string(root.get("displayName", name), "displayName") or name

    images = _parse_images(reader, root, version)
    image_name = images[0].name
    main_service, services = _parse_services(reader, root, version)

    compose = reader.obj(reader.required(root, "compose", ""), "compose")
    reader.known(compose, {"file", "projectName"}, "compose")
    compose_file = reader.string(compose.get("file", "docker-compose.deploy.yml"), "compose.file")
    if not is_asset_name(compose_file):
        raise ManifestError(f"Invalid compose.file (must be a plain file name): {compose_file!r}")
    project_name = reader.string(compose.get("projectName", name), "compose.projectName")
    if not is_app_name(project_name):
        raise ManifestError(f"Invalid compose.projectName: {project_name!r}")

    port = reader.obj(reader.required(root, "port", ""), "port")
    reader.known(port, {"default", "env"}, "port")
    port_default = reader.integer(
        reader.required(port, "default", "port"), "port.default", minimum=1, maximum=65535
    )
    port_env = reader.string(port.get("env", "PORT"), "port.env", allow_empty=False)
    if not is_env_name(port_env):
        raise ManifestError(f"Invalid port.env: {port_env!r}")

    health = reader.obj(reader.required(root, "health", ""), "health")
    reader.known(health, {"path", "timeoutSeconds", "versionField"}, "health")
    health_path = reader.string(
        reader.required(health, "path", "health"), "health.path", allow_empty=False
    )
    if not health_path.startswith("/"):
        raise ManifestError("health.path must start with a slash (/).")
    health_timeout = reader.integer(
        health.get("timeoutSeconds", 120), "health.timeoutSeconds", minimum=1, maximum=3600
    )
    health_version_field = reader.string(
        health.get("versionField", "version"), "health.versionField", allow_empty=False
    )

    modules = _parse_modules(reader, root, version)

    migrations_asset: str | None = None
    if "migrations" in root:
        migrations = reader.obj(root["migrations"], "migrations")
        reader.known(migrations, {"listAsset"}, "migrations")
        if "listAsset" in migrations:
            migrations_asset = reader.string(
                migrations["listAsset"], "migrations.listAsset", allow_empty=False
            )
            if not is_asset_name(migrations_asset):
                raise ManifestError(f"Invalid migrations.listAsset: {migrations_asset!r}")

    raw_env = root.get("env", [])
    if not isinstance(raw_env, list):
        raise ManifestError("The env field must be a list.")
    env = tuple(_parse_env_item(reader, item, i) for i, item in enumerate(raw_env))
    seen: set[str] = set()
    for item in env:
        if item.name in seen:
            raise ManifestError(f"{item.name} appears twice in the env list.")
        seen.add(item.name)
    if port_env in seen:
        raise ManifestError(f"{port_env} is the port.env, so it must not be listed in env.")

    proxy_note = proxy_snippet = ""
    if "proxy" in root:
        proxy = reader.obj(root["proxy"], "proxy")
        reader.known(proxy, {"note", "snippet"}, "proxy")
        proxy_note = reader.string(proxy.get("note", ""), "proxy.note")
        proxy_snippet = reader.string(proxy.get("snippet", ""), "proxy.snippet")

    raw_post = root.get("postInstall", [])
    if not isinstance(raw_post, list):
        raise ManifestError("The postInstall field must be a list.")
    post_install = tuple(
        reader.string(item, f"postInstall[{i}]") for i, item in enumerate(raw_post)
    )

    keep = reader.integer(root.get("keep", DEFAULT_KEEP), "keep", minimum=1, maximum=100)
    backups_keep = DEFAULT_BACKUPS_KEEP
    if "backups" in root:
        backups = reader.obj(root["backups"], "backups")
        reader.known(backups, {"keep"}, "backups")
        backups_keep = reader.integer(
            backups.get("keep", DEFAULT_BACKUPS_KEEP), "backups.keep", minimum=1, maximum=100
        )
    volumes = _parse_volumes(reader, root)

    if "{basePath}" in proxy_snippet and BASE_PATH_ENV not in seen:
        raise ManifestError(
            f"proxy.snippet uses {{basePath}}, so the env list must declare {BASE_PATH_ENV}."
        )

    return Manifest(
        schema_version=version,
        name=name,
        display_name=display_name,
        image_name=image_name,
        compose_file=compose_file,
        project_name=project_name,
        port_default=port_default,
        port_env=port_env,
        health_path=health_path,
        health_timeout_seconds=health_timeout,
        health_version_field=health_version_field,
        modules=modules,
        migrations_asset=migrations_asset,
        env=env,
        proxy_note=proxy_note,
        proxy_snippet=proxy_snippet,
        post_install=post_install,
        keep=keep,
        backups_keep=backups_keep,
        volumes=volumes,
        images=images,
        main_service=main_service,
        services=services,
        warnings=tuple(warnings),
    )


def load_manifest(raw: bytes | str) -> Manifest:
    """Decode JSON text/bytes and validate it."""
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ManifestError(f"deploy.json is not valid JSON: {exc}") from exc
    return parse_manifest(data)


def with_module_configs(manifest: Manifest, configs: dict[str, Any]) -> Manifest:
    """``manifest`` with the parsed module sections; checks what the core can check about them.

    A variable a module writes into ``.env.production`` may not also be declared in ``env``.
    """
    listed = {item.name for item in manifest.env}
    for name, config in configs.items():
        clash = sorted(config.env_names & listed)
        if clash:
            raise ManifestError(
                f"{', '.join(clash)} is written by the module {name}, "
                "so it must not be listed in env."
            )
    return replace(manifest, module_configs=dict(configs))


def module_env_names(manifest: Manifest) -> set[str]:
    """Variables the application's modules write into ``.env.production``."""
    names: set[str] = set()
    for config in manifest.module_configs.values():
        names |= set(config.env_names)
    return names


def module_editable_env_names(manifest: Manifest) -> set[str]:
    """Module-owned variables a person may change (``editable_env_names`` of a module's config;
    a module that declares none keeps all of its variables read-only)."""
    names: set[str] = set()
    for config in manifest.module_configs.values():
        names |= set(getattr(config, "editable_env_names", ()))
    return names


def module_secret_env_names(manifest: Manifest) -> set[str]:
    names: set[str] = set()
    for config in manifest.module_configs.values():
        names |= set(config.secret_env_names)
    return names


def uses_module(manifest: Manifest, name: str) -> bool:
    return any(use.name == name for use in manifest.modules)


def module_has_app_data(manifest: Manifest) -> bool:
    """Does a module hold data that the application's migrations act on (the database)?

    A module that could not be consulted counts as holding some: the safe assumption.
    """
    if any(use.name not in manifest.module_configs for use in manifest.modules):
        return bool(manifest.modules)
    return any(config.has_app_data for config in manifest.module_configs.values())
