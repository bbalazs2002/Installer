# Installer

An interactive tool, started by hand on the server, that downloads a **versioned release of a
private GitHub repository** and **installs or updates** it as a Docker container. The build
happens on GitHub; only the few files needed to run the application reach the server (no source
code, no build). The installer itself is a single file (`installer.pyz`) that uses only the Python
standard library and tools the server already has (`whiptail`, `openssl`, `docker`).

## What it does

- **Install and update** from a chosen release: download, SHA-256 verification, review of the
  compose file changes, loading the Docker image, start, health check, and only after success
  the switch to the new release (the `current` link).
- **Downgrade** to an older version, with a check of the database migrations and a warning.
- **On failure, recovery only with confirmation** (it never rolls back on its own).
- **Available updates** list (also checked when the menu opens).
- **A `.env.production` wizard**, secret generation, an encrypted **vault**, secret rotation.
- **Modules.** The installer itself (the *core*) is small; what an application can ask for
  beyond Docker comes as **modules** that the core downloads, verifies, installs, updates and
  removes by itself (`installer modules ...`). You install only the core by hand. The first
  module is **`database`**: a shared Postgres (creation with SCRAM, a backup before every update,
  restore, the container itself with its localhost access and a restricted login for outside
  tools), see [Modules](#modules) and [The database module](#the-database-module).
- **Removing** an application (`installer remove`), with an explicit choice about its data, a
  plan on the screen and the name typed, see [Removing](#removing-an-application-or-a-module).
- **Data volumes** (bind directories below the application's own folder, which may be links or
  mount points to another disk): every volume is archived (`.tar.gz`) together with the database
  dump before each update and can be restored. The backups the installer makes before an update
  are marked `.auto` and only the newest two of each series stay (`"backups": {"keep": N}` in
  `deploy.json` changes that; backups a person made are never counted). Backups older than a year
  are deleted too, but the newest of the database and of each volume always stays.
  `installer status` shows where each volume's data really is and how much room is left. See
  [Data on another disk](#data-on-another-disk).
- **Self-update** (replacing `installer.pyz` with verification).
- **Scripting:** every operation is also a command (`update --all`, `backup`, `restore`, ...)
  that runs the same code as the menu and stops with exit code 4 instead of asking, see
  [Scripting](#scripting).

What it does not do: update the operating system, change Apache or systemd (it only prints the
suggested configuration), use root privileges (when root is needed it prints the exact command),
install on several machines.

## Requirements on the server

| | |
|---|---|
| System | Ubuntu 22.04, x86_64 |
| Python | `python3` 3.10 or newer (no extra packages) |
| Tools | `whiptail`, `openssl`, `curl`, `jq`, `sha256sum` |
| Docker | Docker Engine and Docker Compose v2 (`docker compose`) |
| User | member of the `docker` group; **no sudo needed**, and the installer refuses to run as root |

## First setup on the server

Step 1 needs root; the installer never runs it for you.

### 1. 🔧 The installer directory (root)

The installer keeps its own files in the directory that contains `installer.pyz` — you choose
where that is (the examples use `/var/Installer`). Create it for the user who will run the
installer:

```bash
sudo mkdir -p /var/Installer && sudo chown "$USER" /var/Installer
```

(If several people share it, use a shared group and mode `2775`.) Every application is installed
into a directory of its own, for example:

```bash
sudo mkdir -p /var/www/<application> && sudo chown "$USER" /var/www/<application>
```

### 2. Create a GitHub token

GitHub → *Settings → Developer settings → Fine-grained personal access tokens*:

- **Repository access:** only the repositories you need: this one (for self-update) and the
  repositories of the projects you install;
- **Permissions:** *Contents: Read*, *Metadata: Read*;
- **Expiration:** at most 90 days.

### 3. Download the installer for the first time

The token reaches `curl` through its configuration on **stdin**, so it never shows up in the
process list. The commands run in a subshell with `set -e`: any failure (wrong token, no release,
checksum mismatch) stops them, and an existing `installer.pyz` stays untouched.

```bash
(
  set -euo pipefail
  cd /var/Installer
  read -rsp 'GitHub token: ' TOKEN; echo
  REPO=bbalazs2002/Installer
  api() { printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" | curl -fsSL -K - "$@"; }

  rm -rf .download && mkdir .download && cd .download
  release=$(api -H 'Accept: application/vnd.github+json' "https://api.github.com/repos/$REPO/releases/latest")
  for name in installer.pyz SHA256SUMS; do
    id=$(printf '%s' "$release" | jq -r --arg n "$name" '.assets[] | select(.name == $n) | .id')
    api -H 'Accept: application/octet-stream' -o "$name" "https://api.github.com/repos/$REPO/releases/assets/$id"
  done

  sha256sum --check SHA256SUMS
  chmod 750 installer.pyz
  mv installer.pyz ../installer.pyz
  cd .. && rm -rf .download
)
```

A successful run prints `installer.pyz: OK`. The token only lives in the subshell's variable.

### 4. Start it and enter the token

```bash
/var/Installer/installer.pyz
```

(Or `python3 /var/Installer/installer.pyz`. For convenience:
`ln -s /var/Installer/installer.pyz ~/bin/installer` — the installer follows the symlink to the real
file, so its own files and the self-update always use the real directory.)

Open *Settings → Set and verify the GitHub token*: the token is entered hidden and saved to
`~/.config/installer/token` (mode 600). The installer checks that it can reach a repository and
warns when the token expires within 14 days.

Then *Install / update*: repository, release, target directory, port, plan, confirmation.

To keep the installer's files somewhere else than next to `installer.pyz`, use `--state-dir
<dir>` or the `INSTALLER_STATE_DIR` environment variable; the token file can be moved with
`--token-file <file>` or `INSTALLER_TOKEN_FILE`.


## Data on another disk

Nothing forces everything onto one drive. Create what you want on another disk **before** the
first installation (or `installer modules install database`), as the user that runs the installer, and the
installer uses it as it is; it never creates what a link points to (a link to a missing directory
is reported):

| What | Where | Typical choice |
|---|---|---|
| Program code | the Docker images, in Docker's storage (`/var/lib/docker`, `data-root` in the Docker settings); `releases/` only holds small files | SSD |
| An application's data | `<application>/shared/data/<hostPath>` (a link or mount point) | HDD for big data |
| Backups of an application | `<application>/backups` (a link or mount point) | HDD |
| The shared database | `<installer directory>/database/data` (a link or mount point; the server's files go in `pgdata` below it) | HDD |
| Database dumps | `<installer directory>/database/dumps` | HDD |

```bash
mkdir -p /mnt/hdd/verteron/blobs && ln -s /mnt/hdd/verteron/blobs /var/www/Verteron/shared/data/blobs
```
(after `mkdir -p /var/www/Verteron/shared/data`). The GitHub token stays in `~/.config/installer`
on purpose. An application that still keeps its data in a named Docker volume (installed before
0.6.0) is moved into `shared/data/<hostPath>` by the update to a release that declares it as a
bind volume; the directory must be empty then.

## Usage

```
Installer — main menu
 Install / update
 Available updates
 Passwords and .env
 Roll back to a previous version
 Backups (database and volumes: back up, restore, delete old)
 Remove an application
 Status
 Services (stop / start optional ones)
 Modules (install, update, remove)
 Logs
 Settings (GitHub token, known repositories)
 Update the installer
 Quit
```

The main menu holds only the core's own operations. *Modules* lists **all modules** (with their
latest versions, to install) and the **installed modules** (information, the module's own menu,
update, remove); the database module's menu (container, restart, viewer password, ...) is
there.

On every screen **Esc** or **Back** goes one step back. In the scrollable text boxes (log, plan,
diff) press **Tab** to jump to the *OK* button, then Enter closes the box.

The operations of the menu are also available as commands, for scripts (see
[Scripting](#scripting)); only the settings (token, known repositories), the log viewer, the
vault and the rotation of passwords stay in the menu. The menu and the commands run the same
operations; the difference is only who answers the questions. There is no `--yes` switch.

| Command | What it does |
|---|---|
| `installer --version` | print the version |
| `installer status [--json]` | the state of the installed applications (prints no secrets) |
| `installer plan <owner/repo> <version> <target>` | print the plan; changes nothing (for an installed application it may run a read-only throw-away container to measure the volumes) |
| `installer updates` | list the available updates |
| `installer update <app>` or `--all` `[--to VERSION] [--json]` | update unattended (strict mode) |
| `installer install <owner/repo> <version\|latest> <target> [--env-file F] [--port N] [--install-modules] [--database-container C] [--database-name N] [--database-user U]` | a new installation (the `--database-*` switches are the database module's) |
| `installer rollback <app> <version> --confirm DOWNGRADE` | go back to an earlier release |
| `installer backup <app> --stop-app\|--live [--json]` | back up the database and the data volumes |
| `installer backups <app> [--json]` | list the backup sets |
| `installer restore <app> <set\|latest> [--db] [--volume NAME]... --confirm-database DB --confirm-app NAME` | restore a backup set |
| `installer cleanup <app> [--delete]` | list (or delete) backups older than a year; the newest of each series stays |
| `installer env list <app> [--json]` | the variables of an application, secrets masked |
| `installer env set <app> NAME --stdin [--restart]` | set one variable, the value read from stdin |
| `installer service <app> <service> stop\|start\|restart\|status [--json]` | control one optional service of a multi-service application; the choice survives updates |
| `installer remove <app> --keep-data\|--delete-data [--final-backup DIR] [--delete-images] [--dry-run] --confirm <app>` | remove an application (see [Removing](#removing-an-application-or-a-module)) |
| `installer modules list [--json]` / `info <name>` | the modules with their latest and installed versions / one module in detail |
| `installer modules install <name> [--version V] [module options]` | download, verify and install a module (and the modules it depends on) |
| `installer modules update <name>\|--all [--yes]` | update a module (lists what it interrupts; the old release is put back on failure) |
| `installer modules remove <name> [--purge] [--final-backup DIR] --confirm <name>` | remove a module (refused while something uses it; its data stays unless `--purge`) |
| `installer database status [--json]` | the state of the shared Postgres container (read-only) |
| `installer database reconfigure [--port N]` | apply the container's definition again (e.g. another localhost port) |
| `installer database start\|restart` / `stop --confirm STOP` | control the container |
| `installer database migrate-data [--confirm MIGRATE]` | move the server's data into `database/data` (dump, stop, copy, start; the old volume stays) |
| `installer database viewer-password [--rotate]` | print (or renew) the password of the outside login |
| `installer auth status [--json]` | the state of the sign-in service (read-only) |
| `installer auth start\|restart` / `stop --confirm STOP` | control the service |
| `installer auth user add\|list\|show\|reset\|disable\|enable\|unlock\|delete` | accounts (`add` prints the invite link; `delete` cannot remove the last administrator; a person can also delete their own account on the profile page) |
| `installer auth invite add\|renew\|revoke\|list CLIENT` | a link (`--email`) a person uses to register for, or accept, an application; nothing is created until it is accepted |
| `installer auth client add\|list\|show\|rotate\|remove` / `access grant\|revoke` | applications that are not installed by the installer; who may use a `listed` one |
| `installer auth backup` / `backups` / `restore SET --confirm installer_auth` | dump and restore the service's database |
| `installer auth config [NAME=VALUE ...]` / `rotate-key --confirm ROTATE` | the settings; the key of the authenticator secrets |
| `installer self-update [--check] [--json]` | update `installer.pyz` itself |

The commands of a module are `installer <module> <command>`; they exist once the module is
installed (`installer <module> --help` lists them). The names of the core's own commands cannot be
used by a module. The old `installer db ...` commands are gone: there is no alias.

A word that is not a command is explained: if it is the name of a module that exists but is not
installed (for example `installer database status` before `modules install database`), the
message says so and prints the command that installs it; a typo (`installer databse`) gets the
closest module or command as a suggestion. The list of modules is read from GitHub only for
such a word; without a token or a connection the message says that it could not be read.

Exit codes: `0` success, `1` failure, `2` cancelled by the user, `3` a prerequisite is missing,
`4` a person has to decide (a command that runs unattended stopped before changing anything).

## Scripting

A command asks nothing. Where the menu would show a question, a command either finds the
answer in its switches or **stops with exit code 4 before anything is changed** and says what
to pass. Nothing is confirmed by default, and `--yes` does not exist. Messages go to stderr,
the result to stdout (`--json` where the table says so), and secrets never appear in either.

**`update` is strict.** It updates only if nothing in the update needs a decision:

- the release must be newer (an older one is a rollback: `installer rollback`);
- the compose file must not gain any line the menu would flag as risky (`privileged`,
  `volumes`, a port not bound to loopback, ...);
- every variable the new release adds must have a default (a required one without a default
  needs a person);
- the pre-checks (free space, ...) must pass; if one fails the update is reported as
  failed (exit 1) and nothing is changed.

An update that needs a person is skipped and reported, and the rest go on (`--all`). Before the new
release is switched in, the database and the volumes are backed up exactly as in the menu; if a
backup fails the update stops (an application that was stopped for the copy is started
again). If the new release does not start, nothing is rolled back: the
failure is left for inspection and the exit code is 1. Restoring is a separate, confirmed
command. The exit code of `update --all` is 1 if any update failed, else 4 if any was skipped,
else 0.

**Confirmations are typed on purpose.** `restore` needs `--confirm-database <db name>` and/or
`--confirm-app <application name>` (the same words the menu asks you to type), `rollback` needs
`--confirm DOWNGRADE`. A missing or wrong word is refused.

**`install`** works for a new directory only (an empty one, or one where you have only prepared
`shared/data/...` links or mount points and `backups`). The values of the application's variables come
from `--env-file` (lines like `NAME='value'`; a name the release does not declare is an error),
the defaults and generated secrets fill the rest (a required value nobody supplied is an
error). The database is created with a generated
password that lives only in `.env.production`: unlike the menu, a command has no vault. It uses
the only running Postgres container (or `--database-container`) and never reuses a database or
role that exists. A module the application needs that is not installed yet is installed only with
`--install-modules`, and only if that needs no decision (for the database module: a Postgres
container is already running, or you installed the module yourself before). A release with data volumes or risky compose lines needs the menu for its first
installation.

**`env set`** reads the value from stdin so that it never shows up in the process list. It
validates it with the release's own rules but does not record a secret in the vault, and the
database password cannot be rotated from a command; use the menu for those.

A nightly update, as the user that runs the installer (needs the GitHub token of that user):

```cron
17 3 * * *  /var/Installer/installer.pyz self-update >> /var/Installer/logs/cron.log 2>&1
37 3 * * *  /var/Installer/installer.pyz update --all --json >> /var/Installer/logs/cron.log 2>&1
```

and a script that reacts to the exit code:

```bash
installer update --all; code=$?
case $code in
  0) ;;                                   # all up to date or updated
  4) echo "an update needs a person: run 'installer' and use the menu" ;;
  *) echo "an update failed (exit $code): see the installer log" ;;
esac
```

Only one run at a time changes anything (a lock in the installer directory); a command that
finds it taken fails at once instead of waiting.

## The database module

The `database` module (`installer modules install database`) gives the applications one shared
Postgres container, which the module **owns**:

- **Definition.** `database/docker-compose.yml`, `compose.env` (the administrator password, 600)
  and `database.json` live in the installer directory. `installer modules install database` writes them (and `installer database reconfigure` applies them again), and
  the container is started from them (restart policy `unless-stopped`, a health check).
- **Taking over a running container.** The container is described from `docker inspect` (image,
  data volume or directory, networks and aliases, `POSTGRES_*` variables, command), a full
  `pg_dumpall` is saved in `database/dumps/`, then the container is stopped, renamed
  `<name>-replaced-<time>` (kept, stopped, so it can be started again; remove it yourself when all
  is well) and recreated with the **same data**. The applications lose their connection for a
  moment. It needs the typed word `RECREATE` (menu, or `modules install database --confirm RECREATE`). If the new container does not start, the old one is started again. With no Postgres
  container at all, a new one is created (data in `database/data`, network `shared-infra`): the
  menu asks for the image (default `postgres:17-alpine`) and whether to download it, a script
  passes `--image postgres:16` and, if the image is not on the server, `--pull-image` (the only
  image the installer ever pulls). `--container NAME` picks which running container to take over
  and `--port N` the localhost port.
- **Where the data lives.** In the installer's folder: `database/data/pgdata` (the server's
  files are one level below the mounted directory, so the `lost+found` of a mounted disk does not
  bother `initdb`). `database/data` may be a link or a mount point you made by hand, so the
  database can sit on a big hard disk. A container taken over from an older setup keeps its old
  volume or directory until you run **`installer database migrate-data`** (menu *Modules* > *Database*): it makes a
  full dump, stops the database, copies the data into `database/data/pgdata` (owners kept), starts
  the container from there and leaves the old volume where it is (remove it yourself). It needs the
  typed word `MIGRATE` (or `--confirm MIGRATE`) and an empty `database/data/pgdata`. The status
  shows where the data is. The Postgres image changes the owner of its files, so the installer's
  user may not be able to look into `database/data/pgdata`; the installer measures and copies it
  through a helper container.
- **Localhost.** The server is published on `127.0.0.1:<port>` only (the first free port from
  15432 up to 15499, or `--port`, which may be any free port from 1024 to 65535). Reaching it from another machine needs an SSH tunnel.
- **The outside login.** Tools outside Docker log in as **`dbviewer`**, never as the
  administrator: `pg_hba.conf` rejects the administrator over the network (`docker exec` through
  the local socket keeps working), and allows `dbviewer` with `scram-sha-256`. `dbviewer` is not a
  superuser, cannot create databases or roles, has at most 5 connections and a time limit per
  statement (`statement_timeout` 60 s, `lock_timeout` 10 s, `idle_in_transaction_session_timeout`
  5 min). It can list databases and tables and run SQL, because it is made a member of the roles
  that own the application databases **and the tables in them** (installing the module and every new
  application database do that); roles with a special attribute (superuser, createdb, ...) are
  never granted. Tables owned by such a role (or by the administrator) are opened for reading and
  changing rows, now and for what that role creates later, but `ALTER TABLE` stays with the owner. Its password is in
  `database/viewer.password`, print it with `installer database viewer-password`. Like `compose.env`
  (the administrator password) and `.env.production`, that file is **plain text** protected only by
  its mode (600): whoever can read the installer's files can read it.
- **Take care.** `dbviewer` can change and delete the data of **every** application, so the
  protection against a wrong `DELETE` is the backup (`installer backup`). Postgres has no
  server-side limit on the number of affected rows.

## The auth module

`installer modules install auth` (it needs the `database` module, installed first if it is
missing) sets up a **central sign-in**: one service where people have an account (e-mail,
password and a code from an authenticator app), and any application that lists `modules.auth` in
its `deploy.json` lets that service sign its users in. The service is a small Node container
(`installer-auth`, image built in CI and loaded from the release, nothing is built on the
server); its database (`installer_auth`) is created by the `database` module.

- **Install.** `installer modules install auth --public-url https://auth.example.com
  [--admin-email E --admin-name N] [--ui-port 2590] [--api-port 2591]`. It prints the link where
  the first administrator sets a password and the authenticator (and gets ten one-time recovery
  codes). The pages listen on `127.0.0.1:2590`: put your Apache (with https) in front of it. The
  API (`127.0.0.1:2591`) is for applications and is reachable inside Docker as `http://auth:2591`;
  do not expose it.
- **Where things are.** `<installer directory>/auth/`: `docker-compose.yml`, `service.env`
  (mode 600: database URL, the key that encrypts the authenticator secrets, the settings),
  `auth.json` (no secrets) and `backups/`. `installer auth config` lists the settings you may
  change (lock limits, session lengths, trusted proxies).
- **People.** There is no self-registration: a maintainer runs `installer auth user add --email
  E --name N` and sends the link. `user reset` gives a new link when somebody lost the password
  or the phone. Five failed logins **lock an account** until a maintainer runs `installer auth
  user unlock E`; an address with too many failures is also blocked for 15 minutes. A browser
  login lasts 14 days of inactivity and 90 days at most; an application that keeps checking its
  session keeps it alive.
- **Applications.** One that is installed with `modules.auth` gets a client and five variables
  (see [the client contract](modules/auth/docs/client-contract.md)); `installer auth client add`
  registers one the installer does not manage (its secret is printed once, or written with
  `--secret-file PATH [--secret-owner USER]` into a file of mode 600; changing the owner needs
  root, otherwise the command says which `sudo chown` to run).
- **Look of an application.** The sign-in and registration pages of an application can wear its
  own style sheet, logo and fonts. The application's release carries them (an archive named in
  `modules.auth.branding.theme` of `deploy.json`, built by the application's own release
  process); the installer applies them on every install and update, so the application is the
  only source and there is no manual command. Needs installer 1.2.0 or later. The pages are English, with a switch to Hungarian; an
  application may make Hungarian its default. `installer auth user add --app <client>` makes an
  invite whose registration pages wear that application's look. The ids and classes, the page
  list and a sample sheet are in [theming](modules/auth/docs/theming.md). An application can also
  sign a person out of the device with `/logout?client_id=…&redirect_uri=…` (see the client
  contract); `installer auth client logout-redirect <client> ADDRESS...` sets the addresses it
  may send people to. A person without access, or who cancels, returns to the application with
  `?error=access_denied`; `POST /api/v1/users/check` tells an application which of its accounts are
  gone. See the client contract.
- **Backups and updates.** `installer auth backup` dumps the database; an update dumps it first.
  `installer auth restore SET --confirm installer_auth` brings a dump back. There is no `rollback`
  command: a failed update puts the old release back on its own.
- **Take care.** The service makes no outgoing connection; the installer prints an optional
  firewall rule to make sure. `dbviewer` (see the database module) can read and change the
  service's tables like any other database, so whoever has that password has the power of an
  administrator of the service.

## What lives where on the server

```
<installer directory>/             the directory that contains installer.pyz
  installer.pyz                    the installer (self-updating); next to it installer.pyz.previous
  repos.json                       known repositories
  installs.json                    the registry of installations (no secrets)
  database/                        the database module: releases/<version>/ and current (its code),
                                   and the shared Postgres container it owns: docker-compose.yml,
                                   compose.env (600), database.json, viewer.password (600), dumps/
                                   (full dumps), data/pgdata/ (the server's data; data/ may be a
                                   link or mount point)
  <module>/releases/<version>/     every other module the same way (module.json, <module>.pyz)
  auth/                            the auth module's own files: docker-compose.yml, service.env (600),
                                   auth.json, backups/ (dumps)
  removing/<app>.json              the marker of an interrupted removal
  vault-export.enc                 the default place of a vault export (menu: you can type another)
  vault/vault.enc                  encrypted vault (600)
  logs/YYYY-MM-DD.log              log (secrets masked)
  tmp/                             temporary downloads (the installer cleans them up)
  .lock                            prevents concurrent runs
~/.config/installer/token           GitHub token (600)

/var/www/<application>/            (the target directory you choose)
  releases/<version>/              the release (compose, deploy.json, .env.production -> ../../shared/...)
  current -> releases/<version>    atomic switch
  shared/.env.production           600  the application's runtime environment (with secrets)
  shared/compose.env               600  compose variables (APP_VERSION, PORT, DB_NETWORK; DATA_DIR, APP_UID, APP_GID when the application has volumes)
  shared/data/<directory>/         bind-mounted application data (never rotated or removed);
                                   may be a link or a mount point to another disk
  backups/                         backups; may be a link or a mount point as well
  backups/<db>-<version>-<time>[.auto].dump          600  database backups
  backups/<volume>-<version>-<time>[.auto].tar.gz    600  data volume backups (same time as the dump)
                                   (.auto: made before an update; only the newest two are kept)
  .install.json                    installation record (no passwords; what each module keeps for the application is under `modules`)
```

## Security principles

- **No way into the server from outside.** GitHub installs nothing: the server only *reads* from
  GitHub, with a read-only token, started by hand.
- **Integrity:** every downloaded file is verified against `SHA256SUMS`. That protects against
  corruption; authenticity comes from the GitHub account. That is why the compose file changes
  are **shown** on every update, risky changed lines (`privileged`, `volumes`, ports not bound
  to loopback, ...) need a separate confirmation (a new installation gets one review of the whole
  file), mounting `docker.sock` or host paths outside the data directory is refused outright (so
  are `secrets:` and `configs:` files outside the application's folder), and `build:` is
  forbidden.
- **Secrets:** the token travels only in the `Authorization` header (the header is dropped on a
  redirect), passwords never appear in command-line arguments or environment variables, and the
  log and the screen replace every known secret with `***`. The vault uses scrypt + AES-256 +
  HMAC (encrypt-then-MAC); the master password is stored nowhere. **If you forget it, the vault
  cannot be recovered.**
- **No root:** the installer never calls `sudo`, and refuses to start as root.
- **Recovery only with confirmation**; a database restore needs the database name typed in, a
  volume restore the application name, and a backup of the current state is always made first.
- **Data is deleted only when you ask for it:** updates, backups and restores never remove a
  volume (no `docker volume rm`, no prune; the release rotation removes only release directories
  and images; the one deletion inside a volume is emptying it during a restore you confirmed).
  Only `installer remove --delete-data` deletes data, after the plan and the typed name, and it
  never deletes a link or a mount point, only what is inside.
- **Modules are verified like the installer:** a module's files are checked against its
  `SHA256SUMS`, its release must match its tag and the contract version, and it runs with the
  installer's own rights, so only install modules from the repository you trust.
- **Volumes:** compose files may mount only directories below the application's data directory
  (`shared/data`), as declared in `deploy.json` (no `docker.sock`, no other host paths, no named
  Docker volumes in new releases).

## Modules

`installer modules list` shows what exists (the releases `<name>-v<version>` of the installer's
repository) and what is installed. `installer modules install database` downloads the module,
checks its sums, its contract version and its dependencies and puts it into
`<installer directory>/database/releases/<version>/` (the `current` link switches only when
everything is in place; a failed first installation leaves nothing behind). An application that
needs a module (`modules` in its `deploy.json`) gets it installed first, after one confirmation.

`installer modules update` shows what the update interrupts, asks, and puts the previous release
back if the new one fails; `installer updates` also lists the modules that have a newer release,
and `installer status` has a *Modules* block. A module cannot be removed while an application or
another module uses it. Without `--purge` its data stays and is taken over when the module is
installed again; `--purge` (the module's name typed, with a warning of what is destroyed, and an
optional `--final-backup DIR`) deletes the data as well.

Writing a module: see the contract in [docs/release-contract.md](docs/release-contract.md#6-modules)
and `modules/database/` as the example (its own `module.json`, `src/installer_<name>/` and tests).

## Removing an application or a module

`installer remove <app>` (menu *Remove an application*) is irreversible, so it is built of
guards:

- **You must choose what happens to the data**: `--keep-data` or `--delete-data` (the menu asks).
  There is no default.
- **The plan comes first**: what is removed (containers and networks, program files, configuration,
  the registry entry, the vault entries when the vault can be unlocked), what the modules do (the
  database module takes a last dump when the data is kept, then drops the application's database
  and role), where the data really is (the real path of links and mount points) and how big it is.
  `--dry-run` shows only this.
- **The name is typed** (`--confirm <app>` in a script; without it the command stops with exit
  code 4 before changing anything).
- **Kept data** (`--keep-data`) stays in `shared/data/...` and `backups/` with the last dump; the
  folder counts as a prepared target, so installing the application again finds the data.
- **Deleted data** (`--delete-data`, optionally `--final-backup DIR`, which archives the database
  and the volumes there first): the *contents* of the data folders are deleted by a helper
  container at each volume's own mount path (files a container created may belong to another
  user). A **link or a mount point is never deleted**, only what is inside; the application's
  folder goes only if it ends up empty and is neither.
- **Interruptions**: the work is done in steps and remembered (`removing/<app>.json` in the
  installer directory); the same command continues it, and the data choice cannot change then.
- `--delete-images` removes the application's Docker images too.

`installer modules remove` has the same spirit: it refuses while the module is in use, keeps the
data unless `--purge`, and asks for the name.

## Making a project installable

Every release of an installable repository must carry exactly the assets defined in the contract
(`deploy.json`, `docker-compose.deploy.yml`, `image.tar.gz`, `migrations.txt`, `SHA256SUMS`). The
details, the fields of `deploy.json` (including releases with several images and services) and
an example are in
[docs/release-contract.md](docs/release-contract.md).

## Development

Running needs only the Python standard library; development needs `ruff` and `mypy`.

```bash
python -m pip install ruff mypy
python -m unittest discover -s core/tests -t core                          # the core's tests
python -m unittest discover -s modules/database/tests -t modules/database  # a module's tests
(cd modules/auth && python -m unittest discover -s tests -t .)             # the auth module's tests
(cd modules/auth/service && npm ci && npm test)                            # its Node service (needs TEST_DATABASE_URL)
ruff check . && ruff format --check . && mypy                              # static checks
python scripts/build_pyz.py                                                # dist/installer.pyz
python scripts/build_module.py database                                    # dist/database/
```

The repository holds the core and the modules side by side: `core/` (the installer: `src/`,
`tests/`), `modules/<name>/` (`module.json`, `src/installer_<name>/`, `tests/`) and `testsupport/`
(the fakes the tests of both share). A module's tests run in a process of their own, and a test
checks that the core never imports a module package.

- The code is split like a small model-view: the operations live in `installer/commands/`
  (one function each, no UI), the menu (`flows_*.py`) and the command line (`cli.py`) only
  collect the answers and show the result. Operations ask questions through
  `installer/channel.py` (dialogs in the menu, a `Policy` built from switches in a script); a
  test keeps the UI out of the operations. The long interactive dialogs (creating the database,
  the `.env` wizard, rotating a password) are injected into them, and a script injects
  non-interactive versions.
- Tests run against a fake GitHub (a local `http.server`), a fake Docker and a fake UI.
- The **real Docker tests** (throw-away `postgres:17-alpine` and `postgres:15-alpine` containers,
  `docker compose config`, throw-away volumes archived and restored through a helper container) and the **real `whiptail` tests** (Linux, pty) are marked separately;
  they are skipped without Docker or with `INSTALLER_SKIP_DOCKER_TESTS=1`. The tests of the copy of a
  volume into a directory need a Linux host (they are skipped on Windows).
- On Windows the Linux-specific parts (`flock`, `whiptail`, atomic link replacement) use fallbacks;
  the full verification runs on Linux (CI: Python 3.10 and 3.12).

## Making a new release

**The core.** 1. Change `__version__` in `core/src/installer/__init__.py`, update `CHANGELOG.md`,
commit. 2. `git tag vX.Y.Z && git push origin vX.Y.Z`. 3. `release.yml` runs the whole CI, checks
that the tag matches the version, builds `installer.pyz` and creates the release with two assets:
`installer.pyz` and `SHA256SUMS`. Tags ending in `-rc.1` and the like are pre-releases; the
self-update does not offer them.

**A module.** 1. Change `version` in `modules/<name>/module.json` (and, for `auth`, in
`service/package.json`, `package-lock.json` and `src/config.js`), commit. 2.
`git tag <name>-vX.Y.Z && git push origin <name>-vX.Y.Z`. 3. `module-release.yml` runs the whole
CI, checks that the tag matches `module.json`, builds the assets (`module.json`, `<name>.pyz`,
`SHA256SUMS`, and the module's built files such as `auth-image.tar.gz`) and creates the release
(never as *Latest*). The core's self-update never takes such a release.

The **major version** of the core and of the database module move together while the contract
between them (`MODULE_API`) is the same: a new major version of either says that something
incompatible changed.

## Upgrading from 0.x

1. `installer self-update` (to 1.0.0 or later).
2. `installer modules install database`. The container, its data and the applications'
   databases are taken over as they are; nothing is recreated.
3. `installer db ...` is now `installer database ...` (and `db setup` is `modules install
   database` the first time and `database reconfigure` afterwards); `--db-*` of `install` is
   `--database-*`.

Installed applications keep working: their `deploy.json` (`schemaVersion` 1 or 2, with the
top-level `database` key) is still read and their `.install.json` is rewritten in the new shape
the next time it is saved. New releases should use `schemaVersion: 3` with `modules.database`.
