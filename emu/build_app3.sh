#!/usr/bin/env bash
# Build what app3.py installs: the 3.0 launcher app (open-mpc/plugin-manager, shim/) whose daemon reads the fixture's catalog, into
# emu/build/fx/app3/. Run emu/build.sh first (the fixture plugins and addin come from its fx/work), and have the Manager's themes built.
#   PM=<plugin-manager checkout> MPC_VST=<mpc-vst-plugins> emu/build_app3.sh [aarch64|armv7]   (armv7: Gen1, app3-armv7.tar)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; pm="${PM:?PM: a plugin-manager checkout on the 3.0 branch}"; MV="${MPC_VST:?MPC_VST}"
fx="$here/build/fx/app3"; work="$here/build/fx/work"
[ -f "$work/catalog.full.json" ] || { echo "run emu/build.sh first" >&2; exit 1; }
arch="${1:-aarch64}"
case "$arch" in
aarch64) img=arm64v8/gcc:12-bookworm; plat=linux/arm64; tar=app3.tar ;;
armv7)   img=arm32v7/gcc:11-bullseye; plat=linux/arm/v7; tar=app3-armv7.tar ;;
*) echo "aarch64 or armv7" >&2; exit 2 ;;
esac
mkdir -p "$fx"; rm -rf "$fx/u" "$fx/pkg" "$fx/$tar"
for f in "$work"/*; do cp -L "$f" "$fx/"; done
FIX=http://10.0.2.2:8731
# the package as released (a second argument is the CPU, for the older per-CPU zips), then the daemon swapped for one that reads the fixture
(cd "$pm" && MPC_VST="$MV" sh shim/package_launcher.sh "$fx/pkg" "$arch" >/dev/null)
docker run --rm --platform "$plat" -u "$(id -u):$(id -g)" -v "$pm":/b:ro -v "$fx":/o -w /b "$img" bash -euc "
    gcc -DPM_DAEMON -O2 -w -std=gnu11 -Isrc -DCATALOG_URL='\"$FIX/catalog.json\"' -DCATALOG_URL_FALLBACK='\"\"' -DPATCHES_URL='\"$FIX/patches.json\"' \
        -DPATCHES_URL_FALLBACK='\"\"' -DTILES_BASE='\"$FIX/tiles/\"' -DDEVICE_APPS_URL='\"$FIX/device_apps.json\"' -DCONTROLLERS_URL='\"$FIX/controllers.json\"' -DTHUMBS_URL='\"$FIX/thumbs-pack.json\"' -DTHUMBS_ZIP_URL='\"$FIX/thumbs-pack.zip\"' \
        src/daemon.c -lpthread -ldl -lm -o /o/openmpc-pm-daemon && strip /o/openmpc-pm-daemon"
mkdir "$fx/u"; python3 -I -c 'import sys,zipfile,glob; zipfile.ZipFile(glob.glob(sys.argv[1]+"/*.zip")[0]).extractall(sys.argv[2])' "$fx/pkg" "$fx/u"
app="$fx/u/plugin-manager"   # one zip for every CPU keeps the 32-bit (Gen1) programs in armv7/; the older per-CPU zips at the top
[ "$arch" = armv7 ] && [ -d "$app/armv7" ] && app="$app/armv7"
cp "$fx/openmpc-pm-daemon" "$app/openmpc-pm-daemon"
tar -C "$fx/u" -cf "$fx/$tar" plugin-manager
rm -rf "$fx/u" "$fx/pkg" "$fx/openmpc-pm-daemon"
ls -l "$fx/$tar"
