# Faceboard Muse

This app sends Muse speech text to Faceboard.
Faceboard keeps its board and buttons. This app changes only the caption.

## Try it

Start Faceboard on port 2525. Use Faceboard 1.0.6 or later.

Run this command with Python 3.11 or later:

```sh
python -m faceboard_muse --demo
```

The demo sends test text. It does not call Muse.

## Use Muse

Install the official Muse Linux SDK with its voice extra in the same Python environment.
The SDK needs PortAudio and a working microphone and speaker.
Use Python from the existing SDK environment.
Install this app with `python -m pip install .` in that environment.
Pair your device with Muse first. This app does not change your pairing.
Use your own VM ID.

```sh
python -m faceboard_muse --vm-id YOUR_VM_ID
```

The command starts a live call. Press Ctrl+C to stop it.
Use `--port 2525` to set the Faceboard port.
The app uses only the local Faceboard HTTP API.

## Test

```sh
python -m pip install coverage
coverage run -m unittest discover -s tests
coverage report
```

The mock tests check the SDK events and HTTP API.
The browser test uses Faceboard 1.0.6 and Chromium.

```sh
npm ci
npx playwright install chromium
npm test
```

The tests use no live Muse call.
A real Muse device needs a separate test.
