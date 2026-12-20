# WGDashboard

Web dashboard for WireGuard and AmneziaWG. Flask backend, Vue 3 frontends, Apache-2.0, public repo
`WGDashboard/WGDashboard` (formerly `donaldzou/wireguard-dashboard`).

## History
Started 2020, most active 2021 and 2024–2025. v4 introduced the Vue frontend, API, SQLAlchemy (SQLite, PostgreSQL,
MySQL), schedule jobs, share links, client portal, OIDC, webhooks and AmneziaWG. Authors: Donald Zou (main),
DaanSelen (co-maintainer, mostly Docker, CI, releases), many contributors. Releases are git tags; see GitHub releases.

## Branches
- `main`: release branch and default. `development`: integration branch; Dependabot and most PRs target it.
- CodeQL runs only on `main`. Docker images build on `main`, `development`, `*dev` and tags.

## Layout
- `src/dashboard.py`: Flask app, all admin routes, auth in `auth_req`, background threads, config discovery.
- `src/client.py`: client portal blueprint under `/client`.
- `src/modules/`: `WireguardConfiguration` (core: parsing, peers, `wg`/`wg-quick` calls, backups),
  `AmneziaConfiguration`/`AmneziaPeer` (subclasses that **duplicate** much of the base: change both),
  `Peer`, `DashboardConfig` (`wg-dashboard.ini`), `DatabaseConnection`, `PeerJobs`, `PeerShareLinks`,
  `DashboardClients*`, `DashboardOIDC`, `DashboardWebHooks`, `DashboardPlugins`, `Email`.
- `src/static/app` (admin) and `src/static/client` (portal): Vue + Vite, built into `src/static/dist` (not tracked).
- `src/static/locales/`: translations keyed by English text; `locale_manager.py`.
- `src/wgd.sh`: install/start/stop/update. `src/gunicorn.conf.py`: 1 worker, 2 threads, daemon.
- `docker/`: `Dockerfile`, `entrypoint.sh`.

## Data model
The `.conf` file is the source of truth for which peers exist; the database holds their metadata. Per configuration:
`<name>`, `<name>_restrict_access`, `<name>_deleted`, `<name>_transfer`, `<name>_history_endpoint`. Shared:
`ConfigurationsInfo`. Separate databases for jobs and logs. `wg-quick save` rewrites the `.conf`.

## Commands
- Backend: `cd src && ./wgd.sh install|start|stop|debug` (needs Linux with `wg`; Python 3.12+).
- Frontend: `cd src/static/app && npm ci && npm run build` (Node 20.19+ / 22.12+).
- There is no test suite.

## Conventions and traps
- Run subprocesses with argument lists, never `shell=True`.
- Render user-supplied templates only with `RenderSandboxedTemplate`.
- Module state is shared across threads; keep per-request state in `flask.g`.
- The version lives in `DashboardConfig.DashboardVersion` and `static/app/package.json`.
