"""What a scenario leaves behind on the guest (PM_AUDIT=1): every writable filesystem is listed before the scenario and after it, and
the difference is written to the scenario's results (audit-diff.txt), with the settings files' own text diffs (audit-settings.diff).
Used to audit the uninstall paths: each install/remove scenario should end where it started, apart from logs and caches.
PM_AUDIT=strict lists only the UNINSTALL scenarios, and fails one on anything left that is not in NOISE, and on Enhancements turned off."""
import difflib, os, re

# what changes on the guest whatever a scenario does (audit_idle shows it), and what a scenario may leave on purpose
NOISE = [re.compile(x) for x in (
    r"^/var/volatile/tmp/filmstrips(/|$)",          # MPC's skin image cache
    r"/sentry(/|$)", r"/softwareunlock/", r"\.crashinfo$", r"\.running$",   # MPC's own bookkeeping
    r"^/run/systemd/", r"^/run/log/journal", r"^/var/log/journal", r"^/run/udev/",
    r"^/tmp/", r"^/sdcard(/|$)", r"/emu-sdcard\.img$",     # the harness's files and its SD card stand-in
    r"\.settings\.bak-",                            # settings backups (the newest 10 are kept)
    r"/\.openmpcpm-history\.json$",                 # the Manager's history of what it installed, kept on purpose
    r"/Settings/MPC( Sample)?$",
)]
# the scenarios that install and then remove everything they installed: PM_AUDIT=strict lists the guest for these only, and fails
# them on anything left. The others leave what they installed on purpose (PM_AUDIT=1 still lists them)
UNINSTALL = {"plugin_install_update_remove", "addin_install_remove", "zip_install_by_hand", "zip_install_by_hand_t", "zip_addin_by_hand",
             "store_install_update_remove", "store_install_update_remove_t", "store_dependency", "store_addin_install_remove",
             "desktop_install_update_remove", "desktop_addin_install_remove", "launcher30_uninstall", "sample_uninstall", "audit_idle"}
CHANGED_OK = re.compile(r"/MPC( Sample)?\.settings$")    # edited by every install and removal; audit-settings.diff shows how
SAMPLE_OK = re.compile(r"/mpc-addins(/sample-rack(/.*)?)?$|/TempProjects/")   # the RACK addin stays when its last plugin goes

# a file's checksum is taken up to this size; bigger ones are compared by size and time
HASH_MAX = 4 * 1024 * 1024
# filesystems that are not storage
SKIP_FS = "proc sysfs devtmpfs devpts cgroup cgroup2 securityfs pstore debugfs tracefs configfs mqueue hugetlbfs bpf fusectl autofs binfmt_misc efivarfs rpc_pipefs nsfs"
LIST = r"""
skip=" %s "
awk '$4 ~ /(^|,)rw(,|$)/ { print $3, $2 }' /proc/mounts | while read -r fs mp; do
    case "$skip" in *" $fs "*) continue ;; esac
    printf '%%s\n' "$mp" | sed 's/\\040/ /g'
done | sort -u > /tmp/.audit-mounts
while read -r mp; do
    find "$mp" -xdev -type d -exec stat -c 'd	%%n' {} + 2>/dev/null
    find "$mp" -xdev -type l -exec stat -c 'l	%%n	%%N' {} + 2>/dev/null
    find "$mp" -xdev -type f -exec stat -c 'f	%%n	%%s	%%Y' {} + 2>/dev/null
    find "$mp" -xdev -type f -size -%dk -exec md5sum {} + 2>/dev/null | sed 's/^/m	/'
done < /tmp/.audit-mounts | grep -v -e '/tmp/\.audit'
echo audit-done
""" % (SKIP_FS, HASH_MAX // 1024)

# text files whose content is kept so a change can be shown line by line
TEXTS = r"""find /data /storage /media /nvme /sdcard /run/systemd /etc/systemd -xdev -type f \( -name 'MPC.settings' -o -name '*.conf' -o -name 'plugin.json' -o -name '.pluginmgr-*' -o -name '*.service' -o -name 'launcher.json' -o -name '*.json' \) -size -512k 2>/dev/null | grep -v -e '/thumbs' -e '/\.git/' | sort -u"""


def snapshot(vm):
    # one stat and one md5sum per batch of files: a shell loop over each file took longer than the timeout on a Gen1
    rc, out = vm.sh(LIST, check=False, timeout=1800)
    if "audit-done" not in out: raise RuntimeError("the file listing did not finish (status %d)" % rc)
    files, sums = {}, {}
    for line in out.splitlines():
        f = line.split("\t")
        if f[0] == "m" and len(f) == 2:
            h, _, p = f[1].partition("  ")
            sums[p] = h
        elif f[0] == "d" and len(f) == 2: files[f[1]] = ("d",)
        elif f[0] == "l" and len(f) == 3: files[f[1]] = ("l", f[2])
        elif f[0] == "f" and len(f) == 4: files[f[1]] = ("f", f[2], f[3])
    for p, v in files.items():
        if v[0] == "f": files[p] = ("f", v[1], sums.get(p) or "big-" + v[2])
    texts = {}
    for p in vm.out(TEXTS, timeout=300).split("\n"):
        p = p.strip()
        if p: texts[p] = vm.read(p) or ""
    return files, texts


def write(out, before, after):
    (fb, tb), (fa, ta) = before, after
    added = sorted(set(fa) - set(fb)); gone = sorted(set(fb) - set(fa)); changed = sorted(p for p in set(fa) & set(fb) if fa[p] != fb[p])
    with open(os.path.join(out, "audit-diff.txt"), "w") as f:
        f.write("# what the scenario left on the guest: + added, - removed, ~ changed (type, then size and md5 for a file)\n")
        for tag, ps, src in (("+", added, fa), ("-", gone, fb), ("~", changed, fa)):
            for p in ps: f.write("%s %s\t%s\n" % (tag, p, "\t".join(src[p])))
    with open(os.path.join(out, "audit-settings.diff"), "w") as f:
        for p in sorted(set(tb) | set(ta)):
            a, b = tb.get(p), ta.get(p)
            if a == b: continue
            f.writelines(difflib.unified_diff((a or "").splitlines(True), (b or "").splitlines(True),
                                              p + (" (before)" if a is not None else " (absent)"), p + (" (after)" if b is not None else " (absent)")))
    return len(added), len(gone), len(changed)


def problems(before, after, sample=False):
    """PM_AUDIT=strict: what the scenario left that it should not have, one line each."""
    (fb, tb), (fa, ta) = before, after
    out = []
    for tag, ps in (("left", sorted(set(fa) - set(fb))), ("deleted", sorted(set(fb) - set(fa))),
                    ("changed", sorted(p for p in set(fa) & set(fb) if fa[p] != fb[p]))):
        for p in ps:
            if any(n.search(p) for n in NOISE) or (tag == "changed" and CHANGED_OK.search(p)) or (sample and SAMPLE_OK.search(p)): continue
            out.append("%s behind: %s" % (tag, p) if tag == "left" else "%s: %s" % (tag, p))
    for p in sorted(set(tb) & set(ta)):
        for k in ("Enabled", "VST2Support", "Launchers"):
            was = re.search(r'"Enhancements\.%s" val="(\d)"' % k, tb[p]); now = re.search(r'"Enhancements\.%s" val="(\d)"' % k, ta[p])
            if was and now and was.group(1) == "1" and now.group(1) == "0": out.append("%s: Enhancements.%s was turned off" % (p, k))
    return out
