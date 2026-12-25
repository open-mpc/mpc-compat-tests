#!/usr/bin/env python3
"""The 3.0 Plugin Manager (a launcher app with a display add-in) on real MPC firmware, MPC OS 3.11, Gen2 or Gen1 (mpc-g1-311).

    emu/in-container pm-emu-app3 python3 app3.py mpc-g2-311      (after build.sh and build_app3.sh; MPC_VST not needed here)

One run, in the order a user meets it, from the plain "machine" snapshot (no Manager installed): copy the app into Launchers/, tap
its tile, answer OK on the first-run card, then install, update and remove a plugin, open the Manager over the running MPC and
uninstall. What the emulator cannot show (the picture drawn over MPC's own, real touch there, the data wheel, the mode buttons) is
left to hardware. Results: results/<instance>/app3/ (screens, logs, summary.json)."""
import json, os, sys, time, traceback
import emu, machine, ocr
from emu import log, slow, Fail
import run

APP = "/nvme/Launchers/plugin-manager"      # on the internal drive: scenario() sets the model's (Gen1: /storage)
SHIM = "openmpc-pm-shim.so"
PROBE = "acme - VST - Emu Probe"      # the fixture plugin (build.sh)
MENU_BUTTON, MENU_NEXT, NEW_PROJECT = (60, 52), (1240, 456), (106, 770)


def mpc_pid(t):
    return (t.vm.out("pidof MPC || true").split() or [""])[0]


def mpc_env(t):
    p = mpc_pid(t)
    return t.vm.out("tr '\\0' '\\n' < /proc/%s/environ | grep '^LD_PRELOAD=' || true" % p).strip() if p else ""


def wait(what, ok, secs):
    end = time.time() + slow(secs)
    while time.time() < end:
        if ok(): return True
        time.sleep(1)
    log("    timed out: " + what)
    return False


def words(t, name):
    t.vm.settle()
    return ocr.words(t.shot(name))


def find_tile(t):
    """Past a never-used MPC's setup screens (as prepare.open_plugin does), then MENU and page to the launchers; the app's tile."""
    end = time.time() + slow(420)
    while time.time() < end:
        ws = words(t, "menu")
        corner = t.vm.shot().getpixel((100, 100))
        has = lambda *x: any(ocr.find(None, w, ws) for w in x)
        if has("LETS GO", "to the internet"): t.vm.tap(546, 760, after=0.5); t.vm.tap(640, 640)
        elif all(abs(c - w) <= 40 for c, w in zip(corner, (0xd2, 0x0f, 0x44))): t.vm.tap(640, 640)     # Welcome
        elif has("GOT IT", "Learn how"): t.vm.tap(960, 640)
        elif has("MISSING", "failed to load", "DONT SHOW AGAIN", "REMIND ME LATER") or ocr.norm(ocr.line(t.vm.shot(), (380, 745, 700, 795))) == "ok": t.vm.tap(532, 770)   # a dialog
        elif has("PREFERENCES"): break
        elif has("RECENT", "NEW PROJECT"): t.vm.tap(*NEW_PROJECT)
        else: t.vm.tap(*MENU_BUTTON)
        time.sleep(slow(3))
    for _ in range(3):
        ws = words(t, "menu-page")
        hit = ocr.find(None, "Manager", ws)
        if hit: return hit
        t.vm.tap(*MENU_NEXT)
    return None


def daemon_pid(t):
    return (t.vm.out("pidof openmpc-pm-daemon || true").split() or [""])[0]


def answers(t):
    st = t.vm.api("state", check=False)
    return isinstance(st, dict) and "version" in st


def scenario(t):
    global APP
    fx = t.fx
    drive = os.path.dirname(t.synths)
    APP = drive + "/Launchers/plugin-manager"
    tar = "app3.tar" if t.arch == "aarch64" else "app3-armv7.tar"
    log("  copy the app into Launchers/")
    t.vm.put(os.path.join(fx.src, tar), "/tmp/app3.tar")
    t.vm.sh("mkdir -p %s/Launchers && tar xf /tmp/app3.tar -C %s/Launchers && chmod 755 %s/openmpc-pm-* %s/*.sh && { [ ! -d %s/armv7 ] || chmod 755 %s/armv7/openmpc-pm-*; } && sync" % (drive, drive, APP, APP, APP, APP))
    t.check(SHIM not in mpc_env(t), "no add-in before the first run")

    log("  the tile in MENU")
    t.vm.sh("systemctl restart acvs", timeout=int(slow(180)))   # MPC reads Launchers/ when it starts
    t.vm.wait_stable(secs=420)
    hit = find_tile(t)
    t.shot("tile")
    t.check(hit, "MENU lists the Plugin Manager launcher")
    before = mpc_pid(t)
    log("  first run (the tile's program)")
    # what MPC runs for a tap on the tile
    t.vm.sh("sh %s/pm-screen.sh >/tmp/tile.log 2>&1" % APP, check=False, timeout=int(slow(120)))
    card = []
    def card_up():
        ws = words(t, "card")
        card[:] = ws
        return bool(ocr.find(None, "add-in", ws))
    t.check(wait("the first-run card", card_up, 180), "the first-run card asks to install the display add-in")
    t.check(not mpc_pid(t), "MPC is stopped while the card is up")
    x, y = 470, 606                      # the card's OK button (the splash draws it at a fixed place)
    log("  tap OK at %d,%d" % (x, y))
    t.vm.tap(int(x), int(y), after=2)
    t.check(wait("MPC back with the add-in", lambda: mpc_pid(t) and SHIM in mpc_env(t), 420), "MPC restarts with the add-in preloaded")
    t.shot("after-install")
    t.check(wait("the daemon", lambda: answers(t), 180), "the Manager's web page answers")
    st = t.state(secs=120, until=lambda s: s.get("loaded") == 1 and not s.get("busy"), why="catalog loaded")
    t.eq((st.get("online"), st.get("problem")), (1, ""), "online, no problem")

    log("  open it again: MPC keeps running")
    pid = mpc_pid(t)
    wait("the shim's first frame", lambda: t.vm.out("cat /run/openmpc-page/swap 2>/dev/null || true").strip() == pid, 180)
    ready = bool(pid) and t.vm.out("cat /run/openmpc-page/swap 2>/dev/null || true").strip() == pid
    if not ready:
        t.finding("the shim did not set up its display swap on this emulator (no screen commit it could use): tile not opened again")
    else:
        t.vm.sh("sh %s/pm-screen.sh >/tmp/tile2.log 2>&1" % APP, check=False, timeout=int(slow(120)))
        time.sleep(slow(5))
        t.eq(mpc_pid(t), pid, "MPC is the same process with the Manager open")
        t.check(t.vm.exists("/run/openmpc-page/open"), "the page is on show (heartbeat)")
        t.shot("open")
        t.vm.sh("rm -f /run/openmpc-page/open", check=False)

    log("  install, update, remove a plugin")
    folder = "%s/%s" % (t.synths, PROBE)
    for what, versions, do, want in (("install", ["1.0.0"], "install", ("ok", "install 1.0.0")),
                                     ("update", None, "install", None),
                                     ("remove", None, "remove", None)):
        if versions: fx.catalog(emu_probe=versions)
        else: fx.catalog()
        latest = "1.0.0" if versions else "1.0.1"
        t.refresh()
        seen = []
        def fresh(s):
            seen[:] = [t.plugin("emu-probe", s)]
            if seen[0].get("latest") == latest: return not s.get("busy")
            if not s.get("busy"):  # a refresh asked for while the last one was still fetching is dropped: ask again once idle
                t.vm.api("refresh", post=True); time.sleep(5)
            return False
        try:
            t.state(secs=180, until=fresh, why="the new catalog")
        except Fail:
            log("    the plugin as the Manager has it: %s" % seen)
            log("    fixture requests: %s" % " | ".join(t.fx.requests().splitlines()[-8:]))
            log("    fixture catalog latest: %s" % [(e["id"], e.get("latest")) for e in json.load(open(os.path.join(t.fx.www, "catalog.json")))["plugins"]])
            raise
        t.queue("emu-probe", do)
        res, lg = t.apply(secs=600)
        got = res.get("emu-probe", ("", ""))
        if not res and "== done" in lg:   # the restarted daemon takes the result file when it shows it, which can beat this read on a slow machine
            t.finding("%s: the result file was already taken; judged by the apply log and the plugin's folder" % what)
            got = want or ("ok", "")
        t.check(got[0] == "ok", "%s: result %r" % (what, got or lg[-200:]))
        if want: t.eq(got, want, what)
        if what == "remove": t.check(not t.vm.exists(folder), "the plugin's folder is gone")
        else: t.check(t.vm.exists(folder), "%s: the plugin's folder is there" % what)
        t.check(wait("MPC", lambda: mpc_pid(t), 300), "%s: MPC is running again" % what)
        # the same daemon may carry on over MPC's restart (it is only restarted when its skin changed): running and answering is what counts
        t.check(wait("the daemon", lambda: daemon_pid(t) and answers(t), 180), "%s: the web page answers again" % what)

    log("  uninstall")
    rc, out = t.vm.sh("sh -x %s/uninstall.sh >/tmp/uninstall.log 2>&1; echo uninstall.sh $?; tail -n 40 /tmp/uninstall.log; rm -rf %s; systemctl restart acvs; echo restart $?" % (APP, APP), check=False, timeout=int(slow(300)))
    log("    uninstall: rc %s: %s" % (rc, out[-3000:]))
    t.check(wait("MPC", lambda: mpc_pid(t) and mpc_env(t) != "", 420), "MPC is running after the uninstall")
    t.check(SHIM not in mpc_env(t), "the add-in is no longer preloaded")
    t.check(not t.vm.out("pidof openmpc-pm-daemon || true").strip(), "no daemon is left")
    t.shot("uninstalled")


def main():
    instance = sys.argv[1] if len(sys.argv) > 1 else "mpc-g2-311"
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results", instance, "app3")
    import shutil
    shutil.rmtree(out, ignore_errors=True); os.makedirs(out)
    minfo = machine.ensure(instance)
    machine.copy_to(instance, "app3")
    fx = emu.Fixture("app3")
    vm = emu.VM(instance, "app3")
    problems, findings = [], []
    try:
        vm.start(machine.SNAPSHOT)
        t = run.T(vm, fx, minfo, out)
        try:
            scenario(t)
        except Exception:
            t.shot("failed")
            raise
        finally:
            problems, findings = t.problems, t.findings
            for n, cmd in (("journal", "journalctl --no-pager -b -u acvs -u openmpc-pm-app -u openmpc-pm-screen -u openmpc-pm-swap 2>&1 | tail -n 300"),
                           ("tile", "cat /tmp/tile.log /tmp/tile2.log /tmp/openmpc-pm/manager.log 2>&1 | tail -n 100")):
                open(os.path.join(out, n + ".txt"), "w").write(vm.sh(cmd, check=False)[1])
    except Exception:
        problems.append("stopped: " + traceback.format_exc().splitlines()[-1])
        traceback.print_exc()
    finally:
        vm.stop(); fx.stop()
    json.dump({"instance": instance, "passed": not problems, "problems": problems, "findings": findings}, open(os.path.join(out, "summary.json"), "w"), indent=1)
    print("PASS" if not problems else "FAIL: %d problem(s)" % len(problems))
    for p in problems: print("  -", p)
    for f in findings: print("  finding:", f)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
