# Changelog

## 0.9.0 (2026-12-06)
- **Full backup and restore** (Настройки → Експорти): one `tar.gz` with the database, the encryption key and
  the invoice PDFs; restoring replaces the data and keeps the previous files in `pre-restore-<time>/`.
  Moves an installation between machines, e.g. from Docker to the Home Assistant app, passwords included.
  The archive is checked first (only known files, no path tricks, a valid Utility Hub database)
- After a restore the HA app re-announces itself, so the integration gets the restored API token

## 0.8.3 (2026-12-06)
- HA app: the integrations and exports pages work under ingress; the API addresses shown for Grafana / Home
  Assistant are the app's internal address, not the ingress URL

## 0.8.2 (2026-12-06)
- HA app: static files load under ingress (the request path now includes the prefix, as ASGI expects)
- HA app: pages under ingress are not mistaken for the API: auth checks use the path without the prefix
  (the app always has an API token for the integration)

## 0.8.1 (2026-12-06)
- HA app: links and redirects under ingress now carry the prefix (0.8.0 checked the peer address, which
  `--proxy-headers` replaces with the browser's, so the prefix was never applied)

## 0.8.0 (2026-12-06)
- **Home Assistant app**: add `https://github.com/ksabev/utility-hub` as an app repository. Opens from the
  sidebar through ingress (behind Home Assistant's login, no open port), data in Home Assistant's backups,
  and announces itself so the integration is discovered with the address and API token filled in
- Ingress support: every internal link and redirect carries the ingress prefix; `X-Ingress-Path` is
  trusted only from the Supervisor's proxy and only when running as the app (`UH_INGRESS=1`)
- The container starts as root only to take ownership of the data dir, then runs as `hub` (uid 1000)

## 0.7.1 (2026-12-06)
- Container image on GHCR (`ghcr.io/ksabev/utility-hub`, amd64 + arm64), built by CI on every push to
  main (`edge`) and tag (`0.7.1`, `0.7`); GitHub Releases created from tags with these notes
- The image includes `scripts/` (demo data: `python -m scripts.demo_data`)

## 0.7.0 (2026-12-06)
- **Secrets at rest: AES-256-GCM** (was Fernet, AES-128-CBC + HMAC). Every stored value names its
  algorithm (`enc:<alg>:…`), `CRYPTO_ALG` picks the one used for new values (`aes256gcm`, default, or
  `chacha20poly1305`) and stored values are re-sealed on startup. Old Fernet values are read and migrated
  automatically; the key file stays the same
- README in Bulgarian and English, screenshots from demo data; `scripts/demo_data.py`
- Logger names `utility_hub.*`

## 0.6.0 (2026-12-05)
- **API token** for `/api/*` (Settings → Integrations): Bearer auth, stored encrypted; empty = API open
- `/api/ha` v2 for the [Home Assistant integration](https://github.com/ksabev/ha-utility-hub):
  current prices, meters with stable ids, active self-reading windows

## 0.5.0 (2026-12-05)
- One tab per utility instead of the single analytics page: **Ток**, **Газ**, **Вода** (`/electricity`, `/gas`,
  `/water`; `/analytics` redirects). Tabs appear only for utilities that have meters
- Each tab opens with **current prices** incl. VAT: electricity day / night tariff (energy + network) and the
  12-month real average; gas €/MWh; water €/m³ (`exports.current_prices()`, the source for the HA entities)
- New charts: kWh per meter on the electricity tab, gas MWh and calorific value, water meter reading;
  self-reading history table on the water tab
- Navigation: Табло · Ток · Газ · Вода · Фактури · Настройки. Providers, exports and run history moved
  under Настройки

## 0.4.0 (2026-12-05)
- **Софийска вода** provider: invoices + PDFs for every place of consumption (36 months), m³, tariff per
  service (supply / sewer / treatment), reading type (estimated vs. real), BGN invoices converted
- **Self-reading windows**: providers report them, ntfy push when a window opens and the day before it
  closes (portal re-checked first, quiet if a reading is on record), "Подай" / "Подадох" buttons,
  dashboard banner with "Подаден"
- Water across the app: dashboard KPI + chart, bills chart, overview, analytics section (estimated vs.
  real readings, tariff vs. €/m³), `/api/water`, CSV export, InfluxDB, `/api/ha`
- ntfy: plain-word tags instead of emoji shortcodes (rendered as broken glyphs on small screens),
  titles "Сметки: …"
- Tests (pytest) for the water parsers and the reminder logic

## 0.3.1 (2026-12-05)
- Image/container `utility-hub`, DB file `utility-hub.db`
- Removed the legacy cron scripts and the one-off legacy config importer
- README

## 0.3.0 (2026-10-23)
- Overgas invoice PDFs parsed: gas/distribution/supply prices (€/MWh), grid fees, VAT; gas section in analytics

## 0.2.0 (2026-10-23)
- Electrohold invoice PDFs downloaded and parsed into tariff breakdown
- Analytics and invoices pages; gas shown in MWh

## 0.1.0 (2026-10-22)
- Rewrite of the old Electrohold/Overgas → Google Sheets cron script as a standalone FastAPI + SQLite app with UI
