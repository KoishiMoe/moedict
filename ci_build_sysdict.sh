#!/usr/bin/env bash
set -euo pipefail

PKG="com.google.android.inputmethod.latin"
IME_ID="${PKG}/com.android.inputmethod.latin.LatinIME"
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

dump_ime_state() {
  echo "--- IME settings ---"
  adb shell "
    echo default_input_method=\$(settings get secure default_input_method)
    echo enabled_input_methods=\$(settings get secure enabled_input_methods)
    echo selected_input_method_subtype=\$(settings get secure selected_input_method_subtype)
  " || true
  echo "--- dumpsys input_method summary ---"
  adb shell "dumpsys input_method" | grep -E "mCurId=|mInputShown=|currentLocale =|mCurrentSubtype" | head -n 20 || true
}

force_gboard_zh_cn() {
  local subtype_hash
  subtype_hash=$(adb shell "dumpsys input_method" | python3 -c '
import re, sys
text = sys.stdin.read()
best = None
for block in text.split("InputMethodSubtype #")[1:]:
    if "mSubtypeLocale=zh_CN" not in block:
        continue
    m = re.search(r"mSubtypeHashCode=(-?\d+)", block)
    if not m:
        continue
    code = m.group(1)
    if "9 键" in block or "9key" in block.lower():
        best = code
        break
    if best is None:
        best = code
if best:
    print(best)
' || true)
  echo "Detected zh_CN subtype hash: ${subtype_hash:-none}"

  adb shell "
    set -e
    ime enable $IME_ID
    ime set $IME_ID
    settings put secure default_input_method $IME_ID
    settings put secure show_ime_with_hard_keyboard 1
    if [ -n \"$subtype_hash\" ]; then
      ENABLED=\$(settings get secure enabled_input_methods | tr -d '\r')
      if ! printf '%s' \"\$ENABLED\" | grep -q \"${IME_ID};.*${subtype_hash}\"; then
        settings put secure enabled_input_methods \"${IME_ID};${subtype_hash}\"
      fi
      settings put secure selected_input_method_subtype \"$subtype_hash\"
    fi
  "
}

open_settings_input() {
  adb shell "input keyevent KEYCODE_WAKEUP; am start -a android.settings.SETTINGS" >/dev/null
  sleep 4
  for attempt in 1 2 3 4 5 6; do
    local dump
    dump=$(adb shell "dumpsys input_method" 2>/dev/null || true)
    if grep -q "mCurId=${IME_ID}" <<< "$dump" \
      && grep -q "mInputShown=true" <<< "$dump" \
      && grep -q "currentLocale = zh_CN" <<< "$dump"; then
      echo "Gboard zh_CN keyboard is active (attempt $attempt)"
      return 0
    fi

    if [ "$attempt" -ge 3 ]; then
      force_gboard_zh_cn
    fi

    adb shell "uiautomator dump /data/local/tmp/ui.xml >/dev/null 2>&1 || true"
    local coords
    coords=$(adb shell "cat /data/local/tmp/ui.xml 2>/dev/null || true" | python3 -c '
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
    if [ -n "$coords" ]; then
      echo "Tapping input node at $coords (attempt $attempt)"
      adb shell "input tap $coords"
    else
      echo "Fallback tap at 350 660 (attempt $attempt)"
      adb shell "input tap 350 660"
    fi
    sleep 3
  done
  return 1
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
"

force_gboard_zh_cn

echo "Opening an input field so Gboard initializes zh-CN HMM engine..."
if ! open_settings_input; then
  echo "Warning: Gboard zh_CN did not confirm active in dumpsys; printing state before compile" >&2
  dump_ime_state
fi

mkdir -p "$OUT_DIR"
compiled=0
for compile_attempt in 1 2 3; do
  echo "Compile attempt $compile_attempt..."
  if python3 ./makesysdict.py "$SOURCE_DICT" "$OUT_DIR/system_optional_dict_3_3" \
    --freq 10 \
    --token-cat 16 \
    --raw-max-len 2 \
    --frida-server "$FRIDA_SERVER"; then
    compiled=1
    break
  fi
  echo "Compile attempt $compile_attempt failed; diagnostics:" >&2
  dump_ime_state
  adb logcat -d | grep -iE "Superpacks|hmmdictionary|AbstractHmm|EngineFactory|LatinIME|SP\s*:" | tail -n 30 || true
  if [ "$compile_attempt" -lt 3 ]; then
    force_gboard_zh_cn
    open_settings_input || true
    # Tap a neutral 9-key digit button (5/jkl) to trigger lazy HMM initialization if needed
    adb shell "input tap 535 1875" || true
    sleep 5
  fi
done

if [ "$compiled" -ne 1 ]; then
  echo "Failed to compile system_optional_dict_3_3 after 3 attempts" >&2
  exit 1
fi

python3 ./makemodule.py "$OUT_DIR/system_optional_dict_3_3" "$OUT_DIR/moedict-gboard-module.zip" \
  --version "$VERSION"
