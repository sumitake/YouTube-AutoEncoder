# Local Tempest weather overlay

The optional panel adds current wind, gusts and air temperature to the video. It uses the [Tempest hub's local UDP messages](https://weatherflow.github.io/Tempest/api/udp/v171/). There is no cloud lookup, API token, browser, or second publisher. The default copy path never starts a weather listener.

## Before enabling

1. Check your permission to display the station data on streams and recordings. The [remote API policy](https://weatherflow.github.io/Tempest/api/remote-developer-policy.html) treats local access separately. Review the [organizational terms](https://help.tempest.earth/hc/en-us/articles/214935288-Terms-Conditions-for-Commercial-Services) when applicable.
2. Verify the hub broadcasts reach the encoder on IPv4 UDP port 50222. A shared internet connection does not ensure local broadcasts can reach both devices. Select the trusted Linux interface that receives the packets. Keep this port off the public internet.
3. Identify the sensor's `ST-` serial from its device settings. The public station number and the hub serial are different identifiers. Serial matching prevents accidental selection of another station. Local UDP is unauthenticated. Treat readings as informational and use an independent lightning warning system.
4. Save the current encoder binary and profile. Compositing requires decoding and re-encoding every frame, even when the panel is hidden. Benchmark the intended resolution, frame rate and bitrate with a private output before changing a live stream.

## Install the optional files

Install the matching supervisor as in the [main guide](../README.md). Place the two Python modules from the same revision beside it. For the standard Debian or Ubuntu system installation, run these commands from the project directory.

```sh
sudo apt install python3-pil fonts-dejavu-core
sudo install -m 0644 bin/yta_weather.py bin/yta_tempest.py /usr/local/bin/
ffmpeg -hide_banner -filters | grep -w overlay
```

Use Python 3.11 or newer with Pillow 10 or newer. For a user installation put both modules in the same directory as the launched script and ensure that Python can find Pillow. No extra systemd service is required.

## Configure

Set these in the existing encoder environment file. Replace the example serial and choose the values appropriate for your own device. The example preserves input dimensions and produces 30 frames per second. The ordinary sample transcode profile scales to 720p unless overridden.

```ini
YTA_MODE=transcode
YTA_TRANSCODE_SCALE=iw:ih
YTA_FPS=30
YTA_GOP=60
YTA_TRANSCODE_ENCODER=libx264
YTA_WEATHER_ENABLED=1
YTA_TEMPEST_SERIAL=ST-00000000
YTA_WEATHER_INTERFACE=eth0
YTA_WEATHER_FIELDS=wind,gust,air,rain,lightning
YTA_WEATHER_UNITS=imperial
YTA_WEATHER_CORNER=lower-left
YTA_WEATHER_WIDTH=480
YTA_WEATHER_BACKGROUND=06342D
YTA_WEATHER_ACCENT=FFDA81
```

- Replace `eth0` with your interface name. The listener requires Linux device binding and defaults to the limited broadcast address `255.255.255.255`. For a directed broadcast set `YTA_WEATHER_DESTINATION` to its numeric IPv4 destination. If device binding fails the panel stays hidden. Do not grant extra privileges or open public ports.
- Choose at least one of `wind`, `gust` and `air`. Wind direction is the direction the wind comes from. The average and maximum three-second gust refer to the observation interval. Wind that rounds to zero displays as calm.
- Use `imperial` for mph and °F or `metric` for km/h and °C. Rain appears on reports of rain or measured precipitation. Recent lightning appears for 30 minutes after a reported strike within 16 km, or a positive strike count with average distance within 16 km. Both indicators require fresh weather.
- Choose `lower-left`, `lower-right`, `upper-left` or `upper-right`. Width is 280–1200 output pixels. About 30% of the output width is a starting point. Colors use six hexadecimal digits. Set `YTA_WEATHER_FONT` to a readable TrueType font if DejaVu Sans Bold is unavailable.
- For Linux hardware H.264 encoding select `YTA_TRANSCODE_ENCODER=h264_vaapi` and set `YTA_VAAPI_DEVICE` to the appropriate render node (default `/dev/dri/renderD128`). The service must already have access to that device and a compatible driver. The encoder uploads NV12 frames after compositing. Test from the service context. Unsupported hardware, filters or codecs can stop FFmpeg. There is no automatic switch to another codec.

## Operation and rollback

The first frame is transparent. Only matching, fresh `obs_st` messages produce the panel. Clock synchronization matters. Future, repeated and stale reports are ignored. The image clears when the latest observation reaches 180 seconds of age, plus video buffering time. Neither rapid wind nor lightning events extend that deadline. The next valid report restores it without restarting FFmpeg.

The listener writes complete RGBA frames to a private temporary directory. Keep temporary storage writable for the stream's lifetime. Socket and rendering errors retry after 15 seconds. If setup fails, the supervisor logs a short reason and proceeds without a panel. Missing observations do not stop the publisher. Removing its active image or losing the underlying storage can still disrupt FFmpeg.

After a planned restart, check for `weather listening` and `weather visible` in the service logs. Check motion, dropped frames, ingest health and machine load. To remove only the panel set `YTA_WEATHER_ENABLED=0`. To return to the old video path restore the saved profile including `YTA_MODE=copy` if it was in use, and restart the same service. Keep the existing broadcast state and credentials intact.

## Developer verification

Install the development requirements, FFmpeg and DejaVu Sans Bold. Run `pytest -q`. The finite video test checks rendered frames before, during and after a panel update without publishing. Set `TEST_FFMPEG` to an alternate binary if needed. It skips when FFmpeg is absent. CI installs FFmpeg explicitly.
