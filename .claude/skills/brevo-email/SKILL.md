---
name: brevo-email
description: Produce the finished, paste-ready Brevo HTML for one of the AgentOS "12 Days" campaign emails from its subject line. Use this whenever the user gives an email subject (or "day 3 prospects", "the Day 7 customer email") and wants the code, the HTML, or the Brevo version, even if they don't say "Brevo" or "code". Handles hosted images, mobile layout, Brevo merge tags, and the Outlook emoji fix in one deterministic script, so never hand-convert an email from index.html.
---

# Brevo email builder

The campaign review portal in `index.html` holds 24 emails (12 days, a customer
and a prospect version each) as base64-heavy iframes with a fixed 600px layout
and placeholder footer links. Brevo strips embedded images, phones clip the
600px card, and Outlook desktop breaks lines around emoji. The user has already
worked through all of that once; the script bakes every fix in so the answer is
the same every time. Your job is to run it, push any new assets, and hand the
code back.

## Steps

1. **Build it.** From the repo root:

   ```bash
   python3 scripts/build_brevo_email.py "<subject the user gave>"
   ```

   The subject match is case-insensitive and accepts a distinctive fragment,
   or `"day 4 customers"` / `"day 4 prospects"`. If the script says the subject
   is ambiguous or unknown, run `--list`, pick the obvious match, and say which
   one you chose. Don't ask the user to re-type a subject you can resolve.

2. **Read the summary it prints.** It reports the subject, preview text,
   output path (`brevo/day-NN-<audience>.html`), a render check at phone and
   desktop widths, and any `WARNING` or `FAILED` lines. No `WARNING` or
   `FAILED` line means it passed; the render line `375px (limit 375)` is the
   normal pass reading, not an edge case. A `FAILED` line means the email is
   not safe to send: look at `brevo/<slug>-preview.png`, fix the cause in the
   script rather than patching the output by hand, and rebuild. If Chromium
   is missing the render check is skipped and says so; the output is still
   valid, you just lose the overflow proof.

3. **Push new assets if it lists any.** Images are served from this repo's
   GitHub Pages site, which builds from `main`. If the output ends with
   `NEW ASSET FILES`, commit those files and push them to `main` (the user has
   authorised pushing image assets to `main` for exactly this purpose), then
   wait for the "pages build and deployment" workflow to succeed before telling
   the user the email is ready. Without that push the images 404 in Brevo.
   Normally every image is already hosted and this step is a no-op. The
   built `brevo/*.html` files are committed too, so a rebuild usually leaves
   `git status` clean; if one changed (because the script changed), commit it
   with the same push.

4. **Deliver.** Send `brevo/<slug>.html` with `SendUserFile` and also paste the
   full code in the reply inside a single ```html block, because the user
   copies from the chat. Above the code, state on their own lines:

   - **Subject:** exactly as in the portal
   - **Preview text:** the preheader the script printed

   Then two or three sentences at most: which email this is (day and
   audience), and anything from `WARNING` lines the user must act on. No
   explanation of the conversion itself; they have seen it before.

## What the script guarantees (so you don't re-check by hand)

- Copy, links, colours and images are identical to the review portal; only
  layout and plumbing change. It verifies the visible text matches.
- Fluid card (100% up to 600px), phone media query, Outlook 600px wrapper.
- Footer `Unsubscribe` → `{{ unsubscribe }}`, `Manage preferences` →
  `{{ update_profile }}`; `{{ contact.FIRSTNAME }}` is already Brevo's format.
- Every emoji becomes the real character for Gmail/Apple/mobile plus a hosted
  18px PNG for Outlook desktop only.
- Headless Chromium render at 375px and 700px with no horizontal overflow.

## When the user asks for something the script doesn't do

Copy edits, a different CTA link, a new image, or a whole new email are
outside the script. Build the email with the script first, then apply the
requested change to the output file, re-run the verification by pointing the
user at what changed, and keep the change minimal. If the same change is
requested for several emails, add it to the script instead so it sticks.
