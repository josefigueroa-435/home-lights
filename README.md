# Home Lights

Control **C by GE / Cync Bluetooth lights** from a Windows laptop. You don't need a hub, a bridge or Alexa.

The laptop's Bluetooth connects to one bulb. The bulbs pass commands to each other (a Telink mesh), so every light in the home is reachable through that one connection.

## First run

1. Run `Install requirements.bat` once. It installs bleak, cryptography and requests.
2. Start `Home Lights.bat`. `Make desktop shortcut.bat` puts a shortcut on the desktop.
3. Click **Sign in to Cync…** and use the email and password from the Cync (or C by GE) phone app. Cync emails a code; type it in.
   - This happens once. The app downloads the light names and the home's Bluetooth key into `data/lights.json`.
   - The password and the sign-in token are never saved.
4. After that the app finds a lamp nearby and connects by itself. No internet is needed.

`Home Lights (demo).bat` opens the app with **SIMULATED** lights, so you can try it without Bluetooth or an account.

## What it does

- **All lights:** all on or off, brightness, and warm-to-cool white.
- **Scenes:** four built-in scenes (Bright, Reading, Relax, Night light) and any you save from the current state.
- **Each light:** on/off switch, brightness, and warmth if the bulb has tunable white. Colour bulbs also get a colour picker.
- **Rooms:** lights are grouped by the rooms set up in the Cync app.
- **Status:** each light shows what it reported last. It says "Not responding" if it went quiet, for example when the wall switch is off.

## Good to know

- Only one device can hold the Bluetooth link to the lights at a time. Close the Cync app on your phone if the laptop can't connect.
- Range is ordinary Bluetooth range, about 10 m. The laptop needs to be near at least one lamp.
- If you reset or re-add lights in the Cync app, use **Sign in again** to download the new key.
- **Alexa** can only reach these Bluetooth bulbs through a Wi-Fi Cync device (C-Reach bridge, Wi-Fi plug, switch or bulb) in the same home.

## Updates

The app checks `release.json` in the public repository at start-up. If there is a new version, it offers it in a blue bar. See `updater.py`; releases are made with `tools/publish.py`.

## Credits

The Bluetooth protocol follows these open-source projects:

- [google/python-dimond](https://github.com/google/python-dimond) (Apache-2.0)
- [juanboro/cync2mqtt](https://github.com/juanboro/cync2mqtt)
- [nikshriv/cync_lights](https://github.com/nikshriv/cync_lights)
- [google/python-laurel](https://github.com/google/python-laurel)

`test_telink.py` checks the port byte-for-byte against python-dimond's functions.
