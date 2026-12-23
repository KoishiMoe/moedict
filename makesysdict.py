#! /usr/bin/env python3
# -*- coding: utf-8 -*-

import argparse
import glob
import hashlib
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_JAVA = os.path.join(SCRIPT_DIR, "BulkCompiler.java")
DEFAULT_PACKAGE = "com.google.android.inputmethod.latin"
REMOTE_FRIDA_SERVER = "/data/local/tmp/frida-server"

FRIDA_SCRIPT = r"""
'use strict';

rpc.exports = {
  compile: function(dexPath, tsvPath, outFileName, freq, tokenCat, rawMaxLen) {
    let result = null;
    Java.perform(function() {
      try {
        const ActivityThread = Java.use('android.app.ActivityThread');
        const app = ActivityThread.currentApplication();
        if (!app) {
          result = {ok: false, error: 'NO_APPLICATION'};
          return;
        }
        const cacheDir = app.getCacheDir().getAbsolutePath();
        const codeCacheDir = app.getCodeCacheDir().getAbsolutePath();
        const outPath = cacheDir + '/' + outFileName;
        const DexClassLoader = Java.use('dalvik.system.DexClassLoader');
        const loader = DexClassLoader.$new(dexPath, codeCacheDir, null, app.getClassLoader());
        const compilerCls = loader.loadClass('BulkCompiler');
        const JString = Java.use('java.lang.String').class;
        const JInt = Java.use('java.lang.Integer').TYPE.value;
        const method = compilerCls.getMethod('compile', [JString, JString, JInt, JInt, JInt]);
        const JInteger = Java.use('java.lang.Integer');
        const raw = method.invoke(null, [
          Java.use('java.lang.String').$new(tsvPath),
          Java.use('java.lang.String').$new(outPath),
          JInteger.valueOf(freq),
          JInteger.valueOf(tokenCat),
          JInteger.valueOf(rawMaxLen),
        ]);
        const parsed = JSON.parse(String(raw));
        parsed.outPath = outPath;
        result = parsed;
      } catch (e) {
        result = {ok: false, error: String(e), stack: e && e.stack ? String(e.stack) : ''};
      }
    });
    return result;
  }
};
"""


def find_tool(explicit, names, extra_globs=()):
    if explicit:
        if not os.path.isfile(explicit):
            raise FileNotFoundError(f"Tool not found: {explicit}")
        return explicit
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    for pattern in extra_globs:
        matches = sorted(glob.glob(pattern), reverse=True)
        for path in matches:
            if os.path.isfile(path):
                return path
    raise FileNotFoundError(f"Cannot locate {names[0]}; specify it explicitly via CLI flag.")


def build_dex(java_source, workdir, javac_override=None, d8_override=None):
    sdk_roots = [
        p for p in (
            os.environ.get("ANDROID_HOME"),
            os.environ.get("ANDROID_SDK_ROOT"),
            "/opt/android-sdk",
            os.path.expanduser("~/Android/Sdk"),
        ) if p
    ]
    d8_globs = [os.path.join(r, "build-tools", "*", "d8") for r in sdk_roots]
    javac = find_tool(javac_override, ["javac"])
    d8 = find_tool(d8_override, ["d8"], d8_globs)

    classes_dir = os.path.join(workdir, "classes")
    dex_dir = os.path.join(workdir, "dex")
    os.makedirs(classes_dir, exist_ok=True)
    os.makedirs(dex_dir, exist_ok=True)

    subprocess.run(
        [javac, "--release", "11", "-encoding", "UTF-8", "-d", classes_dir, java_source],
        check=True,
    )
    class_files = sorted(glob.glob(os.path.join(classes_dir, "*.class")))
    if not class_files:
        raise RuntimeError("javac produced no .class files")
    subprocess.run([d8, "--output", dex_dir, *class_files], check=True)
    dex_path = os.path.join(dex_dir, "classes.dex")
    if not os.path.isfile(dex_path):
        raise RuntimeError("d8 produced no classes.dex")
    return dex_path


def write_clean_tsv(input_file, tsv_path):
    count = 0
    with open(input_file, "r", encoding="utf-8") as src, open(tsv_path, "w", encoding="utf-8", newline="\n") as dst:
        for line in src:
            parts = line.split("\t")
            if len(parts) != 2:
                continue
            word = parts[0].strip()
            py = " ".join(parts[1].strip().split())
            if not word or not py:
                continue
            dst.write(f"{word}\t{py}\n")
            count += 1
    if count == 0:
        raise ValueError(f"No valid word/pinyin entries found in {input_file}")
    return count


class AdbClient:
    def __init__(self, serial=None):
        self.serial = serial
        self.base = ["adb"] + (["-s", serial] if serial else [])
        self._root_mode = None

    def run(self, *args, check=True, capture=True):
        return subprocess.run(
            [*self.base, *args],
            check=check,
            text=True,
            capture_output=capture,
        )

    def detect_root(self):
        res = self.run("shell", "id -u", check=False)
        if res.returncode == 0 and res.stdout.strip() == "0":
            self._root_mode = "direct"
            return
        res = self.run("shell", "su -c 'id -u'", check=False)
        if res.returncode == 0 and res.stdout.strip() == "0":
            self._root_mode = "su"
            return
        raise RuntimeError("Device does not grant root via `adb root` or `su`.")

    def shell_root(self, cmd, check=True):
        if self._root_mode is None:
            self.detect_root()
        if self._root_mode == "direct":
            return self.run("shell", cmd, check=check)
        return self.run("shell", f"su -c {shlex.quote(cmd)}", check=check)


def load_frida_js():
    try:
        import frida
    except ImportError as exc:
        raise RuntimeError("Missing Python dependency: frida (install with `pip install frida frida-tools`).") from exc

    major = int(frida.__version__.split(".", 1)[0])
    if major >= 17:
        spec = importlib.util.find_spec("frida_tools")
        if spec is None or not spec.origin:
            raise RuntimeError("Frida 17+ requires frida-tools for bridges/java.js (`pip install frida-tools`).")
        bridge_path = os.path.join(os.path.dirname(spec.origin), "bridges", "java.js")
        if not os.path.isfile(bridge_path):
            raise RuntimeError(f"Cannot find Frida Java bridge at {bridge_path}")
        with open(bridge_path, "r", encoding="utf-8") as f:
            bridge_code = f.read()
        return frida, bridge_code + "\nconst Java = bridge;\n" + FRIDA_SCRIPT
    return frida, FRIDA_SCRIPT


def get_frida_device(frida, serial=None):
    if serial:
        return frida.get_device(serial, timeout=10)
    return frida.get_usb_device(timeout=10)


def is_frida_server_reachable(dev):
    try:
        # enumerate_processes() succeeds via jailed ADB even without frida-server;
        # query_system_parameters() requires an active frida-server/agent backend.
        params = dev.query_system_parameters()
        return isinstance(params, dict) and params.get("access") == "full"
    except Exception:
        return False


def ensure_frida_server(adb, dev, local_frida_server=None):
    if is_frida_server_reachable(dev):
        return None

    if local_frida_server:
        if not os.path.isfile(local_frida_server):
            raise FileNotFoundError(f"frida-server not found: {local_frida_server}")
        adb.run("push", local_frida_server, REMOTE_FRIDA_SERVER, capture=True)
        adb.shell_root(f"chmod 755 {shlex.quote(REMOTE_FRIDA_SERVER)}")
    else:
        chk = adb.shell_root(f"[ -x {shlex.quote(REMOTE_FRIDA_SERVER)} ]", check=False)
        if chk.returncode != 0:
            raise RuntimeError(
                f"frida-server is not running and {REMOTE_FRIDA_SERVER} is missing. "
                "Start it on the device or pass --frida-server <path>."
            )

    adb.shell_root(f"setsid {shlex.quote(REMOTE_FRIDA_SERVER)} -D >/dev/null 2>&1 </dev/null &")
    last_err = None
    for _ in range(20):
        time.sleep(0.5)
        try:
            if is_frida_server_reachable(dev):
                return True
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"frida-server failed to become reachable: {last_err}")


def find_gboard_pid(adb, dev, package):
    res = adb.run("shell", f"pidof {shlex.quote(package)}", check=False)
    if res.returncode == 0 and res.stdout.strip():
        return int(res.stdout.strip().split()[0])
    for proc in dev.enumerate_processes():
        if proc.name in (package, "Gboard"):
            return proc.pid
    raise RuntimeError(f"Process {package} is not running. Open Gboard in Chinese mode once and retry.")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def compile_sysdict(args):
    if not os.path.isfile(args.input):
        raise FileNotFoundError(f"Input dictionary not found: {args.input}")
    if not os.path.isfile(args.java):
        raise FileNotFoundError(f"Java helper not found: {args.java}")

    frida, js_code = load_frida_js()
    adb = AdbClient(args.serial)
    adb.run("get-state")
    adb.detect_root()

    started_frida = False
    remote_dir = f"/data/local/tmp/moedict_compile_{os.getpid()}_{int(time.time())}"
    remote_out_copy = f"{remote_dir}/system_optional_dict_3_3"
    out_filename = f"moedict_tmp_{os.getpid()}_{int(time.time())}"
    remote_cache_out = None
    session = None

    with tempfile.TemporaryDirectory(prefix="moedict_sysdict_") as workdir:
        tsv_path = os.path.join(workdir, "moedict.tsv")
        entry_count = write_clean_tsv(args.input, tsv_path)
        print(f"Prepared {entry_count:,} entries from {args.input}")

        dex_path = build_dex(args.java, workdir, javac_override=args.javac, d8_override=args.d8)
        print(f"Compiled helper dex: {os.path.getsize(dex_path):,} bytes")

        dev = get_frida_device(frida, args.serial)
        try:
            started_frida = ensure_frida_server(adb, dev, args.frida_server)
            pid = find_gboard_pid(adb, dev, args.package)
            print(f"Attached target: {args.package} (pid={pid})")

            adb.shell_root(f"mkdir -p {shlex.quote(remote_dir)} && chmod 755 {shlex.quote(remote_dir)}")
            adb.run("push", tsv_path, f"{remote_dir}/moedict.tsv", capture=True)
            adb.run("push", dex_path, f"{remote_dir}/bulk.dex", capture=True)
            adb.shell_root(
                f"chmod 644 {shlex.quote(remote_dir + '/moedict.tsv')} "
                f"&& chmod 444 {shlex.quote(remote_dir + '/bulk.dex')}"
            )

            session = dev.attach(pid)
            script = session.create_script(js_code)
            script.on("message", lambda msg, _data: print("FRIDA:", msg, file=sys.stderr))
            script.load()

            res = script.exports_sync.compile(
                f"{remote_dir}/bulk.dex",
                f"{remote_dir}/moedict.tsv",
                out_filename,
                args.freq,
                args.token_cat,
                args.raw_max_len,
            )
            if not isinstance(res, dict):
                raise RuntimeError(f"Unexpected compiler response: {res!r}")

            remote_cache_out = res.get("outPath")
            if res.get("error") == "NEED_INIT_ZH_CN":
                samples = res.get("failedSamples")
                extra = f" (samples={samples})" if samples else ""
                raise RuntimeError(
                    "Gboard has not initialized the zh-CN HMM engine in the current process yet. "
                    "Bring up Gboard's Chinese keyboard once on the device, then re-run."
                    + extra
                )
            if not res.get("ok"):
                raise RuntimeError(f"Dictionary compilation failed: {json.dumps(res, ensure_ascii=False)}")

            print(
                f"Compiled: inserted={res['inserted']:,} failed={res['failed']:,} "
                f"(raw={res.get('rawCount', 0):,}, segmented={res.get('segCount', 0):,}) "
                f"dictSize={res['dictSize']:,} insertMs={res['insertMs']} persistMs={res['persistMs']}"
            )
            if res.get("failed"):
                print(f"Failed samples: {res.get('failedSamples')}", file=sys.stderr)

            adb.shell_root(
                f"cp {shlex.quote(remote_cache_out)} {shlex.quote(remote_out_copy)} "
                f"&& chmod 644 {shlex.quote(remote_out_copy)}"
            )
            out_parent = os.path.dirname(os.path.abspath(args.output))
            if out_parent:
                os.makedirs(out_parent, exist_ok=True)
            adb.run("pull", remote_out_copy, args.output, capture=True)

            size = os.path.getsize(args.output)
            digest = sha256_file(args.output)
            print(f"Saved {args.output} ({size:,} bytes, sha256={digest})")
        finally:
            if session is not None:
                try:
                    session.detach()
                except Exception:
                    pass
            if not args.keep_temp:
                if remote_cache_out:
                    adb.shell_root(f"rm -f {shlex.quote(remote_cache_out)}", check=False)
                adb.shell_root(f"rm -rf {shlex.quote(remote_dir)}", check=False)
            if started_frida:
                name = os.path.basename(REMOTE_FRIDA_SERVER)
                adb.shell_root(
                    f"for p in $(pidof {shlex.quote(name)} 2>/dev/null); do kill \"$p\" 2>/dev/null || true; done",
                    check=False,
                )


def main():
    parser = argparse.ArgumentParser(
        description="Compile a tab-separated moegirl dictionary into Gboard's system_optional_dict_3_3 via Frida."
    )
    parser.add_argument("input", help="Input dictionary file (e.g. moegirl.dict.yaml).")
    parser.add_argument("output", help="Output binary path (e.g. system_optional_dict_3_3).")
    parser.add_argument("--freq", type=int, default=10, help="Word frequency passed to Gboard (default: 10).")
    parser.add_argument("--token-cat", type=int, default=16, help="Token category for multi-syllable words (default: 16 for Chinese pinyin).")
    parser.add_argument(
        "--raw-max-len",
        type=int,
        default=2,
        help="Insert entries with <= N syllables as joined full-pinyin (tokenCat=0) to avoid T9 2-key jianpin collisions (default: 2; 0 disables).",
    )
    parser.add_argument("-s", "--serial", default=None, help="adb/Frida device serial.")
    parser.add_argument("--package", default=DEFAULT_PACKAGE, help=f"Gboard package name (default: {DEFAULT_PACKAGE}).")
    parser.add_argument("--frida-server", default=None, help="Local frida-server binary to push if not running.")
    parser.add_argument("--java", default=DEFAULT_JAVA, help="Path to BulkCompiler.java.")
    parser.add_argument("--javac", default=None, help="Path to javac executable.")
    parser.add_argument("--d8", default=None, help="Path to Android SDK d8 executable.")
    parser.add_argument("--keep-temp", action="store_true", help="Keep temporary files on the device.")
    args = parser.parse_args()
    compile_sysdict(args)


if __name__ == "__main__":
    main()
