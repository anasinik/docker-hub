# Deployment

How to run the whole system with Docker Compose on one machine: the app, the
database, the cache, the container registry, log analytics and the reverse
proxy. For development without Docker, see the [README](../README.md#local-development).

## What runs

All services are in [docker-compose.yml](../docker-compose.yml):

| Service | Image | Purpose | Reachable from the host |
| --- | --- | --- | --- |
| `nginx` | `nginx:alpine` | Reverse proxy, TLS, static files | `https://localhost`, `https://registry.example.com` (ports 80, 443) |
| `django` | `dockerhub-app` (built from the [Dockerfile](../Dockerfile)) | The web app (Gunicorn) | Only through NGINX |
| `ship_logs` | `dockerhub-app` | Sends the app's logs to Elasticsearch every `LOG_SHIP_INTERVAL` seconds | No |
| `db` | `postgres:16-alpine` | Database | No |
| `redis` | `redis:7-alpine` | Cache | No |
| `elasticsearch` | `elasticsearch:8.15.0` | Log search (Analytics) | `127.0.0.1:9200` |
| `registry` | `registry:2.8.3` | Stores the pushed images | `127.0.0.1:5000` (Docker clients use NGINX) |

```text
                    ┌─────────────── nginx (ports 80, 443) ───────────────┐
browser ──────────► │ https://localhost             →  django:8000        │
docker push/pull ─► │ https://registry.example.com  →  registry:5000      │
                    └─────────────────────────────────────────────────────┘
django    → db (PostgreSQL), redis (cache), registry (tag sync, deleting images)
registry  → django (notification after every push or delete)
ship_logs → elasticsearch (new lines of app.json.log, shared app_logs volume)
```

Docker clients get their registry token from the app at
`https://localhost/registry/token/`, which checks the user's permissions.

Data is kept in named volumes and survives `docker compose down`:

| Volume | Contents |
| --- | --- |
| `pg_data` | Database |
| `registry_data` | Pushed images |
| `es_data` | Indexed logs |
| `app_logs` | `app.log`, `app.json.log` |
| `app_secrets` | Super admin password file |
| `staticfiles` | Static files served by NGINX |

## Requirements

- Docker Engine 24+ with the Compose plugin (`docker compose version`), or
  Docker Desktop on Windows/macOS.
- At least 4 GB of memory for Docker (Docker Desktop: Settings > Resources).
  The stack itself uses ~1.5 GB, Elasticsearch alone ~1.1 GB.
- Ports 80 and 443 free on the host.
- [mkcert](https://github.com/FiloSottile/mkcert) for local HTTPS certificates:
  `winget install FiloSottile.mkcert` (Windows), `brew install mkcert` (macOS),
  `sudo apt install mkcert libnss3-tools` (Debian/Ubuntu).
- Git. Python is not needed on the host; one-off commands run in the app image.

Commands below are for a Linux/macOS shell. Where PowerShell differs, it is
shown separately. In Git Bash, prefix `docker run` commands that mount a
directory with `MSYS_NO_PATHCONV=1` and use `$(pwd -W)` instead of `$PWD`.

## 1. Get the code

```bash
git clone https://github.com/anasinik/docker-hub.git
cd docker-hub
git checkout main        # the latest release, or a release tag such as v1.0
```

This guide applies to releases after v0.2; earlier releases do not run the app
in Docker Compose.

## 2. Create `.env`

Create a file named `.env` in the project directory with these four values. Use
a different random value for each:

```dotenv
DJANGO_SECRET_KEY=<random>
POSTGRES_PASSWORD=<random>
ELASTIC_PASSWORD=<random>
REGISTRY_EVENTS_TOKEN=<random>
```

Generate a random value:

```bash
openssl rand -hex 32
```

```powershell
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b); -join ($b | ForEach-Object { $_.ToString('x2') })
```

Everything else has a working default in `docker-compose.yml`. Optional values:

| Variable | Default | Description |
| --- | --- | --- |
| `SUPER_ADMIN_USERNAME` | `superadmin` | Super admin created on the first start |
| `SUPER_ADMIN_EMAIL` | `superadmin@example.com` | Email of the super admin |
| `APP_IMAGE` | `dockerhub-app` (built locally) | Run a published release instead, see [Published image](#published-image) |
| `LOG_SHIP_INTERVAL` | `5` | Seconds between log shipments to Elasticsearch |
| `REGISTRY_PORT` | `5000` | Host port of the registry (bound to `127.0.0.1`) |

> Do not copy `.env.example` to `.env` for this deployment. Its registry
> values are meant for `runserver` on the host and override the compose
> defaults: `REGISTRY_CLIENT_CLASS` is the mock client (pushed tags are never
> shown), and `REGISTRY_TOKEN_REALM` / `REGISTRY_EVENTS_URL` point to
> `host.docker.internal:8000`, where nothing listens (`docker login` and tag
> sync fail).

`POSTGRES_PASSWORD` and `ELASTIC_PASSWORD` are applied only when their volumes
are created. Changing them later requires deleting the `pg_data` or `es_data`
volume.

## 3. Create the HTTPS certificates

NGINX serves the app at `https://localhost` and the registry at
`https://registry.example.com`. Docker refuses to push to a registry with an
untrusted certificate, so create them with mkcert, whose root certificate is
trusted by the browser and Docker:

```bash
mkcert -install
mkdir -p docker/nginx/certs
mkcert -cert-file docker/nginx/certs/app-cert.pem -key-file docker/nginx/certs/app-key.pem localhost 127.0.0.1 ::1
mkcert -cert-file docker/nginx/certs/registry-cert.pem -key-file docker/nginx/certs/registry-key.pem registry.example.com
```

On Windows and macOS, restart Docker Desktop after `mkcert -install` so Docker
trusts the new root certificate.

Point `registry.example.com` to this machine by adding this line to the hosts
file (`C:\Windows\System32\drivers\etc\hosts` as Administrator on Windows,
`/etc/hosts` on Linux/macOS):

```text
127.0.0.1 registry.example.com
```

## 4. Build the image and create the registry keys

The app signs registry tokens with `docker/registry/auth/token.key`, and the
registry checks them with `token.crt`. The registry does not start without
them. Both are created by a command in the app image:

```bash
docker compose build django
mkdir -p docker/registry/auth
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$PWD/docker/registry/auth:/app/docker/registry/auth" \
  dockerhub-app python manage.py generate_registry_keys
```

```powershell
docker compose build django
mkdir docker/registry/auth
docker run --rm -v "${PWD}/docker/registry/auth:/app/docker/registry/auth" dockerhub-app python manage.py generate_registry_keys
```

**Linux only:** the key is mounted into the container as a file owned by your
user with mode 600, but the app runs as the `app` user (uid 999). Give the key
to that user:

```bash
sudo chown 999:999 docker/registry/auth/token.key
```

The directory is in `.gitignore`. Keep the key private: anyone with it can sign
tokens for every repository.

When running a [published image](#published-image), replace
`docker compose build django` with `docker compose pull django` and
`dockerhub-app` with the value of `APP_IMAGE`.

## 5. Start the system

```bash
docker compose up -d
docker compose ps
```

The first start downloads ~2 GB of images and takes a few minutes. Wait until
`db`, `redis`, `elasticsearch`, `registry` and `django` are `healthy`; `nginx`
and `ship_logs` start after them.

On every start the `django` container applies the database migrations, copies
the static files for NGINX and, on the first start only, creates the super
admin ([docker/app/entrypoint.sh](../docker/app/entrypoint.sh)).

## 6. Sign in as the super admin

The super admin's generated password is written to the file
**`/app/secrets/superadmin_password.txt` in the `django` container** (the
`app_secrets` volume). Read it with:

```bash
docker compose exec django cat /app/secrets/superadmin_password.txt
```

Open https://localhost/accounts/login/ and sign in as `superadmin` with that
password. Until the password is changed, every page redirects to the password
change page and `docker login` is refused. After the change the super admin can
use everything, including registering administrators at
https://localhost/accounts/admins/new/. The file is kept, but its password no
longer works. If it is lost before the first sign-in, set a new password with
`docker compose exec django python manage.py changepassword superadmin`.

## 7. Check the deployment

| Check | Expected |
| --- | --- |
| https://localhost/health/ | `{"status": "ok"}` |
| https://localhost/ | Home page with styles (static files from NGINX) |
| `curl -i https://registry.example.com/v2/` | `401` with `WWW-Authenticate: Bearer realm="https://localhost/registry/token/"` |
| `docker compose logs ship_logs` | `Shipped N log entries.` |

Push an image as a regular user. Sign up at https://localhost/accounts/register/,
create a repository named `alpine`, then:

```bash
docker login registry.example.com
docker pull alpine:3.20
docker tag alpine:3.20 registry.example.com/<username>/alpine:1.0
docker push registry.example.com/<username>/alpine:1.0
```

The tag appears on the repository page a moment after the push: the registry
notifies the app, which syncs the tags (`docker compose logs django` shows
`Tags synced: path=<username>/alpine added=1`).

On Windows, use `curl.exe --ssl-no-revoke` instead of `curl`.

## Published image

The CD workflow publishes every release to Docker Hub as
`sinikana/dockerhub-app:<version>`, and `main` as `latest` (see
[Releases](../README.md#releases)). To run one instead of building, check out
the same release tag (so the compose file matches the image) and add to `.env`:

```dotenv
APP_IMAGE=sinikana/dockerhub-app:<version>
```

Then pull it and continue with the steps above:

```bash
docker compose pull django
```

Do not use `docker compose up --build` or `docker compose build` with
`APP_IMAGE` set: it builds the local code and tags it as the release.

## Operations

| Task | Command |
| --- | --- |
| Status | `docker compose ps` |
| Follow the app's logs | `docker compose logs -f django` |
| Stop (data is kept) | `docker compose down` |
| Start again | `docker compose up -d` |
| Run a management command | `docker compose exec django python manage.py <command>` |
| Resync tags after the app was down during pushes | `docker compose exec django python manage.py sync_registry` |
| Free the disk space of deleted images | `docker compose exec registry bin/registry garbage-collect /etc/docker/registry/config.yml` (when nobody is pushing) |

### Updating

Built locally:

```bash
git pull                      # or: git checkout <new release tag>
docker compose up -d --build
```

Published image: change the tag in `APP_IMAGE`, check out the same release, then:

```bash
docker compose pull django
docker compose up -d
```

Migrations run automatically when the `django` container starts.

### Backups

```bash
# Database
docker compose exec -T db pg_dump -U dockerhub dockerhub > backup.sql
# Restore into an empty database
docker compose exec -T db psql -U dockerhub dockerhub < backup.sql
```

Images are in the `registry_data` volume (`docker volume ls` shows it with the
project name as prefix, e.g. `docker-hub_registry_data`). Also keep `.env`,
`docker/registry/auth/` and `docker/nginx/certs/`: they are not in Git.

### Starting over

```bash
docker compose down -v
```

This deletes all volumes: users, repositories, pushed images, logs and the super
admin password. The next start creates a new super admin with a new password.

## Troubleshooting

| Problem | Cause and fix |
| --- | --- |
| `required variable ... is missing a value: Set ... in .env` | A required value is missing from `.env` (step 2). |
| The registry does not start: `bind source path does not exist: .../token.crt` | The registry keys were not created (step 4). |
| `docker login`: `x509: certificate signed by unknown authority` | Run `mkcert -install` and restart Docker Desktop (step 3). |
| `docker login`: `no such host` | The hosts file entry for `registry.example.com` is missing (step 3). |
| `docker login` returns 401 for the super admin | Change the generated password on the website first (step 6). |
| Pushed tags do not appear in the app | `.env` was copied from `.env.example` (step 2): remove `REGISTRY_CLIENT_CLASS`, `REGISTRY_TOKEN_REALM` and `REGISTRY_EVENTS_URL`, run `docker compose up -d`, then `sync_registry`. |
| `PermissionError` for `/run/secrets/registry_token_key` (Linux) | The `app` user cannot read the key: `sudo chown 999:999 docker/registry/auth/token.key` (step 4). |
| `nginx` fails: `address already in use` | Another program uses port 80 or 443 (e.g. IIS, Apache, another container). Stop it. |
| `elasticsearch` exits with code 137 | Not enough memory for Docker. Give Docker Desktop at least 4 GB. |
| `CSRF verification failed` | The site was opened under another host name than `localhost`. See below. |

## Another host name

The configuration is for `localhost` and `registry.example.com`. To serve the
app under other names, change all of these together:

| Where | What |
| --- | --- |
| [docker/nginx/nginx.conf](../docker/nginx/nginx.conf) | `server_name` of the app and registry servers (also the HTTP redirect server) |
| `docker/nginx/certs/` | Certificates for the new names |
| [docker/registry/config.yml](../docker/registry/config.yml) | `http.host` |
| `.env` | `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS` (e.g. `https://hub.example.com`), `REGISTRY_PUBLIC_HOST`, `REGISTRY_TOKEN_REALM` (e.g. `https://hub.example.com/registry/token/`) |
