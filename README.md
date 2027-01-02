# Faceboard Muse

This app sends Muse speech text to Faceboard.
Faceboard keeps its board and buttons. This app changes only the caption.

## Local relay

In persistent mode this adapter is a local server that embeds the
faceboard-relay protocol kernel (`faceboard_muse/relay.py`).
Faceboard dials `http://127.0.0.1:8787` and stays connected; the
microphone button is managed by this local relay, and browser
operation intents use the same envelope (intent, acceptance
number, result, state flow) as Dot over https to the ze relay.
Override the port with `FACEBOARD_RELAY_PORT`; set
`FACEBOARD_RELAY_TOKEN` to require a bearer token. Only one local
relay (Muse or Gemini) should listen at a time.

## Run with npm

Use Node.js 24 or later and Python 3.11 or later.
The npm command uses the Python app in this package.
It does not install Python, Muse SDK or system libraries.
Use the same Python environment as your paired Muse SDK.

```sh
npx faceboard-muse@latest --help
npx faceboard-muse@latest --demo
FACEBOARD_MUSE_PYTHON=/path/to/sdk/venv/bin/python npx faceboard-muse@latest --vm-id YOUR_VM_ID --persistent
```

The default is `python3` on Linux/macOS and `python` on Windows.
Set `FACEBOARD_MUSE_PYTHON` to the SDK Python if needed.
The launcher does not change your pairing or store your login.
The Muse SDK is needed only for live calls.

Use the state directory of your existing paired Muse service.
If that service sets `MUSEGADGET_STATE_DIR`, set the same value
in your shell before you run Faceboard Muse.
Do not copy pairing files or tokens. Do not pair again.
If the pairing or VM is not ready, the microphone button returns
to the waiting state. Fix the setup and press it again.
The app logs a short warning without credentials.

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
The microphone-button to caption path was verified on a real device
(ThinkPad) on 2026-12-29: pressing the button started a call and the
actual speech text reached the Faceboard caption.

## Persistent microphone button

Use Faceboard with the overlay API. Faceboard 1.0.6 only supports the
one-call command above.

```sh
python -m faceboard_muse --vm-id YOUR_VM_ID --persistent
```

Click the microphone button to start a call. During a call the same
place becomes a × button; pressing it ends the call, shows
おやすみなさい, and returns to the waiting screen (the opposite of
the wake word). The × button is already there while 接続中…, so
startup can be cancelled the same way. The microphone button comes
back after the call ends. The caption stays in the overlay
when the board changes. The app does not edit a board; in persistent
mode it owns the overlay controls only; the screen's normal answer
buttons are left untouched.

The microphone and caption live in the Faceboard `/overlay`, not in the
screen answer buttons. The microphone button is
`{"id":"microphone","label":"マイク","icon":"microphone","enabled":true}`
while waiting, and `{"id":"microphone","label":"×","enabled":true}`
during a call (text label, no icon key, because current Faceboard
only knows the microphone icon and rejects unknown icons), as
supported by Faceboard #25
(compact overlay controls). Faceboard #25 draws `icon:"microphone"` as
an icon-only (🎤) button; the label is only the accessible name and is
not shown as text. While waiting the screen shows idle/待機中. After a
press the screen shows 接続中… while the VM lookup and Noise transport
start, then speaking/通話中 once the transport is ready; transcript
events (`TranscriptDelta` / `TranscriptDone`) update the overlay
caption, and the screen returns to idle/待機中 when the call ends.
A manual press gets a 20 second speech window (the wake word keeps
5 seconds), because the startup time used to eat the whole window
and end the call as `no_speech`. The VM lookup is warmed and cached
(120 seconds, refreshed every 60 seconds) while waiting, so a press
does not pay for it. The link session/transport is still created per
call and stopped with it: reusing a stopped session, or holding an
idle transport open, is not a safe SDK contract. Press, detect,
ready, × (`end_press`), and `no_speech` timestamps are logged as
`faceboard-muse timing event=... at=... manual=...` lines, which
systemd captures in the journal. A `faceboard-muse call_end reason=...`
line records a fixed SDK termination reason and elapsed seconds. It
helps distinguish the SDK idle/overall deadline, remote stop, end
of stream, no speech, cancellation, and failure from a display issue.
Unrecognized SDK values are logged as `unknown`; no transcript,
identifiers, or SDK error messages are recorded in this line. To check
an unexpected return to waiting, use `journalctl --user -u faceboard-muse.service`.
The overlay caption carries the
transcript only: state (接続中…/通話中/待機中) goes through
`POST /status`, so a state update never replaces the subtitle.
Only the newest phrase is published, never the cumulative
transcript: sending the whole text showed the same sentence twice
(「100。」/「100。100。」 alternating, swaying left and right).
Caption updates do not flicker: the previous sentence stays until
the next one has text (no empty flash), cumulative transcript
deltas replace instead of duplicating, rapid updates coalesce
(120 ms) with the final `TranscriptDone` text published
immediately in full, and the same caption is never redrawn.
Caption size/contrast/position are rendered by Faceboard's overlay
CSS, not by this app. Registering the
microphone removes earlier microphone registrations (including the
legacy `mic` id and any other button with the microphone icon)
through the overlay API, so only one microphone button is shown. If
an old ad-hoc script keeps re-registering a legacy microphone, stop
that script itself; do not clear the screen's answer buttons. The
status update (`POST /status`) sends only `id`, `face`, and
`caption` — Faceboard rejects any other key with HTTP 400 — so
normal answer buttons stay in place during and after a call.

Add `--wake-word` to listen for Hey Muse and the button at the same time.

```sh
python -m faceboard_muse --vm-id YOUR_VM_ID --persistent --wake-word
```

Use the official SDK wake-word dependencies for this mode. The SDK reads audio
locally while it waits. After you click or say Hey Muse, the SDK sends a call
with up to one second of pre-roll audio. The wake word may detect a false wake.
Only use this mode when you want this behavior. The two triggers share one
microphone and one call. The app does not start a call just because it connects
to Faceboard again. Press Ctrl+C to stop it.

Verified on real hardware on 2026-12-29: the microphone button started
a Muse voice call, `VoiceCall` `on_event` transcript events reached the
Faceboard caption, and the button was usable again after the call.
`tests/test_caption_path.py` covers this path with dummy speech text.

### Reproduce from this repository alone

No extra device script is needed. The verified path is implemented in
this repository:

- `faceboard_muse/persistent.py`: registers the microphone button,
  waits for a press, disables the button during the call, and re-arms
  it afterwards.
- `faceboard_muse/live.py`: opens the SDK link session with
  `app_id='hatch-web'` (required; the call does not start without it),
  creates `VoiceCall(..., on_event=...)` (forwarding to
  `bridge.on_event`, logging `no_speech`), and runs it as
  `call.run(audio.frames(), audio, realtime_input=True)` in that
  argument order.
- `faceboard_muse/bridge.py`: receives `TranscriptDelta` /
  `TranscriptDone` events in `Bridge.on_event` and publishes the text
  as the Faceboard caption (`POST /status`, or the overlay caption in
  persistent mode).

To reproduce on a paired device:

1. Start Faceboard (with the overlay API for persistent mode).
2. Install the official Muse Linux SDK voice extra and this app in
   the same Python environment, as above. Pairing and credentials stay
   inside the SDK; this app never reads or stores credential values
   itself, and none belong in this repository.
3. Run `python -m faceboard_muse --vm-id YOUR_VM_ID --persistent`.
4. Press the microphone button and speak. The caption shows the actual
   speech text, the button is disabled during the call, and it becomes
   usable again after the call ends.

`tests/test_live.py` pins the `app_id`, the `on_event` wiring, and the
`call.run` argument order with dummy values only.

## Speaking avatar

Export the speaking Board JSON from Faceboard UI to a file. Use the
`speakingAvatarBoard` export. Do not copy the face design into this app.

```sh
python -m faceboard_muse --vm-id YOUR_VM_ID --persistent --wake-word --avatar-board speaking-avatar.json
```

The overlay shows the avatar while the SDK queues audible speech. The app
uses the audio output queue and device latency to estimate the end of speech.
It hides the avatar when the audio stops or the call ends. The timing still
needs a test on real audio hardware.

## Test the overlay

Use a Faceboard build with the overlay API and a speaking avatar JSON file
from Faceboard UI.

```sh
FACEBOARD_OVERLAY_PACKAGE=/path/to/faceboard \
FACEBOARD_AVATAR_BOARD=/path/to/speaking-avatar.json \
node tests/overlay-integration.mjs
```

This test uses fake audio, two real browser button presses, and a real local
Faceboard server. It does not start a Muse call.


## Release

Run CI on main before publishing.
The first release needs the package owner to log in to npm and publish
the checked package with `npm publish --access public` (2FA).
Then set up npm trusted publishing for this repository and
`publish.yml`. Do not add an npm token to GitHub.
Push a version tag such as `v0.1.1` only after main CI passes.
The workflow checks the tag, runs tests and publishes the package.
