#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

# Android build-tools 31 (d8) is not compatible with very new JDKs such as 26.
if [ -z "${JAVA_HOME:-}" ] && [ -x /usr/libexec/java_home ]; then
  if /usr/libexec/java_home -v 16 >/dev/null 2>&1; then
    export JAVA_HOME="$(/usr/libexec/java_home -v 16)"
    export PATH="$JAVA_HOME/bin:$PATH"
  fi
fi

SDK="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}}"
BUILD_TOOLS="${BUILD_TOOLS:-$SDK/build-tools/31.0.0}"
PLATFORM="${PLATFORM:-$SDK/platforms/android-31/android.jar}"
BUILD_DIR="$SCRIPT_DIR/build"
OUT_DIR="${OUT_DIR:-$SCRIPT_DIR/dist}"
APK_NAME="${APK_NAME:-hrms-android.apk}"
KEYSTORE="${KEYSTORE:-$SCRIPT_DIR/keystore/hrms-release.jks}"
KEY_ALIAS="${KEY_ALIAS:-hrms}"
KEY_PASS="${KEY_PASS:-hrms-release}"

if [ ! -x "$BUILD_TOOLS/aapt2" ] || [ ! -f "$PLATFORM" ]; then
  echo "Android SDK build-tools 31.0.0 and platforms/android-31 are required." >&2
  exit 1
fi

rm -rf "$BUILD_DIR"
mkdir -p "$BUILD_DIR/res" "$BUILD_DIR/gen" "$BUILD_DIR/classes" "$BUILD_DIR/dex" "$OUT_DIR"

"$BUILD_TOOLS/aapt2" compile --dir "$SCRIPT_DIR/res" -o "$BUILD_DIR/res/resources.zip"
"$BUILD_TOOLS/aapt2" link \
  -o "$BUILD_DIR/app-unaligned.apk" \
  -I "$PLATFORM" \
  --manifest "$SCRIPT_DIR/AndroidManifest.xml" \
  --java "$BUILD_DIR/gen" \
  --min-sdk-version 26 \
  --target-sdk-version 31 \
  "$BUILD_DIR/res/resources.zip"

javac -source 8 -target 8 -Xlint:-options \
  -bootclasspath "$PLATFORM" -cp "$PLATFORM" \
  -d "$BUILD_DIR/classes" \
  $(find "$SCRIPT_DIR/src" "$BUILD_DIR/gen" -name '*.java')

"$BUILD_TOOLS/d8" --lib "$PLATFORM" --output "$BUILD_DIR/dex" \
  $(find "$BUILD_DIR/classes" -name '*.class')

(cd "$BUILD_DIR/dex" && zip -q "$BUILD_DIR/app-unaligned.apk" classes.dex)
"$BUILD_TOOLS/zipalign" -f -p 4 "$BUILD_DIR/app-unaligned.apk" "$BUILD_DIR/app-aligned.apk"

if [ ! -f "$KEYSTORE" ]; then
  mkdir -p "$(dirname "$KEYSTORE")"
  keytool -genkeypair -v \
    -keystore "$KEYSTORE" \
    -alias "$KEY_ALIAS" \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -storepass "$KEY_PASS" -keypass "$KEY_PASS" \
    -dname "CN=HRMS, OU=Viio, O=Viio, L=Bengaluru, ST=Karnataka, C=IN"
fi

"$BUILD_TOOLS/apksigner" sign \
  --ks "$KEYSTORE" \
  --ks-key-alias "$KEY_ALIAS" \
  --ks-pass "pass:$KEY_PASS" \
  --key-pass "pass:$KEY_PASS" \
  --out "$OUT_DIR/$APK_NAME" \
  "$BUILD_DIR/app-aligned.apk"

"$BUILD_TOOLS/apksigner" verify --verbose --print-certs "$OUT_DIR/$APK_NAME"
ls -lh "$OUT_DIR/$APK_NAME"

DEPLOY_DIR="$(cd "$SCRIPT_DIR/.." && pwd)/deploy/android"
mkdir -p "$DEPLOY_DIR"
cp "$OUT_DIR/$APK_NAME" "$DEPLOY_DIR/$APK_NAME"
echo "Copied APK for server distribution to $DEPLOY_DIR/$APK_NAME"
