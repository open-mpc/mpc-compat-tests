"""The Plugin Manager 3.0 launcher app (open-mpc/plugin-manager, shim/) on the real MPC firmware, MPC OS 3.11 and later.

3.0 is a folder in <internal drive>/Launchers/ with a tile in MENU, and a display shim (openmpc-pm-shim.so) that MPC preloads: with it the
page is shown over a running MPC, without it MPC is stopped and the page is full screen. build.sh packages it from the source under test
(two versions of the same code, 9.0.0 and 9.0.1); PM_LAUNCHER_DIR names another folder with Plugin-Manager-Launcher-*.zip files.
The 2.x app and the VST Manager's own tests were removed with 3.0; a source with no shim/ has no such app, and nothing is run on it.

What the emulator can and cannot show here:
  * MPC flips its picture with atomic commits on virtio-gpu, and the addin installer puts the shim after QEngine's own preloads, so the
    shim's display swap runs. The panel is landscape there (rotation 0): rotation stays a hardware check, and so does speed.
  * On virtio-gpu what is written to a buffer that is already on the screen reaches the host only with the next commit. A real panel scans
    the buffer out as it is. So the screen is trusted for the page opening and closing (both are commits), and what the page shows after a
    tap is read from the frame the daemon shares with the shim (frame.raw).
  * The self update is done as the Manager does it from the moment the new folder is unpacked: a launcher app is only downloaded over
    https, and the fixture server has none."""
import copy, glob, os, struct, time
import emu
from emu import Fail, slow
from run import scenario
from routes import P, guest, wait_mpc, preload, mpc_pid, tail, check_installed, check_loads, clean

PAGE = "/run/openmpc-page"
ADDIN = "/data/mpc-addins/pm-shim"
SHIM = ADDIN + "/openmpc-pm-shim.so"
FOLDER = "plugin-manager"
OLD, NEW = "9.0.0", "9.0.1"            # build.sh: the same code under two version numbers
ASK_OK, ASK_NOT_NOW = (470, 605), (810, 605)     # the first run's card (src/screen.c ASK_*)
EXIT = (1178, 771)                     # the tab bar's last slot
APPLY = (1146, 702)                    # the footer's button: APPLY, then RESTART MPC
# the scroll buttons of a list (src/native.h nat_ends), from the top: x, and y of each
SCROLL_X = 1220
SCROLL = {"top": 130, "pgup": 224, "up": 318, "down": 412, "pgdn": 506, "end": 600}
# MPC's own screens
DIALOG_TITLE = (180, 190, 1100, 280)     # the title bar of a tall dialog
MENU_BUTTON = (60, 52)                 # the grid icon at the top left of the touch UI
DIALOG_OK = (532, 770)                 # a dialog's single button
NEW_PROJECT = (106, 770)
MENU_NEXT = (1240, 456)                # MENU's next-page arrow
RAW_HEAD, RAW_W, RAW_H = 16 + 50 * 20 * 4 + 44 * 4, 1280, 800      # src/pmframe.h pm_raw_file_t


def applies(t):
    """The 3.0 app is for MPC OS 3.11 and later, and only a 3.0 source has it."""
    if t.sample or tuple(int(n) for n in t.firmware.split(".")[:2]) < (3, 11): return False
    if os.environ.get("PM_LAUNCHER_DIR") or glob.glob(os.path.join(t.fx.src, "Plugin-Manager-Launcher-*.zip")): return True
    t.finding("not run: the build under test has no 3.0 launcher app")
    return False


# ---- the app's folder and the add-in ----------------------------------------------------------------------------------------------

def app_zip(t, ver):
    folder = os.environ.get("PM_LAUNCHER_DIR") or t.fx.src
    zips = sorted(glob.glob(os.path.join(folder, "Plugin-Manager-Launcher-%s-mpc-%s.zip" % (ver, t.arch))), key=os.path.getmtime)
    if not zips and os.environ.get("PM_LAUNCHER_DIR"):       # a published build: whatever version it is
        zips = sorted(glob.glob(os.path.join(folder, "Plugin-Manager-Launcher-*-mpc-%s.zip" % t.arch)), key=os.path.getmtime)
    if not zips: raise Fail("no Plugin-Manager-Launcher %s zip for %s in %s: run emu/build.sh on a 3.0 source" % (ver, t.arch, folder))
    return zips[-1]


def launchers(t):
    """<internal drive>/Launchers, found as the Manager finds it (src/manager.c internal_root)."""
    root = t.vm.out("for r in /nvme /sdcard /storage /data/UserData; do for s in 'MPC Documents' 'Force Documents' Launchers; do "
                    "[ -d \"$r/$s\" ] && { echo $r; exit 0; }; done; done; echo /nvme").strip()
    return root + "/Launchers"


def put_app(t, ver=OLD, name=FOLDER):
    """Unpack the app's folder into Launchers/, as a user does by hand. Returns the folder."""
    root = launchers(t)
    t.vm.put(app_zip(t, ver), "/tmp/pm-launcher.zip")
    rc, out = guest(t, "mkdir -p %s /tmp/pm-unz && rm -rf /tmp/pm-unz/* && unzip -q -o /tmp/pm-launcher.zip -d /tmp/pm-unz && rm -rf '%s/%s' && "
                       "cp -a /tmp/pm-unz/%s '%s/%s'" % (root, root, name, FOLDER, root, name), "put-app", 600)
    if rc: raise Fail("the app's folder could not be put in %s: %s" % (root, tail(out)))
    return "%s/%s" % (root, name)


def shim_log(t):
    return t.vm.sh("journalctl --no-pager -b -u acvs 2>&1 | grep -E 'dispswap|pm-shim|pm-app' || true", check=False, timeout=int(slow(60)))[1]


def wait_out(t, cmd, want, secs):
    """The output of `cmd` in the guest once it is `want` (or what it is after `secs`, scaled)."""
    end = time.time() + slow(secs)
    while True:
        out = t.vm.out("{ %s; } 2>/dev/null || true" % cmd).strip()
        if out == want or time.time() > end: return out
        time.sleep(0.5)


def swap_ready(t, what, pid):
    """The shim is set up in this MPC: <page dir>/swap names it (written after MPC's first picture)."""
    got = wait_out(t, "cat %s/swap" % PAGE, pid, 180)
    if got != pid:
        t.save_journal("no-swap")
        return t.check(False, "%s: the display shim is set up in MPC (swap says %r, MPC is %s); its log: %s" % (what, got, pid, shim_log(t)[-500:]))
    return True


def wait_daemon(t, what, ver=OLD):
    """The app's own daemon runs and has read the fixture's catalog; returns its pid."""
    pid = "systemctl show -p MainPID --value openmpc-pm-app"
    t.check(wait_out(t, "[ $(%s) != 0 ] && echo up" % pid, "up", 180) == "up", "%s: the app's daemon runs" % what)
    st = t.state(secs=120, until=lambda s: s.get("loaded") == 1 and not s.get("busy"), why="the app's daemon loaded the catalog")
    if not os.environ.get("PM_LAUNCHER_DIR"): t.eq(st.get("version"), ver, "%s: the version that runs" % what)
    return t.vm.out(pid).strip()


def set_up(t, what="setup"):
    """The app and its add-in installed the way the first run does it (pm-screen.sh first_run_install), but without the card; MPC restarted.
    Returns (the app's folder, MPC's pid)."""
    d = put_app(t)
    old = mpc_pid(t)
    rc, out = guest(t, "mkdir -p %s && echo '%s' > %s/app.dir && sh '%s/addin/install.sh' -y" % (ADDIN, d, ADDIN, d), what, 600)
    t.check(rc == 0 and "Done." in out, "%s: the add-in installs: exit %d: %s" % (what, rc, tail(out)))
    pid = wait_mpc(t, other_than=old)
    env = preload(t).replace("LD_PRELOAD=", "").replace(" ", ":").split(":")
    t.eq(env[-1], SHIM, "%s: the shim is the last library MPC preloads" % what)
    if not swap_ready(t, what, pid): raise Fail("the display shim never got ready: nothing more to test")
    t.has(shim_log(t), "dispswap: ready:", "%s: the shim's log" % what)
    wait_daemon(t, what)
    t.vm.wait_stable(secs=300)
    return d, pid


# ---- MENU ----------------------------------------------------------------------------------------------------------------------------

def open_menu_tile(t, what):
    """MENU, then the Plugin Manager tile: what the screen shows after each step is kept in the results. A restarted MPC draws nothing for
    minutes on a slow guest, so MENU is tapped until its grid is up (PREFERENCES: only MENU has it, a track screen can also say
    "Plugin Manager"); the tile is on one of the grid's later pages."""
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
        elif title.endswith("restart"): t.vm.tap(*DIALOG_OK)          # "MPC ... RESTART": it was not properly shut down
        elif ocr.find(None, "RECENT", ws): t.vm.tap(*NEW_PROJECT)     # "Select Project", what a restarted MPC opens on
        else: t.vm.tap(*MENU_BUTTON)
        time.sleep(slow(3))
    t.check(ocr.find(None, "PREFERENCES", ws), "%s: MENU opens" % what)
    for page in ("2", "3"):            # the launchers have pages of their own after the modes
        if ocr.find(None, "Manager", ws): break
        t.vm.tap(*MENU_NEXT)
        t.vm.settle()
        ws = ocr.words(t.shot(what + "-menu" + page))
    t.check(ocr.find(None, "Manager", ws), "%s: MENU shows a Plugin Manager tile" % what)
    t.vm.tap_text("MANAGER", fresh=True)
    t.vm.settle()


# ---- the page ---------------------------------------------------------------------------------------------------------------------

def frame(t, name=None):
    """What the daemon drew last, from the memory it shares with the shim: (the frame's number, a PIL image). name: keep it in the results."""
    import gzip
    from PIL import Image
    raw = t.vm.get_bytes("gzip -1 -c %s/frame.raw" % PAGE)
    raw = gzip.decompress(raw) if raw else b""
    if len(raw) != RAW_HEAD + RAW_W * RAW_H * 4: raise Fail("frame.raw is %d bytes" % len(raw))
    magic, w, h, seq = struct.unpack("<4I", raw[:16])
    if magic != 0x31524D50: raise Fail("frame.raw has no frame yet (magic %x)" % magic)
    img = Image.frombuffer("RGB", (RAW_W, RAW_H), raw[RAW_HEAD:], "raw", "BGRX", 0, 1)
    if name:
        t.nshot += 1
        img.save(os.path.join(t.out, "%02d-%s.png" % (t.nshot, name)))
    return seq, img


def still(t, name, secs=30):
    """The frame once the daemon has stopped drawing new ones for a second and a half."""
    end, last = time.time() + slow(secs), None
    while True:
        seq = frame(t)[0]
        if seq == last or time.time() > end: return frame(t, name)[1]
        last = seq
        time.sleep(1.5)


def words(t, img, name="read"):
    import ocr
    p = os.path.join(t.out, "%s.tmp.png" % name)
    img.save(p)
    try: return ocr.words(p)
    finally: os.remove(p)


def where(t, img, text):
    import ocr
    return ocr.find(None, text, words(t, img))


def tap(t, xy, name):
    """Tap the page and return the frame that follows once it is still."""
    t.vm.tap(*xy)
    return still(t, name)


def tap_word(t, img, text, name):
    hits = where(t, img, text)
    if not hits: raise Fail("the page does not show %r (last frame kept before %s)" % (text, name))
    return tap(t, hits[-1], name)


def open_page(t, d, what, mpc, tile=False):
    """Open the page over the running MPC, by the tile in MENU or by the tile's program. Returns the page's frame."""
    if tile: open_menu_tile(t, what)
    else:
        rc, out = guest(t, "sh '%s/pm-screen.sh'" % d, "pm-screen")
        t.eq(rc, 0, "%s: pm-screen.sh: %s" % (what, tail(out)))
    t.eq(wait_out(t, "systemctl is-active openmpc-pm-swap", "active", 30), "active", "%s: the page's unit runs" % what)
    end = time.time() + slow(30)
    while time.time() < end and "touch grabbed" not in shim_log(t): time.sleep(1)
    img = still(t, what + "-page")
    t.check(where(t, img, "FILTERS"), "%s: the daemon draws the Manager's page" % what)
    # MPC may be idle: the shim's own commit has to bring the page up
    import ocr
    end, up = time.time() + slow(20), False
    while not up and time.time() < end:
        up = bool(ocr.find(None, "FILTERS", ocr.words(t.shot(what + "-screen"))))
        if not up: time.sleep(1)
    t.check(up, "%s: the page is on the screen" % what)
    t.eq(mpc_pid(t), mpc, "%s: MPC was not stopped" % what)
    t.check(not t.vm.exists(PAGE + "/frame.png"), "%s: the shim reads the shared frame, not a picture file" % what)
    return img


def close_page(t, what, mpc, before=None):
    """EXIT: the page goes, MPC's picture is back by itself and MPC is the one that ran before."""
    t.vm.tap(*EXIT)
    t.eq(wait_out(t, "[ -e %s/open ] && echo open || echo gone" % PAGE, "gone", 10), "gone", "%s: EXIT takes the page away" % what)
    t.check(wait_out(t, "systemctl is-active openmpc-pm-swap", "inactive", 15) != "active", "%s: the page's unit ends" % what)
    time.sleep(slow(1))
    after = t.vm.wait_stable()
    after.save(os.path.join(t.out, "%s-closed.png" % what))
    if before is not None: t.check(not emu.changed(before, after, 0.03), "%s: the screen is MPC's again, as it was before" % what)
    else: t.check(not where(t, after, "FILTERS"), "%s: the page is off the screen" % what)
    t.eq(mpc_pid(t), mpc, "%s: MPC still runs" % what)


# ---- the scenarios ----------------------------------------------------------------------------------------------------------------

@scenario
def launcher30_first_run(t):
    """The 3.0 app put in Launchers/ by hand: the tile, the first run's card, OK installs the add-in (and Addin Restore on Gen2) with one
    restart of MPC, and the tile then opens the page over MPC."""
    if not applies(t): return
    d = put_app(t)
    before, old = preload(t), mpc_pid(t)
    open_menu_tile(t, "first")
    t.eq(wait_out(t, "systemctl is-active acvs", "inactive", 60), "inactive", "first run: without the add-in the tile stops MPC")
    t.vm.wait_text("NOT NOW", secs=60)
    t.shot("card")
    t.vm.tap(*ASK_OK)
    pid = wait_mpc(t, other_than=old, secs=300)
    env = preload(t)
    t.has(env, SHIM, "first run: OK put the shim in MPC's preload")
    for lib in [x for x in before.replace("LD_PRELOAD=", "").split(":") if x]: t.has(env, lib, "first run: MPC's preload keeps what it had")
    t.eq(t.vm.read(ADDIN + "/app.dir").strip(), d, "first run: the add-in knows the app's folder")
    if t.arch == "aarch64":
        t.has(t.vm.out("sh '%s/addin-restore-patch.sh' status 2>&1 || true" % d), "state=patched", "first run: Addin Restore is installed")
    if not swap_ready(t, "first run", pid): return
    wait_daemon(t, "first run")
    open_page(t, d, "second", pid, tile=True)
    close_page(t, "second", pid)
    t.settings_ok()


@scenario
def launcher30_not_now(t):
    """NOT NOW on the first run's card: nothing is installed, the page is full screen with MPC stopped, it is not asked again, and EXIT and
    a crash of the full screen both bring MPC back."""
    if not applies(t): return
    d = put_app(t)
    before = preload(t)
    guest(t, "sh '%s/pm-screen.sh'" % d, "pm-screen")
    t.eq(wait_out(t, "systemctl is-active acvs", "inactive", 60), "inactive", "not now: MPC is stopped")
    t.vm.wait_text("NOT NOW", secs=60)
    t.vm.tap(*ASK_NOT_NOW)
    t.vm.wait_text("FILTERS", secs=90)       # drawn from frame.png: the full screen does not know the shared frame
    t.shot("full-screen")
    t.check(t.vm.exists(PAGE + "/frame.png"), "not now: the daemon still writes the picture file for the full screen")
    t.vm.tap(*EXIT)
    wait_mpc(t)
    t.eq(preload(t), before, "not now: MPC's preload is as it was")
    t.vm.wait_stable(secs=300)
    guest(t, "sh '%s/pm-screen.sh'" % d, "pm-screen")
    t.eq(wait_out(t, "systemctl is-active acvs", "inactive", 60), "inactive", "not now: opened again")
    t.vm.wait_text("FILTERS", secs=90)
    t.shot("not-asked-again")
    t.vm.sh("kill -9 $(pidof openmpc-pm-splash)")
    wait_mpc(t)
    t.eq(wait_out(t, "systemctl is-active acvs", "active", 60), "active", "not now: MPC is back after a crash of the full screen")
    t.settings_ok()


@scenario
def launcher30_opens_over_idle_mpc(t):
    """The page over an MPC that is not redrawing: it comes up and goes away by itself each time, MPC and the daemon are the same processes
    throughout, also with a skin file dated in the future (which restarted the daemon at every open)."""
    if not applies(t): return
    d, mpc = set_up(t)
    daemon = t.vm.out("systemctl show -p MainPID --value openmpc-pm-app").strip()
    before = t.vm.wait_stable()
    for n in (1, 2, 3):
        open_page(t, d, "open%d" % n, mpc)
        close_page(t, "open%d" % n, mpc, before)
    t.eq(t.vm.out("systemctl show -p MainPID --value openmpc-pm-app").strip(), daemon, "opening the page does not restart the daemon")
    t.vm.sh("touch -d '2037-01-01 00:00:00' '%s/pm-skin.tar'" % d)
    open_page(t, d, "future1", mpc)        # a newer skin file: unpacked again, once
    close_page(t, "future1", mpc, before)
    daemon = t.vm.out("systemctl show -p MainPID --value openmpc-pm-app").strip()
    open_page(t, d, "future2", mpc)
    close_page(t, "future2", mpc, before)
    t.eq(t.vm.out("systemctl show -p MainPID --value openmpc-pm-app").strip(), daemon, "a skin file from the future is unpacked once, not at every open")
    t.hasnt(shim_log(t), "cannot show the page", "the shim's log")
    t.hasnt(shim_log(t), "cannot close the page", "the shim's log")


@scenario
def launcher30_scroll_and_filters(t):
    """A long list by touch: the six scroll buttons (a row, a page, the ends), and the filter sheet: CANCEL changes nothing, a developer
    chosen and applied shortens the list, CLEAR brings it back."""
    if not applies(t): return
    probe = [e for e in t.fx.full["plugins"] if e["id"] == "emu-probe"][0]
    for i in range(40):
        e = copy.deepcopy(probe)
        e.update(id="emu-long-%02d" % i, name="Long %02d" % i, author="longdev" if i < 30 else "otherdev", repo="acme/emu-long-%02d" % i)
        e.pop("components", None)          # or all of them would be Emu Probe, by its id in MPC
        t.fx.full["plugins"].append(e)
    t.fx.catalog()
    d, mpc = set_up(t)
    img = open_page(t, d, "list", mpc)
    sheet = tap_word(t, img, "FILTERS", "sheet0")          # from the shelves: the sheet's SHOW n RESULTS, right of CANCEL, opens the whole list
    hits = where(t, sheet, "CANCEL")
    if not hits: raise Fail("FILTERS does not open the sheet")
    top = tap(t, (974, hits[-1][1]), "all")
    t.check(where(t, top, "HOME"), "the whole list is open")
    body = lambda i: i.crop((0, 0, 1280, 660))              # not the footer: its status line changes by itself
    same = lambda a, b: not emu.changed(body(a), body(b), 0.002)
    press = lambda b: tap(t, (SCROLL_X, SCROLL[b]), b)
    down = press("down"); t.check(not same(top, down), "a row down moves the list")
    t.check(same(top, press("up")), "a row up brings it back")
    page = press("pgdn"); t.check(not same(top, page) and not same(down, page), "a page down moves it further than a row")
    t.check(same(top, press("pgup")), "a page up brings it back")
    end = press("end"); t.check(not same(page, end), "the last button goes to the end")
    t.check(same(end, press("down")), "there is nothing below the end")
    t.check(same(top, press("top")), "the first button goes to the top")
    sheet = tap_word(t, top, "FILTERS", "sheet")
    t.check(where(t, sheet, "CANCEL"), "FILTERS opens the sheet")
    t.check(same(top, tap_word(t, sheet, "CANCEL", "cancelled")), "CANCEL leaves the list as it was")
    sheet = tap_word(t, top, "FILTERS", "sheet2")
    hits = where(t, sheet, "Developer")
    if not hits: raise Fail("the sheet has no Developer section")
    sheet = tap(t, min(hits), "developers")                # the leftmost: the section, not a heading beside it
    sheet = tap_word(t, sheet, "longdev", "chosen")
    t.check(where(t, sheet, "SHOW 30 RESULTS"), "the sheet counts what is left: 30")
    some = tap_word(t, sheet, "SHOW 30 RESULTS", "filtered")
    t.check(where(t, some, "by longdev"), "the list says whose it is")
    t.check(same(top, tap_word(t, some, "CLEAR", "cleared")), "CLEAR brings the whole list back")
    close_page(t, "list", mpc)


@scenario
def launcher30_installs_plugin(t):
    """A plugin installed from the page over MPC: queued, APPLY and RESTART MPC by touch, MPC comes back with the plugin where it loads it
    from and loads it, and the shim is set up in the new MPC."""
    if not applies(t): return
    p = P(t)
    d, mpc = set_up(t)
    open_page(t, d, "apply", mpc)
    t.queue(p.id)
    img = still(t, "queued")
    t.check(where(t, img, "APPLY"), "the page shows APPLY once something is queued")
    t.vm.tap(*APPLY)
    st = t.state(secs=240, until=lambda s: not s.get("busy") and (s.get("ready") or s.get("failed")), why="APPLY prepared")
    t.eq((st.get("ready"), st.get("failed")), (1, 0), "APPLY prepared the change (%s)" % st.get("status"))
    t.eq(mpc_pid(t), mpc, "preparing leaves MPC as it was")
    still(t, "ready")
    t.log_before = t.vm.read("/tmp/openmpc-pm/apply.log")
    img = tap(t, APPLY, "confirm")
    hits = where(t, img, "RESTART MPC")
    if not t.check(hits and where(t, img, "CANCEL"), "it asks before it restarts MPC"): return
    t.vm.tap(*hits[-1])
    t.wait_done()
    folder = check_installed(t, p, "1.0.1", "app", mpc)
    new = wait_mpc(t)
    swap_ready(t, "after the APPLY", new)
    t.eq(wait_out(t, "[ -e %s/open ] && echo open || echo gone" % PAGE, "gone", 30), "gone", "the page does not come up over the new MPC")
    check_loads(t, p, folder, "app")


@scenario
def launcher30_broken_shim(t):
    """A shim MPC cannot load (a damaged file): MPC starts all the same, and the tile falls back to the full screen."""
    if not applies(t): return
    d, mpc = set_up(t)
    t.vm.sh("head -c 4096 %s > %s.new && mv %s.new %s && systemctl restart acvs" % (SHIM, SHIM, SHIM, SHIM), timeout=int(slow(180)))
    new = wait_mpc(t, other_than=mpc, secs=300)
    t.vm.wait_stable(secs=300)
    t.shot("mpc")
    t.eq(mpc_pid(t), new, "MPC runs, and keeps running, without the shim")
    t.check(t.vm.out("cat %s/swap 2>/dev/null || true" % PAGE).strip() != new, "nothing says this MPC has the shim")
    guest(t, "sh '%s/pm-screen.sh'" % d, "pm-screen")
    t.eq(wait_out(t, "systemctl is-active acvs", "inactive", 60), "inactive", "the tile stops MPC, as without the add-in")
    t.vm.wait_text("FILTERS", secs=90)
    t.shot("full-screen")
    t.vm.tap(*EXIT)
    wait_mpc(t)
    t.eq(wait_out(t, "systemctl is-active acvs", "active", 60), "active", "EXIT brings MPC back")


@scenario
def launcher30_self_update(t):
    """The app updated to a newer version of itself, from the moment its new folder is unpacked: the new daemon takes over without touching
    MPC, the page still opens with the old shim in MPC, the new shim is in place for MPC's next start, and what the app keeps survives."""
    if not applies(t) or os.environ.get("PM_LAUNCHER_DIR"): return
    d, mpc = set_up(t)
    t.vm.write(ADDIN + "/theme", "dark\n")
    # the two builds hold the same library: the installed one is made to differ, as after a release that changed it
    t.vm.sh("cp %s %s.new && printf x >> %s.new && mv %s.new %s" % (SHIM, SHIM, SHIM, SHIM, SHIM))
    old = t.vm.out("systemctl show -p MainPID --value openmpc-pm-app").strip()
    new = put_app(t, NEW, ".pm-new-" + FOLDER)
    rc, out = guest(t, "rm -rf '%s.old' && mv '%s' '%s.old' && mv '%s' '%s' && rm -rf '%s.old' && sh '%s/pm-self-update.sh'" % (d, d, d, new, d, d, d), "self-update")
    t.eq(rc, 0, "pm-self-update.sh: %s" % tail(out))
    t.has(out, "addin", "it says that the add-in changed")
    t.state(secs=120, until=lambda s: s.get("version") == NEW, why="the new daemon answers")
    t.check(wait_daemon(t, "updated", NEW) != old, "the daemon is a new one")
    t.eq(mpc_pid(t), mpc, "the update leaves MPC running")
    t.eq(t.vm.out("cmp -s %s '%s/addin/openmpc-pm-shim.so' && echo same || echo other" % (SHIM, d)).strip(), "same", "the new shim is in the add-in's folder")
    t.eq(t.vm.read(ADDIN + "/theme").strip(), "dark", "the theme is kept")
    open_page(t, d, "updated", mpc)
    close_page(t, "updated", mpc)
    t.vm.sh("systemctl restart acvs", timeout=int(slow(180)))
    swap_ready(t, "updated, MPC restarted", wait_mpc(t, other_than=mpc))


@scenario
def launcher30_uninstall(t):
    """The app removed as the Manager removes it (uninstall.sh, then its folder): MPC keeps running, starts without the shim next time, and
    nothing the app made is left."""
    if not applies(t): return
    before = preload(t)
    d, mpc = set_up(t)
    rc, out = guest(t, "sh '%s/uninstall.sh' && rm -rf '%s'" % (d, d), "uninstall", 600)
    t.eq(rc, 0, "uninstall.sh: %s" % tail(out))
    t.eq(mpc_pid(t), mpc, "the removal does not restart MPC")
    t.vm.sh("systemctl restart acvs", timeout=int(slow(180)))
    wait_mpc(t, other_than=mpc)
    t.eq(preload(t), before, "MPC's preload is what it was")
    left = t.vm.out("ls -d %s '%s' /run/openmpc-pm-app 2>/dev/null || true" % (ADDIN, d)).split("\n")
    t.eq([x for x in left if x.strip()], [], "nothing the app made is left")
    t.eq(t.vm.out("systemctl is-active openmpc-pm-app openmpc-pm-swap openmpc-pm-screen || true").split().count("active"), 0, "none of its units runs")
    clean(t, "uninstall")
