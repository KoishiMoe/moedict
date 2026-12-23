#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import datetime
import os
import re
import zipfile

UPDATE_BINARY = """#!/sbin/sh
umask 022

ui_print() { echo "$1"; }

OUTFD=$2
ZIPFILE=$3

mount /data 2>/dev/null

if [ ! -f /data/adb/magisk/util_functions.sh ]; then
  ui_print "! 未找到 Magisk 运行环境，请使用 Magisk v20.4+、KernelSU 或 APatch 安装"
  exit 1
fi

. /data/adb/magisk/util_functions.sh
if [ "${MAGISK_VER_CODE:-0}" -lt 20400 ]; then
  ui_print "! 需要 Magisk v20.4 及以上版本"
  exit 1
fi

install_module
exit 0
"""

UPDATER_SCRIPT = "#MAGISK\n"

CUSTOMIZE_SH = """PKG="com.google.android.inputmethod.latin"
DICT_NAME="system_optional_dict_3_3"
SRC="$MODPATH/$DICT_NAME"

if [ ! -f "$SRC" ]; then
  abort "! 模块包缺少词库文件 $DICT_NAME"
fi

if [ -d "/data/user/0/$PKG" ]; then
  DATA_DIR="/data/user/0/$PKG"
elif [ -d "/data/data/$PKG" ]; then
  DATA_DIR="/data/data/$PKG"
else
  abort "! 未检测到 Gboard 数据目录，请先安装 Gboard 并启用一次中文输入法"
fi

TARGET_DIR="$DATA_DIR/files"
if [ ! -d "$TARGET_DIR" ]; then
  mkdir -p "$TARGET_DIR" || abort "! 无法创建目录 $TARGET_DIR"
  OWNER=$(stat -c '%u:%g' "$DATA_DIR" 2>/dev/null)
  [ -n "$OWNER" ] && chown "$OWNER" "$TARGET_DIR"
  chmod 700 "$TARGET_DIR"
  DIR_CTX=$(stat -c '%C' "$DATA_DIR" 2>/dev/null)
  if [ -z "$DIR_CTX" ] || [ "$DIR_CTX" = "?" ]; then
    DIR_CTX=$(ls -Zd "$DATA_DIR" 2>/dev/null | awk '{print $1}')
  fi
  [ -n "$DIR_CTX" ] && [ "$DIR_CTX" != "?" ] && chcon "$DIR_CTX" "$TARGET_DIR" 2>/dev/null
fi

OWNER=$(stat -c '%u:%g' "$TARGET_DIR" 2>/dev/null)
if [ -z "$OWNER" ]; then
  OWNER=$(ls -nd "$TARGET_DIR" 2>/dev/null | awk '{print $3":"$4}')
fi
[ -z "$OWNER" ] && abort "! 无法读取目录所有者: $TARGET_DIR"

CTX=$(stat -c '%C' "$TARGET_DIR" 2>/dev/null)
if [ -z "$CTX" ] || [ "$CTX" = "?" ]; then
  CTX=$(ls -Zd "$TARGET_DIR" 2>/dev/null | awk '{print $1}')
fi

TMP_DST="$TARGET_DIR/.${DICT_NAME}.tmp"
DST="$TARGET_DIR/$DICT_NAME"

ui_print "- 正在安装 Gboard 词库到 $DST"
cp -f "$SRC" "$TMP_DST" || abort "! 复制词库文件失败"
chown "$OWNER" "$TMP_DST" || { rm -f "$TMP_DST"; abort "! 设置文件所有者失败"; }
chmod 600 "$TMP_DST" || { rm -f "$TMP_DST"; abort "! 设置文件权限失败"; }
if [ -n "$CTX" ] && [ "$CTX" != "?" ]; then
  chcon "$CTX" "$TMP_DST" 2>/dev/null || true
fi
mv -f "$TMP_DST" "$DST" || { rm -f "$TMP_DST"; abort "! 替换词库文件失败"; }

rm -f "$SRC"
if command -v am >/dev/null 2>&1; then
  am force-stop "$PKG" >/dev/null 2>&1 || true
fi

ui_print "- 安装完成，重新打开 Gboard 后即可生效"
"""

UNINSTALL_SH = """#!/system/bin/sh
PKG="com.google.android.inputmethod.latin"
DICT_NAME="system_optional_dict_3_3"

for BASE in "/data/user/0/$PKG" "/data/data/$PKG"; do
  TARGET="$BASE/files/$DICT_NAME"
  if [ -f "$TARGET" ]; then
    rm -f "$TARGET"
  fi
done

if command -v am >/dev/null 2>&1; then
  am force-stop "$PKG" >/dev/null 2>&1 || true
fi
"""


def default_version():
    last_update_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "last_update")
    if os.path.isfile(last_update_path):
        value = open(last_update_path, "r", encoding="utf-8").read().strip()
        if value:
            return value
    return datetime.date.today().strftime("%Y%m%d")


def derive_version_code(version):
    digits = re.sub(r"\D+", "", version)
    return int(digits) if digits else int(datetime.date.today().strftime("%Y%m%d"))


def add_bytes(zf, arcname, data, mode=0o644):
    info = zipfile.ZipInfo(arcname)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (0o100000 | mode) << 16
    info.create_system = 3  # Unix
    zf.writestr(info, data)


def build_module(input_file, output_file, mod_id, name, version, version_code, author, description):
    if not os.path.isfile(input_file):
        raise FileNotFoundError(f"Dictionary file not found: {input_file}")

    module_prop = (
        f"id={mod_id}\n"
        f"name={name}\n"
        f"version={version}\n"
        f"versionCode={version_code}\n"
        f"author={author}\n"
        f"description={description}\n"
    )

    out_parent = os.path.dirname(os.path.abspath(output_file))
    if out_parent:
        os.makedirs(out_parent, exist_ok=True)

    with zipfile.ZipFile(output_file, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        add_bytes(zf, "META-INF/com/google/android/update-binary", UPDATE_BINARY.encode("utf-8"), 0o755)
        add_bytes(zf, "META-INF/com/google/android/updater-script", UPDATER_SCRIPT.encode("utf-8"), 0o644)
        add_bytes(zf, "module.prop", module_prop.encode("utf-8"), 0o644)
        add_bytes(zf, "customize.sh", CUSTOMIZE_SH.encode("utf-8"), 0o755)
        add_bytes(zf, "uninstall.sh", UNINSTALL_SH.encode("utf-8"), 0o755)

        info = zipfile.ZipInfo("system_optional_dict_3_3")
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = (0o100000 | 0o644) << 16
        info.create_system = 3
        with open(input_file, "rb") as src, zf.open(info, "w") as dst:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                dst.write(chunk)

    print(f"Built module {output_file} ({os.path.getsize(output_file):,} bytes, version={version}, versionCode={version_code})")


def main():
    parser = argparse.ArgumentParser(
        description="Package system_optional_dict_3_3 into a Magisk/KernelSU/APatch module zip."
    )
    parser.add_argument("input", help="Compiled system_optional_dict_3_3 file.")
    parser.add_argument("output", help="Output module zip path.")
    parser.add_argument("--id", dest="mod_id", default="moedict_gboard", help="Module id.")
    parser.add_argument("--name", default="moedict Gboard 词库", help="Module display name.")
    parser.add_argument("--version", default=None, help="Module version (defaults to last_update or today's date).")
    parser.add_argument("--version-code", type=int, default=None, help="Integer versionCode.")
    parser.add_argument("--author", default="KoishiMoe", help="Module author.")
    parser.add_argument(
        "--description",
        default="为 Gboard 简体中文安装萌百扩展词库，不影响个人词典和学习数据。支持 Magisk、KernelSU 和 APatch。",
        help="Module description.",
    )
    args = parser.parse_args()

    version = args.version or default_version()
    version_code = args.version_code if args.version_code is not None else derive_version_code(version)
    build_module(
        args.input,
        args.output,
        args.mod_id,
        args.name,
        version,
        version_code,
        args.author,
        args.description,
    )


if __name__ == "__main__":
    main()
