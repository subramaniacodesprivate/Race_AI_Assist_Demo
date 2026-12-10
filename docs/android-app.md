# Android app "VDVC Voice"

Kotlin, minSdk 26, targetSdk 35. No AWS SDK: the few AWS calls are plain HTTPS with a small SigV4
signer, which keeps the APK small and the auth path easy to audit.

| File | Role |
|---|---|
| `MainActivity.kt` | Phone UI: paste configuration, sign in (password, new password, TOTP, TOTP setup), Talk/Stop, typed commands, levels, conversation |
| `CognitoAuth.kt` | `InitiateAuth` USER_PASSWORD_AUTH, `RespondToAuthChallenge`, `AssociateSoftwareToken`/`VerifySoftwareToken`, refresh; identity pool `GetId`/`GetCredentialsForIdentity` |
| `TokenStore.kt` | Refresh token encrypted with an Android Keystore AES-GCM key |
| `SigV4.kt` | Presigned WSS URL (same algorithm and test vector as `shared/kvs_signaling.py`) and header signing for KVS control-plane calls |
| `KvsSignaling.kt` | `GetSignalingChannelEndpoint` (VIEWER), `GetIceServerConfig` (TURN), signaling WebSocket (OkHttp) |
| `VoiceSession.kt` | WebRTC (Google libwebrtc via `io.getstream:stream-webrtc-android`): mic track with hardware AEC/NS, data channel `vdvc`, offer with gathered TURN candidates, audio routing (Bluetooth hands-free → headset → loudspeaker) |
| `VoiceService.kt` | Foreground service, type `microphone`, owns the session; notification with Stop |
| `VoiceHub.kt` | Shared state (`StateFlow`) for the phone UI and the car screen |
| `car/VdvcCarAppService.kt`, `car/VoiceScreen.kt` | Android Auto: Car App Library, category IOT, PaneTemplate with four rows and Talk/Stop |

## Build

CI builds `app-debug.apk` on every push (`.github/workflows/ci.yml`, job *android*) and runs the
unit tests; download it from the run's artifacts.

Locally: open the `android/` folder in Android Studio (Ladybug or newer). It uses its bundled
Gradle; to create a wrapper once, run `gradle wrapper --gradle-version 8.11.1` in `android/`. Then
**Run** on a device, or `gradle assembleDebug`.

The debug build accepts any Android Auto host (`HostValidator.ALLOW_ALL_HOSTS_VALIDATOR`). A Play
Store release would need a signing config and the host allowlist. It would also need to pass the
car app quality review for IOT apps.

## Session lifecycle

1. **Talk** (phone or car screen) → `VoiceService` starts in the foreground (microphone type).
2. Cognito refresh token → ID token → identity pool credentials (cached until 5 minutes before they expire).
3. `GetSignalingChannelEndpoint` (VIEWER) → `GetIceServerConfig` (TURN servers for this client id).
4. Peer connection: audio track + data channel → offer → wait for ICE gathering (≤ 5 s, includes TURN relay
   candidates) → `SDP_OFFER` over the presigned WebSocket → `SDP_ANSWER` from the gateway.
5. Data channel open → `hello` → gateway starts Nova 2 Sonic and reports `session ready`.
6. **Stop**, the 7.5-minute limit or a network failure ends the session. Everything is disposed and the
   audio mode is restored.

Client id: `phone-<8 hex>`, generated once per installation; the gateway keeps one session per
client id (max two at a time).

## Permissions

`RECORD_AUDIO`, `FOREGROUND_SERVICE_MICROPHONE`, `POST_NOTIFICATIONS` (Android 13+),
`BLUETOOTH_CONNECT` (Android 12+, for the hands-free route), `MODIFY_AUDIO_SETTINGS`, `INTERNET`.

## Next steps for the app

- Wake word ("Hey Jarvis") on the phone (e.g. openWakeWord / Porcupine) to start a session hands-free.
- `CarAudioRecord` (Car App Library 1.5+) to use the car microphone through the projection instead of Bluetooth.
- USB link to the HMI and Wi-Fi Direct to a real CCU, as in the reference setup (tool tunnel on the phone).
