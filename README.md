# TeslaPilot

TeslaPilot is a hobby fork of [comma.ai openpilot](https://github.com/commaai/openpilot). It should work on any car comma supports, but it's built to give you a great experience on Tesla. This is the `rebase` branch, which follows comma's master closely and carries every TeslaPilot feature on top of it.

This is a one-person project. There's no support, and you install it at your own risk.

## Version

The fork reports version **1.0** and is synced with comma openpilot **1.0** (`5df3948e3`). It needs **AGNOS 20.8**, the same OS comma's 1.0 uses, and installs it on the first boot if your comma needs it.

## What openpilot 1.0 brings

The headline of 1.0 is **Autospeed**. On cars where openpilot controls gas and brake, it now picks the speed to drive from the scene. It stops at red lights and goes on green, slows down for curves, and adjusts to the traffic around you. This used to be Experimental mode. It's now out of beta and always on, and your set speed works as a maximum that openpilot won't go over.

The driving personalities were retuned so that relaxed, standard and aggressive feel more distinct. Sleep detection is always on. The comma four UI got a round of polish, including lighter onroad shadows, a retuned driver face indicator, and a fix so the comma stays on Home after a quick ignition cycle. The small driving model is now the Scarab model, and the big model is Springbock.

## Every TeslaPilot feature is kept

Moving to 1.0 doesn't remove anything. Every feature below works alongside Autospeed and the rest of 1.0.

- **MADS** (from sunnypilot): steering can stay engaged on its own while you handle gas and brake, and driver monitoring stays at least as strict as stock while it does.
- **Scroll wheel disengage** (Tesla): stalkless Teslas can press the right scroll wheel to disengage.
- **Cooperative steering** (Tesla): you can nudge the wheel while engaged and openpilot steers with you. Grab it firmly and it still disengages.
- **Auto lane change** (from sunnypilot): off by default. When it's on, the blinker alone starts a lane change above 25 mph if the lane is clear.
- **Step aside for Tesla FSD** (Tesla): on by default. When Autosteer, FSD or Summon is selected or active, TeslaPilot sends nothing to the car until you're back on TACC.
- **Tesla theme**: a custom onroad view with a compass, a choice of compass size, and Tesla Autopilot blue or openpilot green lane lines.
- **Drive summary and stats**: a trip card at the end of each drive and day and week stats on Home, all kept on your device.
- **Jetlink big model**: run a large driving model on an attached Jetson, Mac or iPhone, with a model manager to pick the model.
- **Reliable installs**: runtime assets ship as normal files, so a fresh install never stalls on missing Git LFS files.

## Longitudinal control (gas and brake)

TeslaPilot keeps comma's behavior here exactly. openpilot longitudinal control, and with it Autospeed, is on by default only on cars where comma supports openpilot longitudinal out of the box. On every other car it's an optional developer setting, the same as stock openpilot, and the car's own adaptive cruise handles gas and brake until you turn it on.

Tesla is one of those other cars. Out of the box, Tesla's TACC handles gas and brake and openpilot steers. To let openpilot drive the speed, go to **Settings, developer, alpha longitudinal** and confirm. openpilot restarts if the car is on, and the toggle can't be changed while engaged. comma warns that alpha longitudinal may disable the car's Automatic Emergency Braking, so read that warning before you turn it on. Pressing the brake always disengages openpilot. To go back to Tesla's own TACC, turn **alpha longitudinal** off in the same place.

## Install

On the comma's setup screen, pick **Custom Software** and enter:

```
installer.comma.ai/Memberoffoxhound/rebase
```

This branch follows comma's master and can change often. For the tested build, use `installer.comma.ai/Memberoffoxhound/release`. Branch names are case sensitive. To go back to stock openpilot, enter `openpilot.comma.ai`.

## User data

By default, TeslaPilot uploads driving data to comma's servers, just like stock openpilot, and you can see it in [comma connect](https://connect.comma.ai/). This covers the road cameras, CAN, GPS, IMU and system logs, while the driver camera and microphone are logged only if you turn them on in settings. You can turn data collection off, and by using TeslaPilot you agree to [comma's Privacy Policy](https://comma.ai/privacy).

## Credits and license

TeslaPilot builds on comma's openpilot and ports work from sunnypilot, zoompilot and the Tesla openpilot community. Each ported feature keeps its source's license, see LICENSE, LICENSE.sunnypilot and LICENSE.zoompilot.

**THIS IS ALPHA QUALITY SOFTWARE FOR RESEARCH PURPOSES ONLY. THIS IS NOT A PRODUCT. YOU ARE RESPONSIBLE FOR COMPLYING WITH LOCAL LAWS AND REGULATIONS. NO WARRANTY EXPRESSED OR IMPLIED.**
