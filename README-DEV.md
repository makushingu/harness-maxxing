# Development on Windows with Docker

This guide covers the Windows/Docker Desktop development setup and the project-specific steps for contributing. The repository and source files stay on Windows; Docker bind-mounts the code into the containers so edits are picked up while you work. The maintainer's full contribution guide is [CONTRIBUTING.md](CONTRIBUTING.md); read it before opening a pull request.

## Requirements

- Windows 10 or 11 with Docker Desktop installed and running (WSL 2 backend recommended).
- Docker Compose v2 (`docker compose`).
- A local clone of this repository.

## Before you start contributing

- For a bug, open a [bug report](https://github.com/makushingu/harness-maxxing/issues/new?template=bug.yml) with the version, steps to reproduce, expected and actual behavior, and `maxxing doctor` output when available. For a feature or larger change, open a [feature request](https://github.com/makushingu/harness-maxxing/issues/new?template=feature.yml) and wait for a maintainer's approval before coding. Small fixes can go directly to a pull request. Report security issues privately as described in [SECURITY.md](SECURITY.md).
- Fork the repository, then create a branch from `beta`: `feat/<short-name>` for a feature or `fix/<short-name>` for a fix. Keep one topic per branch and pull request; target `beta`, not `main`.
- Read [CLAUDE.md](CLAUDE.md) for development rules and [docs/dev/PLAN.md](docs/dev/PLAN.md) for architecture. For API or UI changes, consult [docs/dev/API.md](docs/dev/API.md), [docs/dev/INTERNALS.md](docs/dev/INTERNALS.md) and [docs/dev/DESIGN.md](docs/dev/DESIGN.md), as applicable. Update contracts/docs before changing code.
- Keep code, comments and documentation in English. UI text must be added in both English and French. Keep examples product-neutral; never include personal data, credentials, private domains or real server paths.
- Add or update tests for each change. Keep tests isolated from real state and services; use the repository's fake Claude, temporary state and API mocks. Unset any `PYTHONPATH` pointing to an installed copy before running the server suite.
- Every change updates both `CHANGELOG.md` (user-facing) and `docs/dev/CHANGES.md` (maintainer-facing), under `Unreleased` when present. Update the relevant `docs/user/` page for a visible change.
- On your first pull request, sign the [CLA](CLA.md) by posting this exact comment, alone: `I have read the CLA Document and I hereby sign the CLA`.

## Start the development environment

Open PowerShell in the repository root and start both services:

```powershell
docker compose up --build
```

Keep this terminal open to see the service logs. Open <http://localhost:5173> in a Windows browser. Vite serves the UI and forwards `/api` and `/ext` requests to the API container. The API is also exposed at <http://localhost:8801>.

The first build installs the locked Python and web dependencies. Compose stores web `node_modules` and development application state in named Docker volumes. Neither is written into the source folders, and the development state is isolated from any other Harness Maxxing installation.

## First-time setup

The one-time setup token is not printed to Docker logs. After both containers are running, open a second PowerShell window in the repository root and generate a link:

```powershell
docker compose exec api uv run --no-sync maxxing setup-link
```

The token is valid for one hour. Open the following address in the Windows browser, replacing `<token>` with the token printed by the command:

```text
http://localhost:5173/setup?token=<token>
```

Use the token from the command output; its printed host or port may differ from the Docker development URL. Do not share the token.

After creating a password, the welcome wizard starts at **Connect Claude**, because Claude Code is the default engine. To use OpenCode, expand **Use another engine**, install OpenCode, add and select a provider key, then switch engines there. The API image includes Node.js and npm for the OpenCode installer. You can also skip connecting Claude and choose an engine later in **Settings → Engine**.

## Hot reload and dependency changes

- Edits under `web/` hot-reload in the browser.
- Edits under `server/maxxing/` restart the API automatically.
- After changing `web/package.json` or `web/package-lock.json`, refresh the web dependency volume:

  ```powershell
  docker compose run --rm web npm ci
  ```

- After changing `server/pyproject.toml`, `server/uv.lock` or `docker/dev-server.Dockerfile`, rebuild the API:

  ```powershell
  docker compose up --build -d api
  ```

- After changing `docker/dev-web.Dockerfile`, rebuild the web service:

  ```powershell
  docker compose up --build -d web
  ```

## Checks required for a pull request

Run the checks for every part you changed. Docker is used here to run the application and web checks; run the Python suite in WSL 2 with Python 3.11 or newer and `uv` installed:

```bash
cd /mnt/c/path/to/harness-maxxing/server
uv sync
uv run pytest
```

For web changes, run the checks in the web container from PowerShell at the repository root:

```powershell
docker compose run --rm web npm run typecheck
docker compose run --rm web npm run build
```

The build writes `web/dist` into the Windows checkout. If your change touches web sources, commit the rebuilt `web/dist` with the sources; otherwise, do not include a rebuilt `web/dist`. The full UI browser check is `scripts/ui-check.sh` (see [CONTRIBUTING.md](CONTRIBUTING.md) for its Chromium requirements).

Follow the contribution guide for changes to `link/` or `android/`, dependency notices, changelog entries and user documentation. Add or update tests for changes. Tests must use fake state and services; never run them against a real install, crontab, Telegram bot, credentials or production service.

Pull requests without the maintainer-approved issue (for features), required tests/docs/changelogs, matching `web/dist`, or a signed CLA on the first contribution will not be merged. A maintainer reviews the PR and may request changes.

## Stop and reset

Stop the foreground stack with `Ctrl+C`, then remove its containers and network:

```powershell
docker compose down
```

This keeps the named volumes, including your development state and installed OpenCode. To deliberately reset all Compose data as well, run:

```powershell
docker compose down --volumes
```

That also deletes the development state, installed OpenCode and cached web dependencies.
