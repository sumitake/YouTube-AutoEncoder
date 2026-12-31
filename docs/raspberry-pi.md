# Raspberry Pi Deployment Notes

These notes describe a low-overhead Raspberry Pi deployment for a dedicated streaming bridge.

## Upgrade an existing encoder

Use a maintenance window. Stop here if you do not know which account, service mode or configuration paths are in use. On an existing host, skip the fresh installation and authorization sections below.

**RTSP compatibility on upgrade.** The encoder now requests video alone by default, including on existing installations. Cameras that require audio or metadata during setup can enter repeated source retries. If unsure about an unattended camera, set `YTA_RTSP_VIDEO_ONLY=0` in its service environment file before starting the upgraded encoder. Test the default during a maintenance window. The output keeps silent AAC audio either way.

FFprobe and FFmpeg check their own RTSP options, so mixed versions may request different tracks. If either tool cannot read its options, it skips optional flags and can check again on the next attempt after 60 seconds. Check the service log for each tool's choice. If video-only setup fails, use the procedure below to restart with `YTA_RTSP_VIDEO_ONLY=0` and confirm camera motion, ingest and public playback.

1. Record the service name, enablement and running states of the service and timer, overrides, installed version and last known event. Keep this record through rollback. Stop any running telemetry timer first, even if disabled at boot, and wait for its one-shot service to finish.

   Check the encoder's retry history before stopping it. Use an account with journal access and keep the output private. Run `journalctl --list-boots`. For each retained boot through the current one, in order, substitute the listed 32-digit hexadecimal ID for `BOOT_ID`. Use the deployed unit name and, for a user service, its numeric account ID for that boot.

   - For system mode, run `journalctl -b BOOT_ID -o short-monotonic -u youtube-autoencoder@encoder.service`.
   - For retry messages from the user service, run `journalctl -b BOOT_ID -o short-monotonic _SYSTEMD_USER_UNIT=youtube-autoencoder.service _UID=NUMERIC_UID`.

   Check back to the last time you confirmed that no retry was pending. The journal may be volatile, rotated or incomplete. If only the current boot appears or entries are missing, check independent records such as a maintenance log or the provider's retry deadline. Empty output alone cannot rule out a retry. If you cannot establish whether an earlier wait is still pending, defer the upgrade and restore the previous timer state.

   - For `could not persist recovery cooldown` or `retry_not_before=not persisted`, allow the full `retry_in` interval from the failure message plus one second for rounding. Within the current boot, compare the resulting monotonic deadline with `python3 -c 'import time; print(time.monotonic())'`. Never compare monotonic readings across boots. For earlier boots, repeat the query with `--utc -o short-iso-precise` in place of `-o short-monotonic`. Use the failure time plus the interval only if both the recorded and current UTC are reliable.
   - If you see `could not persist public-stream API cooldown`, check the following public-stream retry message. Its `retry_not_before` is a UTC timestamp even when the write failed. Verify that UTC was correct when the encoder computed it and is correct now. Wait until that deadline has passed.
   - Wait through the latest applicable deadline, including across service restarts. Keep saved deadlines intact. If a gap in the logs, an incomplete message, a reboot or a clock change prevents you from confirming a pending deadline, defer the upgrade and restore the previous timer state. A server-supplied delay can exceed the normal backoff limit.

   Stop the encoder, confirm its FFmpeg child exited and recheck the journal through shutdown. A retry can begin between the first check and the stop. For both upgrades and rollbacks, keep the encoder and timer stopped until any new waits above have elapsed and any state write failures are fixed. If a wait is unclear, keep them stopped while you verify the deadline. Check free space, mount options and write access to the configured state directory as the service account.

   Secure a recoverable copy of the installed scripts, unit files and private data. Include the environment, any OBS profile, client credentials, token, instance ID, lifecycle state and custom locations. Encrypt the backup, keep it off the boot media and out of source control, and preserve ownership and private directory and file modes (`0700` and `0600`).
2. Keep the same account, permissions, paths and unit overrides. Install the reviewed scripts together using the mode `0755` commands under [Install YouTube AutoEncoder](#install-youtube-autoencoder). Keep the existing paths if customized. Review unit changes separately. If you change or restore units, run `sudo systemctl daemon-reload` for system mode or `systemctl --user daemon-reload` for user mode.
3. Restore the recorded boot and runtime states of the encoder first and the timer last. An upgrade alone does not require a reboot. Use the checks below that apply to this host. Expect a new boot ID only after a reboot, and check live ingest only if streaming was previously active. If the update fails, repeat the stop and drain sequence in step 1 before restoring scripts or units. Verify the earlier release understands the current state, including retry deadlines, before starting it. If unsure, keep the encoder and timer stopped for migration. Otherwise reload systemd if needed and recheck after restoring prior activation. Preserve current lifecycle state and tokens across rollback. Restoring stale state can lose a pending create or credential refresh.

## Check a field unit after a boot

Use an existing management connection. The [VSC-RemoteSSH health checks](https://github.com/sumitake/VSC-RemoteSSH/blob/main/docs/architecture-and-operations.md#health-checks) also work from the client when that relay is deployed. Substitute the actual service account. The example uses system mode. For user mode, run `systemctl --user show` from the service account’s login session against `youtube-autoencoder.service`. Check the corresponding telemetry timer if previously enabled. These commands inspect the host without reading the camera URL, token or FFmpeg arguments.

```bash
uname -r
cat /proc/sys/kernel/random/boot_id
findmnt -n -o FSTYPE,OPTIONS /
df -P / /home /var
df -Pi / /home /var
timedatectl show -p NTPSynchronized
date -u
systemctl show -p LoadState -p UnitFileState -p ActiveState -p SubState -p NRestarts youtube-autoencoder@encoder.service
```

- After a reboot, compare the boot ID with the previous one. Confirm the expected kernel, a writable root, free blocks and inodes, and correct UTC. Check separate data mounts with `findmnt -T /home` and `findmnt -T /var` as applicable. Compare UTC with a trusted clock. If available, check `vcgencmd get_throttled` for power or thermal events. Check the supply and cabling under streaming load. A clean current reading cannot rule out an earlier power interruption.
- When the supervisor loads a retry deadline from disk, it rechecks UTC at least every 30 seconds while waiting, then reloads state before retrying. For a newly scheduled retry, the first sleep uses a monotonic timer. The supervisor then reloads any saved UTC deadline. A backward clock adjustment can extend the total wait. Fix clock synchronization first. Do not delete state to force recovery.
- Compare the service and timer with their recorded boot enablement and intended runtime state. Verify the remote shell after a cold boot. If the encoder should be running, check for a loaded, active service with a stable restart count. Verify healthy ingest, expected event identity and visibility, public playback when appropriate and no duplicate events in YouTube Studio. A running service can be waiting for a camera or authorization.
- If the kernel panics before userspace, capture the exact message and call trace locally. The service and tunnel cannot start at that point. Image the unmounted media before repair. Check both partitions on a copy. Replace media with read errors. Use a tested high-endurance card or SSD, reliable power and clean shutdown. Keep a known-good spare offline and never start a clone alongside the original.

## Measure writes to the boot media

The encoder sends media to the ingest service and reads FFmpeg progress through a pipe. During normal streaming the supervisor checks progress in memory. Startup and recovery can write temporary API output, lock files, refreshed tokens and broadcast or retry state. Keep the durable writes that protect recovery after a power loss. Repeated encoder errors can also generate journal traffic. Optional telemetry stores samples and collector state when enabled.

Identify the device backing the working files and any swap first. A swap file on the SD card and compressed RAM swap have different costs. Review the journal configuration including drop-ins and check where the running journal stores data. Disk usage alone cannot show its write rate.

```bash
findmnt -T /home
findmnt -T /tmp
lsblk -o NAME,TYPE,SIZE,MOUNTPOINTS
swapon --show
systemd-analyze cat-config systemd/journald.conf
journalctl --disk-usage
vmstat 5 12
```

Ignore the first data row of `vmstat` and look for sustained swap-out in `so`. For a system service, take two snapshots at least a minute apart. Substitute the whole device and account. Run as the service user to read its process counters when permitted.

```bash
device=mmcblk0
unit=youtube-autoencoder@encoder.service
date -u
cat /proc/uptime
cat /proc/sys/kernel/random/boot_id
awk '{printf "writes=%s bytes_written=%.0f\n", $5, $7 * 512}' "/sys/class/block/$device/stat"
systemctl show -p MainPID -p ExecMainStartTimestampMonotonic -p NRestarts "$unit"
pid=$(systemctl show -p MainPID --value "$unit")
if [ "${pid:-0}" -gt 0 ] && [ -r "/proc/$pid/io" ]; then
  grep -E '^(write_bytes|cancelled_write_bytes):' "/proc/$pid/io"
fi
```

Compare [completed write counts and bytes](https://docs.kernel.org/block/stat.html) on the same device and boot. Divide the byte difference by the increase in the first field of `/proc/uptime` for average bytes per second. This avoids errors if UTC changes. These are host writes across all processes. They cannot establish physical flash wear. The supervisor counters are a clue only when the PID and start time stay the same. Cancelled writes, helpers, buffered writes and journal activity prevent exact attribution. Repeat over longer intervals during steady streaming and any naturally occurring recovery or maintenance. Avoid triggering an outage to test wear.

## Install Runtime Packages

The remaining instructions are for first installation. Use one installer and a trusted, service-owned home and `.config` location. The initial setup requires a new private encoder directory. Inspect unexpected paths or symlinks before proceeding.

```bash
sudo apt update
sudo apt install -y ffmpeg python3
```

## Install YouTube AutoEncoder

From a checkout of this repository:

```bash
sudo install -m 0755 bin/youtube-autoencoder /usr/local/bin/youtube-autoencoder
sudo install -m 0755 bin/youtube-autoencoder-api /usr/local/bin/youtube-autoencoder-api
sudo install -m 0755 bin/youtube-autoencoder-test-pattern /usr/local/bin/youtube-autoencoder-test-pattern
sudo install -m 0755 bin/youtube-autoencoder-telemetry /usr/local/bin/youtube-autoencoder-telemetry
```

For the recommended system-mode deployment on a dedicated Pi, install the system units:

```bash
sudo install -m 0644 systemd/youtube-autoencoder@.service /etc/systemd/system/youtube-autoencoder@.service
sudo install -m 0644 systemd/youtube-autoencoder-telemetry@.service /etc/systemd/system/youtube-autoencoder-telemetry@.service
sudo install -m 0644 systemd/youtube-autoencoder-telemetry@.timer /etc/systemd/system/youtube-autoencoder-telemetry@.timer
sudo systemctl daemon-reload
```

These commands install but do not enable the system telemetry timer. The user timer also remains disabled unless it is separately installed and enabled.

Create the dedicated account if it does not already exist, then install its private configuration:

Check that the source files are readable before setup. If the first install stops after creating the private directory, inspect it before retrying. Only an empty directory created by that attempt should be removed with `rmdir`. Preserve any files and investigate unexpected ownership or links. Before installing OAuth credentials, verify that the directory is a real directory owned by the service account with mode `0700`.

```bash
id -u encoder >/dev/null 2>&1 || sudo useradd --create-home --user-group --shell /usr/sbin/nologin encoder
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

Edit the config file for your camera URL, OBS profile path, stable instance ID, staging/live privacy, and bitrate. For a public production stream, the lifecycle settings should include:

```text
YTA_INSTANCE_ID=encoder-hostname
YTA_YOUTUBE_STAGING_PRIVACY=unlisted
YTA_YOUTUBE_LIVE_PRIVACY=public
YTA_YOUTUBE_POLL_INTERVAL_SEC=5
YTA_OAUTH_BLOCKED_POLL_SEC=5
YTA_FFMPEG_PROGRESS_TIMEOUT_SEC=45
YTA_YOUTUBE_COMPLETE_ON_EXIT=false
```

## Authorize YouTube

Install your OAuth client JSON for the system service account:

```bash
target=/home/encoder/.config/youtube-autoencoder/google-oauth-client.json
if sudo test ! -e "$target" && sudo test ! -L "$target"; then
  sudo install -m 0600 -o encoder -g encoder google-oauth-client.json "$target"
else
  printf 'Setup stopped. Check permissions and existing paths for %s\n' "$target" >&2
  false
fi
```

Only after successful installation, run the following command. Stop on any unexpected path or error.

```bash
sudo -u encoder -H youtube-autoencoder-api authorize
```

Approve the device code in a browser for the Google account that owns the YouTube channel.

If YouTube rejects a cached access token with HTTP 401, the helper performs one serialized refresh and replays the exact request once. All refreshers share the mode-`0600` `youtube-token.json.lock` advisory lock, which must remain on local storage. If the refresh token later expires or is revoked, the service enters an OAuth-blocked state without creating or mutating broadcasts. Run the same authorization command again. The service detects the atomically saved replacement token and resumes automatically; no service restart is required.

For a fresh deployment without an existing reusable stream, provision and validate it before enabling the production service:

```bash
sudo -u encoder -H env YTA_INSTANCE_ID=encoder-hostname youtube-autoencoder-api run-visible-test \
  --duration 900 --privacy unlisted --create-stream --complete
```

The explicit `--complete` makes this a disposable validation event. Unattended production recovery never completes a broadcast automatically.

## Enable the Service

For user `encoder`:

```bash
sudo systemctl enable --now youtube-autoencoder@encoder.service
```

Watch logs:

```bash
journalctl -u youtube-autoencoder@encoder.service -f
```

## Optional Video Telemetry

Telemetry is disabled by default and never controls encoder recovery. For system mode, set this in `/home/encoder/.config/youtube-autoencoder/youtube-autoencoder.env`:

```text
YTA_TELEMETRY_ENABLED=true
```

Choose exactly one timer mode. For the system service user `encoder`:

```bash
sudo systemctl enable --now youtube-autoencoder-telemetry@encoder.timer
```

For a user-service deployment, first complete the [user-service installation](../README.md#installation). Set `YTA_TELEMETRY_ENABLED=true` in `~/.config/youtube-autoencoder/youtube-autoencoder.env`, then install the user telemetry pair and enable its timer instead:

```bash
mkdir -p ~/.config/systemd/user
cp systemd/user/youtube-autoencoder-telemetry.service ~/.config/systemd/user/
cp systemd/user/youtube-autoencoder-telemetry.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now youtube-autoencoder-telemetry.timer
```

Inspect the system timer and the service account's local samples:

```bash
sudo systemctl status youtube-autoencoder-telemetry@encoder.timer
sudo -u encoder python3 -m json.tool /home/encoder/.local/state/youtube-autoencoder/telemetry/latest.json
sudo -u encoder tail /home/encoder/.local/state/youtube-autoencoder/telemetry/"$(date -u +%F)".jsonl
```

For user mode, inspect `systemctl --user status youtube-autoencoder-telemetry.timer` and samples under `~/.local/state/youtube-autoencoder/telemetry/`. For system mode, disable the timer before setting the flag back to `false`:

```bash
sudo systemctl disable --now youtube-autoencoder-telemetry@encoder.timer
```

For user mode:

```bash
systemctl --user disable --now youtube-autoencoder-telemetry.timer
```

At the five-minute minimum interval, one active timer uses at most 288 `videos.list` quota units per 24 hours. It adds no separately priced service or external storage. Current-viewer and other optional YouTube values may be `null` when the API omits them.

## Headless Mode

If the Pi is only a streaming bridge, set the default target to non-GUI:

```bash
sudo systemctl set-default multi-user.target
```

Keep SSH, Raspberry Pi Connect, a remote tunnel, or another remote-management path enabled and verified before rebooting. Disabling the graphical target can remove screen-sharing capability even when command-line remote access remains available, so verify the management mode required for deployment before removing desktop packages.

## Recovery Model

- Camera offline: source probe fails, no new broadcast is created, and source backoff is persisted.
- Camera returns: after the source probe passes, the helper validates or stages and binds one description-neutral unlisted event before FFmpeg starts ingest.
- Pre-live failure: the same unlisted broadcast ID remains available for the next attempt.
- Confirmed live health: two consecutive healthy observations promote the event to configured live visibility.
- FFmpeg or camera failure after live: the event and watch URL remain; the service resumes ingest without completing it.
- Pi reboot: systemd starts the service, honors persisted cooldowns, and reconciles the same nonterminal event.
- API quota or outage before FFmpeg starts: startup fails closed and waits under a persisted cooldown rather than trusting cached public state.
- API quota or outage after validated public ingest is active: the already-running stream can continue without nonessential API polling.
- Unowned bound event: the helper blocks before FFmpeg starts so legacy auto-start settings cannot expose an unmanaged event.
- Ambiguous insert response: schema-v3 `verify_create` state polls for one exact fingerprint match and never issues another insert automatically.
- Missing marker-free state: same-stream or same-title conflicts fail closed; do not reset state to bypass the guard.
- Ambiguous remote state: the helper creates nothing until an operator resolves the ambiguity.

## Test Pattern

Run a visible, API-managed test broadcast:

```bash
youtube-autoencoder-api run-visible-test --duration 900 --privacy unlisted --complete
```

Stop a test encoder early without completing its broadcast:

```bash
pkill -INT -x ffmpeg
```

Complete only a known live broadcast through the explicit operator command:

```bash
youtube-autoencoder-api complete
```
