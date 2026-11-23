# Subject 74 — mobile

Expo (React Native) client for the Subject 74 server: chat with streaming answers and citations, document library and uploads, conversation history, and LiveKit voice calls.

## Run in development

```bash
cd mobile
npm install
npx expo run:ios      # or: npx expo run:android
```

Voice uses native WebRTC, so Expo Go won't work — use a dev build (`expo run:*`).

On first launch, enter your computer's LAN IP (port 8100 is assumed) and an API key from the web app (Settings → API keys).

## Get the iOS app (unsigned IPA)

The [iOS IPA workflow](../.github/workflows/ios-ipa.yml) builds an unsigned `Subject74.ipa` on GitHub Actions. It runs on every push to `main` that touches `mobile/`, on `v*` tags, and on demand (Actions → *iOS IPA* → *Run workflow*).

Download it from either place:

- **Releases**: the `latest-build` pre-release always holds the newest IPA. A `v*` tag gets its own release.
- **Actions run**: the `Subject74-ipa` artifact, kept for 30 days. It downloads as a zip; unzip it to get the `.ipa`.

Install on an iPhone with TrollStore: open the release page in Safari, tap `Subject74.ipa`, then Share → TrollStore. The IPA is unsigned, so it won't install through Xcode or AltStore without re-signing.

## Checks

```bash
npx tsc --noEmit
npx expo lint
npx expo-doctor
```
