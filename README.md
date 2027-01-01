# Midea Smart AC – Room Sensor

Home Assistant integration for Midea air conditioners. This is a beta fork of [mill1000/midea-ac-py](https://github.com/mill1000/midea-ac-py). It adds a local Midea AC LAN device import and an optional room thermometer for type 0xAC units in **Cool** mode. The original controls and manual setup are still available.

**Test your AC before enabling automatic reports.** Some units [acknowledge Follow Me but ignore the external temperature](https://github.com/mill1000/midea-ac-py/issues/513). The AC decides whether to use the reading and when to return to internal sensing.

## Install via HACS

1. Back up Home Assistant. This fork requires Home Assistant 2026.11.0 or newer and shares the `midea_ac` folder with the original **Midea Smart AC**. If HACS has that version installed, remove its download before installing this fork. Keep your existing integration entry if you have one.
2. Go to **HACS → ⋮ → Custom repositories**. Add `https://github.com/Outlain/midea-ac-py` as **Integration**. Download **Midea Smart AC – Room Sensor** from `main` and restart Home Assistant.
3. If the built-in **Midea** integration or **Midea AC LAN** controls the same unit, temporarily disable the entry for that AC in each active integration. Use the entry menu in **Settings → Devices & services**. Turning off debug logging alone leaves the connection open. Keep your device file and existing entries for rollback. Pause any automation that sends Follow Me temperatures. Turn off Follow Me or ComfortSense on the physical remote.

**Updating this fork?** In HACS, open **Midea Smart AC – Room Sensor → ⋮ → Redownload**, select `main`, then restart Home Assistant. Keep your existing entry and thermometer selection.

## Connect without cloud discovery

If your existing **Midea Smart AC** entry already connects, go directly to [Choose and test the thermometer](#choose-and-test-the-thermometer).

1. Open **Settings → Devices & services → Add integration → Midea Smart AC – Room Sensor**.
2. Choose **Import Midea AC LAN JSON**. Upload the numbered device JSON or paste the complete object into the masked field. Use only one input. The import accepts a single conventional V3 AC record (type 172, protocol 3, up to 16 KiB). Keep your account file, credentials and backups private.
3. Confirm the AC's current private IPv4 address. The integration checks the responding device ID, type, protocol and port via local UDP discovery before trying the token and key. If your network only permits the TCP connection, choose **Configure manually** and enter the device ID, host, port, AC type, token and key yourself.

This path bypasses cloud token retrieval, including error 9999. The separate **Discover device** option still uses the upstream cloud path for V3 credentials. The importer never scans a folder. Home Assistant stores the device credentials in the integration entry so it can reconnect. Protect Home Assistant backups accordingly. No Midea account password is required for the JSON path.

### Troubleshooting local setup

If the first row above **Configure manually** is blank, reopen the Home Assistant frontend to refresh its labels. That first row opens the JSON importer. Use either `backup_file` for a file or `backup_text` for a complete pasted record.

On a connection error, check **Settings → System → Logs** for `Local Midea AC import failed`. Share only the short code in parentheses. Keep logs, tokens, keys and the device JSON private.

| Code | What to check |
| --- | --- |
| `backup_no_reply` or `backup_discovery` | Verify the current IP and local UDP discovery. Authentication has not started. |
| `backup_mismatch` | The response disagreed with the device record. Check the AC and the file before retrying. |
| `backup_refused`, `backup_network` or `backup_timeout` | Check competing connections and the network path to the AC's TCP port. A timeout can also occur during authentication. |
| `backup_auth` or `backup_protocol` | Check that the saved V3 device file is current and other controllers are disconnected. |
| `backup_status` | Authentication succeeded. The AC failed to return a usable status. Check for a competing controller. |

## Choose and test the thermometer

1. Open the Midea integration entry's **Configure** gear. Select **Room temperature sensor** and choose the separate room thermometer, such as an Aqara temperature entity. Leave **Send room temperature automatically** off. Keep **Maximum reading age** at 30 minutes for the first test. Save.
2. For an automated comparison, skip to [Run the native Follow Me tests once](#run-the-native-follow-me-tests-once). For a single thermometer report, continue here.
3. With the AC powered on in **Cool**, choose a target above the AC’s indoor reading and below the reading you plan to send. Wait for cooling to be idle. If the two sensors are close, use the [adjustable test temperature](#use-a-simulated-temperature) below.
4. Open the device page and check **Room sensor status**. Under **Configuration**, press **one** of the buttons below once. Leave ComfortSense on the remote off. Neither button requires a separate Follow Me action.
5. After the next online poll (normally about 15 seconds), check **Room sensor status → Details**. Watch for actual cooling after the compressor delay. A beep, a matching temperature or a Follow Me flag alone cannot prove that the AC is regulating on the room thermometer.
6. Leave automatic reports off. Wait at least 10 minutes and verify the AC returns to its own sensor before testing another command. The timeout varies by model. If the behavior is unclear, keep automatic reports off.

### Run the native Follow Me tests once

Beta 6 runs a single queue of native LAN tests. It retries interrupted combinations, repeats a promising result, then stops and sends a notification on verified cooling. It keeps the AC target fixed. **A simulated high temperature can cause real cooling.** Stay nearby and stop if the room gets uncomfortable.

1. In **Settings → Devices & services → Midea Smart AC – Room Sensor → Configure**, keep your thermometer selected and **Send room temperature automatically** off. At the top of the form, **Follow Me success notification (optional)** lists each phone directly. Tap the circle next to your iPhone's `notify.mobile_app_…` action for push alerts, or choose **Home Assistant only**. Save these options first, since reloading the entry resets test settings.
2. Turn off Follow Me on the physical remote. Pause competing integrations, schedules and automations. Wait for previous reports to expire. Put the AC in **Cool** and let the compressor idle. Choose a target above both the intake reading and room temperature if possible. For an AC reading of 68 °F in a cool room, a 73 °F target and 86 °F simulated reading give clear separation.
3. On the AC's device page under **Configuration**, set **Follow Me test temperature** (default 80 °F). Leave the delays at their defaults. Both Run buttons use this number directly and clear **Use test temperature once**.
4. Press **Run all Follow Me tests once**. You can close the phone app. Each trial takes about 10 minutes. The first combination could verify in about 22 minutes. A full pass takes about three hours, plus any retries, repeat trials and reconnects. For one combination, select **Follow Me test combination** and press **Run selected Follow Me test**. The same retry and verification rules apply.
5. Open **Diagnostic → Follow Me test progress → ⋮ → Details** for **Verified combination**, **Results by test**, **Retries attempted**, **Incomplete combinations** and **Success notifications**. **Stop Follow Me tests** remains available during disconnects. It stops future transmissions after any in-flight operation and allows guarded cleanup. Changing an AC control through this integration also interrupts testing.

#### How a win is verified

| Result | What the runner observed |
| --- | --- |
| Unconfirmed | No valid temperature report reply or subsequent Follow Me indication. |
| Acknowledged | A valid AC response appeared during a report window. It could be a delayed reply. |
| Accepted | At least one later poll showed the Follow Me flag or the simulated temperature. A separate enable can set the flag by itself. |
| Candidate | The AC started idle at least 2 °F below target, and the simulated reading was at least 2 °F above target. At least two polls then showed a running compressor together with either the simulated reading or an active flag and a still-low intake temperature. |
| Verified | The same combination produced the candidate behavior twice. After each trial the AC reported Follow Me off, intake at least 2 °F below target and compressor frequency back at zero on two fresh checks at least 30 seconds apart. |

A candidate pauses the remaining tests. The runner waits up to five minutes of scheduled checks for the return to idle, plus recovery time. It stops if the return cannot be verified. Otherwise it repeats the same combination. An inconclusive repeat lets the queue continue if cleanup is safe. A verified repeat ends the entire run. The runner leaves automatic Aqara reporting off. It does not promote an experimental command into everyday use.

**Alerts work without a script or automation.** Verified cooling creates a persistent Home Assistant notification. To also get a phone alert, select one registered Companion App action as described above. If your phone is missing, check that the Companion App is connected to this server and has notification permission. The runner only requests one push on success. A mobile result of `requested` means Home Assistant processed the request. Phone delivery is separate. Missing or unavailable targets never trigger a broadcast.

**Limits of this test.** Verification requires the AC to report actual compressor frequency. Missing readings, an already running compressor, or a small temperature difference can prevent verification. A beep, a flag, or a temperature echo alone cannot trigger an alert. Repeated behavior is evidence for this unit under these conditions. An inconclusive run cannot rule out every possible command.

#### What each test does

The runner starts with **0x81 / enable / pair**. It queues 18 combinations with the selected delays and stops early on verification or a safety check.

| Choice | Meaning |
| --- | --- |
| 0x81, Default, 0x21 | Full-length query, the pinned library's normal report (0x23 or 0x63 with sound), or the [earlier experimental format](https://github.com/mill1000/midea-msmart/pull/298). |
| enable | Send a separate Follow Me enable command, then report after **Follow Me enable delay** (0.70 s by default, adjustable from 0.45 to 3 s). |
| direct | Report immediately after checking the AC, with no separate enable. |
| quiet | Wait four seconds after the check with no intervening integration poll, then report without a separate enable. |
| pair or single | Send two reports or one. **Follow Me pair delay** defaults to 1.16 s between writes and accepts 0.50–3 s. A missing first reply does not cancel the planned second report on an intact connection. |

The pair timing comes from [a wired Midea controller capture](https://github.com/fabcoded/blaueis-hvacshark/blob/1f0eb4f3d168bdbd632a9d4c4337d267cff48582/protocols/midea/analysis/analysis_follow_me_serial.md#35-when-the-temperature-frame-is-sent). Whether a particular Wi-Fi module passes these commands through is unknown. All three formats encode temperature in half-degrees Celsius with an offset of 50. Both 86 °F and 30 °C produce the same byte, 110. The runner records the display unit and leaves it unchanged.

Each trial checks the actual AC state before sending. A Follow Me enable or release is a full-state command. It copies the supported settings from a fresh reply, including power, mode, target, fan and display unit. The library cannot preserve every model-specific setting or timer. The runner stops on a detected power, mode or target change, reported fault, pre-existing Follow Me flag, or unverified cleanup. It never starts a second run automatically.

#### Disconnects, cleanup and results

- A brief disconnect pauses the affected status check for roughly 90 seconds with increasing retry delays. The runner skips overdue samples and records the actual timing. A sustained outage ends the run. A silent report on a live connection counts as an observation.
- An interrupted transmission goes to the back of the queue after observation and safe cleanup. The runner never immediately replays an uncertain write. Each combination gets up to two additional attempts across its initial and verification trials combined. A successful retry clears that combination from the incomplete list. If a different combination verifies first, testing ends with the unused queue discarded.
- The runner checks indoor temperature, Follow Me and compressor frequency at 15, 30, 60, 180, 300 and 600 seconds. It rechecks an interrupted baseline before sending. If the first two Group 1 requests fail, it tries again on the next trial. Once the unit has provided compressor data, polling continues through missed replies. A matching poll is within 1 °F of the encoded reading with a baseline at least 3 °F away.
- If the AC still reports a new Follow Me flag and controls are unchanged, the runner requests release once and checks again. A lingering test temperature or unverified release ends the pass. Power loss, manual intervention or network outages can leave recovery to the AC's firmware. Check the unit after testing.
- Home Assistant keeps the last 72 trials locally. The progress sensor summarizes the latest attempt per combination. **Download diagnostics** includes the individual attempts in `follow_me_tests`. Keep the rest of the file private. A restart stops the run without resuming or resending notifications. Removing the integration entry deletes the local archive. The older one-shot buttons below still report in **Room sensor status**.

### Use a simulated temperature

1. Open **Configuration** on the AC device page. Set **Follow Me test temperature** to a reading clearly above the current AC measurement. It defaults to **80 °F** and accepts 50–95 °F. The number resets to 80 °F on reload or restart.
2. Turn on **Use test temperature once**. These two controls only prepare the test. They never adjust the AC setpoint or edit the thermometer. For example, an AC reading of 67 °F, a target of 70 °F and a test reading of 80 °F should produce different cooling decisions.
3. Press **Test Follow Me (0x81)** once. Either test button can use the override. The switch turns off when the report is attempted, including on timeout. Check **Room sensor status → Details** for `last_attempt_source` = **Test temperature** and `requested_test_f` = **80**. The AC protocol rounds to 0.5 °C, so the actual report is **26.5 °C (79.7 °F)**. Set 86 °F for an exact 30 °C report.
4. Observe the AC and check the next poll. The switch returning to off shows the test input was consumed. The AC may continue using that one reading until its firmware times out. Wait for internal sensing to resume before another test.

This manual override can send a simulated reading even if the selected thermometer is temporarily unavailable. Normal polls continue checking sensor health. The switch defaults to off, and all test controls are unavailable during automatic reporting. Automatic reports only use the configured thermometer.

### Compare the two native commands

| Button | What it sends |
| --- | --- |
| **Test room temperature** | The original msmart-ng report, also used by automatic updates. |
| **Test Follow Me (0x81)** | One experimental [full-length state query with a temperature](https://github.com/mill1000/midea-msmart/pull/298#issuecomment-6930711233). It uses the existing LAN connection and makes one attempt. It does not change the AC target, send a separate enable command or start a timer. |

The most recent manual test replaces the previous snapshots. Check `last_command` and `last_attempt_fahrenheit` against the three readings below. Home Assistant displays these attribute names with spaces.

| When | AC reading in °F | Follow Me flag |
| --- | --- | --- |
| Just before the test | `indoor_before_f` | `follow_me_before` |
| Immediately after the command | `indoor_reply_f` | `follow_me_reply` |
| First subsequent online poll | `indoor_next_poll_f` | `follow_me_next_poll` |

**No AC response** means the report timed out or communication was lost. **No valid state reply** means the alternate query returned no usable AC state. The reply fields stay empty in either case. A later normal poll can still succeed. **Sent, Follow Me unconfirmed** means the AC did not report the flag on. Compare the readings even if that flag stays off. The alternate test keeps the reply separate from the regular indoor temperature sensor.

**Automatic reports always use the original command.** Only enable **Send room temperature automatically** after verifying that **Test room temperature** works and the AC returns to internal sensing. If only the 0x81 test works, leave automatic reports off. After enabling, reloading or restarting, the integration waits for a fresh thermometer report.

## What happens if the sensor stops reporting

- Automatic reports go out on the next normal AC poll when three minutes have elapsed. The AC must be online, on and in Cool. Readings in °F or °C are converted to the nearest half degree Celsius. The accepted range is 50–95 °F (10–35 °C).
- At the next poll, a missing, unavailable, restored, invalid or stale reading stops new reports. The default age limit is 30 minutes, adjustable from 5 to 120. An unchanged temperature can still be fresh. Home Assistant's last report time can also reflect cached data. If available, select **Last seen sensor** from the same Zigbee device for an additional timestamp check. Both checks must pass. Reports resume with valid fresh data.
- If this integration observed Follow Me turn on after its report, it makes one best-effort request to release it on sensor loss or unload, while the unit is reachable in Cool. The library sends the current AC settings with that request. The controller does not intentionally change the target or switch the AC on or off. If Home Assistant, the network or the AC goes offline, fallback depends on the AC's own timeout.
- To stop using the sensor, turn off automatic reports and clear the thermometer selection. For rollback, remove this fork's download in HACS, reinstall the original integration and restart Home Assistant, or re-enable your previous LAN connection after disabling this one. Leave the old integration's private storage intact.

## Device support

Midea is an OEM for many brands, including the following.
AirCon, Alpine Home Air, Artel, Beko, Canair, Carrier, Century, Comfee, Electrolux, Friedrich, Galactic, Goodman, Hualing, Idea, Inventor, Kaisai, Kenmore, Klimaire, Lennox, LG, Mitsui, Mr. Cool, Neoclima, Olimpia Splendid, Pioneer, Pridiom, QLIMA, Qzen, Rotenso, Royal Clima, Samsung, Senville, Thermocore, Toshiba, Trane and more.

A device is likely supported if it uses one of the following Android apps or its iOS equivalent.
* Artic King (com.arcticking.ac)
* Midea Air (com.midea.aircondition.obm)
* NetHome Plus (com.midea.aircondition)
* SmartHome/MSmartHome (com.midea.ai.overseas)
* Toshiba AC NA (com.midea.toshiba)
* 美的美居 (com.midea.ai.appliances)

__Note: Only air conditioner devices (type 0xAC and 0xCC) are supported.__ 

See [Getting Device Info](#getting-device-info) to determine if a device is supported.

## General Features
* Automatic device discovery and configuration via the GUI.
* Device capability detection. Only supported functions are displayed.
* Minimum and maximum target temperatures provided by the device.

### Device 0xAC Features
* Support for sleep, eco, boost (turbo), and away (freeze protection) presets.
* Switch for device display<sup>1</sup>.
* Device error codes as an attribute.
* Selectable data format and scale for energy and power sensors.<sup>2</sup>
* Advanced indoor/outdoor unit sensors.<sup>2</sup>
* Advanced controls (when supported by the device):
  * Purifier (Ionizer/UV/Sterilizer)
  * Device filter alert
  * Custom fan speeds
  * Out silent mode (PortaSplit)
  * Service to enable the "Follow Me" function<sup>3</sup>
  * Swing angle (fan position)
  * Indoor humidity sensor
  * Target humidity in Dry mode
  * Start and monitor self-cleaning
  * Rate selection (Gear mode)
  * "Breeze" modes (e.g., breeze away, breeze mild, breezeless)
  * iECO (ECOMaster/ECO+)
  * Auxiliary heating mode
  * Flash cool/heat (Jet cool)
  * Cascade
  * Fresh air (ventilation) fan

<small>

1. Device dependent. Some devices only support display control via IR.
2. Sensors must be manually enabled on the device page. A device may not support all sensors.
3. Experimental. Some devices require an IR remote. See [Choose and test the thermometer](#choose-and-test-the-thermometer) to verify LAN support.
</small>

### Device 0xCC Features
* Support for eco, silent, and sleep presets.
* Advanced controls (when supported by the device):
  * Purifier (Ionizer/UV/Sterilizer)
  * Swing angle (fan position)
  * Indoor humidity sensor
  * Target humidity in Dry mode
  * Auxiliary heating mode

## Translations
Thanks to the community the integration is available in the following languages.
  * български
  * Català
  * Čeština
  * 简体中文
  * 繁體中文
  * Deutsch
  * English
  * Español
  * Euskara
  * Français
  * Hrvatski
  * Italiano
  * 한국어
  * македонски јазик
  * Magyar
  * Nederlands
  * Norsk (bokmål)
  * Polski
  * Português
  * Română
  * Pусский
  * Slovenčina
  * Slovenski
  * Türkçe
  * українська
  * [Help contribute a new language](https://github.com/mill1000/midea-ac-py/issues/54)

## Install Manually
1. Locate the `custom_components` directory in your Home Assistant configuration directory. It may need to be created.
2. Copy the `custom_components/midea_ac` directory into the `custom_components` directory.
3. Restart Home Assistant.

## Configuration
Midea Smart AC is configured via the GUI. See [the HA docs](https://www.home-assistant.io/getting-started/integration/) for more details.

Click the _Add Integration_ button and search for "Midea Smart AC – Room Sensor".

![Add Device](docs/add_device.png)

Use [local JSON import](#connect-without-cloud-discovery), automatic discovery or manual setup. The screenshots below show the original integration.

### Automatic Configuration
For automatic configuration, select "Discover devices". 

Enter a hostname or IP address to configure a specific device, or leave it blank to search the local network.

__Note: Depending on your location, a different cloud region may be necessary to authenticate V3 devices. If you are unable to add a device with your region, please try again with the other region options.__

![Discover Devices](docs/discover_devices.png)

If automatic configuration fails or cannot find your device, it may be possible to [manually configure](#manual-configuration) it instead.

### Manual Configuration
For manual configuration, select "Configure manually". 

Enter the device ID, IP, and port. V3 devices require the token and key parameter. This information must be [acquired manually](#getting-device-info).

![Manual Configuration](docs/manual_config.png)

---
Name | Description | Required | Example 
:--- | :--- | :--- | :---
**ID** | Device ID | Yes | 123456789012345
**Host** | Device IP address | Yes | 192.168.1.100
**Port** | Device port | Yes | 6444
**Device Type** | Device type | Yes | AC
**Token** | Device token | For V3 devices | ACEDDA53831AE5DC... (128 character hexadecimal string)
**Key** | Device key | For V3 devices | CFFA10FC... (64 character hexadecimal string)

## Integration Options
Additional options are available to tweak integration behavior per device. The available options depend on the device type.

---
Name | Default | Device Type | Description 
:--- | :--- | :--- | :--- 
**Update Interval** | 15 | All | Device polling interval in seconds.
**Reverse Horizontal Swing Angle** | False | All | Reverse the order of horizontal swing angles from left-to-right to right-to-left.
**Temperature Step** | 1.0 | All | Step size for temperature set point.
**Maximum Connection Lifetime** | Empty | All | Limit the time (in seconds) a connection to the device will be used before reconnecting. If left blank, the connection will persist indefinitely. If your device disconnects at regular intervals, set this to a value below the interval.
**Device Capability Overrides** | Empty | All | Override or extend the device's reported capabilities. See below for more information.
**Beep** | True | AC | Enable beep on setting changes.
**Fan Speed Step** | 1 | AC | Step size for custom fan speeds.
**Energy Sensor Format > Data Format** | BCD | AC | Select the data format for decoding energy data from the device.
**Energy Sensor Format > Scale** | 1.0 | AC | Select the data scale for reporting energy data from the device.
**Power Sensor Format > Data Format** | BCD | AC | Select the data format for decoding power data from the device.
**Power Sensor Format > Scale** | 1.0 | AC | Select the data scale for reporting power data from the device.
**Workarounds > Use Fan-only Workaround** | False | AC | Enable this option if device updates cause the device to turn on and switch to fan-only.

### Device Capability Overrides
Device capability overrides are an advanced feature that allows you to explicitly define or adjust the capabilities reported by a device. These overrides do **not** enable new functionality. Overrides are intended only to correct or refine incorrectly reported capabilities.

Overrides are specified as YAML key-value pairs. Only the specified keys are affected, any keys not included in the override will retain their existing values. Overrides can either be merged with the detected capabilities or fully replace them.

Refer to the `_SUPPORTED_CAPABILITY_OVERRIDES` property in msmart-ng for supported override keys.

- [AC Device](https://github.com/mill1000/midea-msmart/blob/main/msmart/device/AC/device.py)
- [CC Device](https://github.com/mill1000/midea-msmart/blob/main/msmart/device/CC/device.py)

Example:
```yaml
min_target_temperature: 16
max_target_temperature: 30
supported_modes:
  - AUTO
  - COOL
  - DRY
  - HEAT
supported_capabilities:
  - CUSTOM_FAN_SPEED
  - ECO
  - FREEZE_PROTECTION
  - TURBO
  - IECO
```

### AC Options
![Integration Options](docs/ac_options.png)


### CC Options
![Integration Options](docs/cc_options.png)

## Resolving Connectivity Issues
Some users have reported issue with their devices periodically becoming unavailable, and with logs full of warnings and errors. This is almost always due to the device terminating the existing connection and briefly rejecting new connections. 

It can usually be resolved by setting the `Maximum Connection Lifetime` to a value of about 90 seconds.

## Getting Device Info
Use [msmart-ng](https://github.com/mill1000/midea-msmart) to obtain device information.
```shell
pip install msmart-ng
msmart-ng discover
```
Check the output to ensure the type is 0xAC and the `supported` property is True.

## Gratitude
This project is a fork of [mac-zhou/midea-ac-py](https://github.com/mac-zhou/midea-ac-py), and builds upon the work of:
* [NeoAcheron/midea-ac-py](https://github.com/NeoAcheron/midea-ac-py)
* [andersonshatch/midea-ac-py](https://github.com/andersonshatch/midea-ac-py)
* [yitsushi/midea-air-condition](https://github.com/yitsushi/midea-air-condition)

