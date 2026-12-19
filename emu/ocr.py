"""Find text on an MPC screenshot. The screens are a few flat colours with one clean typeface, so tesseract reads them well once the
picture is enlarged; each word comes back with its box, and neighbouring words on a line are joined so "Plugin Manager" can be asked for."""
import csv, hashlib, io, os, re, subprocess
from PIL import Image, ImageOps

SCALE = 2


# the whole screen; the button bar again by itself (it is missed inside the full picture); and the Manager's title (in the full picture
# "OPEN MPC - PLUGIN MANAGER" is read as two lines)
REGIONS = ((0, 0, 1280, 800), (0, 738, 1280, 800), (15, 112, 700, 168))


_CACHE = {}                 # the words of the last few captures, by their pixels: a screen read twice is read once


def _tesseract(png_bytes):
    # one thread each: six of these run at once, and with jobs.py several emulators' worth of them
    return subprocess.run(["tesseract", "-", "-", "--psm", "11", "tsv"], input=png_bytes, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          env=dict(os.environ, OMP_THREAD_LIMIT="1")).stdout.decode("utf-8", "replace")


def words(png):
    """[(text, x, y, w, h, line key)] in screen pixels. The six readings (three regions, each as it is and inverted) are independent
    tesseract runs, so they run side by side; what comes back is the same, in the same order."""
    from concurrent.futures import ThreadPoolExecutor
    full = Image.open(png).convert("L")
    key = hashlib.sha1(full.tobytes()).hexdigest()
    if key in _CACHE: return list(_CACHE[key])
    jobs = []
    for ri, box in enumerate(REGIONS):
        im = full.crop(box); im = im.resize((im.width * SCALE, im.height * SCALE), Image.LANCZOS)
        for vi, variant in enumerate((im, ImageOps.invert(im))):     # light-on-dark and dark-on-light text are both on these screens
            buf = io.BytesIO(); variant.save(buf, "PNG")
            jobs.append((ri, vi, box, buf.getvalue()))
    with ThreadPoolExecutor(len(jobs)) as ex:
        tsvs = list(ex.map(lambda j: _tesseract(j[3]), jobs))
    out = []
    for (ri, vi, box, _), tsv in zip(jobs, tsvs):
            for r in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
                t = (r.get("text") or "").strip()
                if not t or float(r.get("conf") or -1) < 30: continue
                out.append((t, box[0] + int(r["left"]) // SCALE, box[1] + int(r["top"]) // SCALE, int(r["width"]) // SCALE, int(r["height"]) // SCALE,
                            (ri, vi, r["block_num"], r["par_num"], r["line_num"])))
    if len(_CACHE) > 8: _CACHE.clear()
    _CACHE[key] = list(out)
    return out


def line(img, box):
    """The words in one part of a capture (a PIL image), read by themselves, as one string: some labels are read only this way."""
    im = img.convert("L").crop(box); im = im.resize((im.width * SCALE, im.height * SCALE), Image.LANCZOS)
    buf = io.BytesIO(); im.save(buf, "PNG")
    return subprocess.run(["tesseract", "-", "-", "--psm", "11"], input=buf.getvalue(), stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL).stdout.decode("utf-8", "replace")


def norm(s):
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def find(png, text, ws=None):
    """Centres (x, y) of each place `text` appears (case and punctuation ignored), top to bottom."""
    ws = words(png) if ws is None else ws
    want = norm(text); hits = []
    for i, w in enumerate(ws):
        acc = ""; x0 = w[1]; y0 = w[2]; x1 = w[1] + w[3]; y1 = w[2] + w[4]
        for v in ws[i:i + 8]:
            if v[5] != w[5]: break
            acc += norm(v[0]); x1 = max(x1, v[1] + v[3]); y0 = min(y0, v[2]); y1 = max(y1, v[2] + v[4])
            if acc == want:
                c = ((x0 + x1) // 2, (y0 + y1) // 2)
                if not any(abs(c[0] - h[0]) < 12 and abs(c[1] - h[1]) < 12 for h in hits): hits.append(c)
                break
            if not want.startswith(acc): break
    return sorted(hits, key=lambda c: (c[1], c[0]))


def text(png):
    return " ".join(w[0] for w in words(png))


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 2:
        for t in sys.argv[2:]: print(t, find(sys.argv[1], t))
    else:
        print(text(sys.argv[1]))
