"""Attempts to reproduce open-mpc/plugin-manager#104 on the emulator: an update that never takes, a plugin that stays under Available,
and the Plugin Manager app that will not reinstall after a removal. Each scenario sets up one condition the reports point at and checks
what the Manager shows afterwards. Only on firmware that loads plugins from "<drive>/VST2 Plugins" (MPC OS 3.10.1+), where the reports are."""
import time
from run import scenario
from emu import log, slow
from scenarios import PROBE, add_drive, api_install, leftovers
from routes import wait_mpc, mpc_pid, guest

ZIP_DIR = "Emu-Probe-%s/portable/" + PROBE


def by_hand(t, ver, syn, name=PROBE, drop=()):
    """Copy the plugin's folder from its release zip into syn/name the way a person does it by hand (no installer, no Manager)."""
    src = t.fx.src + "/Emu-Probe-%s-mpc-%s.zip" % (ver, t.arch)
    t.vm.put(src, "/tmp/bh.zip")
    rm = "".join(" && rm -f '%s/%s'" % ("/tmp/bh/" + ZIP_DIR % ver, f) for f in drop)
    rc, out = guest(t, "rm -rf /tmp/bh && mkdir -p /tmp/bh '%s' && cd /tmp/bh && unzip -q /tmp/bh.zip%s && cp -a '/tmp/bh/%s' '%s/%s'"
                    % (syn, rm, ZIP_DIR % ver, syn, name), "by-hand")
    t.check(rc == 0, "copied %s %s by hand to %s/%s: %s" % (PROBE, ver, syn, name, out.strip()[-200:]))


def restart(t):
    """MPC restarted, as after a by-hand copy, and the Manager opened again: its state."""
    pid = mpc_pid(t)
    t.vm.sh("systemctl restart acvs", check=False, timeout=int(slow(120)))
    wait_mpc(t, other_than=pid)
    return t.reopen()


def probe_state(t, st, what):
    p = t.plugin("emu-probe", st)
    log("    %s: emu-probe installed=%r latest=%r state=%r" % (what, p.get("installed"), p.get("latest"), p.get("state")))
    return p.get("installed"), p.get("state")


def copies(t):
    """Every Emu Probe folder on the machine: its path and the version in its manifest."""
    # one line per folder, not per path: on Gen1 /storage is also mounted at /media/acvs-content
    out = t.vm.out("find /nvme /storage /media /sdcard /data -name emu_probe.so 2>/dev/null | while read -r f; do d=${f%/*}; "
                   "echo \"$(stat -c '%d:%i' \"$d\")|$d|$(grep -o '\"version\": \"[^\"]*' \"$d/mpc-plugin.json\" 2>/dev/null | cut -d'\"' -f4)\"; done | sort -u -t'|' -k1,1")
    return [l.split("|", 1)[1] for l in out.splitlines() if l.strip()]


def update_and_check(t, what):
    """Update emu-probe through the Manager, open it again, and check it no longer offers the update."""
    res, lg = api_install(t, "emu-probe")
    t.eq(res.get("emu-probe"), ("ok", "install 1.0.1"), "%s: result of the update" % what)
    st = t.reopen()
    got = probe_state(t, st, what + ", after the update")
    t.eq(got, ("1.0.1", "installed"), "%s: after the update the Manager shows 1.0.1 installed, not the update again (copies: %s)" % (what, copies(t)))
    st = restart(t)
    got = probe_state(t, st, what + ", after another MPC restart")
    t.eq(got, ("1.0.1", "installed"), "%s: still 1.0.1 installed after MPC restarts again" % what)


@scenario
def r104_update_after_by_hand(t):
    """#104 (1): a plugin copied by hand from its release zip, then updated with the Manager: the update must take."""
    if not t.external: return
    t.fx.catalog(emu_probe=["1.0.0"])
    by_hand(t, "1.0.0", t.synths)
    st = restart(t)
    t.eq(probe_state(t, st, "copied by hand"), ("1.0.0", "installed"), "a folder copied by hand counts as installed")
    t.fx.catalog()
    st = t.refresh()
    t.eq(probe_state(t, st, "1.0.1 on offer"), ("1.0.0", "update"), "the update is offered")
    update_and_check(t, "by hand")
    t.eq(leftovers(t, t.synths), [], "nothing left over")


@scenario
def r104_update_renamed_folder(t):
    """#104 (1): the same, with the folder under a name of its own (as a by-hand copy can have): the update must replace it, not
    leave it next to a new folder that still says 1.0.0."""
    if not t.external: return
    t.fx.catalog()
    by_hand(t, "1.0.0", t.synths, name="Emu Probe")
    st = restart(t)
    t.eq(probe_state(t, st, "renamed by hand"), ("1.0.0", "update"), "a renamed folder counts as installed, with its update")
    update_and_check(t, "renamed folder")
    c = copies(t)
    t.eq(len(c), 1, "one copy of the plugin after the update, the renamed folder taken over: %s" % c)
    t.check(not t.vm.exists(t.synths + "/Emu Probe"), "the renamed folder is gone")


@scenario
def r104_update_two_drives(t):
    """#104 (1): a copy on the internal drive and one on a card (both VST2 Plugins, as after moving to a card): after an update, the
    Manager must not keep offering it because of the copy it did not update."""
    if not t.external: return
    mnt = add_drive(t, "EMU CARD", "exfat", "rw", mb=128, mkfs="-c 128K")
    t.fx.catalog()
    by_hand(t, "1.0.0", t.synths)
    by_hand(t, "1.0.0", mnt + "/VST2 Plugins")
    st = restart(t)
    t.eq(probe_state(t, st, "two copies"), ("1.0.0", "update"), "two copies: installed, with the update")
    update_and_check(t, "two drives")


@scenario
def r104_no_manifest(t):
    """#104 (2): a folder copied by hand from a zip without mpc-plugin.json (older releases, other sites): it must still count as
    installed (matched by name or UID), not stay under Available."""
    if not t.external: return
    t.fx.catalog(emu_probe=["1.0.0"])
    by_hand(t, "1.0.0", t.synths, drop=("mpc-plugin.json",))
    st = restart(t)
    t.eq(probe_state(t, st, "no mpc-plugin.json")[1], "installed", "a folder without mpc-plugin.json counts as installed")


@scenario
def r104_install_to_card_then_reopen(t):
    """#104 (2): installed with the Manager to a card, then the Manager opened again with the internal drive as the target: the plugin
    must show as installed."""
    if not t.external: return
    mnt = add_drive(t, "EMU CARD", "exfat", "rw", mb=128, mkfs="-c 128K")
    syn = mnt + "/VST2 Plugins"
    t.vm.sh("mkdir -p '%s'" % syn)
    t.fx.catalog(emu_probe=["1.0.0"])
    st = t.refresh()
    names = [x["path"] for x in st["targets"]]
    if not t.check(syn in names, "the card is an install target: %s" % names): return
    t.vm.api("target?k=%d" % names.index(syn), post=True)
    time.sleep(2)
    res, lg = api_install(t, "emu-probe")
    t.eq(res.get("emu-probe"), ("ok", "install 1.0.0"), "result of the install to the card")
    st = t.reopen()
    names = [x["path"] for x in st["targets"]]
    if t.synths in names: t.vm.api("target?k=%d" % names.index(t.synths), post=True); time.sleep(2)
    st = t.reopen()
    t.eq(probe_state(t, st, "on the card, target internal"), ("1.0.0", "installed"), "a plugin on the card shows as installed")
    st = restart(t)
    t.eq(probe_state(t, st, "after an MPC restart"), ("1.0.0", "installed"), "still installed after MPC restarts")


@scenario
def r104_app_remove_reinstall(t):
    """#104 (3): the Plugin Manager app installed from the catalog, removed with the Manager, then installed again: the Manager must
    show it as not installed in between, and the second install must bring the app back (its files, its daemon, its tile)."""
    if not t.external: return
    from modeslot import serve_app, app_checks
    ver = serve_app(t)
    st = t.refresh()
    if st.get("migrate"): t.vm.api("migrate?on=0", post=True)
    t.queue("pm-app")
    res, lg = t.apply()
    t.eq(res.get("pm-app"), ("ok", "install %s" % ver), "result of the first install")
    app_checks(t, "first install")
    st = t.reopen()
    # once the app is in, its own daemon answers the web API; this scenario can drive it only when that daemon reads the fixture catalog
    # (an app built with the fixture's CATALOG_URL), not the published app, which looks for the live site
    if not t.plugin("emu-probe", st):
        log("    the app's daemon does not read the fixture catalog (a published or release build): removal and reinstall not driven")
        return
    t.eq(t.plugin("pm-app", st).get("installed"), ver, "the Manager sees the app")
    t.queue("pm-app", "remove")
    res, lg = t.apply()
    t.eq(res.get("pm-app", ("",))[0], "ok", "result of the removal")
    t.check(not t.vm.exists("/data/mpc-addins/pm-app"), "the app's folder is gone")
    st = t.reopen()
    p = t.plugin("pm-app", st)
    log("    after the removal: pm-app installed=%r state=%r" % (p.get("installed"), p.get("state")))
    t.eq((p.get("installed") or "", p.get("state")), ("", "install"), "after the removal the Manager offers the app again, not as installed")
    t.queue("pm-app")
    res, lg = t.apply()
    t.eq(res.get("pm-app"), ("ok", "install %s" % ver), "result of the second install")
    t.check(t.vm.exists("/data/mpc-addins/pm-app/modeslot.so"), "the app is back in /data/mpc-addins/pm-app")
    app_checks(t, "reinstalled")
    st = t.reopen()
    t.eq(t.plugin("pm-app", st).get("installed"), ver, "the Manager sees the reinstalled app")
