# Changelog

Core releases are `vX.Y.Z`; module releases are `<module>-vX.Y.Z` (see [Modules](#modules)).

## Unreleased

Nothing yet.

## 1.3.0

- **A minimum version of a module.** `modules.<name>.minVersion` in `deploy.json` (for example
  `"1.3.0"`): the core checks it against the installed module and refuses the install or update
  with "installer modules update <name>" when the module is older. The module does not see the
  key. Only modules have it.

## 1.2.1

- **Fewer backups kept.** The backups the installer makes by itself before an update are marked
  `.auto` (`<db>-<version>-<time>.auto.dump`), and only the newest N of each series stay:
  `backups.keep` in `deploy.json`, default 2. Backups a person made, the ones made before a
  restore, the last copy at removal and all made before this version are never counted or
  deleted by this rule. The one-year rule stays.

## 1.2.0

- **Release files for modules.** A module can name release files of an application that it needs
  (`asset_names` of its parsed `modules.<name>` section). The core downloads and verifies them
  after the plan is confirmed, keeps them in `releases/<version>/modules/<module>/` and passes
  them in `AppRequest.assets`. Limits: 8 files per module, 32 MiB each.
- **New hook `Module.apply_release(request)`**: runs for the modules an application already uses
  on every update, reinstall and rollback; an error stops the update or rollback before anything
  is switched.
- **`MODULE_API` is 2**; modules written for 1 still work (`SUPPORTED_APIS = (1, 2)`). An older
  core refuses a module of API 2 with "update the installer first".

## 1.1.0

Additions to the module contract, for modules that keep a service of their own and depend on
other modules. They are additive: `MODULE_API` stays 1, and modules built for 1.0.0 work as they
did.

- **Modules reach their dependencies** through `ctx.dependency(name)`: the dependency's module,
  version and context, and `handle.request(consumer, section)` to call its per-application hooks
  (`provision`, `backup`, `deprovision`, ...) as a consumer, like an application does. Only what
  the module declared in `dependsOn` is reachable.
- **An update may bring a module the application did not use before.** The module's `precheck`
  and `provision` run for it (its record is saved, its variables written, the plan shows the
  step); the modules the installation already has are untouched. `provision` must be idempotent.
- **`describe` is called** when the plan is made: the lines each module returns appear under the
  plan's module steps (for a new installation, a module used for the first time, and for the
  modules an update backs up), in `installer plan`, the menu and the rollback plan.
- **`ready` is called** before every start of an application that uses the module (installation,
  update, restart, a service start); a module that is not ready stops the start with its reason.
- **`reconfigure` is called** when a person changes a module-owned variable that the module lists
  in `editable_env_names` (`installer env set`, the menu); the module validates and decides what
  is written. Variables of modules that list none stay read-only.

## 1.0.0

**Breaking.** The installer is split into a *core* and downloadable *modules*; the database
support is now the first module. The major version says so, and it moves together with the
`database` module's (also 1.0.0).

- **Modules.** `installer modules list|info|install|update|remove`: modules are released as
  `<name>-v<semver>` (assets `module.json`, `<name>.pyz`, `SHA256SUMS`), downloaded, verified
  and installed by the core into `<installer dir>/<module>/releases/<version>/` (+ `current`).
  The contract (`MODULE_API = 1`, `installer/modulecontract.py`) gives a module lifecycle hooks, its own
  commands (`installer <module> <command>`) and menu, and per-application hooks (provision,
  backup, restore, secrets, deprovision). A module update lists what it interrupts and puts the
  old release back on failure; a module in use cannot be removed; `--purge` is typed and warned.
- **The `database` module** (1.0.0) holds everything database-related that used to be in the
  core. **Commands:** `installer db ...` is `installer database ...` (no alias),
  `db setup` is `modules install database` and then `database reconfigure`, `install --db-*` is
  `--database-*`. A script installs a missing module only with `--install-modules`.
- **`deploy.json` `schemaVersion: 3`:** the `database` key moved to `modules.database`.
  Releases of schemaVersion 1 and 2 (the top-level `database` key) are still read, so installed
  applications keep working. **`.install.json` `schemaVersion: 2`:** `modules: {name: record}`;
  version 1 (the `database` object) is read and rewritten.
- **Removing an application:** `installer remove <app> --keep-data|--delete-data` (menu *Remove an
  application*): the data choice is required, the plan is shown, the name is typed, a link or
  mount point is never deleted (only its contents, by a helper container), an interrupted removal
  continues, and the modules clean up (the database module dumps, then drops the database and
  role). `--final-backup DIR`, `--delete-images`, `--dry-run`.
- `installer status` has a *Modules* block, `installer updates` lists module updates.
- An unknown command (`installer database status` before the module is installed, or a typo)
  says whether a module of that name exists, prints the install command and suggests the closest
  module or command. The interactive install of the database module asks for the image when no
  Postgres container runs.
- The repository is organised as `core/`, `modules/<name>/` and `testsupport/`; releases of the
  core stay `vX.Y.Z`, a module's are `<name>-vX.Y.Z` (`module-release.yml`).
- Upgrade: `installer self-update`, then `installer modules install database` (the existing
  container and databases are taken over, nothing is recreated).
- Documentation brought in line with 0.6.x: the contract describes the single bind form, the
  helper mount at `mountPath` (and the `VOLUME`-below-`mountPath` limit) and the prepared target
  folder; the README has `db migrate-data`, a "Data on another disk" section and the
  `secrets:`/`configs:` rule.
- A dangling link in place of `releases`, `shared` or `backups` is explained instead of failing
  with a Python error.

## 0.6.1

- **`secrets:` and `configs:` files must lie inside the application's folder.** They are mounted
  into the container like a bind mount, but only the `volumes:` of the services were checked, so
  `secrets: x: {file: /etc/shadow}` would have passed. The installation or update now stops
  before anything is changed.
- **A rejected host path comes with the lines to write instead.** The error for a bind mount
  outside `${DATA_DIR}` (or a relative one) prints `${DATA_DIR}/<name>:<container path>` and the
  `deploy.json` entry (`"kind": "bind", "hostPath": "<name>"`); the contract now states that
  host paths are never taken as given.

## 0.6.0

(Never published on its own: its CI run failed, so the first release that contains it is 0.6.1.
The failure showed a real gap, fixed in 0.6.1: a new installation was refused when the operator had
already prepared `shared/data/<name>` links or mount points in the empty target folder, which is
now allowed.)

- **Everything of an application and of the installer lives in a known folder, on any disk.**
  - **No more named Docker volumes in new releases.** They sit in Docker's own storage, outside
    every installation folder. A release declares its data as `kind: bind` volumes below
    `${DATA_DIR}` (`<target>/shared/data/<hostPath>`). `shared/data/<hostPath>` (and `backups/`,
    and the database's `data/`) may be a **symbolic link or mount point you created by hand**, to
    put big data on another disk; the installer follows it, never creates what a link points to
    (a dangling link is explained), and `installer status` shows where the data really is and how
    much room is left.
  - **Updating an installed application that still has a named volume** copies the volume's data
    into the new bind directory (one time, the application stopped meanwhile, owners set to the
    installer's user, entry count checked). The old volume is never removed; the installer prints
    the command. Installed applications keep working (backups too) until their next update.
  - **The shared database keeps its data in `database/data/pgdata`** (inside the installer's
    folder) instead of the Docker volume `installer-db-data`; `database/data` may be a link or a
    mount point. An existing setup is moved with the new `installer db migrate-data` (menu
    *Database*): dump, stop, copy, start from the new place; the old volume stays. `installer db
    status` shows where the data is.
  - **The vault export** is offered in the installer's folder (`vault-export.enc`) instead of the
    home directory.
  - **Breaking for release authors:** a release with a named volume is refused; see
    `docs/release-contract.md`.

## 0.5.5

- **Volume backup works with images that declare `VOLUME` at the mount path.** The helper
  container mounted every volume at a fixed `/data`; an image with `VOLUME /data/blobs` made
  Docker create a mount point inside that read-only mount ("read-only file system"), so the
  backup, the size measurement and the restore failed (and an update stopped at the backup). The
  helper now mounts the volume at its own `mountPath` from `deploy.json`, quoted for the shell;
  the archive format is unchanged, so every old backup can still be restored. If the image
  declares a `VOLUME` *below* the `mountPath`, the error now says what to do (give that path its
  own volume).

## 0.5.4

- **`dbviewer` can read the tables of every owner.** "permission denied for table ..." appeared
  where the tables belong to another role than the database (a database restored by the
  administrator, an older application with its own role). `installer db setup` now looks at the
  owners of the tables, views, sequences and schemas in every database: a plain role makes the
  viewer a member (so `ALTER` and `DROP` work too); for a role with a special attribute
  (superuser, createdb, ...) the viewer gets the data rights on its schemas, now and for new
  objects, without ever being able to become that role.

## 0.5.3

- **`installer db setup` no longer fails its own login test.** The test logged in as `dbviewer`
  to the database `postgres` *before* the `CONNECT` grants were given, so a server where that
  database is closed to the public stopped with "User does not have CONNECT privilege". The grants
  come first now, and the test uses the `postgres` database or, if the viewer may not enter it,
  any database it may enter.

## 0.5.2

- **`dbviewer` can connect to every database.** A database whose `CONNECT` privilege was revoked
  from everybody, or that belongs to the administrator, answered "User does not have CONNECT
  privilege". `installer db setup` now grants `CONNECT` on every database the viewer cannot reach
  yet (only the catalog is visible there, the data stays with the owner), and every new
  application database gets it too.

## 0.5.1

- **The 0.1.x compatibility is gone.** Releases no longer carry `telepito.pyz`, the program does
  not answer as `telepito` or rename itself any more, the `TELEPITO_STATE_DIR` and
  `TELEPITO_TOKEN_FILE` variables and the token location `~/.config/telepito/token` are no longer
  read. An installation that is still on 0.1.x has to be updated by replacing `installer.pyz`
  by hand (download it from the 0.2.0 or any later release). Vaults written by 0.1.x still open.

## 0.5.0

- **The installer owns the shared Postgres container** (`installer db ...`, menu *Database*):
  `status` (state, version, port, databases with sizes, connections, the outside login), `setup`,
  `start`, `restart`, `stop`, `viewer-password`. A container that already runs is taken over by
  recreating it with the same data, after a full `pg_dumpall` and a typed `RECREATE`; the old
  container is kept, stopped, and started again if the new one fails.
- **Localhost access.** The server is published on `127.0.0.1:<port>` (first free port from 15432 to 15499; `--port` accepts any free port from 1024).
- **A restricted login, `dbviewer`**, for tools outside Docker: it lists databases and tables and
  runs SQL on the application databases (it is a member of their owner roles), cannot create
  databases or roles, has a connection limit and statement/lock/idle timeouts. The administrator
  is refused over the network by `pg_hba.conf`.
- The Docker layer gained container operations (stop, start, rename, remove, pull) and a richer
  `inspect` (mounts, published ports, command, state, health).

## 0.4.0

- **Releases with several services and images** (`deploy.json` `schemaVersion: 2`): `images[]`
  (one `*.tar.gz` asset each), `mainService` and `services.<name>` (`health`, `timeoutSeconds`,
  `optional`). Version 1 releases work unchanged; an older installer rejects version 2.
- **No image is ever downloaded.** Every image a compose service runs must be one the release
  ships; anything else (an image from a registry, a service without an image, another version) is
  a blocker, and the containers start with `--pull never`. This also applies to version 1.
- **Per-service health.** After the main service is healthy the installer waits for the other
  services that have a healthcheck; a required one failing fails the start, an `optional` one is
  a warning. `status` (and `--json`) lists the services.
- **Optional services can be controlled**: `installer service <app> <service>
  stop|start|restart|status`, and a *Services* menu with CPU and memory. The main and required
  services are refused. A stopped service stays stopped through updates, restarts and backups.
- **Compose review in two tiers.** `!!` (risky) still needs a confirmation; the new `!` notice
  (`mem_limit`, `memswap_limit`, `mem_reservation`, `cpus`, `pids_limit`) is shown but never asked
  about and never stops an unattended update. `security_opt: [no-new-privileges:true]` (one-line
  form) is no longer flagged.
- Volume backups run with the image of the service that mounts the volume.

## 0.3.0

- **Every operation is available as a command**, for scripts such as an automatic updater:
  `update` (one application or `--all`), `install`, `rollback`, `backup`, `backups`, `restore`,
  `cleanup`, `env list|set`, `self-update`, next to the existing `status`, `plan` and
  `updates`. See "Scripting" in the README.
- The menu and the commands run the **same functions** (`installer/commands/`). The operations
  no longer use the terminal interface: they notify and ask through `installer/channel.py`,
  which the menu answers with dialogs and a script with a policy built from its switches.
- **Strict unattended mode.** A command never asks; whatever it cannot decide it refuses with the
  new **exit code 4** *before changing anything*: risky compose lines, a new variable without a
  default, an older release, an existing database, a restore without the typed confirmation
  (`--confirm-database`, `--confirm-app`, `--confirm DOWNGRADE`). There is no `--yes`.
- `install` from a script: values from `--env-file`, a generated database password (only in
  `.env.production`), no reuse of existing databases or roles.
- The menu's sequence of questions is unchanged.

## 0.2.0

- **Everything is called `installer` now**: the file (`installer.pyz`), the command, the
  `--version` output (`installer <version>`), the environment variables (`INSTALLER_STATE_DIR`,
  `INSTALLER_TOKEN_FILE`; the `TELEPITO_*` names still work), the vault file header and the
  internal names. The self-update downloads the asset `installer.pyz`.
- **Upgrading from 0.1.x keeps working.** Each release also carries the identical archive as
  `telepito.pyz`, which a 0.1.x updater needs; run from a file with that name the program reports
  itself as `telepito <version>`, as those updaters require. On its first interactive start such
  a file renames itself to `installer.pyz` and leaves a `telepito.pyz` symlink behind.
- Vaults written by 0.1.x (header `TELEPITO-VAULT`) still open and are rewritten with the new
  header on the next save.
- **Data volumes.** `deploy.json` may declare `volumes` (named volumes, or bind mounts below
  `${DATA_DIR}`). The compose file is checked through `docker compose config --format json`:
  undeclared mounts, `docker.sock`, other host paths, `external` or renamed volumes stop the
  installation before anything is changed, and a new installation shows the volumes and the
  risky settings and asks once.
- **Volume backups.** Before every update, downgrade or reinstall each volume with
  `backup: true` is archived as `<volume>-<version>-<time>.tar.gz` (mode 600, read back to
  verify) together with the database dump, which now share one time stamp. The application is
  stopped while the volumes are copied and started again if the operation is cancelled. The
  plan, the free-space check and the status screen know about the volumes.
- **Restore and recovery.** The menu entry *Database* became *Backups*: back up now, restore any
  part of any backup set (database and/or volumes, a safety copy is made first and the
  application name must be typed), delete old backups. When a new release does not start, the
  recovery menu can restore the volumes together with the database.
- **Retention changed:** backups older than a year are still deleted, but the newest backup of
  the database and of each volume is always kept, however old (also for applications that only
  have a database).
- `proxy.snippet` may use `{basePath}`, replaced by the installation's `BASE_PATH`.
- The compose review no longer flags `user: "${APP_UID}:${APP_GID}"`.

## 0.1.1

- The whole program is in English: the interface, messages, documentation and README.
- The Python package was renamed from `telepito` to `installer`. The program name (`telepito`),
  the `telepito.pyz` asset and the `telepito <version>` output of `--version` are unchanged, so
  installers deployed earlier can still update themselves.
- **The installer directory is no longer fixed.** By default the installer keeps its files
  (`installs.json`, `repos.json`, `vault/`, `logs/`, `tmp/`) in the directory that contains
  `telepito.pyz`; `--state-dir` and `TELEPITO_STATE_DIR` still override it.
- The GitHub token now lives in `~/.config/installer/token`. A token left by 0.1.0 in
  `~/.config/telepito/token` is still read if the new file does not exist.
- Downgrade confirmation word: `DOWNGRADE`.

## 0.1.0

The first release.

- Install, update, downgrade and recover from GitHub releases as Docker containers, with SHA-256
  verification, a review of compose file changes and a health check.
- A `whiptail` menu; read-only commands: `status`, `plan`, `updates`.
- An interactive `.env.production` wizard, an encrypted vault (scrypt, AES-256, HMAC) and secret
  rotation.
- Postgres: create the database and user (SCRAM-SHA-256), a backup before every update, restore,
  and deletion of backups older than a year.
- Self-update by replacing `telepito.pyz`.

## Modules

- **`database`**: see 1.0.0 below (released with the core's modularization).
- **`auth` 1.4.1**: the service has a logo (`/static/logo.svg`): it is the tab icon of every page
  and shows above the title on the pages that carry no application's look.
- **`auth` 1.4.0**: deleting an account. A person can delete their own account on the profile page
  (they type their e-mail address and confirm with the password and a code); the menu has
  *Delete an account* for the maintainer (the address is typed there as well; `installer auth user
  delete` stays). Both remove the devices, the links and the sessions, keep only the id for the
  applications (`users/check` answers `deleted`), and refuse to delete the last administrator.
  **Fixed:** the profile's confirmation field took only recovery codes; a code from the
  authenticator app is accepted again (password, e-mail, recovery codes).
- **`auth` 1.3.2**: `installer auth invite add` (and the menu entry) for an address that already has
  an account waited until the command timed out; it answers now. The maintainer tool works on a
  single database connection, and a check inside the invitation used another one. The tests now run
  on one connection as well.
- **`auth` 1.3.1**: profile page fixes: the buttons under *Signed-in devices* no longer show a stray
  class name and sit apart, changing the password asks for it twice, and *Set up a new phone* is now
  *Change phone*.
- **`auth` 1.3.0** (`api: 2`, migration `003`; `minVersion` needs installer 1.3.0): **invitations**:
  `installer auth invite add|list|renew|revoke <client> --email ADDRESS` makes a link a maintainer
  sends by hand; a new person registers on it, a person with an account signs in and accepts.
  Nothing exists or is granted until then; for a `listed` application accepting grants the access
  (`user add --app` does as well). *Cancel* and *no access* return to the application with
  `?error=access_denied&state=…`; the *No access* page wears the application's look and offers
  *Use another account*. `POST /api/v1/users/check` tells an application which accounts are gone.
  `branding.homepage` defaults to the application's address and the profile links back.
  `user.emailVerified` is in the answers (no mail is sent). An SVG logo may carry its own inline
  style.
- **`auth` 1.2.1** (installer 1.2.1 or later for the new rules): the dump made before an update is
  marked automatic and only the newest two stay (`installer auth backup` dumps are never
  deleted); an update removes the images of earlier releases.
- **`auth` 1.2.0** (needs installer 1.2.0, `api: 2`): the look of an application comes from its
  release: `modules.auth.branding.theme` names a `.tar.gz` with the style sheet, logo and fonts,
  read in memory and applied on every install and update; the client is registered again (its
  secret stays), which also gives older applications their sign-out address. Without `theme` the
  pages are default. **Removed:** `installer auth client brand` (from 1.1.0).
- **`auth` 1.1.0**: a look of its own for an application's sign-in and registration pages
  (documented ids and classes, [theming](modules/auth/docs/theming.md); the same strict content
  policy, so no script and nothing from elsewhere), invites that belong to an application
  (`user add|reset --app`), and sign-out from an application (`/logout?client_id=…&redirect_uri=…`
  signs the person out of this device, every application on it, and redirects to a registered
  address: `logoutPath`, `client add --logout-redirect`, `client logout-redirect`). New migration
  `002_brand.sql`.
- **`auth` 1.0.1**: fixes a 403 on every form (`Referrer-Policy: no-referrer` made browsers send
  `Origin: null`). The pages are English with a Hungarian switch; the setup asks for the password
  first and shows the QR code only after the server accepted it; the authenticator profile is
  named after the domain (`TOTP_ISSUER` overrides it).
- **`auth` 1.0.0**: a central sign-in service (a Node container): accounts with a password and an
  authenticator app, a sign-in for every application that asks (`modules.auth`), the
  `installer auth ...` commands and a menu. Module releases may carry a built asset
  (`scripts/build_module.py` runs a module's `build_assets.py`; the image is `auth-image.tar.gz`).

