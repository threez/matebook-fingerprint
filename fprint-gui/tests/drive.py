#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Drives the GUI against mock_fprintd.py and saves screenshots.

Run via tests/run.sh (private D-Bus session + headless GTK4 Broadway display).
Usage: drive.py OUTDIR SCENARIO   (SCENARIO: full | nodevice | docs)

Headless Broadway (no browser attached) ticks the frame clock only about once
per second, and libadwaita opens dialogs and toasts on a tick. Steps therefore
wait for app state with wait_until() and for a few frames with settle() before
taking a screenshot.
"""
import os
import sys
import traceback

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["FPRINT_GUI_BUS"] = "session"

import fingerprint_manager as fm  # noqa: E402  (selects GTK 4 + Adw)
import gi  # noqa: E402

gi.require_version("Gsk", "4.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, Gdk, GLib, Graphene, Gsk, Gtk  # noqa: E402

OUT, SCENARIO = sys.argv[1], sys.argv[2]
failures = []
app = None
frames = [0]
DOCS_HEIGHT = 1090  # fits the reader header, Test Any Finger, both hands, Delete All


def shot(name, height=None):
    """Render the main window (including any dialog over it) to PNG.
    height: lay the window out taller than the headless screen allows."""
    # A WidgetPaintable only replays the last drawn frame; snapshot_child()
    # renders the tree on demand. The window's internal child (Adw's dialog
    # host) holds the content and any presented dialog.
    win = app.window
    child = win.get_first_child()
    w, h = child.get_width(), height or child.get_height()
    child.allocate(w, h, -1, None)  # catch up on layout since the last tick
    rect = Graphene.Rect()
    rect.init(0, 0, w, h)
    snap = Gtk.Snapshot()
    bg = Gdk.RGBA()  # snapshot_child() skips the window's own background
    bg.parse("#222226" if Adw.StyleManager.get_default().get_dark() else "#fafafb")
    snap.append_color(bg, rect)
    win.snapshot_child(child, snap)
    renderer = Gsk.CairoRenderer()
    renderer.realize_for_display(Gdk.Display.get_default())
    renderer.render_texture(snap.to_node(), rect).save_to_png(os.path.join(OUT, f"{name}.png"))
    renderer.unrealize()
    print("SHOT", name, flush=True)


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what, flush=True)
    if not cond:
        failures.append(what)


def wait_until(cond, what, timeout_ms=15000):
    waited = 0
    while not cond():
        if waited >= timeout_ms:
            failures.append(f"timeout waiting for {what}")
            print("FAIL timeout waiting for", what, flush=True)
            return
        yield 50
        waited += 50


def settle(n=2):
    target = frames[0] + n
    yield from wait_until(lambda: frames[0] >= target, f"{n} frames")


def visible(cls):
    d = app.window.get_visible_dialog()
    return d if isinstance(d, cls) else None


def open_dialog(cls):
    yield from wait_until(lambda: visible(cls) is not None, cls.__name__)
    yield from settle()


def answer_alert(response, screenshot=None):
    yield from open_dialog(Adw.AlertDialog)
    alert = visible(Adw.AlertDialog)
    if screenshot:
        shot(screenshot)
    alert.emit("response", response)
    alert.force_close()
    yield from wait_until(lambda: visible(Adw.AlertDialog) is None, "alert closed")


def close_dialog(dlg):
    dlg.close()
    yield from wait_until(lambda: app.window.get_visible_dialog() is None, "dialog closed")


def scenario_full():
    win = app.window
    yield from settle()
    shot("01-main")
    check(win.enrolled == ["right-index-finger"], "initial list from fprintd")
    check(Adw.StyleManager.get_default().get_dark(), "follows Adwaita-dark GTK theme")

    # Enroll a new finger, screenshot mid-way and at the end.
    win.enroll("left-index-finger")
    yield from open_dialog(fm.EnrollDialog)
    dlg = visible(fm.EnrollDialog)
    yield from wait_until(lambda: dlg.stages >= 3, "3 enroll stages")
    shot("02-enroll-progress")
    check(0 < dlg.stages < dlg.total, f"enroll in progress ({dlg.stages}/{dlg.total})")
    yield from wait_until(lambda: not dlg.running and dlg.stages == dlg.total, "enroll end")
    yield from settle(1)
    shot("03-enroll-done")
    check("enrolled" in dlg.status.get_label(), "enroll success message")
    yield from close_dialog(dlg)
    yield from settle()
    shot("04-main-after-enroll")
    check(sorted(win.enrolled) == ["left-index-finger", "right-index-finger"],
          "list refreshed after enroll")
    check(win.last_message == "Your left index finger was enrolled", "enroll toast")

    # Verify any finger, like the lock screen: first result match, then
    # Try Again -> no-match.
    check(win.test_any_row.get_sensitive(), "Test Any Finger available")
    win.test_any_row.emit("activated")
    yield from open_dialog(fm.VerifyDialog)
    dlg = visible(fm.VerifyDialog)
    check(dlg.finger == "any", "Test Any Finger verifies any finger")
    yield from wait_until(lambda: dlg.running, "verify start")
    check("an enrolled finger" in dlg.status.get_label(),
          f"asks for any enrolled finger ({dlg.status.get_label()!r})")
    yield from wait_until(lambda: "didn't read" in dlg.status.get_label(), "retry hint")
    yield from settle(1)
    shot("05-verify-retry-hint")
    yield from wait_until(lambda: dlg.retry_button.get_visible(), "verify result")
    yield from settle(1)
    shot("06-verify-match")
    check("Match" in dlg.status.get_label(), "verify match shown")
    dlg.retry_button.emit("clicked")
    yield from wait_until(lambda: dlg.retry_button.get_visible(), "second verify result")
    yield from settle(1)
    shot("07-verify-nomatch")
    check("No match" in dlg.status.get_label(), "verify no-match shown")
    yield from close_dialog(dlg)

    # Re-enroll an existing finger: confirm, FingerAlreadyEnrolled -> delete -> enroll.
    win.enroll("right-index-finger")
    yield from answer_alert("ok", "08-confirm-reenroll")
    yield from open_dialog(fm.EnrollDialog)
    dlg = visible(fm.EnrollDialog)
    yield from wait_until(lambda: not dlg.running and dlg.stages == dlg.total, "re-enroll end")
    check(dlg.replaced_old, "re-enroll replaced the old print")
    yield from close_dialog(dlg)

    # Cancel an enrollment half-way.
    win.enroll("left-thumb")
    yield from open_dialog(fm.EnrollDialog)
    dlg = visible(fm.EnrollDialog)
    yield from wait_until(lambda: dlg.stages >= 1, "first stage")
    # Regression: a new dialog opened in the same tick must not lose the race
    # against the closing dialog's EnrollStop + Release (-> AlreadyInUse).
    dlg.close()
    win.verify("right-index-finger")
    yield from wait_until(lambda: visible(fm.VerifyDialog) is not None, "verify dialog")
    v = visible(fm.VerifyDialog)
    yield from wait_until(lambda: v.running or "busy" in v.status.get_label(), "verify start")
    check(v.running, "claim waited for the previous dialog's release")
    yield from close_dialog(v)
    yield 500
    check("left-thumb" not in win.enrolled, "cancelled enroll left nothing behind")

    # Delete one finger.
    win.delete_finger("left-index-finger")
    yield from answer_alert("ok")
    yield from wait_until(lambda: win.enrolled == ["right-index-finger"], "single delete")

    # Reader busy (mock fails the 7th Claim).
    win.verify("right-index-finger")
    yield from open_dialog(fm.VerifyDialog)
    dlg = visible(fm.VerifyDialog)
    yield from wait_until(lambda: "busy" in dlg.status.get_label(), "busy message")
    yield from settle(1)
    shot("09-busy-error")
    yield from close_dialog(dlg)

    # A cancelled confirmation must not delete anything.
    win.delete_all()
    yield from answer_alert("cancel")
    yield 500
    check(win.enrolled == ["right-index-finger"], "cancel keeps prints")

    # Delete all.
    win.delete_all()
    yield from answer_alert("ok")
    yield from wait_until(lambda: win.enrolled == [], "delete all")
    yield from settle()
    shot("10-main-empty")
    check(not win.delete_all_row.get_sensitive(), "Delete All disabled when empty")
    check(not win.test_any_row.get_sensitive(), "Test Any Finger disabled when empty")


def scenario_docs():
    """README screenshots: the main window, and an enrollment in progress."""
    win = app.window
    yield from settle()
    shot("main", height=DOCS_HEIGHT)
    win.enroll("left-index-finger")
    yield from open_dialog(fm.EnrollDialog)
    dlg = visible(fm.EnrollDialog)
    yield from wait_until(lambda: dlg.stages >= 6, "6 enroll stages")
    shot("enroll", height=DOCS_HEIGHT)
    yield from close_dialog(dlg)


def scenario_nodevice():
    yield from settle()
    shot("11-no-device")
    check(app.window.stack.get_visible_child_name() == "empty", "no-device page shown")


def main():
    global app
    app = fm.App(fm.gtk_theme_name())

    def tick(_w, _clock):
        frames[0] += 1
        return GLib.SOURCE_CONTINUE

    def steps():
        app.window.add_tick_callback(tick)
        gen = {"full": scenario_full, "docs": scenario_docs,
               "nodevice": scenario_nodevice}[SCENARIO]()

        def advance():
            try:
                delay = next(gen)
            except StopIteration:
                app.quit()
                return False
            except Exception as e:
                failures.append(f"exception: {e!r}")
                traceback.print_exc()
                app.quit()
                return False
            GLib.timeout_add(delay, advance)
            return False
        GLib.idle_add(advance)

    app.connect("activate", lambda _a: GLib.idle_add(steps))
    app.run([])
    print("RESULT", "OK" if not failures else f"FAILED: {failures}", flush=True)
    sys.exit(1 if failures else 0)


main()
