# CatLink Autoclean Fallback Worker

**IT-SA reference:** N/A  
**Document version:** 1.0  
**Last updated:** 2026-06-13

## Table of contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Configuration](#configuration)
4. [Integrations](#integrations)
5. [Installation](#installation)
6. [Running locally](#running-locally)
7. [Deployment (systemd)](#deployment-systemd)
8. [Common operations](#common-operations)
9. [Known issues and limitations](#known-issues-and-limitations)

---

## Overview

This worker polls the CatLink cloud API directly and watches for litter box visit logs (`WC` type). If no clean cycle log (`RUN` type) appears after a visit within a configurable timeout, it sends a manual clean command (`start`) to the scooper.

It runs alongside Home Assistant and the CatLink HA integration. It does not replace them. Duplicate polling of the same account is expected and acceptable.

The worker targets the first `SCOOPER` device on the account. No manual device ID configuration is required.

---

## Architecture

The project is a single Python package with three modules:

| Module | Role |
|--------|------|
| `catlink_fallback/config.py` | Loads settings from `.env` |
| `catlink_fallback/api.py` | CatLink API client (login, signing, devices, logs, actions) |
| `catlink_fallback/worker.py` | Poll loop and WC/RUN fallback logic |

Entry point: `python -m catlink_fallback`

### Poll loop

```
startup
  → login
  → find first SCOOPER
  → loop every N seconds:
       fetch today's scooper logs
       track new WC events
       if RUN exists after tracked WC → done
       if timeout reached → check device state → start (or skip)
```

### WC tracking rules

- **Clean slate on start:** The first poll seeds all existing WC log IDs as seen. No action is taken on visits that happened before the worker started.
- **Most recent WC only:** A new WC supersedes any earlier pending WC.
- **RUN cancels fallback:** Any `RUN` log with a timestamp after the tracked WC satisfies the visit. There is no upper time bound on when the RUN must appear.
- **Fire once:** At timeout the worker attempts `start` once (or skips once if the device blocks it), then marks that WC handled. No retries.

### Device state guard

Before calling `start` at timeout, the worker fetches live device detail and skips the trigger if:

- `workStatus` is `01` (running) or `02` (need_reset)
- `deviceErrorList` is non-empty
- `currentError` is set and is not `Normal` or `Normal Operation`

`currentMessage` and `currentErrorMessage` are ignored. On Scooper PRO devices those fields often contain telemetry (e.g. `100% 28℃ 56RH%`), not fault text.

---

## Configuration

Settings come from a `.env` file in the project root. See `.env.example` for a template.

### Required variables

| Variable | Description |
|----------|-------------|
| `CATLINK_PHONE_IAC` | International dialling code (e.g. `351`) |
| `CATLINK_PHONE` | Account phone number |
| `CATLINK_PASSWORD` | CatLink account password (plaintext in `.env`) |
| `CATLINK_API_BASE` | API base URL for your region |

Regional API bases:

| Region | URL |
|--------|-----|
| Global | `https://app.catlinks.cn/api/` |
| Singapore | `https://app-sgp.catlinks.cn/api/` |
| USA | `https://app-usa.catlinks.cn/api/` |
| China | `https://app-china.catlinks.cn/api/` |

Use the same base URL that works for your CatLink mobile app account.

### Optional variables

| Variable | Default | Description |
|----------|---------|-------------|
| `CATLINK_POLL_INTERVAL_SECONDS` | `60` | Seconds between API polls (minimum 10) |
| `CATLINK_FALLBACK_TIMEOUT_MINUTES` | `15` | Minutes after a WC before triggering `start` (minimum 1) |
| `CATLINK_DRY_RUN` | off | Set to `yes` to log actions without calling the start API |

### Security

Credentials live in `.env` only. The file is listed in `.gitignore` and must not be committed. Restrict file permissions on the host:

```bash
chmod 600 ~/Projects/catlink_autoclean_fallbackworker/.env
```

---

## Integrations

### CatLink cloud API

The worker talks to CatLink over HTTPS using the same auth flow as the official app:

| Operation | Endpoint | Method |
|-----------|----------|--------|
| Login | `login/password` | POST |
| Device list | `token/device/union/list/sorted` | GET |
| Device detail | `token/device/info` | GET |
| Scooper logs | `token/device/scooper/stats/log/list` | GET |
| Manual clean | `token/device/actionCmd` (`cmd=01`) | POST |

Requests are signed with MD5 over sorted parameters plus a fixed key. Passwords are RSA-encrypted before login.

Auth session: login once at startup. Re-login automatically when the API returns token expiry (`returnCode` 1002).

### Home Assistant

No direct integration. The worker and the HA CatLink integration may poll the same account independently.

---

## Installation

These steps assume a Linux host with Python 3.10 or later and network access to the CatLink API.

### 1. Clone or copy the project

```bash
mkdir -p ~/Projects
cd ~/Projects
git clone <repo-url> catlink_autoclean_fallbackworker
cd catlink_autoclean_fallbackworker
```

If the repo is already present locally, skip to step 2.

### 2. Create a virtual environment and install dependencies

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

For development and tests:

```bash
.venv/bin/pip install -r requirements_test.txt
```

### 3. Configure credentials

```bash
cp .env.example .env
chmod 600 .env
```

Edit `.env` and set:

- `CATLINK_PHONE_IAC`
- `CATLINK_PHONE`
- `CATLINK_PASSWORD`
- `CATLINK_API_BASE` (match your CatLink app region)

Adjust optional timing settings if needed.

### 4. Test in dry-run mode

Run the worker in the foreground with dry-run enabled. Confirm login succeeds and polls run without calling `start`:

```bash
CATLINK_DRY_RUN=yes .venv/bin/python -m catlink_fallback
```

Expected log lines on startup:

```
Logged in to CatLink API
Monitoring SCOOPER <name> (<id>), poll=60s, fallback=15min, dry_run=True
Initial poll: seeded N existing WC entries (clean slate)
```

Stop with `Ctrl+C`.

### 5. Run unit tests (optional)

```bash
.venv/bin/pytest tests/test_worker.py -v
```

### 6. Install the systemd user service

```bash
mkdir -p ~/.config/systemd/user
cp deploy/catlink-autoclean-fallback.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now catlink-autoclean-fallback.service
```

To keep the service running after logout:

```bash
loginctl enable-linger "$USER"
```

### 7. Go live

Remove `CATLINK_DRY_RUN=yes` from `.env` (or comment it out), then restart:

```bash
systemctl --user restart catlink-autoclean-fallback.service
```

---

## Running locally

From the project root with `.env` configured:

```bash
# foreground, live actions
.venv/bin/python -m catlink_fallback

# foreground, dry-run
CATLINK_DRY_RUN=yes .venv/bin/python -m catlink_fallback
```

Logs go to stdout. When run under systemd, use journalctl (see below).

---

## Deployment (systemd)

The unit file lives at `deploy/catlink-autoclean-fallback.service`. It is a **user** service, not a system service.

| Setting | Value |
|---------|-------|
| Working directory | `~/Projects/catlink_autoclean_fallbackworker` |
| Environment file | `~/Projects/catlink_autoclean_fallbackworker/.env` |
| Exec command | `.venv/bin/python -m catlink_fallback` |
| Restart policy | on-failure, 30 second delay |
| Boot target | `default.target` (starts on user login; use `enable-linger` for boot without login) |

### Service commands

```bash
# status
systemctl --user status catlink-autoclean-fallback.service

# follow logs
journalctl --user -u catlink-autoclean-fallback.service -f

# restart after config change
systemctl --user restart catlink-autoclean-fallback.service

# stop
systemctl --user stop catlink-autoclean-fallback.service

# disable on boot
systemctl --user disable catlink-autoclean-fallback.service
```

If the project path or username differs from `%h/Projects/catlink_autoclean_fallbackworker`, edit the unit file paths before installing.

---

## Common operations

### Change fallback timeout

Edit `CATLINK_FALLBACK_TIMEOUT_MINUTES` in `.env`, then restart the service.

### Change poll interval

Edit `CATLINK_POLL_INTERVAL_SECONDS` in `.env`, then restart the service.

### Test behaviour without triggering a clean

Set `CATLINK_DRY_RUN=yes` in `.env` and restart. The worker logs `DRY RUN: would call start for WC ...` at timeout instead of calling the API.

### Verify the worker is tracking a visit

After a new WC event, logs should show:

```
Tracking WC <id> at <datetime>
```

If a RUN follows:

```
WC <id> satisfied by RUN after visit
```

If the fallback fires:

```
Calling start for WC <id> after fallback timeout
Start action response: returnCode=0
```

If the device blocks the trigger:

```
WC <id> fallback skipped at timeout (<reason>); marking handled
```

### Update code

```bash
cd ~/Projects/catlink_autoclean_fallbackworker
git pull
.venv/bin/pip install -r requirements.txt
systemctl --user restart catlink-autoclean-fallback.service
```

---

## Known issues and limitations

- **SCOOPER only.** The worker auto-selects the first `SCOOPER` on the account. Other device types (C08, LITTER_BOX_599, etc.) are not supported.
- **Single device.** Accounts with multiple scoopers are not handled. Only the first match is monitored.
- **Today's logs only.** Each poll fetches logs for the current calendar date. A WC at 23:55 with a timeout crossing midnight relies on the WC being re-seen or tracked in memory before midnight. In practice the pending WC stays in memory across the date boundary until handled.
- **No retry after skip or start.** Each WC is marked handled after one timeout attempt, whether `start` was sent, skipped, or dry-run logged. A wrongly skipped WC is not retried until the worker restarts and a new visit occurs.
- **Log timestamps are minute precision.** Scooper log entries expose `time` as `HH:MM` without seconds. Timeout comparison uses minute boundaries.
- **Telemetry vs errors.** Earlier versions treated `currentMessage` as an error and could skip triggers on normal telemetry strings. Current logic uses `deviceErrorList` and `currentError` only. The Home Assistant CatLink integration still surfaces `currentMessage` on the error sensor; that behaviour is separate from this worker.
- **Credentials in plaintext.** There is no Key Vault or secret manager integration. Protect `.env` on the host.
