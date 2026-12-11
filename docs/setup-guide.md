# Setup and test guide (v2)

Three parts: **(A)** the AWS side from CloudShell, **(B)** the Android app on your phone, and
**(C)** Android Auto on the laptop emulator (DHU) and in the car. Part D lists what to say and what
you should see. Daily stop/start and troubleshooting come at the end.

You need: the personal AWS account (CloudShell in **ap-south-1**), an Android phone (Android 8 or
newer; Android 12+ recommended for car audio routing), the authenticator app you used for v1, and
for part C a laptop with Android Studio and a USB cable.

---

## A. AWS (CloudShell, ~20 minutes)

### A1. Get the new version

```bash
cd ~/race_ai_assist_demo
git pull
make setup-deploy
```

If the repository is private, `git pull` asks for a GitHub token (Settings → Developer settings →
Personal access tokens, read access to the repo).

### A2. Preflight

```bash
make preflight
```

Expected:

- `PASS bedrockRegion ap-northeast-1 hosts Nova 2 Sonic` and `PASS amazon.nova-2-sonic-v1:0: ACTIVE`.
- `PASS reasoner global.anthropic.claude-sonnet-4-6 answers`, **or** a `WARN` telling you to submit
  the Anthropic use-case form (next step). Without the form the demo still works: complex questions
  are answered by the fallback model (Nova Lite).
- `WARN v1 IoT certificate still attached …`: fine, `make deploy` removes it.

### A3. Enable Claude Sonnet (once per account, optional but recommended)

1. AWS console → switch region to **Asia Pacific (Tokyo)** → **Amazon Bedrock** → **Model catalog**.
2. Open **Claude Sonnet 4.6** (Anthropic) → **Submit use case details** (company "personal / demo",
   use case "vehicle dynamics voice assistant demo") → submit.
3. Wait ~15 minutes, then run `make preflight` again until the reasoner line is `PASS`.

### A4. Deploy

```bash
make deploy
```

- First it deletes the v1 IoT certificate. Then CloudFormation removes the web app, API, Lambda,
  DynamoDB and IoT resources. It creates the two KVS signaling channels and the gateway instance,
  and it replaces the CCU instance.
- Your Cognito user pool and users stay, including the TOTP authenticator entry.
- The stack finishes in ~10 minutes. The gateway then builds its container on first boot, which
  takes about 5 more minutes. The CCU installs its services in parallel.
- CloudShell timed out? Run `make deploy` again. It continues where it stopped.

### A5. Check the cloud side

```bash
make status      # both instances "running"
make selftest    # on the gateway, with its own role
```

`make selftest` must end with `SELFTEST OK`. It shows the transcript Sonic produced for a typed
question, `audio received: … s` (speech came back), and the reasoner's JSON answer. If it says
`NOTE: Claude Sonnet is not usable yet`, finish A3.

```bash
make logs        # gateway: "vehicle hello: {'ccu_id': 'ccu-sim-01', …}"  → CCU is connected
                 # CCU:     "data channel open; tool tunnel ready"
```

### A6. App configuration and user

```bash
make app-config  # prints one JSON line: region, user pool, app client, identity pool, channel ARN
```

Send that line to your phone (e-mail it to yourself or use a chat with yourself). It contains ids and
an ARN, nothing secret. For another person: `make user EMAIL=colleague@example.com`.

---

## B. Android app on the phone

### B1. Get the APK

GitHub → repository → **Actions** → latest green **ci** run on `main` → **Artifacts** →
**vdvc-voice-debug-apk** → download, unzip → `app-debug.apk`.
(With the GitHub CLI: `gh run download --name vdvc-voice-debug-apk`.)

### B2. Install

- Copy the APK to the phone and open it. Allow **Install unknown apps** for the file manager or
  browser when Android asks. Or, with USB debugging enabled, run `adb install -r app-debug.apk`.
- The app is called **VDVC Voice**.

### B3. First start

1. Paste the JSON line from A6 → **Save configuration**.
2. **Sign in** with your e-mail and password, then the 6-digit code from your authenticator app.
   New users go through two extra steps: first a new password, then TOTP setup (the app shows a
   key to add to the authenticator app).
3. Allow **microphone**, **notifications** and **nearby devices** (Bluetooth, used to route audio to the car).

The app keeps an encrypted refresh token (Android Keystore) for 30 days, so later you can start
a session from the car without typing anything.

### B4. First conversation (phone only, over GSM or Wi-Fi)

1. Tap **Talk**. The status goes `connecting – signing in` → `contacting the cloud` →
   `waiting for the voice gateway` → `listening`. The *Vehicle* section shows `online` and the
   five levels.
2. Say *"Set traction control to six."* Jarvis answers. *Last tool call* shows
   `adjust_vehicle_dynamics: applied (… ms) Done. Traction Control from level 4 to 6.`, and the
   levels change.
3. No microphone at hand? Type into *type a command instead of speaking* → **Send text**.
4. Tap **Stop** when you are done. A session also ends by itself after 7.5 minutes (Bedrock's stream
   limit is 8 minutes); tap **Talk** again to continue.

To watch the CAN side at the same time, use `make can-ui-allow IP=<your laptop IP>`, then
`make can-ui-password` (direct access). Or use `make can-ui` (SSM tunnel). The CAN trace shows
0x3A0 going out and 0x3A1 coming back for each command.

---

## C. Android Auto

The app uses the Car App Library (category IOT, PaneTemplate). Sideloaded apps only appear in Android
Auto after you enable **Unknown sources**:

**On the phone, once:** Android Auto settings → scroll down → tap **Version** 10 times → **OK**
(developer mode) → ⋮ menu → **Developer settings** → enable **Unknown sources**.

### C1. On the laptop: Desktop Head Unit (DHU)

1. Android Studio → **SDK Manager** → *SDK Tools* → tick **Android Auto Desktop Head Unit Emulator** → Apply.
2. On the phone: Android Auto → ⋮ → **Start head unit server**. Connect the phone over USB (USB debugging on).
3. On the laptop:
   ```bash
   adb forward tcp:5277 tcp:5277
   cd "$ANDROID_HOME/extras/google/auto"   # Windows: %LOCALAPPDATA%\Android\Sdk\extras\google\auto
   ./desktop-head-unit                      # Windows: desktop-head-unit.exe
   ```
4. In the DHU window, open the app launcher → **VDVC Voice** → **Talk**. The DHU uses the laptop's
   microphone and speakers (`desktop-head-unit --usb` can help if it does not connect).
   The car screen shows status, *You*, *Jarvis* and *Levels*, refreshed as the conversation goes.

### C2. In the car

1. Phone paired with the car over Bluetooth (hands-free) and connected to Android Auto (USB or wireless),
   with *Unknown sources* enabled as above.
2. Car screen → app launcher → **VDVC Voice** → **Talk**. The first time, Android may ask for the
   microphone on the phone; allow it.
3. Audio: the app selects the **Bluetooth hands-free device** as its communication device. You talk
   to the car's microphone and hear Jarvis through the car speakers, like a phone call. If the car offers
   no hands-free route, it falls back to a wired/USB headset or the phone's loudspeaker.
4. Mobile data: about 10 kB/s while a session is active (Opus voice both ways), roughly 35 MB per hour.

Safety: while the car is moving, only use voice. The car screen deliberately has a single Talk/Stop button.
For anything that lowers stability (ESP or traction control below 1), Jarvis asks for "confirm", and the CCU
refuses ESP off above 60 km/h. The simulated speed can be changed in the CAN UI.

---

## D. Test script and expected results

| Say | Tool (Sonic → CCU) | Expected answer / CAN |
|---|---|---|
| "Set traction control to six" | `adjust_vehicle_dynamics` set 6 | applied; 0x3A0 TrcCtrlLvlReq 4→6, 0x3A1 TrcCtrlLvlSts 6 |
| "Increase brake balance by two" | increase 2 (resolved on the CCU: 6→8) | applied |
| "The car understeers, sharper steering please" | steering_response increase 1 | applied 7→8 |
| "Activate the wet track setup" | `apply_preset` wet_track | five signals change in one frame |
| "Switch ESP off" | set 0 → `needs_confirmation` | Jarvis asks you to say "confirm"; nothing on CAN yet |
| "Confirm" | `confirm_pending_action` | applied with EspOffConfirmed = 1 (rejected above 60 km/h) |
| "Undo that" | `cancel_last_command` | previous levels restored |
| "What are my settings?" | `get_current_settings` | spoken summary, no CAN change |
| "In slow corners the car pushes wide and the rear is nervous under braking, what should I change?" | `consult_reasoner` (Claude Sonnet) | filler, then advice (e.g. more steering response, less rear brake bias); asks before applying |
| Talk over Jarvis while it speaks | (barge-in) | it stops talking and listens |

Hindi or German questions work too: Nova 2 Sonic answers in the language you used.

---

## Daily operation

```bash
make stop     # end of the day: both instances stopped, only disks billed
make start    # next day: gateway and CCU reconnect by themselves within ~2 minutes
make selftest # optional check before a demo
```

The app needs nothing: tap **Talk** once the instances run.

## Changing things

| What | How |
|---|---|
| Bedrock region (e.g. Stockholm like the counterparts) | `infra/cdk.json` → `"bedrockRegion": "eu-north-1"` → `make deploy` (the fallback becomes `eu.amazon.nova-lite-v1:0`) |
| Reasoner model | `"reasonerModelId"`, e.g. `global.anthropic.claude-sonnet-5-5` → `make deploy` |
| Voice | `"sonicVoiceId"` (e.g. `matthew`, `tiffany`, `amy`) → `make deploy` |
| Prompt or tools | edit `specs/llm/*` → `make deploy` (instances are replaced with the new code) |
| Back to the web version | `git checkout v1-web && make deploy` (recreates the v1 stack) |

## Troubleshooting

| Symptom | Check |
|---|---|
| App: *the voice gateway did not answer* | `make status` (running?), `make logs` (gateway container still building on first boot? `docker build` errors?) |
| App: *AccessDenied… kinesisvideo* or *NotAuthorized* | configuration from an older deploy: paste the current `make app-config` again; sign out and in |
| App: *speech model unavailable* / session ends immediately | `make selftest`; Bedrock region or model id wrong, or the account has no Nova 2 Sonic access in that region |
| Jarvis answers but says the vehicle is offline | `make logs` → CCU part; `vdvc-v2c-pipeline` should show `data channel open`. `make start` if the CCU was stopped |
| Tool result `rejected … km/h` | the CAN UI's simulated speed is above 60 km/h; lower it |
| No sound in the car | phone connected to the car over **Bluetooth** hands-free? Otherwise sound comes from the phone speaker |
| Car screen does not list the app | Android Auto *Unknown sources* enabled? Reconnect the phone after installing the APK |
| `make deploy`: *insufficient t4g.small capacity in the Availability Zone* | AWS is short of that instance type in one zone. Switch `"instanceAz"` in `infra/cdk.json` between `"a"` and `"b"` (default `"b"`), then `make deploy` again |
| `make deploy` fails on the IoT thing | run `bash scripts/cleanup-v1.sh`, then `make deploy` again |
