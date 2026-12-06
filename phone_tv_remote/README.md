# Aurora TV Remote — direct phone connection (Android)

One button in the Android remote calls Android's public BluetoothHidDevice.connect() for an already bonded TV. This is the same API used by the proven third-party Bluetooth Remote, not a GATT client and not HA's reconnect endpoint.

## Use
Open the app on the phone, press Подключить, grant Nearby devices if required, and select the already paired TV once. Later taps reconnect to the saved device; no bond removal, server, TV APK, ADB, Wi-Fi, or BlueZ changes. Android only allows one registered HID app at a time; exit other HID remote apps first. Connection status is based on HID profile callback and not a successful API submission. Direct arrow/OK/back/home/menu and media reports use the same report map as the existing Aurora profile. Test navigation physically on YaOS before declaring acceptance. The application is foreground-only and releases its profile when it goes to the background.

## Frontend integration contract
From an explicitly tapped link in an Android HA Companion dashboard, launch:
`intent://connect#Intent;scheme=aurora-tv;package=org.domaurora.phoneremote;end`

The native screen opens and initiates the connection using the stored TV (or the one-time selector). The native screen sends all its key presses directly. It does NOT make existing HA web buttons local, and it does not expose a network listener or externally callable key commands. Do not deploy the dashboard link until the native APK is installed and the real TV connection is verified. For the existing tested third-party app a link app://io.github.jqssun.btremote merely opens it, not a verified connect action; do not label it as automatic connection.

## iPhone
No supported public Bluetooth HID Device API equivalent on stock iOS. Apple DTS explicitly states iOS apps cannot publish HOGP services: https://developer.apple.com/forums/thread/858265 . Do not add a false Connect action or silently fall back to HA. A separate verified compatible direct transport is required. No iOS implementation is claimed by this Android-only change.

## Scope / acceptance
No changes to HA add-ons, integrations, system Bluetooth, existing dashboards or television settings. Debug APK is a first physical candidate; build and unit tests verify code and report bytes, not RF behavior. Acceptance: select known bonded TV once; tap Connect; verify arrow and OK/back/home; close/reopen and connect again after TV restart. Test a real Android Companion intent link before integrating into either theme.
