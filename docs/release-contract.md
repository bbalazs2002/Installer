# The release contract and `deploy.json`

This document describes **what the installer expects from a repository it installs**. Whoever
makes a project (for example Investment or Games Center) installable must satisfy it.

## 1. The release assets

Every release of an installable repository carries exactly these **assets**. The source archives
that GitHub adds automatically are never downloaded by the installer.

| Asset | Content |
|---|---|
| `deploy.json` | the repository's descriptor (see below) |
| `docker-compose.deploy.yml` | how to run it; **uses only `image:`, there is no `build:`** |
| `image.tar.gz` | `docker save <image>:<version> \| gzip`; the tag is the version **without the `v`** (tag `v1.2.0` → `1.2.0`) |
| `migrations.txt` | one database migration name per line (if there is a database; otherwise empty) |
| `SHA256SUMS` | the SHA-256 sums of the four files above (`sha256sum` format) |

- A release with more than one image (`schemaVersion: 2`) carries one more `*.tar.gz` asset per
  extra image, named in `deploy.json` (`images[].asset`, see section 3); each one is listed in
  `SHA256SUMS` too.
- The version is SemVer (`vMAJOR.MINOR.PATCH[-prerelease]`). Pre-releases are marked by GitHub's
  `prerelease` flag; the installer never shows a draft release.
- Versions are compared by SemVer 2.0 rules (a pre-release is lower than its final release,
  build metadata is ignored).
- `SHA256SUMS` protects against *corruption*; authenticity comes from the GitHub account.

## 2. Rules for the compose file

The installer does **not edit** `docker-compose.deploy.yml`; it passes values to it through
`shared/compose.env` (`--env-file`). Expected in the compose file:

- `image: <name>:${APP_VERSION}`: the installer sets the version;
- `env_file: .env.production`: in the release directory the installer creates a symlink to
  `shared/.env.production`;
- network: `networks: { db: { external: true, name: "${DB_NETWORK}" } }`, and the service joins the
  `db` network. The **database module** supplies `DB_NETWORK` (the network of the chosen database
  container); an application that uses no module has no such variable;
- port: `127.0.0.1:${PORT}:${PORT}` (bound to loopback only); `PORT` comes from `compose.env`;
- `restart: unless-stopped`; a `healthcheck` is optional (the installer does its own health check).

Example:

```yaml
services:
  app:
    image: investment:${APP_VERSION}
    env_file: .env.production
    ports:
      - "127.0.0.1:${PORT}:${PORT}"
    networks: [db]
    restart: unless-stopped
networks:
  db:
    external: true
    name: "${DB_NETWORK}"
```

### Several services (`schemaVersion: 2`)

A compose file may run several services. One of them is the **main service** (`app` unless
`mainService` says otherwise): it answers the health endpoint and is always running. Every other
service is a *secondary* service; it can be marked `optional` in `deploy.json`, and only an
optional service can be stopped by the operator (`installer service`, menu *Services*).

- **Every image must be shipped.** Each service's `image:` (after Compose resolved
  `${APP_VERSION}`) must be one of the images named in `deploy.json` with the release's version
  as tag, e.g. `investment-compiler:${APP_VERSION}`. An image that would be downloaded from the
  internet (`redis:7`, `postgres:16`, ...), a service without an image and an image of another
  version are **blockers** at install time. The installer starts the containers with
  `docker compose up --pull never`, so it never pulls anything; this applies to schemaVersion 1
  releases too.
- **The database network.** Only the service that needs the database joins the external `db`
  network; the others stay on the project's own network.
- **Internal networks.** The project may declare its own networks, including an internal one
  (`internal: true`, no route to the outside) for services that must only talk to each other,
  for example the main service and a worker that has no business on the internet. The installer
  does not touch networks other than the external `db` one and does not check them; the review
  only shows the lines that change. Example:

  ```yaml
  services:
    app:
      image: investment:${APP_VERSION}
      networks: [db, backend]
    compiler:
      image: investment-compiler:${APP_VERSION}
      networks: [backend]          # no database, no outside access
  networks:
    db:
      external: true
      name: "${DB_NETWORK}"
    backend:
      internal: true
  ```

- **Health.** A service with a compose `healthcheck` is waited for after the main service is
  healthy (`services.<name>.health`, see below). A required service that does not become healthy
  fails the start (and the usual recovery choices apply); an `optional` one only produces a
  warning.
- **The main service cannot be stopped on its own.** An optional service that the operator
  stopped stays stopped through updates and restarts; `installer service <app> <service> start`
  undoes that.

### What the compose review marks

The text difference between the installed and the new compose file is always shown. Added or
changed lines are marked in two tiers:

- `!!`: risky (`volumes`, `privileged`, `cap_add`, `network_mode`, `security_opt`, a port that is
  not bound to loopback, ...). A person has to confirm; an unattended `update` stops (exit 4).
  The one exception is the exact single-line form `security_opt: [no-new-privileges:true]`,
  which only hardens the container.
- `!`: a notice (`mem_limit`, `memswap_limit`, `mem_reservation`, `cpus`, `pids_limit`). Shown,
  but never asked about and never stops an unattended update, so that resource limits are visible
  without getting in the way.

### Data volumes (anything the application keeps outside the image)

Persistent files must live in a volume, never in the container's own file system and never in
the release directory (`releases/<version>/` is rotated and deleted). A new release has exactly
one form of persistent data, the bind mount below `${DATA_DIR}` (1.), and **every one must be
declared in `deploy.json` under `volumes`** (and every declared volume must be mounted).

**Since installer 0.6.0 an application's data lives in its installation folder.** The installer
refuses a release that declares a *named* Docker volume: Docker keeps those in its own storage
(`/var/lib/docker/volumes`), where the operator cannot choose the disk and the installer cannot
keep everything of an application in one known place. Use a bind mount instead:

1. **A bind mount below `${DATA_DIR}`.** The installer sets `DATA_DIR` in `compose.env` to
   `<target>/shared/data`, creates `${DATA_DIR}/<hostPath>` (owned by the installer's user) and
   never rotates or removes it. `APP_UID` and `APP_GID` hold the installer user's ids; running
   the container as `user: "${APP_UID}:${APP_GID}"` keeps the files reachable for that user
   (this exact form does not count as a risky change in the compose review).

   ```yaml
       volumes:
         - ${DATA_DIR}/media:/app/media
   ```

   `shared/data/<hostPath>` may be a **symbolic link or a mount point** that the operator created
   by hand, for example to keep a large data set on a hard disk while the program code stays on
   an SSD. The installer follows it (the `status` screen shows where the data really is and how
   much room is left), uses it as it is, and never creates what a link points to: a link to a
   directory that does not exist is reported, not replaced. The operator may prepare these
   links, mount points and directories (and `backups/`) in the still empty target folder before
   the first installation: a folder that holds only `shared/data/...` and `backups` counts as
   empty for a new installation.

2. **A named volume is only legacy.** An application installed before 0.6.0 that still uses one
   keeps working (backups and restores included) until its next update. When the new release
   declares the same volume `name` as a `bind` volume, the update **copies the old volume's data
   into `shared/data/<hostPath>`** (the application is stopped meanwhile, the old volume is
   never removed; the installer prints the `docker volume rm` command; the copied files belong
   to the installer's user afterwards). The target directory must be empty; if an earlier attempt was interrupted, empty it and run the update again.

**Not allowed** (the installation stops before anything is changed): a named volume, any other bind mount
(relative ones such as `./data` would be lost with the release directory), mounting
`docker.sock`, `external` volumes, volumes with a custom `name:`, and volumes the compose file
mounts but `deploy.json` does not declare. Unnamed volumes (`- /cache`) are tolerated but
reported as *not backed up*.

**Host paths are never taken as given.** A compose file never says where on the server data goes:
it writes `${DATA_DIR}/<name>` and declares `<name>` as the `hostPath` in `deploy.json`; the
installer decides what `${DATA_DIR}` is (`<target>/shared/data`). A different host path is
refused, and the error message prints the lines to write instead. The same holds for the files of
top-level **`secrets:` and `configs:`** (`file: ...`): they are mounted into the container like a
bind mount, so they must lie inside the application's own folder (for example
`./key.txt`, which resolves into `releases/<version>/`, or `${DATA_DIR}/...`); a file such as
`/etc/shadow` stops the installation.

For the backup the image must contain `sh` and `tar` (every Debian/Alpine/busybox based image
does; a distroless image does not). The installer starts a throw-away container of the
application's own image for it, so nothing has to be downloaded. The container mounts the volume
at its own `mountPath`, so an image that declares `VOLUME` at that path works. A `VOLUME` *below*
the `mountPath` (for example `mountPath: /data` and `VOLUME /data/blobs` in the image) does not:
Docker would have to create a mount point inside the read-only copy; give that path a volume of
its own.

## 3. `deploy.json` (`schemaVersion: 1`, `2` or `3`)

```json
{
  "schemaVersion": 3,
  "name": "investment",
  "displayName": "Investment",
  "images": [{ "name": "investment", "asset": "image.tar.gz" }],
  "compose": { "file": "docker-compose.deploy.yml", "projectName": "investment" },
  "port": { "default": 2570, "env": "PORT" },
  "health": { "path": "/healthz", "timeoutSeconds": 120, "versionField": "version" },
  "modules": {
    "database": {
      "required": true,
      "engine": "postgres",
      "description": "The application stores its data in a Postgres database.",
      "urlEnv": "DATABASE_URL",
      "urlTemplate": "postgresql://{user}:{password}@{host}:{port}/{database}",
      "defaultDatabase": "investment",
      "defaultUser": "investment"
    }
  },
  "migrations": { "listAsset": "migrations.txt" },
  "env": [
    { "name": "NODE_ENV", "fixed": "production" },
    { "name": "BASE_PATH", "description": "The application's sub-path", "default": "/investment/",
      "validate": "^/([a-z0-9._~-]+/)*$", "group": "basic" },
    { "name": "APIKEY_MASTER_SECRET", "description": "Second factor of the API key encryption.",
      "rotationWarning": "After the change the existing API keys can no longer be viewed.",
      "secret": true, "required": true, "generate": { "bytes": 48 }, "minLength": 32, "group": "basic" },
    { "name": "INTRADAY_COLLECT_ENABLED", "default": "false", "validate": "^(true|false)$", "group": "advanced" }
  ],
  "volumes": [
    { "name": "uploads", "kind": "bind", "hostPath": "uploads", "description": "Uploaded files",
      "mountPath": "/app/uploads" },
    { "name": "media", "kind": "bind", "hostPath": "media", "mountPath": "/app/media", "backup": false }
  ],
  "proxy": {
    "note": "Into the Apache VirtualHost :443 block (the installer does not change it):",
    "snippet": "ProxyPass \"{basePath}\" \"http://127.0.0.1:{port}/\"\nProxyPassReverse \"{basePath}\" \"http://127.0.0.1:{port}/\""
  },
  "postInstall": ["Create the first user: docker compose -p investment exec app npx tsx scripts/create-user.ts <name>"],
  "keep": 3
}
```

The paths, variable names, Apache block and `postInstall` in the example are only illustrations;
the installer hard-codes nothing and reads everything from the downloaded `deploy.json`.

### Fields

- **`name`**: the identifier (`^[a-z][a-z0-9-]{0,40}$`); `compose.projectName` and `image.name`
  have the same shape.
- **`port`**: `default` is the default port (1–65535), `env` the name of the compose variable.
- **`health`**: `path` starts with `/`; the installer polls once a second up to `timeoutSeconds`
  and considers the start successful when the answer is 200 and the JSON field `versionField`
  equals the installed version.
- **`modules`** (`schemaVersion: 3`): the modules the application needs, each with the section
  that module defines. A module is used when its section has `required: true`; a missing module
  is installed before the installation (after one confirmation, or with `--install-modules` in a
  script), and an installation whose module cannot be installed is refused. A section the module
  does not accept is an error. The core only knows the contract of a module (see
  [Modules](#6-modules)); what a section means is the module's business. The section of the
  **`database`** module:
  - if `required: false` or missing, the installer does not deal with a database. `engine` is
    `postgres` only for now. The `description` (*why* it is needed) is shown before the
    questions. Placeholders of `urlTemplate`: `{user}`, `{password}` (URL-encoded), `{host}`,
    `{port}`, `{database}`. The `urlEnv` variable is filled in by the installer, so it **must
    not** also be listed in `env[]`.
  - **Before `schemaVersion: 3`** the same section was the top-level `database` key. Releases of
    `schemaVersion` 1 and 2 (already installed ones included) keep working: the key is read as
    `modules.database`. In a `schemaVersion: 3` release the top-level key is an error, and a
    `modules` section needs `schemaVersion: 3`.
  The section of the **`auth`** module (the central sign-in, see
  [the auth module](../modules/auth/docs/client-contract.md)):
  - `required: true`, `callbackPath` (where the application receives the sign-in, a path such as
    `/auth/callback`), `logoutPath` (the path, on the application's public address, that the
    service may redirect to after a sign-out the application started; default `/`), `access` (`all`
    for every account of the service, or `listed` for the accounts a maintainer lists),
    `branding` (optional: `theme`, the name of a `.tar.gz` release file (listed in `SHA256SUMS`)
    with the style sheet, the logo and the fonts, plus `logo` and `base`; `tagline` per language
    (`en`, `hu`), `defaultLanguage`, `homepage`; see
    [theming](../modules/auth/docs/theming.md)), `description` (the name people see, default: the application's
    name) and `env` (optional renames of the five variables: `publicUrl`, `apiUrl`, `clientId`,
    `clientSecret`, `redirectUri`). The installer fills in `AUTH_PUBLIC_URL`, `AUTH_API_URL`,
    `AUTH_CLIENT_ID`, `AUTH_CLIENT_SECRET` and `AUTH_REDIRECT_URI` (none of them may be listed in
    `env[]`), and puts the variable `AUTH_NETWORK` into `compose.env`: the compose file joins that
    external network to reach the service as `http://auth:2591`. The application's public address
    is asked (`--auth-public-url`). `AUTH_REDIRECT_URI` can be changed with `installer env set`.
- **`env[]`** items:
  - `name`, `description`, `default`;
  - `fixed`: a fixed value that is never asked;
  - `required`;
  - `secret`: hidden input, also saved to the vault;
  - `generate: {bytes}`: a random secret can be generated;
  - `validate`: a regular expression for the whole value; `minLength`;
  - `rotationWarning`: a warning shown when the secret is rotated (secret items only);
  - `group`: `basic` or `advanced`; the wizard skips `advanced` items with their defaults unless
    asked to show them.
  Values **must not contain** an apostrophe (`'`), a line break or a NUL character.
- **`migrations.listAsset`**: for the downgrade check (the installed version's migrations must not
  be newer than the requested version's).
- **`volumes[]`** (optional): the application's data volumes, see "Data volumes" above.
  - `name`: `^[a-z][a-z0-9_]{0,31}$`; it appears in the backup file name, and when an installed
    application still has a *named* volume of the same name, that is the data copied into the
    bind directory;
  - `mountPath`: the absolute path inside the container;
  - `kind`: `bind` with a `hostPath`. (`named`, which is also the default when `kind` is left out,
    is refused for a new release; see "Data volumes".) `hostPath`: the relative directory
    below `${DATA_DIR}` (plain names separated by `/`, at most four, no `..`);
  - `backup`: default `true`. A volume with `"backup": false` is not archived (and the plan and
    the status screen say so);
  - `description`: shown in the plan.
  Names, `mountPath`s and `hostPath`s must be unique.
- **`schemaVersion: 3`** adds `modules` and replaces the top-level `database` key (see above);
  everything of version 2 stays. `images` is the usual way to name the image(s) of a version 3
  release.
- **`schemaVersion: 2`** adds the fields below. A release that uses any of them with
  `schemaVersion: 1` is rejected, and an installer older than 0.4.0 rejects every version 2
  release ("update the installer").
  - `images`: `[{ "name": "investment", "asset": "image.tar.gz" }, { "name": "investment-compiler",
    "asset": "image-compiler.tar.gz" }]`. At most 8; `name` is `^[a-z][a-z0-9-]{0,40}$`; each
    `asset` is a unique `*.tar.gz` (not `deploy.json` or `SHA256SUMS`). It replaces `image`; if
    both are given `image.name` must equal the first entry. The first image is the default one for
    helper containers (a volume's backup uses the image of the service that mounts it). With
    version 1, `image` is the single image in `image.tar.gz`.
  - `mainService`: the compose service that answers the health endpoint (default `app`).
  - `services`: per compose service `{ "health": "docker" | "none", "timeoutSeconds": N,
    "optional": true }`. `health` defaults to `docker` if the service has a compose
    healthcheck, else `none`. The main service takes neither `health` nor `optional`. Service
    names are `^[a-z][a-z0-9_-]{0,40}$`.

  Example of the additions:

  ```json
  "schemaVersion": 2,
  "images": [
    { "name": "investment", "asset": "image.tar.gz" },
    { "name": "investment-compiler", "asset": "image-compiler.tar.gz" }
  ],
  "mainService": "app",
  "services": { "compiler": { "health": "docker", "timeoutSeconds": 60, "optional": true } }
  ```
- **`keep`**: how many earlier releases to keep (default 3).
- **`proxy.snippet`**: informational only, printed at the end of an installation. `{port}` is
  substituted, and so is `{basePath}` by the value of the `BASE_PATH` variable of the
  installation (so the printed block follows the sub-path the administrator chose; using
  `{basePath}` requires `BASE_PATH` in `env[]`).
- **`postInstall`**: to-do items printed at the end of an installation.

Unknown keys are accepted with a warning (forward compatibility), but a missing required field
(`schemaVersion`, `name`, `image`, `port`, `health`) is an error. A `schemaVersion` above 3 is
rejected ("update the installer").

## 4. Backups, restores and what is never deleted

Before every update, downgrade or reinstall the installer makes a **backup set**: the database
dump and one compressed archive (`<volume>-<version>-<time>.tar.gz`, mode 600) of every volume
with `backup: true`, all with the same time stamp and the version whose data they hold. The
application is stopped while the volumes are copied, so the copy is consistent; it is started
again if the operation is cancelled. Every archive is read back completely before it counts.

- A failed backup is explained and the operation stops, unless the user explicitly chooses to
  continue without that backup.
- If the new release does not start, the recovery menu can roll back to the previous release
  **and** restore the database and volumes from this set (it always asks first).
- The Backups menu (or the commands `backup`, `restore`, `cleanup`) can make a set at any time
  and restore any part of any set. A restore asks for the database name (database) or the
  application name (volumes), saves the current state first (`…-pre-restore-…`), and replaces
  the *contents* of the database or volume.
- **Retention by count:** the files the installer makes by itself before an update are marked
  `.auto` in their name (`<db>-<version>-<time>.auto.dump`, `….auto.tar.gz`). Right after such a
  backup only the newest **N** of each series stay (N = `backups.keep` in `deploy.json`, an
  integer 1 to 100, default **2**; the backup just made counts). Backups without the mark are never
  counted or deleted by this rule: those a person made (`installer backup`), the ones made before
  a restore (`pre-restore`), the last copy when an application is removed, and all made by
  installers before 1.2.1. A big image with a large data set may want `"backups": {"keep": 1}`.
  (Releases are separate: `keep` is how many earlier *releases* stay.)
- **Retention by age:** files older than a year can be deleted, **except that the newest file of each
  series (the database dumps; each volume) is always kept**, however old it is. The files of
  one set expire together.
- Updates, backups and restores never delete a volume: no `docker volume rm`, no prune, and the
  `keep` rotation only removes release directories and images. The only deletion inside a volume
  is emptying it during a restore the user confirmed.
- **Removing an application** (`installer remove`, menu *Remove an application*) is the one
  operation that deletes data, and only if the user chose `--delete-data` (there is no default;
  `--keep-data` leaves the data folders, the backups and a last database dump where they are),
  saw the plan and typed the application's name. Only the *contents* of a data folder are deleted
  (by a helper container, at the volume's own `mountPath`); a link or mount point itself is never
  deleted, and the folder is removed only when it ends up empty and is neither. An interrupted
  removal is continued by the same command.

## 5. What the application is expected to do

- Serve `health.path` **without authentication**, exposing only what is needed, for example
  `{"status":"ok","version":"1.2.0"}`.
- Take its version from the `APP_VERSION` environment variable (baked into the image) or from
  its package.
- Run its database migrations at startup (`prisma migrate deploy` or similar); migrations only go
  forward, which is why the downgrade check exists.

## 6. Modules

The installer itself (the *core*) knows nothing about databases or other services. A **module**
is a separately released piece of code that the core downloads, verifies, installs, updates and
removes (`installer modules ...`). An application asks for modules in `deploy.json` (`modules`);
a module can also have commands of its own (`installer <module> <command>`, for example
`installer database restart`) and a menu (*Modules* > *Installed modules*).

**Release of a module.** A GitHub release of the installer's repository whose tag is
`<name>-v<semver>` (for example `database-v1.0.0`; the core's own tags stay `v<semver>`, and a
module tag is never taken for a core release). Assets:

| Asset | Content |
|---|---|
| `module.json` | the descriptor: `name`, `version` (equal to the tag), `title`, `description`, `api` (the contract version the module was written for: `1` or `2`), `entry` (`package:attribute`, e.g. `installer_database:MODULE`), `code` (the archive name, `<name>.pyz`), `dependsOn` (`{ "other": ">=1.0,<2" }`) and `files` (extra asset names) |
| `<name>.pyz` | the module's Python code, a zip with the package `installer_<name>` (loaded by `zipimport`) |
| other files | those named in `files` |
| `SHA256SUMS` | the sums of all the files above; verified before anything is installed |

**On disk.** `<installer directory>/<module>/releases/<version>/` and a link `current` to the one
in use; a module counts as installed when `current/module.json` is valid. The two newest releases
are kept. A module's own data lives next to them (the database module: `database/data`,
`database/dumps`, ...).

**The contract** (`installer/modulecontract.py`, `MODULE_API = 2`; the core also accepts modules written for `1`): the entry point is an instance
of a subclass of `Module` whose hooks all have do-nothing defaults:

- lifecycle: `install`, `update`, `remove(purge, final_backup)`, `status`, `ready`,
  `install_blockers`, `impact_of_update`, `purge_warnings`;
- command line and menu: `register_install_options`, `register_app_options`, `register_cli`,
  `run_cli`, `menu`;
- applications: `parse_config`, `describe`, `precheck`, `provision`, `compose_env`,
  `dump_series`, `backup`, `restore`, `rotatable_secrets`, `rotate_secrets`, `reconfigure`, `apply_release` (API 2) and
  `deprovision(keep_data)` (called when an application is removed). What a module keeps for an
  application is a JSON record in the application's `.install.json` (`modules.<name>`), never a
  secret.

A module is refused if its `api` is not one the core supports (`SUPPORTED_APIS`: 1 and 2; a module of API 2 on an older core is refused with "update the installer first"), if a dependency is missing or does not fit,
or if its name is one of the core's own commands. The core never imports a module package.

**How the core calls the per-application hooks.**

- `precheck`, `describe` (plan lines) and `provision` run for every module an application uses on a
  new installation, and, on an update, for the modules the installation has **no record of yet**
  (a release that makes an installed application use a module for the first time). The modules
  the application already uses are left alone. `provision` may run again after an interrupted
  attempt, so it must take over what it created before instead of failing.
- `ready(ctx)` runs before **every** start of an application that uses the module (installation,
  update, restart, a service start). A `ModuleError` stops the start and is shown as the reason.
- `reconfigure(request, {NAME: value})` runs when a person changes a variable the module owns
  (`installer env set`, the menu). Only names the module's config lists in the optional
  `editable_env_names` reach it (secrets are rotated, not typed); the default refuses, so a
  module's variables stay read-only unless it says otherwise. The module validates the value
  (raising `ModuleError` refuses it) and returns what is written: a `Provision` (its `env` goes
  into `.env.production`, its `record` replaces the module's record) or `None` for "as typed".

**Release files for a module (API 2).** The module, not the core, says which release files of
the application it needs: its parsed config may have an `asset_names` property (plain file names,
default none), read from the module's own section of `deploy.json` (an `auth` section names its
theme archive, for example). After the module is installed and its section checked, and after the
user confirmed the plan, the core downloads each file into the staging folder and verifies it
against `SHA256SUMS`. A name must be a plain file name that is not `deploy.json`, `SHA256SUMS`, the
compose file, the migration list or an image; two modules may not ask for the same file; at most 8
files per module, 32 MiB each; the release must carry the file and its sum. Any of this failing
stops the run before the application is touched. The files are kept in the release folder
(`releases/<version>/modules/<module>/`), so they go with the release and a rollback can give them
back. `AppRequest.assets` maps the name to the downloaded file; the path is valid only during the
call (read the content, do not keep the path). The module file list is not part of the plan.

- `provision` (new installation, or first use on an update) receives the files.
- `apply_release(request)` runs for modules that already hold a record of the application, on
  every update or reinstall (after the backup, before the new release is activated), and again
  when a release is rolled back to (with that release's stored files; an automatic rollback after
  a failed update does it best effort and only logs a problem). It must be idempotent. A
  `ModuleError` stops an update or a rollback before anything is switched. It returns `None`
  (record unchanged) or a `Provision` (new record, `env` added to `.env.production`).

**A minimum version.** An application can ask for a newer module than it was written for:
`"modules": {"auth": {"minVersion": "1.3.0", ...}}`. The core reads `minVersion` itself (the module
never sees it) and compares it with the installed module before anything is planned: too old
ends with "needs auth 1.3.0 or later (installed: 1.2.1): installer modules update auth". Only
modules have it; there is no such key for the installer itself.

**How modules reach each other.** One way only, and the same for every module: a module may use
the modules listed in its own `dependsOn`, as a *consumer*, exactly like an application does.
`ctx.dependency("name")` returns a handle with the dependency's loaded `module`, its `version`
and its own `context`; `handle.request(consumer, section)` builds the request for the
dependency's per-application hooks (`provision`, `backup`, `restore`, `deprovision`, ...), where
`consumer` is the name the resources are held for and `section` is what an application would write
under `modules.<name>` in its `deploy.json` (the dependency checks it with its `parse_config`).
What the dependency returns (its record, the variables it wants passed on) the consumer keeps in
its own state; the dependency's record of a consumer is never shared. A module that was not
declared, is not installed, or is installed in a version outside the declared range raises
`ModuleError`. The `database` module is one such dependency; a module that needs a database for
its own tables asks it exactly as an application would.

**Lifecycle commands.** `installer modules list|info|install|update|remove`. `update` lists what
it interrupts, asks, and puts the old release back if the new one fails. `remove` is refused while
an application or another module uses the module; without `--purge` its data stays, `--purge`
needs the module's name typed and shows what is destroyed, and `--final-backup DIR` saves a last
dump first.
