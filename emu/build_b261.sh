#!/usr/bin/env bash
# Build what bundle261.py installs, into emu/build/fx/b261/ (or $1): "Plugin Manager 3" as packaged from a 3.0 checkout, the released 2.x
# "Plugin Manager App" add-in, and every daemon in them swapped for one that reads the fixture's catalog. Have the Manager's themes and both
# daemons built in the checkout first (vst/build_themes.sh aarch64, vst/build_daemon.sh armv7, vst/build_splash.sh armv7). Needs docker and gh.
#   PM=<plugin-manager checkout> MPC_VST=<mpc-vst-plugins> emu/build_b261.sh [OUT_DIR]
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; pm="${PM:?PM: a plugin-manager checkout on the 3.0 branch}"; MV="${MPC_VST:?MPC_VST}"
fx="${1:-$here/build/fx/b261}"; mkdir -p "$fx"; fx="$(cd "$fx" && pwd)"
U=http://10.0.2.2:8731
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
mkdir "$W/src261" "$W/dist" "$W/old"
git -C "$pm" archive plugin-manager-g2-v2.6.1 src vst | tar -x -C "$W/src261"
(cd "$pm" && MPC_VST="$MV" sh shim/package_launcher.sh "$W/dist" >/dev/null)
gh release download plugin-manager-app-v2.6.1 -R open-mpc/plugin-manager -p 'Plugin-Manager-App-2.6.1-*.zip' -D "$W/old"
for arch in aarch64 armv7; do
    case $arch in aarch64) img=arm64v8/gcc:12-bookworm; plat=linux/arm64 ;; armv7) img=arm32v7/gcc:11-bullseye; plat=linux/arm/v7 ;; esac
    for v in 261:"$W/src261" 300:"$pm"; do
        docker run --rm --platform $plat -u "$(id -u):$(id -g)" -v "${v#*:}":/b:ro -v "$fx":/o -w /b $img bash -euc "
            gcc -DPM_DAEMON -O2 -w -std=gnu11 -Isrc -DCATALOG_URL='\"$U/catalog.json\"' -DCATALOG_URL_FALLBACK='\"\"' -DPATCHES_URL='\"$U/patches.json\"' \
              -DPATCHES_URL_FALLBACK='\"\"' -DTILES_BASE='\"$U/tiles/\"' -DDEVICE_APPS_URL='\"$U/device_apps.json\"' -DCONTROLLERS_URL='\"$U/controllers.json\"' \
              -DTHUMBS_URL='\"$U/thumbs-pack.json\"' -DTHUMBS_ZIP_URL='\"$U/thumbs-pack.zip\"' src/daemon.c -lpthread -ldl -lm -o /o/pm${v%%:*}-$arch && strip /o/pm${v%%:*}-$arch"
    done
done
rm -f "$fx"/Plugin-Manager-App-*.zip "$fx"/old-*.zip
python3 -I - "$W/dist" "$W/old" "$fx" <<'PY'
import glob, hashlib, io, os, sys, tarfile, zipfile
dist, old, fx = sys.argv[1:4]
daemon = lambda v, arch: open("%s/pm%s-%s" % (fx, v, arch), "rb").read()


def rewrite(src, dest, change):
    """The zip with change(top folder, files) applied, its SHA256SUMS following."""
    with zipfile.ZipFile(src) as z:
        infos = z.infolist(); data = {i.filename: z.read(i) for i in infos}
    top = infos[0].filename.split("/")[0]
    name, body = change(top, data)
    data[top + "/" + name] = body
    lines = data[top + "/SHA256SUMS"].decode().splitlines()
    data[top + "/SHA256SUMS"] = "".join((hashlib.sha256(body).hexdigest() + "  " + name if l.endswith("  " + name) else l) + "\n" for l in lines).encode()
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for i in infos: z.writestr(i, data[i.filename])
    print("fixture", os.path.basename(dest))


def packed_app(top, data):
    swap = {"plugin-manager/openmpc-pm-daemon": daemon("300", "aarch64"), "plugin-manager/armv7/openmpc-pm-daemon": daemon("300", "armv7")}
    out, done = io.BytesIO(), 0
    with tarfile.open(fileobj=io.BytesIO(data[top + "/pm-app-folder.tar.gz"]), mode="r:gz") as a, tarfile.open(fileobj=out, mode="w:gz") as b:
        for m in a.getmembers():
            f = a.extractfile(m) if m.isfile() else None
            body = f.read() if f else None
            if m.name in swap: body = swap[m.name]; m.size = len(body); done += 1
            b.addfile(m, io.BytesIO(body) if body is not None else None)
    assert done == 2
    return "pm-app-folder.tar.gz", out.getvalue()


for src in glob.glob(dist + "/Plugin-Manager-App-*.zip"):
    rewrite(src, os.path.join(fx, os.path.basename(src)), packed_app)
for arch in ("armv7", "aarch64"):
    rewrite("%s/Plugin-Manager-App-2.6.1-mpc-%s.zip" % (old, arch), "%s/old-%s.zip" % (fx, arch),
            lambda top, data: ("openmpc-pm-daemon", daemon("261", arch)))
PY
