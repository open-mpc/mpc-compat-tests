#!/usr/bin/env python3
"""The 2.6.1 Manager (its background server, built from the release tag against the fixture catalog) installs "Plugin Manager 3", the add-in
(pm-app) that carries the 3.0 launcher app, on MPC OS 3.11. With "old" as a second argument the 2.x "Plugin Manager App" add-in is
installed first, and the update is run by its own daemon. emu/build_b261.sh makes what it needs, in build/fx/b261/.

    emu/in-container pm-emu-b261 python3 bundle261.py mpc-g2-311|mpc-g1-311 [old]"""
import glob, hashlib, json, os, shutil, sys, time, traceback, zipfile
import emu, machine
from emu import log, slow, Fail
import run
from app3 import find_tile, mpc_pid, mpc_env, wait, answers, SHIM

HERE = os.path.dirname(os.path.abspath(__file__))
B = os.path.join(HERE, "build", "fx", "b261")
ADDIN = "/data/mpc-addins/pm-app"
OLD = "old" in sys.argv[2:]
FIX = "http://10.0.2.2:8731"


def offer(fx):
    """The fixture catalog plus the pm-shim add-in, as catalog_build.py would list it."""
    fx.catalog()
    assets, man = {}, None
    for arch in ("armv7", "aarch64"):
        z = glob.glob(os.path.join(B, "Plugin-Manager-App-3.*-mpc-%s.zip" % arch))[0]
        data = open(z, "rb").read()
        fx.put(os.path.basename(z), data)
        assets[arch] = {"url": "%s/%s" % (FIX, os.path.basename(z)), "sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        if arch == "armv7":
            with zipfile.ZipFile(z) as f:
                man = json.loads(f.read([n for n in f.namelist() if n.endswith("/mpc-plugin.json")][0]))
    v = dict(assets["armv7"], version=man["version"], assets=assets, defer=True, channel="stable", date="2026-01-02", yanked=False,
             manifest=man, max_glibc=man["max_glibc"], os_compat=[], gen2=True, notes="")
    path = os.path.join(fx.www, "catalog.json")
    c = json.load(open(path))
    c["plugins"].append({"id": "pm-app", "name": "Plugin Manager 3", "author": "sd88me", "repo": "open-mpc/plugin-manager", "kind": "addin",
                         "license": "MIT", "style": "utility", "tags": ["manager"], "summary": man["about"], "distribution": "release",
                         "source_available": True, "min_os": "3.10.1", "latest": man["version"], "versions": [v]})
    json.dump(c, open(path, "w"))


def scenario(t):
    drive = os.path.dirname(t.synths)
    app = drive + "/Launchers/plugin-manager"
    exe = "openmpc-pm-daemon" if t.arch == "aarch64" else "armv7/openmpc-pm-daemon"
    if OLD:
        t.vm.sh("echo dark > '%s/.openmpcpm-theme'" % t.settings.split("/Settings/")[0])   # a saved DARK theme, as SETTINGS THEME keeps it
        log("  the 2.x Plugin Manager App add-in, installed as released")
        with zipfile.ZipFile(os.path.join(B, "old-%s.zip" % t.arch)) as z:
            top = z.namelist()[0].split("/")[0]
        t.vm.put(os.path.join(B, "old-%s.zip" % t.arch), "/data/old.zip")
        out = t.vm.out("cd /data && rm -rf oldpkg && unzip -q old.zip -d oldpkg && cd oldpkg/%s && sh install.sh -y -t %s 2>&1; echo rc $?; rm /data/old.zip" % (top, ADDIN), timeout=int(slow(600)))
        t.check("rc 0" in out, "the 2.x add-in installs: %s" % out[-600:])
        t.check(wait("MPC with the 2.x add-in", lambda: mpc_pid(t) and "modeslot.so" in mpc_env(t), 420), "MPC runs with the 2.x add-in's library")
    else:
        log("  the 2.6.1 Manager")
        t.vm.put(os.path.join(B, "pm261-" + t.arch), "/data/pm261/openmpc-pm-daemon")
        t.vm.sh("chmod 755 /data/pm261/openmpc-pm-daemon && systemd-run --unit=openmpc-pm-daemon --collect /data/pm261/openmpc-pm-daemon")
    offer(t.fx)
    t.check(wait("2.6.1", lambda: answers(t), 180), "2.6.1's web page answers")
    log("    version %s" % t.state(secs=120, until=lambda s: s.get("loaded") == 1 and not s.get("busy"), why="catalog loaded").get("version"))
    t.refresh()
    p = t.plugin("pm-app")
    log("    2.6.1 lists it as: %s" % json.dumps(p)[:300])
    t.check(p, "2.6.1 lists the add-in")
    if OLD:
        t.check("update" in json.dumps(p).lower() or p.get("installed") == "2.6.1", "it is offered as an update of the installed 2.6.1: %s" % json.dumps(p)[:300])
    t.check(not t.vm.exists(app), "the app is not there yet")

    log("  install it from 2.6.1")
    t.queue("pm-app", "install")
    res, lg = t.apply(secs=600)
    got = res.get("pm-app", ("", ""))
    if not res and "== done" in lg:
        t.finding("install: the result file was already taken; judged by the apply log")
        got = ("ok", "")
    t.check(got[0] == "ok", "install: result %r %s" % (got, lg[-1500:]))
    t.check(wait("MPC with the add-in", lambda: mpc_pid(t) and SHIM in mpc_env(t), 420), "MPC runs with the add-in preloaded")
    t.check(wait("the app unpacked", lambda: t.vm.exists(app + "/launcher.json") and not t.vm.exists(ADDIN + "/pm-app-folder.tar.gz"), 180),
            "the app is in Launchers/ and the pack is gone")
    t.eq(t.vm.out("cat %s/app.dir" % ADDIN).strip(), app, "app.dir")
    if t.arch == "aarch64":
        status = lambda: t.vm.out("sh %s/addin-restore-patch.sh status 2>&1 | tail -n 1" % app).strip()
        t.check(wait("Addin Restore", lambda: "state=patched" in status(), 120), "Addin Restore is installed: %s" % status())
    pid3 = []
    def three():
        pid3[:] = t.vm.out("pidof openmpc-pm-daemon || true").split()
        return len(pid3) == 1 and exe in t.vm.out("readlink /proc/%s/exe || true" % pid3[0]) and answers(t)
    t.check(wait("the 3.0 daemon", three, 300), "the 3.0 daemon (and only it) runs and answers")
    env = mpc_env(t)
    t.check(ADDIN + "/" + SHIM in env and "modeslot.so" not in env and "/pm-shim/" not in env, "only the new library is preloaded: %s" % env[:400])
    left = t.vm.out("ls %s" % ADDIN).split()
    log("    the add-in folder: %s" % " ".join(left))
    t.check(not [f for f in left if f in ("modeslot.so", "openmpc-pm-daemon", "pm-screen.sh", "page.png")], "nothing of the 2.x add-in is left")
    if OLD:
        t.eq(t.vm.out("cat %s/theme 2>/dev/null || true" % ADDIN).strip(), "dark", "the theme is kept")
    st = t.state(secs=120, until=lambda s: s.get("loaded") == 1 and not s.get("busy"), why="3.0 loaded its catalog")
    log("    now version %s" % st.get("version"))
    offer(t.fx)
    t.refresh()
    st = t.state()
    log("    3.0 lists %d plugins and add-ins" % len(st.get("plugins", [])))
    t.check(st.get("plugins") and not t.plugin("pm-app", st), "3.0 lists the test catalog, without the add-in")

    log("  the tile in MENU, without another restart")
    hit = find_tile(t)
    t.shot("tile")
    t.check(hit, "MENU lists the Plugin Manager launcher")
    before = mpc_pid(t)
    t.vm.sh("sh %s/pm-screen.sh >/tmp/tile.log 2>&1" % app, check=False, timeout=int(slow(120)))
    time.sleep(slow(15))
    t.shot("tile-opened")
    log("    tile: MPC %s" % ("kept running" if mpc_pid(t) == before else "stopped"))
    t.check(not t.vm.out("pgrep -f '[o]penmpc-pm-splash --ask' || true").strip(), "no first-run card: the add-in is there already")


def main():
    instance = sys.argv[1] if len(sys.argv) > 1 else "mpc-g2-311"
    out = os.path.join(HERE, "results", instance, "b261-old" if OLD else "b261")
    shutil.rmtree(out, ignore_errors=True); os.makedirs(out)
    minfo = machine.ensure(instance)
    machine.copy_to(instance, "b261")
    fx = emu.Fixture("app3")
    vm = emu.VM(instance, "b261")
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
            for n, cmd in (("journal", "journalctl --no-pager -b -u acvs -u openmpc-pm-app -u openmpc-pm-daemon 2>&1 | tail -n 300"),
                           ("logs", "cat /tmp/tile.log /tmp/openmpc-pm/manager.log /tmp/openmpc-pm/apply.log 2>&1 | tail -n 150")):
                open(os.path.join(out, n + ".txt"), "w").write(vm.sh(cmd, check=False)[1])
    except Exception:
        problems.append("stopped: " + traceback.format_exc().splitlines()[-1])
        traceback.print_exc()
    finally:
        vm.stop(); fx.stop()
    print("FAIL" if problems else "PASS")
    for p in problems: print("  -", p)
    for f in findings: print("  finding:", f)
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
