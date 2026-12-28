# Lunora for Android

`de.yfserver.lunora`: the website in a WebView, plus what a website can't do. Kotlin, no UI library, Android 12 and newer.

- `MainActivity.kt`: the WebView. Sign-in, system bars (the page runs behind the see-through status bar and learns its
  height as `--app-inset-top`, see `--safe-top` in `base.css`), file picker, downloads, camera/microphone/location
  permissions, text shared from other apps (`/share/`), back button.
- `Widgets.kt`: the home screen widgets "Einkaufszettel" (the user's own list) and "Aufgaben" (open tasks).
- `Sync.kt`: the widgets' data. A tick shows at once, waits in a queue and is sent when there is a connection. Widgets
  refresh after leaving the app and every 30 minutes. They use the WebView's session cookies.

The server side is `app/views/app_views.py`: `/app/widgets/` (data and ticks), `/app/connect/` and `/app/login/`.

## Sign-in

Google refuses to sign in inside a WebView, and passkeys don't work there either. "Mit yfserver-Konto fortfahren" therefore
opens `/app/connect/` in the browser. Its button hands a one-time code back to the app, which trades it for a session of
its own. The code only works together with a secret that never left the app (like PKCE).

## Known limits

- No push notifications: a WebView has no Web Push. The installed web app (PWA) keeps getting them.
- Connecting a Google calendar has to be done in the browser, for the same reason as the sign-in.
- The shopping widget shows the user's own list, not lists shared with them.

## Build and test

```powershell
cd android
$env:ANDROID_HOME = "$env:LOCALAPPDATA\Android\Sdk"
.\gradlew.bat assembleDebug -PlunoraUrl=http://localhost:8000
adb reverse tcp:8000 tcp:8000
adb install -r build\outputs\apk\debug\lunora-debug.apk
```

Without `-PlunoraUrl` the app opens lunora.yfserver.de. The debug build installs next to the real app. The dev instance
doesn't work in the app, because Cloudflare Access blocks the widgets' requests.

## Release

`.github/workflows/android.yml` builds a debug APK for pull requests that touch `android/`. On `main` it signs the APK and
replaces the release `latest` (`Lunora.apk`), which YFAppstore picks up. It needs the repository secrets
`ANDROID_KEYSTORE_BASE64` and `ANDROID_KEYSTORE_PASSWORD` (PKCS12, alias `lunora`). Keep a copy of the key: without it
no installed app can be updated.
