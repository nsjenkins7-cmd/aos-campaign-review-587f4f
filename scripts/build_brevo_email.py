#!/usr/bin/env python3
"""Build a Brevo-ready, responsive HTML email from the campaign review portal.

Usage:
    python3 scripts/build_brevo_email.py --list
    python3 scripts/build_brevo_email.py "Day 3: know them before you call"
    python3 scripts/build_brevo_email.py "day 3 prospects"      # day + audience also works
    python3 scripts/build_brevo_email.py --all                   # rebuild every email

What it does, in order:
  1. Finds the email in index.html whose subject matches (case-insensitive,
     substring). "day N customers" / "day N prospects" also works.
  2. Decodes the email out of its iframe srcdoc.
  3. Replaces every embedded base64 image with a hosted URL under
     https://<pages-site>/assets/..., reusing any already-hosted copy with the
     same content hash and writing new files under assets/img/ when needed.
  4. Rewrites the fixed 600px layout into a fluid, mobile-friendly one
     (100% width up to 600px, Outlook conditional wrapper, phone media query).
  5. Swaps the placeholder footer links for Brevo's {{ unsubscribe }} and
     {{ update_profile }} tags.
  6. Replaces emoji characters with a client-conditional pair: the real
     character for Gmail/Apple/mobile, a small hosted PNG for Outlook desktop
     (which otherwise breaks the line around emoji).
  7. Verifies the visible copy is unchanged, that nothing base64 or "#" is
     left, and (when Chromium is available) that the email does not overflow
     at phone width. Writes brevo/<slug>.html and brevo/<slug>-preview.png.

Exit code is non-zero if a verification fails. New asset files that must be
committed and pushed to main (so GitHub Pages serves them) are listed at the
end of the output.
"""
import argparse
import base64
import glob
import hashlib
import html
import os
import re
import shutil
import subprocess
import sys
import unicodedata

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INDEX = os.path.join(REPO, "index.html")
ASSETS = os.path.join(REPO, "assets")
OUT_DIR = os.path.join(REPO, "brevo")
PAGES_BASE = "https://nsjenkins7-cmd.github.io/aos-campaign-review-587f4f/"
CHROME_CANDIDATES = sorted(glob.glob("/opt/pw-browsers/chromium*/chrome-linux*/chrome")) + [
    shutil.which("chromium") or "", shutil.which("chromium-browser") or "", shutil.which("google-chrome") or ""]

AUDIENCE = {"a": "customers", "b": "prospects"}

HEAD_TEMPLATE = """<!-- Subject: {subject} -->
<!-- Preview text: {preheader} -->
<!DOCTYPE html>
<html lang="en" xmlns="http://www.w3.org/1999/xhtml" xmlns:v="urn:schemas-microsoft-com:vml" xmlns:o="urn:schemas-microsoft-com:office:office">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="X-UA-Compatible" content="IE=edge">
<meta name="x-apple-disable-message-reformatting">
<title>{title}</title>
<!--[if mso]><xml><o:OfficeDocumentSettings><o:PixelsPerInch>96</o:PixelsPerInch></o:OfficeDocumentSettings></xml><![endif]-->
<link href="https://fonts.googleapis.com/css2?family=Outfit:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
html,body{{margin:0 !important;padding:0 !important;width:100% !important;-webkit-text-size-adjust:100%;-ms-text-size-adjust:100%;}}
table{{border-collapse:collapse;mso-table-lspace:0;mso-table-rspace:0;}}
img{{border:0;display:block;outline:none;text-decoration:none;-ms-interpolation-mode:bicubic;}}
body{{font-family:'Outfit','Segoe UI',Roboto,Helvetica,Arial,sans-serif;background:#f2f2f3;}}
.container{{width:100%;max-width:600px;}}
@media only screen and (max-width:620px){{
  .container{{width:100% !important;max-width:100% !important;}}
  .outer-pad{{padding:12px 8px 20px !important;}}
  .px{{padding-left:20px !important;padding-right:20px !important;}}
  .body-copy{{font-size:16px !important;line-height:25px !important;}}
  .badge{{font-size:9px !important;padding:5px 10px !important;}}
  .cta{{padding:14px 26px !important;font-size:15px !important;}}
}}
</style>
</head>
<body style="margin:0;padding:0;background:#f2f2f3;">
"""

PREHEADER_PAD = "&nbsp;&zwnj;" * 12


def die(msg):
    print("ERROR: " + msg, file=sys.stderr)
    sys.exit(1)


def norm(s):
    return " ".join(html.unescape(s).lower().split())


def visible_text(doc):
    """Text a reader sees: strips comments, styles, tags; ignores title and zwnj padding."""
    s = re.sub(r"<!--.*?-->", "", doc, flags=re.S)
    s = re.sub(r"<style.*?</style>", "", s, flags=re.S)
    s = re.sub(r"<title>.*?</title>", "", s, flags=re.S)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("‌", "")
    return " ".join(s.split())


def is_emoji(ch):
    cp = ord(ch)
    return cp >= 0x1F000 or (cp > 0x2600 and unicodedata.category(ch) in ("So", "Sk"))


# --------------------------------------------------------------------------- lookup

def load_emails():
    src = open(INDEX, encoding="utf-8").read()
    emails = []
    for day, body in re.findall(r'<section class="pane[^"]*" data-day="(\d+)">(.*?)</section>', src, re.S):
        for view, inner in re.findall(r'<div class="view view-(\w+)[^"]*">(.*?)(?=<div class="view view-|\Z)', body, re.S):
            m_sub = re.search(r'<span class="sv">(.*?)</span>', inner)
            m_frame = re.search(r'<iframe class="mailframe"[^>]*srcdoc="(.*?)"', inner, re.S)
            if not (m_sub and m_frame):
                continue
            emails.append({
                "day": int(day),
                "audience": AUDIENCE.get(view, view),
                "subject": html.unescape(m_sub.group(1)),
                "html": html.unescape(m_frame.group(1)),
            })
    if not emails:
        die("no emails found in index.html")
    return emails


def find_email(emails, query):
    q = norm(query)
    exact = [e for e in emails if norm(e["subject"]) == q]
    if len(exact) == 1:
        return exact[0]
    m = re.match(r"^day\s*(\d+)\s*(customers?|prospects?|a|b)?$", q)
    if m:
        day = int(m.group(1))
        aud = (m.group(2) or "").rstrip("s")
        cands = [e for e in emails if e["day"] == day and (not aud or e["audience"].startswith(aud))]
        if len(cands) == 1:
            return cands[0]
        if cands:
            die("Day %d has %d emails; say which one:\n  " % (day, len(cands))
                + "\n  ".join("%s: %s" % (e["audience"], e["subject"]) for e in cands))
    subs = [e for e in emails if q in norm(e["subject"])]
    if len(subs) == 1:
        return subs[0]
    if len(subs) > 1:
        die("subject is ambiguous; matches:\n  " + "\n  ".join(e["subject"] for e in subs))
    die("no email with a subject like %r. Run with --list to see all subjects." % query)


# --------------------------------------------------------------------------- assets

def hosted_index():
    """content-hash -> repo-relative path for every PNG already under assets/."""
    idx = {}
    for p in glob.glob(os.path.join(ASSETS, "**", "*.png"), recursive=True):
        h = hashlib.md5(open(p, "rb").read()).hexdigest()[:12]
        idx.setdefault(h, os.path.relpath(p, REPO))
    return idx


def host_images(doc, new_files):
    idx = hosted_index()

    def repl(m):
        raw = base64.b64decode(m.group(1))
        h = hashlib.md5(raw).hexdigest()[:12]
        rel = idx.get(h)
        if rel is None:
            rel = os.path.join("assets", "img", h + ".png")
            os.makedirs(os.path.join(REPO, "assets", "img"), exist_ok=True)
            open(os.path.join(REPO, rel), "wb").write(raw)
            idx[h] = rel
            new_files.append(rel)
        return PAGES_BASE + rel.replace(os.sep, "/")

    return re.sub(r"data:image/png;base64,([A-Za-z0-9+/=]+)", repl, doc)


def chrome():
    for c in CHROME_CANDIDATES:
        if c and os.path.exists(c):
            return c
    return None


def emoji_png(ch, new_files):
    """Return repo-relative path of a PNG for this emoji, rendering it if needed."""
    name = "-".join("%x" % ord(c) for c in ch) + ".png"
    rel = os.path.join("assets", "emoji", name)
    path = os.path.join(REPO, rel)
    if os.path.exists(path):
        return rel
    ch_bin = chrome()
    try:
        from PIL import Image
    except ImportError:
        Image = None
    if not ch_bin or Image is None:
        return None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_html = os.path.join(OUT_DIR, "_emoji.html")
    tmp_png = os.path.join(OUT_DIR, "_emoji.png")
    os.makedirs(OUT_DIR, exist_ok=True)
    open(tmp_html, "w", encoding="utf-8").write(
        "<body style=\"margin:0;background:#fff\"><div style=\"position:absolute;left:0;top:0;width:96px;height:96px;"
        "display:flex;align-items:center;justify-content:center;font-size:64px;line-height:1;"
        "font-family:'Noto Color Emoji','Apple Color Emoji','Segoe UI Emoji',sans-serif\">%s</div></body>" % ch)
    subprocess.run([ch_bin, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
                    "--window-size=600,400", "--screenshot=" + tmp_png, "file://" + tmp_html],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    im = Image.open(tmp_png).convert("RGBA").crop((0, 0, 96, 96))
    px = im.load()
    pts = [(x, y) for y in range(96) for x in range(96) if sum(px[x, y][:3]) < 720]
    if not pts:
        return None
    xs, ys = zip(*pts)
    im = im.crop((min(xs), min(ys), max(xs) + 1, max(ys) + 1))
    px = im.load()
    for y in range(im.height):
        for x in range(im.width):
            r, g, b, a = px[x, y]
            if r > 240 and g > 240 and b > 240:
                px[x, y] = (255, 255, 255, 0)
    side = max(im.size) + 6
    out = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    out.paste(im, ((side - im.width) // 2, (side - im.height) // 2), im)
    out.resize((48, 48), Image.LANCZOS).save(path)
    for t in (tmp_html, tmp_png):
        os.remove(t)
    new_files.append(rel)
    return rel


def replace_emoji(doc, new_files, warnings):
    body_start = doc.find("<body")
    head, body = doc[:body_start], doc[body_start:]
    seen = {}

    def repl(m):
        ch = m.group(0)
        if ch not in seen:
            seen[ch] = emoji_png(ch, new_files)
        rel = seen[ch]
        span = ("<!--[if !mso]><!--><span style=\"font-family:'Apple Color Emoji','Segoe UI Emoji',"
                "'Noto Color Emoji',sans-serif;\">%s</span><!--<![endif]-->" % ch)
        if rel is None:
            warnings.append("could not render a PNG for %s; Outlook desktop may break the line around it" % ch)
            return span
        img = ("<!--[if mso]><img src=\"%s%s\" width=\"18\" height=\"18\" alt=\"\" border=\"0\" "
               "style=\"display:inline-block;width:18px;height:18px;vertical-align:middle;\" /><![endif]-->"
               % (PAGES_BASE, rel.replace(os.sep, "/")))
        return span + img

    # Match emoji plus any variation selector / ZWJ sequence pieces glued to it.
    body = re.sub(r"[^\x00-◿](?:[️‍][^\x00-◿]?)*",
                  lambda m: repl(m) if any(is_emoji(c) for c in m.group(0)) else m.group(0), body)
    return head + body


# --------------------------------------------------------------------------- layout

def responsive(doc, subject, warnings):
    m_pre = re.search(r'<div style="display:none;max-height:0;overflow:hidden;">(.*?)</div>', doc, re.S)
    preheader = html.unescape(m_pre.group(1)).strip() if m_pre else ""
    body = doc[doc.find(">", doc.find("<body")) + 1:]
    body = body[:body.rfind("</body>")]
    body = re.sub(r'<div style="display:none;max-height:0;overflow:hidden;">(.*?)</div>',
                  lambda m: '<div style="display:none;max-height:0;overflow:hidden;mso-hide:all;">%s%s</div>'
                  % (m.group(1), PREHEADER_PAD), body, count=1, flags=re.S)

    # Outer full-width table and its centering cell.
    body = body.replace('<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f2f2f3;">',
                        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="width:100%;background:#f2f2f3;">', 1)
    body, n = re.subn(r'<td align="center" style="padding:24px 12px 28px;">',
                      '<td align="center" class="outer-pad" style="padding:24px 12px 28px;">\n'
                      '<!--[if mso]><table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" align="center"><tr><td><![endif]-->',
                      body, count=1)
    if n != 1:
        warnings.append("outer centering cell not found; Outlook wrapper not added")
    # Fixed 600px cards -> fluid.
    body, n = re.subn(r'<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:600px;max-width:600px;',
                      '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" class="container" style="width:100%;max-width:600px;', body)
    if n == 0:
        warnings.append("no 600px tables found; layout may already be fluid")
    body = body.replace("background:#fff;", "background:#ffffff;")
    # Close the Outlook wrapper before the outer table closes.
    tail = "</td></tr></table>"
    if body.rstrip().endswith(tail):
        body = body.rstrip()[:-len(tail)] + "\n<!--[if mso]></td></tr></table><![endif]-->\n" + tail + "\n"
    else:
        warnings.append("could not find outer table close; Outlook wrapper left open")
    # Gradient bar: give Outlook a flat fallback colour.
    body = body.replace("font-size:0;background:linear-gradient(", "font-size:0;background:#4DCFBD;background-image:linear-gradient(")
    # Cells with 32px side padding get the phone padding class.
    body = re.sub(r'<td((?:(?!class=)[^>])*?) style="((?:[^"]*?)padding:[^;"]*\b32px[^"]*)"',
                  r'<td\1 class="px" style="\2"', body)
    # Body copy, badge, CTA, logo.
    body = re.sub(r'<p style="(margin:[^"]*font-size:16px;[^"]*)"', r'<p class="body-copy" style="\1"', body)
    body = re.sub(r'<span style="(display:inline-block;background:#e6f8f4;[^"]*)"',
                  r'<span class="badge" style="\1white-space:nowrap;"', body)
    body = body.replace('<td align="left" valign="middle"><img', '<td align="left" valign="middle" width="60%"><img', 1)
    body = body.replace('<td align="right" valign="middle"><span class="badge"', '<td align="right" valign="middle" width="40%"><span class="badge"', 1)
    body = re.sub(r'<a href="([^"]*)" style="(display:inline-block;padding:14px 32px;[^"]*)"', r'<a href="\1" class="cta" style="\2"', body)
    body = re.sub(r'(<img src="[^"]*" width="140" alt="[^"]*" style="width:140px;)height:auto;"', r'\1max-width:100%;height:auto;"', body)
    # Footer links -> Brevo tags.
    body = re.sub(r'<a href="#"([^>]*)>Unsubscribe</a>', r'<a href="{{ unsubscribe }}"\1>Unsubscribe</a>', body)
    body = re.sub(r'<a href="#"([^>]*)>Manage preferences</a>', r'<a href="{{ update_profile }}"\1>Manage preferences</a>', body)
    if 'href="#"' in body:
        warnings.append('a placeholder href="#" link remains; give it a real URL before sending')

    head = HEAD_TEMPLATE.format(subject=subject, preheader=preheader, title=html.escape(subject, quote=False))
    return head + body.strip() + "\n</body>\n</html>\n", preheader


# --------------------------------------------------------------------------- verify

def render_check(out_path, preview_path):
    """Render at phone and desktop width; return (ok, message)."""
    ch_bin = chrome()
    if not ch_bin:
        return None, "Chromium not found; skipped render check"
    harness = out_path + ".harness.html"
    name = os.path.basename(out_path)
    open(harness, "w", encoding="utf-8").write(
        '<body style="margin:0;background:#888;display:flex;gap:20px;padding:10px">'
        '<div><div style="color:#fff;font:14px sans-serif">375px</div>'
        '<iframe id="m" src="%s" style="width:375px;height:1150px;border:0;background:#fff"></iframe></div>'
        '<div><div style="color:#fff;font:14px sans-serif">700px</div>'
        '<iframe id="d" src="%s" style="width:700px;height:1150px;border:0;background:#fff"></iframe></div>'
        '<script>window.onload=function(){var m=document.getElementById("m").contentDocument.documentElement;'
        'var d=document.getElementById("d").contentDocument.documentElement;'
        'document.title="W "+m.scrollWidth+" "+d.scrollWidth;}</script></body>' % (name, name))
    # Fonts and images come from the network; fail those requests instantly so the
    # check measures layout (which doesn't depend on them) without waiting on timeouts.
    base = [ch_bin, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
            "--allow-file-access-from-files", "--no-proxy-server",
            "--host-resolver-rules=MAP * ~NOTFOUND", "--window-size=1130,1200"]
    try:
        dom = subprocess.run(base + ["--dump-dom", "file://" + harness], capture_output=True, text=True, timeout=90).stdout
        subprocess.run(base + ["--screenshot=" + preview_path, "file://" + harness],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)
    finally:
        os.remove(harness)
    m = re.search(r"<title>W (\d+) (\d+)</title>", dom)
    if not m:
        return None, "could not measure widths; look at the preview image instead"
    mobile, desktop = int(m.group(1)), int(m.group(2))
    ok = mobile <= 375 and desktop <= 700
    return ok, "phone-width content %dpx (limit 375), desktop %dpx (limit 700)" % (mobile, desktop)


# --------------------------------------------------------------------------- main

def build(email, new_files):
    warnings = []
    doc = email["html"]
    doc = host_images(doc, new_files)
    doc, preheader = responsive(doc, email["subject"], warnings)
    doc = replace_emoji(doc, new_files, warnings)

    slug = "day-%02d-%s" % (email["day"], email["audience"])
    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, slug + ".html")
    open(out_path, "w", encoding="utf-8").write(doc)

    problems = []
    if "base64" in doc:
        problems.append("an embedded base64 image is still present")
    if re.search(r'width="600"(?![^<]*<!\[endif\])', re.sub(r"<!--\[if mso\]>.*?<!\[endif\]-->", "", doc, flags=re.S)):
        problems.append("a fixed 600px width is still present outside the Outlook wrapper")
    orig_text = visible_text(email["html"])
    new_text = visible_text(doc)
    if orig_text != new_text:
        problems.append("visible copy changed during conversion (this should never happen)")
    ok, msg = render_check(out_path, os.path.join(OUT_DIR, slug + "-preview.png"))
    if ok is False:
        problems.append("overflows: " + msg)

    print("=" * 72)
    print("Subject:       " + email["subject"])
    print("Preview text:  " + preheader)
    print("Audience:      Day %d, %s" % (email["day"], email["audience"]))
    print("Output:        " + os.path.relpath(out_path, REPO))
    print("Preview image: " + os.path.relpath(os.path.join(OUT_DIR, slug + "-preview.png"), REPO))
    print("Render check:  " + msg)
    for w in warnings:
        print("WARNING: " + w)
    for p in problems:
        print("FAILED: " + p)
    return not problems


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("subject", nargs="?", help="email subject (or 'day N customers' / 'day N prospects')")
    ap.add_argument("--list", action="store_true", help="list every email subject and exit")
    ap.add_argument("--all", action="store_true", help="build every email")
    args = ap.parse_args()

    emails = load_emails()
    if args.list:
        for e in emails:
            print("Day %2d  %-9s  %s" % (e["day"], e["audience"], e["subject"]))
        return
    if args.all:
        targets = emails
    elif args.subject:
        targets = [find_email(emails, args.subject)]
    else:
        ap.print_help()
        sys.exit(2)

    new_files = []
    all_ok = all([build(e, new_files) for e in targets])
    print("=" * 72)
    if new_files:
        print("NEW ASSET FILES (commit and push these to main so GitHub Pages serves them):")
        for f in new_files:
            print("  " + f)
    else:
        print("No new asset files; every image is already hosted.")
    if not all_ok:
        print("One or more emails FAILED verification; do not send them until fixed.")
        sys.exit(1)


if __name__ == "__main__":
    main()
