# Checklist app

A testing checklist with pass/fail verdicts and image evidence.

- Local only: http://127.0.0.1:8090 (not exposed publicly)
- Remote access (normal): Tailscale — open `http://hermes-vps:8090` from any device on the tailnet.
  `tailscale serve --bg --http=8090 http://localhost:8090` proxies the tailnet name to loopback;
  the app itself never leaves loopback.
- Remote access (fallback): `ssh -L 8090:localhost:8090 root@<vps>`, then http://localhost:8090
- Service: `systemctl status|restart checklist-app`
- Data: `/var/lib/checklist/data.db` (SQLite, WAL) + `/var/lib/checklist/uploads/` (image files)

## Files

- `server.py` — stdlib HTTP server, JSON API, serves `static/` and `uploads/`
- `static/` — `index.html`, `app.css`, `app.js` (no build step, no dependencies)
- `checklist` — CLI, installed to `/usr/local/bin/checklist` as a wrapper that runs it as the `checklist` user
- `share.py` — on-demand Cloudflare quick tunnel for read-only, single-list public links
- `backup_db.py` — WAL-safe nightly SQLite backup with integrity check and retention
- `deploy/` — systemd units and the environment file template
- `data.db` — lists, items, attachments (lives outside the code dir; never committed)
- `uploads/` — stored images, named by uuid, served at `/uploads/<file>` (never committed)

## Deployment

The app runs as its own unprivileged system user, separate from the rest of the host:

- user `checklist` (system account, no shell, no login)
- code `/opt/checklist` — root-owned, read-only to the app
- data `/var/lib/checklist` — `data.db`, `uploads/`, `backups/`
- config `/etc/checklist/env`
- unit `checklist-app.service`, bound to `127.0.0.1:8090`

```sh
useradd --system --no-create-home --home-dir /var/lib/checklist \
  --shell /usr/sbin/nologin checklist
install -d -o root -g root -m 0755 /opt/checklist /opt/checklist/static
install -d -o checklist -g checklist -m 0700 /var/lib/checklist
install -d -o checklist -g checklist -m 0750 /var/lib/checklist/uploads
install -d -o checklist -g checklist -m 0700 /var/lib/checklist/backups
install -d -o root -g checklist -m 0750 /etc/checklist
install -m 0640 -g checklist deploy/env.example /etc/checklist/env
install -m 0644 deploy/*.service deploy/*.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now checklist-app.service checklist-backup.timer
```

The unit hardens the process with `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`,
`PrivateDevices`, `NoNewPrivileges`, `RestrictNamespaces`, `RestrictAddressFamilies`,
`MemoryMax` and `UMask=0077`; `/var/lib/checklist` is the only writable path.

Data paths are read from the environment (`CHECKLIST_DB`, `CHECKLIST_UPLOADS`,
`CHECKLIST_BACKUP_DIR`, `CHECKLIST_STATE_DIR`), so the code and the data do not have to
share a directory. `checklist-backup.timer` runs nightly with a 30-day retention and
verifies `integrity_check` on every copy.

The CLI wrapper must drop privileges, otherwise root-owned files appear in the data
directory and the service loses the ability to write them:

```sh
#!/bin/sh
set -a; . /etc/checklist/env; set +a
exec setpriv --reuid=checklist --regid=checklist --init-groups \
  /usr/bin/python3 /opt/checklist/checklist "$@"
```

## Verdicts

Each item has one of three states: `pending`, `pass`, `fail`. The pair of buttons on the
left of a row sets it; clicking the active one again clears it back to pending. A passed
item is struck through and dimmed, a failed one turns red. The progress line counts
`passed/total` and shows the failure count separately, because a red item must not be
buried under a green summary.

Rows never reorder when a verdict is set — position is stable, so a test run keeps its
place. "Clear passed" removes passed items from the current list; failures stay until
you fix or delete them.

## Sections

A list can be split into sections, one per menu area of the app under test
(`Informasi Rekening`, `Transfer`, …). Sections are rows in their own table, per list,
ordered by `position`.

- **Create** — the `+` button next to the section header row in the UI (`Section`), or
  `checklist section-add 6 "Informasi Rekening"`.
- **Add into a section** — the `+` on a section header focuses the add box with the
  `In:` dropdown preset to that section, or pick it from the dropdown yourself, or
  `checklist add 6 "text" --section "Informasi Rekening"` (id or name).
- **Rename** — double-click the section name (Enter saves, Esc cancels), or
  `checklist section-rename 2 "New name"`.
- **Delete** — the trash icon on the header, or `checklist section-rm 2`. Items are kept:
  `items.section_id` is `ON DELETE SET NULL`, so deleting a section never destroys
  evidence, it just drops its rows into the `Unsectioned` bucket at the end.

Section headers show their own `passed/total`, and the header count is separate from the
list progress line above.

## Evidence images

Any item can hold any number of screenshots:

- **From the browser** — the image icon on a row opens a file picker; you can also drag
  images onto a row. Click a thumbnail to open it full size, delete it from the lightbox.
- **From the CLI** — `checklist attach <item-id> file1.png file2.png`. Images uploaded
  this way are tagged `agent` and carry a blue AGENT badge on the thumbnail, so it is
  obvious which evidence came from Hermes and which came from you.

Limits: png, jpg, gif, webp, 12 MB each. Files are served with a one-year immutable cache
header since names are uuid-based and content never changes.

### Why raw-body uploads

The upload endpoint takes the file as the request body with `X-Filename` and `X-Source`
headers instead of multipart/form-data. Python removed `cgi` in 3.13, and hand-rolling a
multipart parser for one file field is not worth it — `fetch(file)` sends the raw bytes
and the server just reads `Content-Length`.

## Renaming

Double-click a tab to rename it in place (Enter saves, Esc cancels). From chat:
`checklist rename-list <id> "New name"`.

## Live updates

The page polls `/api/version` every 2s; when the digest changes it refetches `/api/state`
and re-renders in place — no reload. Any change counts: another tab, the CLI, or Hermes
attaching a screenshot. The poll is skipped while you are typing (add box or inline
edit) and replayed on blur, so an incoming update never eats what you were writing.

## Scope

Checklists only. No LLM, no question thread, no agent calls — the app works with Hermes
stopped. The old `messages` table is dropped on startup.

## CLI

```
checklist lists
checklist items [list]
checklist add Today "text" [--section "Name"]
checklist pass <item-id>
checklist fail <item-id>
checklist reset <item-id>
checklist attach <item-id> shot.png
checklist detach <attachment-id>
checklist new-list "Name"
checklist rename-list <list-id> "New name"
checklist sections [list]
checklist section-add <list> "Name"
checklist section-rename <section-id> "New name"
checklist section-rm <section-id>
checklist rm <item-id>
checklist rm-list "Name"
```

`attach` talks to the running server over HTTP (it needs to write files and rows);
everything else writes SQLite directly.

## API

```
GET    /api/state                     -> {version, lists[{id,name,sections[{id,name}],items[...]}]}
GET    /api/version                   -> {version}
POST   /api/items                     {list_id, text, section_id?}
PATCH  /api/items/<id>                {text?, status?, section_id?}
DELETE /api/items/<id>
POST   /api/items/<id>/attachments    raw image body, X-Filename, X-Source: ui|agent
DELETE /api/attachments/<id>
POST   /api/lists/<id>/sections       {name}             -> {id}
PATCH  /api/sections/<id>             {name}
DELETE /api/sections/<id>                                items kept, section_id -> NULL
POST   /api/lists                     {name}
PATCH  /api/lists/<id>                {name}
DELETE /api/lists/<id>
POST   /api/clear-done                {list_id}          deletes passed items
GET    /uploads/<file>
```

## Tailscale

The tailnet is the access layer: `tailscale serve --http=8090` publishes the app to
`http://hermes-vps:8090` for tailnet members only (MagicDNS short name works).
`tailscale serve status` shows the mapping; `tailscale serve --http=8090 off` removes it.
Serve config lives in tailscaled state, so it survives reboots along with `tailscaled` (enabled).

HTTPS is not available on this tailnet — `tailscale cert` returns
`your Tailscale account does not support getting TLS certs`. Enable "HTTPS Certificates"
under DNS in the admin console first, then `tailscale serve --bg --https=443 http://localhost:8090`
gives a cert-backed URL. Port 80 on the public interface is Caddy's, so `--http=80` cannot be used.

## Caddy

Caddy does not proxy this app: the `/checklist/*` block was removed and Caddy is back to a
plain static file server. The server binds `127.0.0.1` only, so the only way in is an SSH
tunnel. To expose it again deliberately, add a Caddy block or use Tailscale — do not bind
`0.0.0.0`.
