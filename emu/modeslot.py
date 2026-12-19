"""The Plugin Manager app (open-mpc/plugin-manager, modeslot/) on the real MPC firmware.

The app's shim turns MPC's unused mode slot 0x2090 into a "Plugin Manager" tile in MENU whose page the Manager's daemon draws. It
loads into MPC and patches its code, so it only runs on the firmware builds it was profiled for (MPC OS 3.10.1: Gen2, Gen1 MPC and
Force) and must leave every other build alone. The scenario runs the published release zip on each machine:
  * on a 3.10.1 machine: the shim installs ("modeslot: installed ... named "Plugin Manager"" in MPC's log), MENU has the tile, the tile
    opens the page, and after the removal MPC runs without the shim;
  * on any other machine: the shim refuses ("modeslot: refused") and the app's web page still answers.
build.sh puts the zips beside the fixture's files; PM_MODESLOT_DIR names another folder (a build to check before it is published).
"""
import glob, os, re, time
from PIL import Image
import emu, ocr
from emu import Fail, slow
from run import scenario
from routes import guest, wait_mpc, preload, mpc_pid, tail, clean

DIALOG_TITLE = (180, 190, 1100, 280)     # the title bar of a tall dialog
MENU_BUTTON = (60, 52)                 # the grid icon at the top left of the touch UI
DIALOG_OK = (532, 770)                 # a dialog's single button
NEW_PROJECT = (106, 770)
MENU_NEXT = (1240, 456)                # MENU's next-page arrow


def newest_zip(folder, prefix, arch):
    zips = sorted(glob.glob(os.path.join(folder, "%s-*-mpc-%s.zip" % (prefix, arch))), key=os.path.getmtime)
    return zips[-1] if zips else None


def mpc_log(t):
    """What the shim and the app's start script said inside MPC (the service's journal)."""
    return t.vm.sh("journalctl --no-pager -b -u acvs 2>&1 | grep -E 'modeslot|pm-app' || true", check=False, timeout=int(slow(60)))[1]


def install(t, prefix, what):
    """Put the release zip in the guest and run its install.sh; the restart is real. Returns (folder in the guest, the new MPC pid)."""
    folder = os.environ.get("PM_MODESLOT_DIR") or t.fx.src
    z = newest_zip(folder, prefix, t.arch)
    if not z: raise Fail("%s: no %s zip for %s in %s: run emu/build.sh" % (what, prefix, t.arch, folder))
    pid = mpc_pid(t)
    t.vm.put(z, "/tmp/%s.zip" % prefix)
    rc, out = guest(t, "rm -rf /tmp/ms && mkdir /tmp/ms && cd /tmp/ms && unzip -q /tmp/%s.zip && cd %s-* && sh install.sh -y" % (prefix, prefix), what + "-install", 600)
    t.check(rc == 0 and "Done." in out, "%s: install.sh exit %d: %s" % (what, rc, tail(out)))
    return os.path.basename(z), wait_mpc(t, other_than=pid)


def open_menu_tile(t, what):
    """MENU, then the Plugin Manager tile: what the screen shows after each step is kept in the results. A restarted MPC draws nothing for
    minutes on a slow guest, so MENU is tapped until its grid is up (PREFERENCES: only MENU has it, a track screen can also say
    "Plugin Manager"); the tile can be on the grid's second page."""
    import ocr                         # here, not above: --list and --plan run on the host, which need not have PIL
    from PIL import Image
    t.vm.wait_stable(secs=300)
    end = time.time() + slow(180)
    while True:
        t.vm.settle()
        shot = t.shot(what + "-menu")
        ws = ocr.words(shot)
        if ocr.find(None, "PREFERENCES", ws) or time.time() > end: break
        # "Project is missing plug-in files" covers MENU's button; in the whole picture its title is not read, so read the title alone
        title = ocr.norm(ocr.line(shot if hasattr(shot, "crop") else Image.open(shot), DIALOG_TITLE))
        if ocr.find(None, "MISSING", ws) or "missing" in title: t.vm.tap(*DIALOG_OK)
        elif ocr.find(None, "RECENT", ws): t.vm.tap(*NEW_PROJECT)     # "Select Project", what a restarted MPC opens on
        else: t.vm.tap(*MENU_BUTTON)
        time.sleep(slow(3))
    t.check(ocr.find(None, "PREFERENCES", ws), "%s: MENU opens" % what)
    if not ocr.find(None, "Manager", ws):
        t.vm.tap(*MENU_NEXT)
        t.vm.settle()
        ws = ocr.words(t.shot(what + "-menu2"))
    t.check(ocr.find(None, "Manager", ws), "%s: MENU shows a Plugin Manager tile" % what)
    t.vm.tap_text("MANAGER", fresh=True)
    t.vm.settle()


def expect_page(t, what, *texts):
    import ocr
    t.vm.wait_stable()
    ws = ocr.words(t.shot(what + "-page"))
    for text in texts:
        t.check(ocr.find(None, text, ws), "%s: the slot's page shows %r" % (what, text))


@scenario
def modeslot_app(t):
    """The Plugin Manager app from its zip: on a machine that loads plug-ins from VST2 Plugins (MPC OS 3.10.1 and 3.11.0, the builds
    the app has profiles for) the tile shows the Manager's own page and the web page answers; elsewhere the shim refuses but the app
    still starts, so the web page answers; a clean removal."""
    expect = t.external
    _, pid = install(t, "Plugin-Manager-App", "pmapp")
    remove_script = t.vm.exists("/data/mpc-addins/pm-app/pm-app-remove.sh")
    log = mpc_log(t)
    # up to 2.5.3 the app read MPC's program for launchers before it started its daemon, a minute or two on a build the mode slot
    # refuses the first time (plugin-manager, the launcher check now runs in the background)
    end = time.time() + slow(180)
    while time.time() < end and not t.vm.out("pidof openmpc-pm-daemon || true").strip(): time.sleep(1)
    t.check(t.vm.out("pidof openmpc-pm-daemon || true").strip(), "pm-app: the app's daemon is running")
    exe = t.vm.out("readlink /proc/$(pidof openmpc-pm-daemon | cut -d' ' -f1)/exe || true").strip()
    t.eq(exe, "/data/mpc-addins/pm-app/openmpc-pm-daemon", "pm-app: the daemon that runs is the app's own")
    t.has(log, "modeslot: started /data/mpc-addins/pm-app/pm-app-start.sh", "pm-app: the shim ran the start script")
    state = ""
    end = time.time() + slow(60)
    while time.time() < end and '"version"' not in state:
        state = t.vm.out("wget -q -O - http://127.0.0.1:8790/api/state 2>/dev/null || true")
        time.sleep(2)
    t.has(state, '"version"', "pm-app: the web page's state answers on port 8790")
    if expect:
        t.has(log, "modeslot: installed:", "pm-app: the shim installed on this firmware")
        open_menu_tile(t, "pmapp")
        expect_page(t, "pmapp", "PLUGIN MANAGER")
    else:
        t.has(log, "modeslot: refused", "pm-app: the shim refuses this firmware")
        t.hasnt(log, "modeslot: installed:", "pm-app: nothing is patched on this firmware")
    pid = mpc_pid(t)
    rc, out = guest(t, "sh /data/mpc-addins/pm-app/uninstall.sh -y", "pmapp-uninstall")
    t.check(rc == 0 and "Removed" in out, "pm-app: uninstall.sh exit %d: %s" % (rc, tail(out)))
    wait_mpc(t, other_than=pid)
    t.hasnt(preload(t), "modeslot.so", "pm-app: MPC no longer preloads it")
    if remove_script:   # an app with pm-app-remove.sh (ADDIN_REMOVE, addin-lib 2026-12) also takes away what it made while it ran
        clean(t, "pm-app: uninstall.sh")
        left = t.vm.out("ls -d /run/openmpc-pm-app /data/mpc-addins/pm-app '/nvme/MPC Documents/Launchers/OpenMPC Plugin Manager' "
                        "'/storage/MPC Documents/Launchers/OpenMPC Plugin Manager' 2>/dev/null || true").split("\n")
        if not t.vm.out("pidof openmpc-pm-daemon || true").strip(): left += t.vm.out("ls -d /run/openmpc-page 2>/dev/null || true").split("\n")
        t.eq([x for x in left if x.strip()], [], "pm-app: nothing the app made is left")


def serve_app(t):
    """The app's zip as a catalog entry and the real Addin Restore patch (from MPC_VST) in the fixture, as the live catalog lists them."""
    import hashlib, json, zipfile
    folder = os.environ.get("PM_MODESLOT_DIR") or t.fx.src
    z = newest_zip(folder, "Plugin-Manager-App", t.arch)
    if not z: raise Fail("no Plugin-Manager-App zip for %s in %s" % (t.arch, folder))
    data = open(z, "rb").read()
    with zipfile.ZipFile(z) as f:
        man = json.loads(f.read([n for n in f.namelist() if n.endswith("/mpc-plugin.json")][0]))
    t.fx.put("pm-app.zip", data)
    a = {"url": "http://10.0.2.2:8731/pm-app.zip", "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
    ver = dict(a, version=man["version"], assets={t.arch: a}, defer=True, channel="stable", date="2026-04-01", yanked=False,
               manifest=man, max_glibc=man.get("max_glibc", ""), os_compat=[], gen2=t.arch == "aarch64", notes="A fixture release.")
    t.fx.full["plugins"].append({"id": "pm-app", "name": "Plugin Manager App", "author": "sd88me", "repo": "open-mpc/plugin-manager",
        "kind": "addin", "license": "MIT", "style": "utility", "tags": ["test"], "summary": "The app under test.",
        "distribution": "release", "source_available": True, "latest": man["version"], "versions": [ver]})
    mv = os.environ["MPC_VST"]
    script = open(os.path.join(mv, "tools/mpc_patch/addin_restore/addin-restore-patch.sh"), "rb").read()
    entry = [p for p in json.load(open(os.path.join(mv, "catalog/patches.json")))["patches"] if p["id"] == "addin-restore"][0]
    entry["script"] = {"url": "http://10.0.2.2:8731/addin-restore.sh", "sha256": hashlib.sha256(script).hexdigest()}
    t.fx.put("addin-restore.sh", script)
    t.fx.put("patches.json", json.dumps({"schema": 1, "patches": [entry]}))
    t.fx.catalog(only=["plugin-manager-g2", "pm-app"])
    return man["version"]


def loaded(t, what, secs=300):
    """Wait for an MPC that preloads the shim (after a reboot Addin Restore restarts MPC once to get there)."""
    end = time.time() + slow(secs)
    while time.time() < end:
        env = t.vm.sh("p=$(pidof MPC) && tr '\\0' '\\n' < /proc/${p%% *}/environ | grep '^LD_PRELOAD='", check=False)[1]
        if "pm-app/modeslot.so" in env: return True
        time.sleep(2)
    return t.check(False, "%s: MPC preloads the app's shim" % what)


def app_checks(t, what):
    if not loaded(t, what): return
    end = time.time() + slow(90)
    while time.time() < end and not t.vm.out("pidof openmpc-pm-daemon || true").strip(): time.sleep(1)
    t.has(mpc_log(t), "modeslot: installed:", "%s: the shim installed" % what)
    state = ""
    end = time.time() + slow(90)
    while time.time() < end and '"version"' not in state:
        state = t.vm.out("wget -q -O - http://127.0.0.1:8790/api/state 2>/dev/null || true")
        time.sleep(2)
    t.has(state, '"version"', "%s: the web page answers on port 8790" % what)
    open_menu_tile(t, what)
    expect_page(t, what, "PLUGIN MANAGER")


@scenario
def app_from_catalog(t):
    """The Plugin Manager app installed the way a user gets it: from the catalog, through the Manager (which adds Addin Restore on
    Gen2), and still there after the machine reboots."""
    if not t.external: return
    ver = serve_app(t)
    st = t.refresh()
    if st.get("migrate"): t.vm.api("migrate?on=0", post=True)
    t.queue("pm-app")
    res, lg = t.apply()
    t.eq(res.get("pm-app"), ("ok", "install %s" % ver), "result of the install")
    t.check(t.vm.exists("/data/mpc-addins/pm-app/modeslot.so"), "the app is in /data/mpc-addins/pm-app")
    restore = t.vm.out("ls /nvme/'MPC Documents/Devices/Addin Restore' 2>/dev/null || true")
    if t.arch == "aarch64": t.has(restore, "addin_restore.lua", "Addin Restore was installed with the app")
    app_checks(t, "installed")
    # an orderly shutdown: MPC is stopped first (a cut with it running only adds its "not properly shut down" box), then off and on
    t.vm.sh("systemctl stop acvs && sync", check=False, timeout=int(slow(120)))
    t.vm.kill()
    t.vm.start()
    app_checks(t, "rebooted")
    t.keep("device.txt")
