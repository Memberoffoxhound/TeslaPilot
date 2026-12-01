> User-facing README: [README.md](README.md). This file is Highland working notes only.

# TeslaPilot: Highland

These notes describe **Highland-Dev**: version **0.11.24**, synced through comma master `4bd73298e` (openpilot **0.11.4**).

AGNOS is **20.6** (`launch_env.sh`). The first boot on an older OS flashes it. Other branches may use different versions.

## opendbc pin

`.gitmodules` points `opendbc_repo` at `Memberoffoxhound/TeslaPilot-opendbc` (same-org sibling, not commaai/opendbc; Tesla 3-bit / coop steering cannot live on comma's SHA).

Structure matches comma: gitlink SHA is what ships, not the branch tip. The SHA is **comma openpilot master's opendbc pin plus Tesla-only commits**:

- comma base: `5cb4ca34` (the pin in comma master `4bd73298e`)
- extras: 3-bit `DAS_steeringControlType`, cooperative steering, scroll-wheel cancel, local EPS fingerprint overlay after stock identification

```bash
cd opendbc_repo
git fetch origin
git checkout <gitlink SHA>
cd ..
git add opendbc_repo
git commit -m "opendbc: bump Highland (comma pin + Tesla extras)"
```

Current gitlink: `39a6559c` (comma `5cb4ca34` merged into the Highland changes).

## Fingerprint

Stock recognition runs first. Unknown cars remain onroad in dashcam mode. The UI can save a Model 3/Y EPS reply in `/data/teslapilot/fingerprints/tesla-fw-v1.json`; normal firmware matching uses it after restart. No platform is forced.

## Params

| Param | Default | Meaning |
|---|---|---|
| `AutoLaneChangeEnabled` | off | Nudgeless lane change >45 mph, 0.75 s after the blinker, once Tesla BSM is clear. Warning + slide-to-enable. rav4kumar / sunnypilot. |
| `LaneColor` | tesla | `0` Openpilot green, `1` Tesla Autopilot blue (lanes, wheel, confidence, compass, DM). |
| `CompassSize` | small | Custom UI only. `0` small left, `1` large top-right. |
| `TeslaStepAside` | on | While Tesla Autosteer/FSD is selected (not TACC) or Autopilot/FSD/Summon is active, openpilot goes passive before CarParams: `noOutput`, relay never closes. 5 s alert, then display off (touch wakes). Back via onroad cycle once Tesla is idle on TACC 3 s and in P or cruise off. `TeslaSteppedAside` (cleared on ignition) is the per-drive state. See `selfdrive/car/tesla_step_aside.py`. |
| `ParkOffroad` | off | "Go Offroad in Park" (warning confirm; also sets `DriveSummary`). After R/D this ignition cycle, Park held 3 s, not engaged → normal offroad. Only R/D returns onroad (new route); ignitionCan staying on never does. Ignition off ≥ 5 s clears it. No gear frames 2 s → stock until the next ignition cycle. Summon/Autopark stays offroad. `selfdrive/car/park_offroad.py` (parkd), hardwared `not_parked`. |
| `ParkOffroadState` | 0 | parkd's output: 0 none, 1 parking, 2 parked. Cleared on manager start only, re-asserted every second. |
| `DriveSummary` | off | Trip card as the onroad page when a trip ends (stopped, ≥ 0.1 mi / 30 s); stock scroll to home after 20 s (`SHOW_S`) or a tap; swipe back to see it until the next drive. With `ParkOffroad`: up at the first Park sample with brightness held, and R/D skips `ONROAD_DELAY` and the brightness ramp. Any car; see PORTING.md. |
| `DriveSummaryLast` | none | The one trip-stats store (JSON): 400 days of totals, lifetime, best stretch, best streak, last drive, drives not stored yet. See `selfdrive/ui/tripstats/README.md`. |
| `Timezone` | none | Time zone for trip-stats days, looked up from `LastGPSPosition` in the offline 190 KB map (`tzgrid.bin`). The system zone is used until the first GPS fix. Written off the UI thread. There is no manual override. |

## Trip stats

Trip stats live in one param, `DriveSummaryLast`, written by one recorder in the UI (`selfdrive/ui/tripstats`). Home's Day / Week, the card, Statistics and the web page all read the same numbers from it. There are no qlog scans, no `/data` files and no background jobs.

A drive is saved every 30 s while it runs. If power is cut, it closes at its last save, and its card comes up once at the next start as "last trip summary".

Days follow the device's time zone. GPS gives the position, `tzgrid.bin` turns it into a zone, and the zone goes in `Timezone`. With no GPS fix yet, the system zone is used. Each drive is saved with its end time and the zone offset at that moment, so a later zone change never moves it. A drive that ends on a wrong clock waits until the clock is valid. Weeks start on the local first day of the week for the `Timezone` zone's country (`weekstart.json`, from CLDR), or Sunday with no GPS zone. Details: `selfdrive/ui/tripstats/README.md`.

Older builds left `/data/trip_stats.json`, `/data/trip_seed_cache.json`, `/data/trip_meter.json` and
`/data/trip_*.lock` behind. Nothing reads them now, and they are safe to delete.

## Alpha longitudinal (stock)

For a recognized Tesla, stock master sets `alphaLongitudinalAvailable = True`.

- Visible on development branches (`AlphaLongitudinalEnabled` is `DEVELOPMENT_ONLY`).
- Can change onroad while not engaged. Cannot while engaged.
- Change requests an onroad cycle (`OnroadCycleRequested`) so panda safety reinits.

Tesla stock ACC until this is on. Experimental is gated on openpilot long.

## Screenshots / LAN

Hold display 3s → `/data/media/0/screenshots`. Web GUI `system/webgui` on **8089**, runs at boot (manager `RestartingPythonProcess`, always_run), no auth: stats, screenshots.

## Jetlink

`jetlink_repo` is pinned at `9cfde98` (**v0.9.0**, adapter API 4). The comma, Jetson and phone runtime versions must agree.

- `selfdrive/jetlink_adapter` uses Jetlink's `Stock` adapter and `Hooks`; keep it aligned with zoompilot's porting guide.
- **Settings → models** is zoompilot's mici panel (`mici/layouts/settings/models.py`, `ui/model_info.py`), big models only: select model, cancel download, the **jetlink** Off/USB/iOS setting (`JetlinkLink`, never auto-detected, hidden beside a chestnut), refresh models and clear cache. There is no charge-phone control; `JetlinkChargePhone` remains default-off because Jetlink's keys require it.
- The model manager is zoompilot's (`sunnypilot/models`, process `models_manager`, offroad only, publishes `modelManagerSP`). With a chestnut fitted or seen (`ChestnutSeen`, latched by hardwared) the big-model list is sunnypilot's `driving_models_chestnut_v28` and the pick's prebuilt SPTGPLN1 file downloads to `Paths.model_root()` (`/data/media/0/models`); an empty slot downloads the Default (Light Speed 2). Without a chestnut the list is Jetlink's index (`jetlink_adapter.big_catalog`) and nothing downloads on the comma. `BigCatalogCache` refetches once when the hardware flips. Clear cache keeps only the pick's files.
- modeld loads the downloaded pick through zoompilot's `plain_jit.py` loader, then the bundled big model if it was pulled by hand, then the small model. Nothing compiles on the comma.
- Jetlink's `Status` and `/dev/shm/jetlink/modeld.json` feed the existing chestnut icons. Waiting is dim; active is green.
- selfdrived reports available/lost/active events (`log.capnp` @107 to 109; Tesla step-aside is @106). A swap briefly blocks entry with `bigModelLoading`; link events do not disengage.
- hardwared reports an unavailable accelerator and coordinates shutdown. The launch hook stops USB-C charging while the link is enabled; turning ADB on turns Jetlink off.
- modeld retains the stock USB-host exclusion when detecting a chestnut cable and publishes `lat_delay` for the joining model.

## CommaView

Like sunnypilot, this tree carries no CommaView code, toggle or daemon. CommaView's external installer owns its UI patch, runtime and boot hook.

## Git LFS

Every file comma keeps in LFS is a normal git blob here (`.gitattributes` exempts it), with two exceptions. The AGNOS updater (`common/hardware/comma/updater`) stays in LFS like comma: updated runs `tools/lfs.sh pull` (comma's Hugging Face store `commaai/openpilot-lfs`) before it finalizes an update, so the device gets the real binary. The chestnut-only `models/big_driving_tinygrad.pkl` (776 MB, over GitHub's 100 MB limit) stays in LFS like comma, but neither launch nor updated pulls it: a chestnut runs the model manager's download instead. `chestnut_compiled()` is false while it is a pointer, so modeld never loads a placeholder. Its warps (`big_driving_warp_*.pkl`) are normal blobs, which downloaded models use.

`python3 scripts/teslapilot_lfs.py` checks this (`--fix` converts newly added LFS files). `selfdrive/test/test_no_lfs_pointers.py` runs it in the test suite.

## Tesla step aside

When Tesla's Self-Driving selection is Autosteer or FSD (anything but TACC), or stock Autopilot, FSD or Autopark is active, TeslaPilot goes passive: card publishes CarParams with `passive=True` and safetyModel `noOutput`, so the panda never closes the harness relay and Tesla's frames pass through unchanged. The UI shows "Tesla FSD/Autopilot active" for about 5 s, then turns the display off (touch wakes it). When Tesla is back on TACC and idle, TeslaPilot comes back through an onroad cycle (`OnroadCycleRequested`), with no reboot.

It is decided at startup, before CarParams. On route `3e2de7ed673817c2/0000000d` the car was driving itself on FSD from power-on. The panda stayed in ELM327 (relay open) until card and selfdrived had started, about 9.8 s later. Then it switched to tesla safety mode, which blocks AP's `DAS_steeringControl` (type 4 = FSD) and puts TeslaPilot's own frames on the car's bus. FSD stopped 2.4 s later. The relay is open during fingerprinting and the AP's frames (bus 2) are on CAN, so card can see Tesla in charge before it ever asks for tesla safety mode.

Signals, all from the AP side (bus 2) except `DI_state` (bus 0):

- Active (verified on the route above): `DAS_status.DAS_autopilotState` in 3 to 6 (`ACTIVE_*`) or 8 (`ABORTING`); `DAS_steeringControl.DAS_steeringControlType == 4` (FSD); `DI_state.DI_autoparkState` in 2/3/4/5/7/9 (not verified on HW4: no Summon log).
- Selected but idle (heuristic, from one FSD route against 31 TACC segments): `DAS_control.DAS_accState == 13` (`ACC_CANCEL_GENERIC_SILENT`) for at least 1.5 s. With FSD selected it reads 13 for the whole route, including parked after FSD stopped. With TACC selected it reads 0 (`ACC_CANCEL_GENERIC`) idle and 4 (`ACC_ON`) cruising, with 13 only in blips of at most 0.41 s (the scroll-wheel cancel). Also `DAS_status.DAS_autopilotState == 2` (`AVAILABLE`) held 2 s: seen with FSD selected while parked, never in 31 TACC segments (always 1).
- `DAS_settings.DAS_autosteerEnabled` is not used: it read 0 throughout FSD, and `DAS_settings` was byte-identical between the FSD and TACC routes.

Params keys are read tolerantly (`common/params_compat.py`): a prebuilt params library older than these keys falls back to the raw params file.

## Safety

Does not touch driver monitoring, actuation checks, or panda safety. See [SAFETY.md](SAFETY.md).
