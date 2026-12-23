#!/usr/bin/env bash
set -euo pipefail

PKG="com.google.android.inputmethod.latin"
ASSETS="${ASSETS_DIR:-${RUNNER_TEMP:?RUNNER_TEMP or ASSETS_DIR must be set}/assets}"
FRIDA_SERVER="${FRIDA_SERVER:-${RUNNER_TEMP:?RUNNER_TEMP or FRIDA_SERVER must be set}/frida-server}"
SOURCE_DICT="${SOURCE_DICT:-./moegirl.dict.yaml}"
OUT_DIR="${OUT_DIR:-./dist-sysdict}"
VERSION="${MOEDICT_VERSION:-$(cat last_update 2>/dev/null || date +%Y%m%d)}"

wait_boot() {
  adb wait-for-device
  for _ in $(seq 1 120); do
    if [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = "1" ]; then
      return 0
    fi
    sleep 1
  done
  echo "Timed out waiting for Android boot completion" >&2
  return 1
}

ensure_root() {
  adb wait-for-device
  adb root || true
  sleep 1
  adb wait-for-device
  if [ "$(adb shell id -u 2>/dev/null | tr -d '\r')" != "0" ]; then
    echo "Failed to acquire root via adb root" >&2
    return 1
  fi
}

wait_boot
ensure_root

if adb shell "[ -d /product/app/LatinIMEGooglePrebuilt ]"; then
  echo "Removing preinstalled LatinIMEGooglePrebuilt..."
  adb disable-verity
  adb reboot
  wait_boot
  ensure_root
  adb remount
  adb shell "rm -rf /product/app/LatinIMEGooglePrebuilt"
  adb reboot
  wait_boot
  ensure_root
fi

echo "Installing Gboard..."
BUNDLE=$(find "$ASSETS" -maxdepth 1 \( -name '*.apkm' -o -name '*.xapk' -o -name '*.zip' \) | head -n 1 || true)
if [ -n "$BUNDLE" ]; then
  TMP_APK="$(mktemp -d)"
  trap 'rm -rf "$TMP_APK"' EXIT
  unzip -q "$BUNDLE" -d "$TMP_APK"
  mapfile -t APKS < <(find "$TMP_APK" -name '*.apk' | sort)
  if [ "${#APKS[@]}" -eq 0 ]; then
    echo "No APK files found inside $BUNDLE" >&2
    exit 1
  fi
  adb install-multiple -r "${APKS[@]}"
else
  SINGLE_APK=$(find "$ASSETS" -maxdepth 1 -name '*.apk' | head -n 1 || true)
  if [ -z "$SINGLE_APK" ]; then
    echo "No Gboard APK/bundle found in $ASSETS" >&2
    exit 1
  fi
  adb install -r "$SINGLE_APK"
fi

echo "Seeding Gboard zh-CN configuration and superpack..."
if [ ! -f "$ASSETS/gboard-zh-seed.tar.gz" ]; then
  echo "Missing gboard-zh-seed.tar.gz in $ASSETS" >&2
  exit 1
fi
adb push "$ASSETS/gboard-zh-seed.tar.gz" /data/local/tmp/gboard-zh-seed.tar.gz
adb shell "
  set -e
  mkdir -p /data/user/0/$PKG /data/user_de/0/$PKG
  tar -xzf /data/local/tmp/gboard-zh-seed.tar.gz -C /
  rm -f /data/local/tmp/gboard-zh-seed.tar.gz
  OWNER=\$(stat -c '%u:%g' /data/user/0/$PKG)
  if [ \"\$OWNER\" = \"0:0\" ]; then
    UID_NUM=\$(dumpsys package $PKG | awk -F= '/(userId|appId)=/{print \$2; exit}' | tr -d '\r')
    OWNER=\"\$UID_NUM:\$UID_NUM\"
  fi
  if [ -z \"\$OWNER\" ] || [ \"\$OWNER\" = \":\" ] || [ \"\$OWNER\" = \"0:0\" ]; then
    echo \"Failed to determine UID:GID for $PKG\" >&2
    exit 1
  fi
  chown -R \"\$OWNER\" /data/user/0/$PKG /data/user_de/0/$PKG
  restorecon -R /data/user/0/$PKG /data/user_de/0/$PKG
  am force-stop $PKG
  ime enable $PKG/com.android.inputmethod.latin.LatinIME
  ime set $PKG/com.android.inputmethod.latin.LatinIME
"

echo "Opening an input field so Gboard initializes zh-CN HMM engine..."
adb shell "input keyevent KEYCODE_WAKEUP; am start -a android.settings.SETTINGS"
sleep 4
for attempt in 1 2 3 4; do
  if adb shell "dumpsys input_method" | grep -q "mInputShown=true"; then
    break
  fi
  adb shell "uiautomator dump /data/local/tmp/ui.xml >/dev/null 2>&1 || true"
  COORDS=$(adb shell "cat /data/local/tmp/ui.xml 2>/dev/null || true" | python3 -c '
import re, sys, xml.etree.ElementTree as ET
raw = sys.stdin.read()
start = raw.find("<?xml")
if start < 0:
    sys.exit(0)
try:
    root = ET.fromstring(raw[start:])
except ET.ParseError:
    sys.exit(0)
for node in root.iter("node"):
    text = (node.attrib.get("text") or "") + " " + (node.attrib.get("content-desc") or "")
    cls = node.attrib.get("class") or ""
    if "Search" in text or cls == "android.widget.EditText":
        m = re.match(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", node.attrib.get("bounds", ""))
        if m:
            x1, y1, x2, y2 = map(int, m.groups())
            print(f"{(x1+x2)//2} {(y1+y2)//2}")
            break
' || true)
  if [ -n "$COORDS" ]; then
    echo "Tapping input node at $COORDS (attempt $attempt)"
    adb shell "input tap $COORDS"
  else
    echo "Fallback tap at 350 660 (attempt $attempt)"
    adb shell "input tap 350 660"
  fi
  sleep 3
done

if ! adb shell "dumpsys input_method" | grep -q "mInputShown=true"; then
  echo "Failed to show Gboard input window" >&2
  adb shell "dumpsys input_method" | grep -E "mCurId|mInputShown|mCurrentSubtype" || true
  exit 1
fi

mkdir -p "$OUT_DIR"
python3 ./makesysdict.py "$SOURCE_DICT" "$OUT_DIR/system_optional_dict_3_3" \
  --freq 10 \
  --token-cat 16 \
  --raw-max-len 2 \
  --frida-server "$FRIDA_SERVER"
python3 ./makemodule.py "$OUT_DIR/system_optional_dict_3_3" "$OUT_DIR/moedict-gboard-module.zip" \
  --version "$VERSION"
