# YouTube AutoEncoder

[![CI](https://github.com/sumitake/YouTube-AutoEncoder/actions/workflows/ci.yml/badge.svg)](https://github.com/sumitake/YouTube-AutoEncoder/actions/workflows/ci.yml)
[![CodeQL](https://github.com/sumitake/YouTube-AutoEncoder/actions/workflows/codeql.yml/badge.svg)](https://github.com/sumitake/YouTube-AutoEncoder/actions/workflows/codeql.yml)
[![Secret Scan](https://github.com/sumitake/YouTube-AutoEncoder/actions/workflows/secret-scan.yml/badge.svg)](https://github.com/sumitake/YouTube-AutoEncoder/actions/workflows/secret-scan.yml)
[![License: MPL-2.0](https://img.shields.io/badge/License-MPL--2.0-blue.svg)](LICENSE)

YouTube AutoEncoder is a headless, self-recovering live-stream bridge for unattended RTSP-style cameras and YouTube Live. It is designed for small Linux hosts such as Raspberry Pi systems where a full OBS desktop stack is too heavy, but where the stream still needs to recover from camera power loss, encoder crashes, network interruptions, host reboots, and YouTube broadcast lifecycle edge cases.

The project runs FFmpeg under systemd, optionally reuses OBS profile data for camera and stream-key compatibility, and can manage YouTube Live broadcasts through the YouTube Data API.

## Executive Summary

YouTube AutoEncoder turns a dedicated Linux device into an unattended YouTube streaming encoder. The core service performs three jobs:

- Validate the camera source, stage one description-neutral unlisted broadcast, and require healthy media before lifecycle transitions.
- Push the stream with FFmpeg using low-CPU video copy mode or explicit transcode mode.
- Reconcile one exact cached YouTube broadcast ID, stage it unlisted, and publish it only after live health is confirmed.

The intended outcome is an appliance-like encoder that can be deployed on a Raspberry Pi, left headless, and managed remotely through normal Linux tools. Camera, encoder, service, network, and host failures retain the same nonterminal broadcast and watch URL. A replacement is allowed only after YouTube confirms that the previous event is terminal or missing.

## Current Status

- Project maturity: operational package with unattended lifecycle recovery.
- Primary target: Debian/Raspberry Pi OS with systemd.
- Runtime dependencies: Python 3.11 or newer, FFmpeg, FFprobe.
- The default encoder uses the Python standard library. The optional [Tempest weather overlay](docs/weather.md) also uses Pillow and a TrueType font.
- YouTube integration: OAuth device flow plus YouTube Data API v3 live-streaming endpoints.

## Architecture

See the [system architecture diagram](docs/architecture-and-flows.md#system-architecture) for component boundaries and media/control data flows.

The supervisor owns local process health, polling, backoff, and publication timing. The API helper owns OAuth, remote resource reconciliation, durable lifecycle state, and serialized mutations. YouTube remains authoritative; the local state file is a recovery cache and is revalidated before mutations.

For the detailed reconciliation algorithm, lifecycle states, and test strategy, see the [idempotent lifecycle recovery design](docs/superpowers/specs/2026-07-10-idempotent-youtube-lifecycle-design.md).

### Components

| Component | Path | Responsibility |
| --- | --- | --- |
| Supervisor | `bin/youtube-autoencoder` | Source probing, FFmpeg capability and progress supervision, lifecycle timing, publication gates, and persisted recovery policy. |
| API helper | `bin/youtube-autoencoder-api` | OAuth, reusable stream management, exact broadcast reconciliation, serialized mutations, privacy verification, and explicit completion. |
| Test pattern | `bin/youtube-autoencoder-test-pattern` | FFmpeg-generated moving video and tone for end-to-end YouTube ingest testing. |
| Telemetry collector | `bin/youtube-autoencoder-telemetry` | Optional, quota-bounded `videos.list` sampling into private local files; disabled by default and isolated from recovery. |
| Example config | `config/youtube-autoencoder.env.example` | Service environment variables for source selection, FFmpeg mode, YouTube lifecycle, retry timing, and transcode settings. |
| System service | `systemd/youtube-autoencoder@.service` | System-level service template for a dedicated encoder user. |
| User service | `systemd/user/youtube-autoencoder.service` | User-level service alternative. |
| Telemetry timers | `systemd/youtube-autoencoder-telemetry@.*`, `systemd/user/youtube-autoencoder-telemetry.*` | Alternative system or user one-shot schedules; installation does not enable either timer. |
| Pi runbook | `docs/raspberry-pi.md` | Raspberry Pi deployment notes. |

### Persistent Local State

By default the runtime expects service-owned files under:

```text
~/.config/youtube-autoencoder/
```

Important files:

- `youtube-autoencoder.env`: private service configuration.
- `google-oauth-client.json`: Google OAuth client configuration.
- `youtube-token.json`: OAuth access and refresh token cache.
- `youtube-token.json.lock`: mode-`0600` advisory lock serializing access-token refreshes across the encoder, API helper, authorization flow, and optional telemetry.
- `youtube-live-state.json`: versioned, non-secret lifecycle cache containing exact resource IDs, local create intent, privacy, lifecycle, and retry metadata.
- `youtube-live-state.lock`: serialized mutation lock for create, bind, transition, privacy, and explicit completion operations.
- `supervisor.lock`: process-lifetime lock preventing two encoder supervisors from running concurrently.

When optional telemetry is enabled, private collector state is stored under:

```text
~/.local/state/youtube-autoencoder/telemetry/
```

- `collector-state.json`: write-ahead throttle timestamps for attempted and successful API calls.
- `latest.json`: the most recent validated sample.
- `YYYY-MM-DD.jsonl`: append-only UTC daily samples retained for the configured number of days.
- `telemetry.lock`: nonblocking collector lock preventing overlapping timer runs.

OBS compatibility mode can also read and update:

```text
~/.config/obs-studio/basic/profiles/YouTube_AutoEncoder/service.json
~/.config/obs-studio/basic/scenes/Untitled.json
```

## Process Flow

### Normal Production Loop

1. systemd starts `youtube-autoencoder`.
2. The supervisor acquires its single-instance lock and honors any persisted recovery deadline.
3. The source and ingest URLs are resolved from direct settings or OBS compatibility files.
4. FFprobe checks the RTSP source; unavailable sources use bounded source backoff without a broadcast insert.
5. Before ingest starts, the helper validates the exact cached broadcast ID, checks the reusable stream for ownership conflicts, and reuses or stages exactly one unlisted broadcast.
6. A new event uses a durable schema-v3 create intent, omits the YouTube description field, stores the returned broadcast ID, and verifies binding before the supervisor starts FFmpeg.
7. FFmpeg emits machine-readable progress and pushes to the reusable YouTube stream.
8. One-shot API checks wait for both recent media progress and active YouTube ingest.
9. Before and after each `testing` or `live` transition, the supervisor rechecks FFmpeg progress and YouTube ingest.
10. Two consecutive healthy `live` observations are required before visibility changes to `YTA_YOUTUBE_LIVE_PRIVACY`.
11. The helper verifies the privacy readback, clears retry metadata, and the supervisor stops nonessential API polling.
12. FFmpeg remains supervised until source loss, process failure, service stop, rotation, or host interruption; failures persist a class-specific cooldown and reuse the same broadcast without completing it.

### Optional Telemetry Loop

Telemetry is a separate one-shot path and is disabled by default:

1. Exactly one system or user timer invokes `youtube-autoencoder-telemetry` at five-minute intervals.
2. The collector exits without creating files or calling YouTube unless telemetry is enabled and cached lifecycle state identifies a live broadcast outside lifecycle and telemetry cooldowns.
3. Under a private nonblocking lock, the collector persists `last_attempt_at` before invoking the API helper.
4. The helper performs one read-only `videos.list` request for aggregate live-stream and video statistics.
5. A validated sample is written to `latest.json` and the current UTC daily JSONL file; old daily files are pruned after the configured retention period.

The minimum interval is 300 seconds. With one timer mode active, a continuously eligible stream uses at most 288 `videos.list` quota units per 24 hours. The collector never starts or restarts FFmpeg, changes broadcast lifecycle or privacy, or alters encoder retry state.

### Recovery Behavior

Every recovery path first preserves ownership and retry state. After a passing source probe, the YouTube control plane must reconcile ownership and binding before FFmpeg starts, including for cached public state. Fresh media and active YouTube ingest remain mandatory before `testing`, `live`, or public promotion.

See the [recovery state machine](docs/architecture-and-flows.md#recovery-state-machine) for startup, managed-generation, and durable-cooldown transitions.

| Failure | Expected behavior |
| --- | --- |
| Camera offline before stream start | Source probe fails; no new broadcast is created; source backoff is persisted. |
| Camera loses power during stream | FFmpeg exits; the same broadcast and watch URL remain; source backoff continues until the camera returns. |
| Host reboots | systemd restarts the service, the durable cache is reconciled, and the same nonterminal event resumes. |
| FFmpeg exits or stalls | The child and any in-flight API helper stop; the same event is retained for retry. |
| YouTube ingest does not become active | The single staged unlisted event is retained; no transition or publication occurs. |
| YouTube API rate limit or outage before FFmpeg starts | Startup fails closed, no ingest begins, and the retry class and deadline persist. |
| YouTube API rate limit or outage after validated public ingest is active | The already-running public stream can continue without control-plane mutation. |
| Unowned event is bound to the reusable stream | Reconciliation fails closed before FFmpeg starts, preventing an unintended legacy auto-start. |
| Insert response is lost or ambiguous | The durable `verify_create` intent polls under ambiguous backoff and never issues another insert automatically. |
| Lifecycle state is missing or corrupt | Legacy markers may be read once for migration; otherwise conflicting same-stream or same-title resources block creation until an operator reconciles ownership. |
| Ambiguous or unknown remote state | Reconciliation fails closed and creates nothing until the ambiguity is resolved. |
| OAuth access token expires locally or YouTube rejects the cached token with HTTP 401 | The API helper performs one serialized refresh and replays the exact buffered JSON request once. Concurrent helpers reuse the first successful refresh. |
| OAuth refresh token is missing, invalid, expired, revoked, unreadable, or malformed | API mutation pauses without entering ambiguous backoff. The service waits for the token file to change and resumes automatically after `youtube-autoencoder-api authorize` saves a replacement. If a verified public stream is already running, FFmpeg remains under its local progress watchdog while the control plane is blocked. |
| Previous broadcast is `complete`, `revoked`, or confirmed missing | One new unlisted generation may be staged after the source probe passes. |

Recovery deadlines survive service and host restarts. Exponential backoff uses these class floors and caps:

| Class | Initial floor | Maximum | Typical causes |
| --- | ---: | ---: | --- |
| Source/encoder | 10 seconds | 5 minutes | Camera unavailable, FFmpeg exit, stale media progress, inactive ingest. |
| API | 30 seconds | 15 minutes | Network timeout, transient HTTP failure, unavailable API service. |
| Quota | 15 minutes | 6 hours | `userRequestsExceedRateLimit`, quota errors, HTTP 429. |
| Ambiguous | 5 minutes | 1 hour | Multiple managed candidates, unknown lifecycle, conflicting state. |

OAuth authorization failures are blocked conditions, not retry classes. They do not consume API quota while the token file is unchanged.

Token refresh serialization uses an advisory `fcntl` lock and therefore requires a local filesystem. Every process that can refresh or replace the token must use the same lock path; override `YTA_YOUTUBE_TOKEN_REFRESH_LOCK_FILE` only when the encoder, helper, authorization command, and telemetry share that exact local path.

The project never sets or updates YouTube `liveBroadcast` or `liveStream` descriptions. Normal recovery validates the exact broadcast ID in the private schema-v3 state file. Before a new insert, the helper persists the required title, scheduled start, privacy, creation window, and stream relationship; if the insert outcome is ambiguous, those fields may identify exactly one remote candidate, but they can never authorize another automatic insert. Legacy description markers are read only during one-way migration from schema v2.

### Test Pattern Flow

For visual validation, `youtube-autoencoder-api run-visible-test` starts `youtube-autoencoder-test-pattern`, waits for active ingest, reconciles the managed event, and transitions it live. It leaves the event running unless `--complete` is explicitly supplied.

This verifies the YouTube account, OAuth token, reusable stream, ingest URL, broadcast transitions, FFmpeg output, and visible end-stream quality without requiring the real camera to be online. Use `--complete` for a disposable test so the later production camera run receives a fresh event and title.

## Installation

**Existing host?** Follow the [upgrade and recovery checklist](docs/raspberry-pi.md#upgrade-an-existing-encoder) instead. The following steps provision a new host. Run them once with one installer, a trusted service-owned home and `.config` location, and no pre-existing encoder directory. Keep existing files and investigate unexpected symlinks or ownership before continuing.

Provision the YouTube control plane and the encoder host in this order. The detailed console steps and commands remain in the sections that follow.

See the [provisioning and deployment flow](docs/architecture-and-flows.md#provisioning-and-deployment) for the end-to-end setup sequence.

Install runtime packages:

```bash
sudo apt update
sudo apt install -y ffmpeg python3
```

Install the scripts:

```bash
sudo install -m 0755 bin/youtube-autoencoder /usr/local/bin/youtube-autoencoder
sudo install -m 0755 bin/youtube-autoencoder-api /usr/local/bin/youtube-autoencoder-api
sudo install -m 0755 bin/youtube-autoencoder-test-pattern /usr/local/bin/youtube-autoencoder-test-pattern
sudo install -m 0755 bin/youtube-autoencoder-telemetry /usr/local/bin/youtube-autoencoder-telemetry
```

For a system service, create the dedicated account if it does not already exist:

```bash
id -u encoder >/dev/null 2>&1 || sudo useradd --create-home --user-group --shell /usr/sbin/nologin encoder
```

Create its private configuration and install the system units:

Check that the source files are readable before setup. If the first install stops after creating the private directory, inspect it before retrying. Only an empty directory created by that attempt should be removed with `rmdir`. Preserve any files and investigate unexpected ownership or links. Before installing OAuth credentials, verify that the directory is a real directory owned by the service account with mode `0700`.

```bash
target=/home/encoder/.config/youtube-autoencoder/youtube-autoencoder.env
if sudo -u encoder mkdir -p /home/encoder/.config &&
   sudo -u encoder mkdir -m 0700 /home/encoder/.config/youtube-autoencoder &&
   sudo test ! -e "$target" && sudo test ! -L "$target"; then
  sudo install -m 0600 -o encoder -g encoder config/youtube-autoencoder.env.example "$target"
else
  printf 'Setup stopped. Check permissions and existing paths for %s\n' "$target" >&2
  false
fi
```

Only after the new file is in place, install the units for this mode. Stop on any error.

```bash
sudo install -m 0644 systemd/youtube-autoencoder@.service /etc/systemd/system/youtube-autoencoder@.service
sudo install -m 0644 systemd/youtube-autoencoder-telemetry@.service /etc/systemd/system/youtube-autoencoder-telemetry@.service
sudo install -m 0644 systemd/youtube-autoencoder-telemetry@.timer /etc/systemd/system/youtube-autoencoder-telemetry@.timer
sudo systemctl daemon-reload
```

For a user service instead:

```bash
target=~/.config/youtube-autoencoder/youtube-autoencoder.env
if mkdir -p ~/.config &&
   mkdir -m 0700 ~/.config/youtube-autoencoder &&
   test ! -e "$target" && test ! -L "$target"; then
  install -m 0600 config/youtube-autoencoder.env.example "$target"
else
  printf 'Setup stopped. Check permissions and existing paths for %s\n' "$target" >&2
  false
fi
```

Only after the new file is in place, install the units for this mode. Stop on any error.

```bash
mkdir -p ~/.config/systemd/user
cp systemd/user/youtube-autoencoder.service ~/.config/systemd/user/
cp systemd/user/youtube-autoencoder-telemetry.service ~/.config/systemd/user/
cp systemd/user/youtube-autoencoder-telemetry.timer ~/.config/systemd/user/
systemctl --user daemon-reload
```

The encoder unit is installed but deliberately left disabled until OAuth, source, ingest, and visible-stream validation succeed. Installing the telemetry units does not enable or start either telemetry timer.

For Raspberry Pi specific notes, see `docs/raspberry-pi.md`.

## Configuration Model

The service is configured entirely through environment variables. The most important values are:

| Variable | Purpose |
| --- | --- |
| `YTA_SOURCE_URL` | Direct camera/source URL. Preferred for non-OBS deployments. |
| `YTA_OBS_SERVICE_FILE` | OBS service file containing YouTube ingest server and stream key. |
| `YTA_OBS_SCENE_FILE` | OBS scene file used to discover a VLC/RTSP source when `YTA_SOURCE_URL` is not set. |
| `YTA_OBS_SOURCE_NAME` | Optional OBS VLC source name selector. |
| `YTA_MODE` | `copy` for low CPU video copy, or `transcode` for re-encoding. |
| `YTA_WEATHER_ENABLED` | Add the [local Tempest weather panel](docs/weather.md) in transcode mode. Disabled by default. |
| `YTA_YOUTUBE_LIFECYCLE` | Enable or disable API-managed broadcast lifecycle. |
| `YTA_INSTANCE_ID` | Stable deployment identity stored in private lifecycle state and used to scope legacy migration. |
| `YTA_YOUTUBE_STAGING_PRIVACY` | Visibility for a new event before health confirmation; use `unlisted`. |
| `YTA_YOUTUBE_LIVE_PRIVACY` | Visibility applied after two healthy live observations; use `public` for a public channel stream. |
| `YTA_YOUTUBE_TITLE_PREFIX` | Prefix used for generated broadcast titles. |
| `YTA_YOUTUBE_POLL_INTERVAL_SEC` | Poll interval used only during bounded ingest, transition, and publication gates. |
| `YTA_YOUTUBE_TRANSITION_TIMEOUT_SEC` | Upper bound for a lifecycle transition sequence. |
| `YTA_FFMPEG_PROGRESS_TIMEOUT_SEC` | Maximum time without increasing FFmpeg media output before restart. |
| `YTA_SOURCE_PROBE` | Probe the camera before creating a broadcast. |
| `YTA_RTSP_VIDEO_ONLY` | Request only video from RTSP and RTSPS cameras in both copy and transcode modes. Defaults to `1`. Set to `0` to restore the previous track negotiation. |
| `YTA_MAX_RUNTIME` | Optional forced FFmpeg rotation interval. `0` disables rotation. |
| `YTA_TELEMETRY_ENABLED` | Enable optional local video telemetry. Defaults to `false`. |
| `YTA_TELEMETRY_MIN_INTERVAL_SEC` | Minimum delay between eligible API attempts; values below `300` are clamped to `300`. |
| `YTA_TELEMETRY_RETENTION_DAYS` | Number of UTC daily JSONL files to retain. Defaults to `30`. |
| `YTA_TELEMETRY_API` | API helper path used for the read-only `video-metrics` command. |

Minimal direct source configuration:

```text
YTA_SOURCE_URL=rtsp://camera.example.local/stream1
```

OBS compatibility configuration:

```text
YTA_OBS_SERVICE_FILE=/home/encoder/.config/obs-studio/basic/profiles/Stream/service.json
YTA_OBS_SCENE_FILE=/home/encoder/.config/obs-studio/basic/scenes/Untitled.json
YTA_OBS_SOURCE_NAME=Camera RTSP
```

The OBS service file supplies the reusable YouTube RTMPS server and stream key. It must exist, be writable by the service user, and contain a non-empty `settings.key` before `--create-stream` runs. For a fresh deployment, keep the service disabled and seed a placeholder key:

```json
{
  "settings": {
    "key": "provision-new-stream"
  }
}
```

The placeholder is not a YouTube stream key. `--create-stream` uses it to confirm that no existing stream matches, then replaces it with the new reusable stream key and writes the ingest server before starting the test encoder. A missing file or empty key does not enter the creation path.

## YouTube API and OAuth Provisioning

YouTube AutoEncoder needs OAuth, not just an API key. The service creates and manages `liveBroadcast` and `liveStream` resources, binds them, transitions broadcasts through `testing` and `live`, and updates visibility. Completion is an explicit operator action. These operations must be authorized by the Google account that owns or manages the YouTube channel.

Official references:

- [YouTube Live Streaming API Overview](https://developers.google.com/youtube/v3/live/getting-started)
- [Obtaining authorization credentials](https://developers.google.com/youtube/registering_an_application)
- [OAuth device flow for limited-input devices](https://developers.google.com/youtube/v3/guides/auth/devices)
- [Google Auth Platform audience settings](https://support.google.com/cloud/answer/15549945)
- [Google Auth Platform OAuth clients](https://support.google.com/cloud/answer/15549257)

### 1. Prepare the YouTube Channel

1. Sign in to YouTube Studio with the Google account that owns or manages the channel.
2. Confirm that live streaming is enabled for the channel. New channels, restricted channels, or channels with policy holds may not be able to stream immediately.
3. If the channel is a Brand Account, authorize with a Google account that can manage that Brand Account.

### 2. Create or Select a Google Cloud Project

1. Open the [Google Cloud Console](https://console.cloud.google.com/).
2. Create a new project for the encoder, or select an existing project dedicated to this deployment.
3. Open **APIs & Services > Library**.
4. Enable **YouTube Data API v3** for the project.

The Live Streaming API is exposed through the YouTube Data API v3 for the broadcast and stream operations this project uses.

### 3. Configure Google Auth Platform

Open **Google Auth Platform** for the same project and configure the app before creating the OAuth client.

Audience:

- Use **External** when the Google account authorizing the YouTube channel may be outside your Google Cloud Organization.
- Use **Internal** only when every authorizing account is in the same Google Cloud Organization as the project.
- If you see `org_internal` during authorization, the OAuth app is limited to organization users. Change the audience to External or authorize with an account inside that organization.

Publishing status:

- **Testing** is fine for initial setup. Add the streaming Google account as a test user before authorizing.
- Testing-mode authorizations for non-basic scopes can expire after seven days, including refresh tokens. For unattended deployments, move the app to **In production** and complete any required Google verification.
- In production, users may see an unverified-app warning until Google verifies the app and requested scopes.

Data access / scopes:

- Add `https://www.googleapis.com/auth/youtube`.
- This scope is broad, but it is the scope this project uses to manage YouTube Live broadcasts and streams.
- Avoid adding extra scopes unless the code actually needs them; additional sensitive or restricted scopes can increase verification requirements.

Branding:

- Use an app name that identifies the deployment, such as `YouTube AutoEncoder`.
- Provide a monitored support email.
- Add privacy policy, terms, and authorized domain information if Google requires them for your app state.

### 4. Create the OAuth Client

1. Open **Google Auth Platform > Clients**.
2. Click **Create client**.
3. Choose **TVs and Limited Input devices** where available. This matches the device-code flow used by `youtube-autoencoder-api authorize`.
4. Name the client, for example `YouTube AutoEncoder`.
5. Create the client and download the JSON credentials.

If the console only offers a generic installed-app flow in your environment, use the device or installed/native option intended for command-line or limited-input devices. If authorization later fails with `invalid_client`, create a new client with the explicit **TVs and Limited Input devices** application type.

### 5. Install the OAuth Client JSON

Install the downloaded JSON for the selected service mode. For system mode:

```bash
target=/home/encoder/.config/youtube-autoencoder/google-oauth-client.json
if sudo test ! -e "$target" && sudo test ! -L "$target"; then
  sudo install -m 0600 -o encoder -g encoder google-oauth-client.json "$target"
else
  printf 'Setup stopped. Check permissions and existing paths for %s\n' "$target" >&2
  false
fi
```

For user mode:

```bash
target=~/.config/youtube-autoencoder/google-oauth-client.json
if test ! -e "$target" && test ! -L "$target"; then
  install -m 0600 google-oauth-client.json "$target"
else
  printf 'Setup stopped. Check permissions and existing paths for %s\n' "$target" >&2
  false
fi
```

The file contains OAuth client credentials. Do not commit it, paste it into issue trackers, or store it in a world-readable location.

### 6. Authorize the Encoder

Stop if the installation above reported an existing path or error. Check the account, owner, mode and file type before starting authorization.

For system mode, run the helper as the service account:

```bash
sudo -u encoder -H youtube-autoencoder-api authorize
```

For user mode, run `youtube-autoencoder-api authorize` directly.

The command prints a verification URL and user code. Open the URL on any browser-capable device, enter the code, and approve access with the Google account that owns or manages the target YouTube channel.

After approval, the helper stores a mode-`0600` OAuth token cache under the selected service account:

```text
/home/encoder/.config/youtube-autoencoder/youtube-token.json  # system mode
~/.config/youtube-autoencoder/youtube-token.json              # user mode
```

Keep this file private. It contains the refresh token used for unattended operation.

### 7. Validate the YouTube API Setup

If you already have an OBS-compatible `service.json` with a YouTube stream key:

For system mode, run `sudo -u encoder -H youtube-autoencoder-api status`. For user mode, run `youtube-autoencoder-api status`.

For a fresh setup, create the writable OBS service file with the placeholder `settings.key` shown in the Configuration Model. Then provision the reusable stream through an API-managed visible test after the rest of the encoder config is in place:

```bash
sudo -u encoder -H env YTA_INSTANCE_ID=encoder-hostname youtube-autoencoder-api run-visible-test \
  --duration 900 --privacy unlisted --create-stream --complete
```

For user mode, omit `sudo -u encoder -H env` and place `YTA_INSTANCE_ID=encoder-hostname` before the helper command.

This validates OAuth, reusable-stream provisioning, idempotent broadcast reconciliation, stream binding, ingest detection, transitions to `testing` and `live`, and explicit completion. The normal unattended service never completes on exit.

### 8. Enable the Service

After visible validation succeeds, enable the system service:

```bash
sudo systemctl enable --now youtube-autoencoder@encoder.service
```

For a user service instead:

```bash
systemctl --user enable --now youtube-autoencoder.service
```

### Common Authorization Problems

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `org_internal` | OAuth app audience is Internal and the authorizing account is outside the project's Google Cloud Organization. | Change the app audience to External, or authorize with an account inside the organization. |
| `invalid_client` | OAuth client type does not support the device-code flow. | Create a client for TVs and Limited Input devices, then replace `google-oauth-client.json`. |
| `authorization_pending` | The browser approval has not completed yet. | Finish the device-code flow; the CLI will keep polling until the code expires. |
| `slow_down` | Polling is too frequent. | The helper backs off automatically. |
| `invalid_grant` | The refresh token expired, was revoked, or no longer belongs to the OAuth client. Testing-mode authorizations commonly expire after seven days. | Move the OAuth app to In production for unattended use, rerun `youtube-autoencoder-api authorize`, and select the account that owns or manages the intended channel. The running service detects the saved token and resumes automatically. |
| Token works briefly then expires | App is still in Testing mode. | Add the correct test user for setup, then move the app to In production for unattended use and complete required verification. |
| API calls fail despite valid OAuth | The account does not own/manage the YouTube channel, live streaming is not enabled, or quota/policy blocks the operation. | Reauthorize with the right channel account, enable live streaming, and check project quota and YouTube Studio restrictions. |

## Operations

Check service status:

```bash
systemctl status youtube-autoencoder@encoder.service
```

Follow logs:

```bash
journalctl -u youtube-autoencoder@encoder.service -f
```

Check YouTube stream status:

```bash
youtube-autoencoder-api stream-status
youtube-autoencoder-api state
youtube-autoencoder-api broadcast-status
```

Run a direct test-pattern stream using the configured OBS service file:

```bash
youtube-autoencoder-test-pattern 900
```

Run a disposable visible API-managed test broadcast:

```bash
youtube-autoencoder-api run-visible-test --duration 900 --privacy unlisted --complete
```

Complete the last known broadcast manually:

```bash
youtube-autoencoder-api complete
```

### Optional Video Telemetry

Telemetry is opt-in. First set this in the same private environment file used by the selected service mode:

```text
YTA_TELEMETRY_ENABLED=true
```

Then enable exactly one timer mode. For the system service user `encoder`:

```bash
sudo systemctl enable --now youtube-autoencoder-telemetry@encoder.timer
```

For a user service instead:

```bash
systemctl --user enable --now youtube-autoencoder-telemetry.timer
```

Do not enable both timers. For system mode, inspect timer execution and the service account's private samples with:

```bash
sudo systemctl status youtube-autoencoder-telemetry@encoder.timer
sudo journalctl -u youtube-autoencoder-telemetry@encoder.service
sudo -u encoder python3 -m json.tool /home/encoder/.local/state/youtube-autoencoder/telemetry/latest.json
sudo -u encoder tail /home/encoder/.local/state/youtube-autoencoder/telemetry/"$(date -u +%F)".jsonl
```

For user mode:

```bash
systemctl --user status youtube-autoencoder-telemetry.timer
journalctl --user -u youtube-autoencoder-telemetry.service
python3 -m json.tool ~/.local/state/youtube-autoencoder/telemetry/latest.json
tail ~/.local/state/youtube-autoencoder/telemetry/"$(date -u +%F)".jsonl
```

For system mode, disable the timer before setting `YTA_TELEMETRY_ENABLED=false`:

```bash
sudo systemctl disable --now youtube-autoencoder-telemetry@encoder.timer
```

For user mode:

```bash
systemctl --user disable --now youtube-autoencoder-telemetry.timer
```

Each eligible collection performs one [`videos.list`](https://developers.google.com/youtube/v3/docs/videos/list) call costing one YouTube Data API quota unit. One five-minute timer can therefore consume at most 288 units per 24 hours. This feature adds no separately priced service, package, external storage, or compute dependency. `concurrent_viewers` is nullable because YouTube may omit it when a stream is not actively reporting that value.

## Caveats

- YouTube Live must already be enabled on the channel. New or restricted channels may not be allowed to stream immediately.
- The YouTube Data API flow requires OAuth user consent. A simple API key is not enough for creating, binding, or transitioning live broadcasts.
- Google OAuth app restrictions can block authorization if the app is limited to an organization that does not include the streaming account.
- A source that passes its probe and then fails can leave one unlisted upcoming event. Recovery reuses its exact cached ID; it does not create another generation.
- YouTube API quota, API outages, or account policy restrictions can prevent lifecycle operations even when FFmpeg is healthy.
- Optional telemetry consumes Data API quota independently of lifecycle operations; keep exactly one timer mode active and account for its maximum 288 units per day.
- Telemetry statistics are aggregate snapshots. `concurrent_viewers` and other fields may be `null` when YouTube omits them, and the collector intentionally does not backfill YouTube Analytics or Reporting data.
- Recovery reuses one exact cached nonterminal broadcast ID. A new generation is permitted only after the previous managed event is `complete`, `revoked`, or confirmed missing.
- Releases before schema v3 wrote instance and generation markers into the broadcast description. Current code can read those markers only to migrate ownership; it never writes or clears descriptions.
- Do not delete or reset a `verify_create` state to force progress. When YouTube cannot prove whether an insert succeeded, operator reconciliation is required to avoid creating a duplicate event.
- Total loss of marker-free lifecycle state intentionally fails closed when a recoverable broadcast uses the reusable stream or requested title. Back up the private state file with the host configuration.
- A live broadcast cannot return to a scheduled or testing state. After an event reaches `live`, recovery preserves it until an operator explicitly completes it.
- A public event intentionally remains public during a camera or host outage, so its existing watch page may temporarily show unavailable video while the encoder recovers.
- `YTA_MODE=copy` is lowest CPU, but it only works when the camera video stream is compatible with YouTube ingest expectations. H.265 or unusual camera output usually requires `YTA_MODE=transcode`.
- FFmpeg and FFprobe each use `-allowed_media_types video` when their own RTSP demuxer advertises it. This can prevent freezes caused by synchronizing video with an unused camera audio track. It cannot fix missing video frames or faulty video timestamps.
- Some cameras require additional tracks during setup. If the camera check or encoder starts failing after an upgrade, follow the [upgrade checklist](docs/raspberry-pi.md#upgrade-an-existing-encoder) and set `YTA_RTSP_VIDEO_ONLY=0` in the service environment. Both settings send generated silent AAC audio to YouTube.
- The OBS scene parser is intentionally narrow. It looks for VLC sources and playlist URLs; complex OBS scenes, filters, browser sources, or arbitrary OBS plugins are not reproduced.
- The scripts redact credentials from their own logs, but privileged local users may still see full FFmpeg command-line arguments while a stream is active.
- Copy mode can expose camera timestamp or codec defects. Public promotion remains blocked unless YouTube reports active, healthy, live ingest; inspect health details before selecting a transcode mode.
- Keep at least one non-GUI remote-management path operational before disabling the desktop. Raspberry Pi Connect screen sharing still depends on a graphical session, while SSH or a remote shell remains suitable for headless service management.
- This project does not install or configure firewalling, VPN, remote management, OS hardening, or camera power control.

## Changelog

Only the most recent changelog entry is shown here. See `CHANGELOG.md` for full history.

### Unreleased

- Add an opt-in local Tempest panel with automatic expiration and recovery, and support VAAPI H.264 encoding on compatible Linux hosts.

## Repository Layout

```text
bin/youtube-autoencoder              Production FFmpeg and lifecycle supervisor
bin/youtube-autoencoder-api          YouTube OAuth and Live Streaming API helper
bin/youtube-autoencoder-test-pattern Temporary moving test-pattern stream
bin/youtube-autoencoder-telemetry    Optional private video telemetry collector
bin/yta_weather.py                   Optional weather display and UDP listener
bin/yta_tempest.py                   Tempest observation reader
config/youtube-autoencoder.env.example
systemd/youtube-autoencoder@.service System service template
systemd/youtube-autoencoder-telemetry@.service System telemetry one-shot template
systemd/youtube-autoencoder-telemetry@.timer System telemetry timer template
systemd/user/youtube-autoencoder.service User service template
systemd/user/youtube-autoencoder-telemetry.service User telemetry one-shot
systemd/user/youtube-autoencoder-telemetry.timer User telemetry timer
docs/architecture-and-flows.md       Architecture and operational flow diagrams
docs/raspberry-pi.md                 Raspberry Pi deployment notes
CHANGELOG.md                         Full project changelog
```

## License

MPL-2.0. See `LICENSE`.
