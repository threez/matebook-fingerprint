#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Fingerprint Manager: a small libadwaita front end for fprintd.

Enroll, test and delete the current user's fingerprints. Talks to fprintd
over D-Bus (see fprint_dbus.py), so prints land where pam_fprintd (lock
screen, login, sudo) looks for them. Enrolling and deleting ask for your
password once (polkit action net.reactivated.fprint.device.enroll).
"""
import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from fprint_dbus import (  # noqa: E402
    ENROLL_MESSAGES, HANDS, VERIFY_MESSAGES, FprintError, find_device, finger_label)

APP_ID = "local.FingerprintManager"
ICON = "auth-fingerprint-symbolic"


class OperationDialog(Adw.Dialog):
    """Shared layout and claim/stop/release bookkeeping for enroll and verify.

    Async replies can arrive after the dialog was closed; every callback checks
    self.closing and then only cleans up (stop the action, release the reader)
    without touching widgets.
    """

    stop_method = None  # "EnrollStop" / "VerifyStop"

    def __init__(self, device, title):
        # can-close=False: clean up on the close *request* (button, Escape,
        # header X). "closed" only fires after the close animation, which would
        # let a new dialog's Claim overtake our Release.
        super().__init__(title=title, content_width=420, can_close=False)
        self.device = device
        self.claimed = False
        self.running = False      # an EnrollStart/VerifyStart is active
        self.closing = False
        self._after_stop = None   # callbacks waiting for an in-flight stop

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18,
                      margin_start=24, margin_end=24, margin_top=6, margin_bottom=24)
        view.set_content(box)

        self.icon = Gtk.Image(icon_name=ICON, pixel_size=128)
        box.append(self.icon)

        self.heading = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER,
                                 css_classes=["title-2"])
        box.append(self.heading)

        self.progress = Gtk.ProgressBar(show_text=True)
        box.append(self.progress)

        self.status = Gtk.Label(wrap=True, justify=Gtk.Justification.CENTER,
                                max_width_chars=40, height_request=48,
                                valign=Gtk.Align.START)
        box.append(self.status)

        self.buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.close_button = Gtk.Button(label="_Cancel", use_underline=True,
                                       css_classes=["pill"])
        self.close_button.connect("clicked", lambda _b: self.close())
        self.buttons.append(self.close_button)
        box.append(self.buttons)

        self.connect("close-attempt", self._on_close_attempt)
        self.connect("closed", lambda _d: self._shutdown())
        self._sig = device.proxy.connect("g-signal", self._on_signal)

    # ---- UI helpers -------------------------------------------------------

    def set_heading(self, text):
        self.heading.set_label(text)

    def set_status(self, text, kind=None):
        """kind: None, 'success' or 'error' (tints the big icon)."""
        if self.closing:
            return
        self.status.set_label(text)
        for cls in ("success", "error"):
            self.icon.remove_css_class(cls)
        if kind:
            self.icon.add_css_class(kind)

    def fail(self, err):
        if self.closing:
            return
        text = err.friendly() if isinstance(err, FprintError) else str(err)
        self.set_status(text, "error")
        self.progress.set_visible(False)
        self.finish_ui()

    def finish_ui(self):
        if not self.closing:
            self.close_button.set_label("_Done")

    # ---- reader lifecycle -------------------------------------------------

    def begin(self):
        """Claim the reader, then call self.start()."""
        def claimed(_r, err):
            if err:
                self.fail(err)
                return
            self.claimed = True
            if self.closing:
                self._cleanup()
                return
            self.start()

        self.set_status("Getting access to the reader…")
        self.device.claim(claimed)

    def action_started(self, err):
        """Common handling of the EnrollStart/VerifyStart reply. True if running."""
        if err:
            self.fail(err)
            return False
        self.running = True
        if self.closing:
            self._cleanup()
            return False
        return True

    def stop_then(self, then):
        """Stop the running action (if any), then call then()."""
        if self.running:
            self.running = False
            self._after_stop = [then]
            self.device.call(self.stop_method, None, self._stopped)
        elif self._after_stop is not None:
            self._after_stop.append(then)
        else:
            then()

    def _stopped(self, _r, _e):
        callbacks, self._after_stop = self._after_stop, None
        for cb in callbacks:
            cb()

    def _cleanup(self):
        """Stop the action (if any), then release the reader (if claimed)."""
        if self.claimed:
            self.claimed = False
            # Promise the release now so new claims wait for it.
            self.stop_then(self.device.promise_release())
        else:
            self.stop_then(lambda: None)

    def _shutdown(self):
        if self.closing:
            return
        self.closing = True
        self.device.proxy.disconnect(self._sig)
        self._cleanup()

    def _on_close_attempt(self, _dialog):
        self._shutdown()
        self.force_close()

    def _on_signal(self, _proxy, _sender, name, params):
        if not self.closing:
            self.on_status(name, params.unpack())


class EnrollDialog(OperationDialog):
    stop_method = "EnrollStop"

    def __init__(self, device, finger, on_done):
        super().__init__(device, "Enroll Fingerprint")
        self.finger = finger
        self.on_done = on_done
        self.stages = 0
        self.total = device.num_stages
        self.replaced_old = False
        self.set_heading(f"Enroll your {finger_label(finger)}")
        self._update_progress()

    def _update_progress(self):
        if self.total > 0:
            self.progress.set_fraction(min(self.stages / self.total, 1.0))
            self.progress.set_text(f"{min(self.stages, self.total)} of {self.total}")
        else:
            self.progress.pulse()
            self.progress.set_text(str(self.stages))

    def start(self):
        if self.closing:
            self._cleanup()
            return
        self.set_status("Waiting for authorization…")
        self.device.call("EnrollStart", GLib.Variant("(s)", (self.finger,)), self._started)

    def _started(self, _r, err):
        if err and err.name == "FingerAlreadyEnrolled" and not self.replaced_old:
            # fprintd refuses to overwrite; delete the old print, then retry.
            self.replaced_old = True
            self.device.call("DeleteEnrolledFinger", GLib.Variant("(s)", (self.finger,)),
                             lambda _r2, e2: self.fail(e2) if e2 else self.start())
            return
        if self.action_started(err):
            verb = "Swipe your finger across" if self.device.is_swipe else "Touch"
            self.set_status(f"{verb} the sensor with your {finger_label(self.finger)}.")

    def on_status(self, name, params):
        if name != "EnrollStatus" or not self.running:
            return
        result, done = params
        if result == "enroll-stage-passed":
            self.stages += 1
            self._update_progress()
        if not done:
            self.set_status(ENROLL_MESSAGES.get(result, result))
            return

        self.stop_then(lambda: None)
        if result == "enroll-completed":
            self.stages = max(self.stages, self.total)
            self._update_progress()
            self.set_status(ENROLL_MESSAGES[result], "success")
            self.on_done(f"Your {finger_label(self.finger)} was enrolled")
        else:
            self.set_status(ENROLL_MESSAGES.get(result, result), "error")
            self.on_done(None)
        self.finish_ui()


class VerifyDialog(OperationDialog):
    stop_method = "VerifyStop"

    def __init__(self, device, finger):
        super().__init__(device, "Test Fingerprint")
        self.finger = finger  # a finger name, or "any"
        self.selected = None  # the finger fprintd actually checks against
        self.progress.set_visible(False)
        self.retry_button = Gtk.Button(label="_Try Again", use_underline=True,
                                       css_classes=["pill", "suggested-action"],
                                       visible=False)
        self.retry_button.connect("clicked", lambda _b: self.start())
        self.buttons.append(self.retry_button)
        target = "an enrolled finger" if finger == "any" else f"your {finger_label(finger)}"
        self.set_heading(f"Test {target}")

    def start(self):
        if self.closing:
            self._cleanup()
            return
        self.retry_button.set_visible(False)
        self.close_button.set_label("_Cancel")
        self.set_status("Starting…")
        self.device.call("VerifyStart", GLib.Variant("(s)", (self.finger,)), self._started)

    def _started(self, _r, err):
        if self.action_started(err):
            self._prompt(self.selected or self.finger)

    def _prompt(self, finger):
        verb = "Swipe your finger across" if self.device.is_swipe else "Touch"
        who = "an enrolled finger" if finger == "any" else f"your {finger_label(finger)}"
        self.set_status(f"{verb} the sensor with {who}.")

    def on_status(self, name, params):
        if name == "VerifyFingerSelected":
            # May arrive before the VerifyStart reply.
            self.selected = params[0]
            if self.running:
                self._prompt(self.selected)
            return
        if name != "VerifyStatus" or not self.running:
            return
        result, done = params
        if not done:
            self.set_status(VERIFY_MESSAGES.get(result, result))
            return
        if result == "verify-match":
            self.set_status("Match. This fingerprint is recognized.", "success")
        elif result == "verify-no-match":
            self.set_status("No match. This fingerprint was not recognized.", "error")
        else:
            self.set_status(VERIFY_MESSAGES.get(result, result), "error")
        self.finish_ui()
        # Only offer a retry once fprintd has really stopped the verification.
        self.stop_then(lambda: None if self.closing else self.retry_button.set_visible(True))


class FingerRow(Adw.ActionRow):
    def __init__(self, window, finger):
        super().__init__(title=finger_label(finger, with_hand=False))
        self.finger = finger

        self.check = Gtk.Image(icon_name="object-select-symbolic", css_classes=["success"])
        self.add_prefix(self.check)

        def button(label=None, icon=None, tooltip=None, classes=(), handler=None):
            b = Gtk.Button(valign=Gtk.Align.CENTER, tooltip_text=tooltip,
                           css_classes=list(classes))
            if label:
                b.set_label(label)
            if icon:
                b.set_icon_name(icon)
            b.connect("clicked", lambda _b: handler(finger))
            self.add_suffix(b)
            return b

        self.test_button = button("Test", tooltip="Check that this finger is recognized",
                                  classes=["flat"], handler=window.verify)
        self.enroll_button = button(handler=window.enroll)
        self.delete_button = button(icon="user-trash-symbolic",
                                    tooltip="Delete this fingerprint",
                                    classes=["flat"], handler=window.delete_finger)

    def set_enrolled(self, enrolled):
        self.set_subtitle("Enrolled" if enrolled else "Not enrolled")
        self.check.set_opacity(1.0 if enrolled else 0.0)
        self.enroll_button.set_label("Re-enroll…" if enrolled else "Enroll…")
        if enrolled:
            self.enroll_button.add_css_class("flat")
        else:
            self.enroll_button.remove_css_class("flat")
        self.test_button.set_visible(enrolled)
        self.delete_button.set_visible(enrolled)


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Fingerprints", icon_name=ICON,
                         default_width=520, default_height=820)
        self.device = None
        self.enrolled = []
        self.rows = {}
        self.last_message = None

        self.toasts = Adw.ToastOverlay()
        self.set_content(self.toasts)
        view = Adw.ToolbarView()
        self.toasts.set_child(view)
        header = Adw.HeaderBar()
        refresh = Gtk.Button(icon_name="view-refresh-symbolic",
                             tooltip_text="Look for the reader again")
        refresh.connect("clicked", lambda _b: self.refresh())
        header.pack_start(refresh)
        view.add_top_bar(header)

        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        view.set_content(self.stack)

        # Page: no reader
        self.empty_page = Adw.StatusPage(icon_name=ICON, title="No Fingerprint Reader Found")
        again = Gtk.Button(label="_Refresh", use_underline=True, halign=Gtk.Align.CENTER,
                           css_classes=["pill", "suggested-action"])
        again.connect("clicked", lambda _b: self.refresh())
        self.empty_page.set_child(again)
        self.stack.add_named(self.empty_page, "empty")

        # Page: reader + fingers
        page = Adw.PreferencesPage()
        intro = Adw.PreferencesGroup()
        head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        head.append(Gtk.Image(icon_name=ICON, pixel_size=64, css_classes=["accent"],
                              margin_bottom=6))
        self.device_label = Gtk.Label(css_classes=["title-3"], wrap=True,
                                      justify=Gtk.Justification.CENTER)
        self.summary_label = Gtk.Label(css_classes=["dim-label"])
        head.append(self.device_label)
        head.append(self.summary_label)
        intro.add(head)
        page.add(intro)

        # What the lock screen does: fprintd accepts any enrolled finger if the
        # reader can identify, otherwise it picks one and asks for it by name.
        test_group = Adw.PreferencesGroup()
        self.test_any_row = Adw.ButtonRow(title="Test Any Finger…", start_icon_name=ICON)
        self.test_any_row.connect("activated", lambda _r: self.verify("any"))
        test_group.add(self.test_any_row)
        page.add(test_group)

        for hand, fingers in HANDS:
            group = Adw.PreferencesGroup(title=hand)
            for finger in fingers:
                row = FingerRow(self, finger)
                self.rows[finger] = row
                group.add(row)
            page.add(group)

        danger = Adw.PreferencesGroup()
        self.delete_all_row = Adw.ButtonRow(title="Delete All Fingerprints…",
                                            start_icon_name="user-trash-symbolic")
        # add, don't pass css_classes=: that would drop the row's own classes
        self.delete_all_row.add_css_class("destructive-action")
        self.delete_all_row.connect("activated", lambda _r: self.delete_all())
        danger.add(self.delete_all_row)
        page.add(danger)
        self.stack.add_named(page, "fingers")

        self.refresh()

    def toast(self, text):
        self.last_message = text
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    def refresh(self):
        self.device, problem = find_device()
        if self.device is None:
            self.empty_page.set_description(problem)
            self.stack.set_visible_child_name("empty")
            return
        self.device_label.set_label(self.device.name)
        try:
            self.enrolled = self.device.list_fingers()
        except FprintError as e:
            self.enrolled = []
            self.toast(e.friendly())
        for finger, row in self.rows.items():
            row.set_enrolled(finger in self.enrolled)
        n = len(self.enrolled)
        self.summary_label.set_label(
            "No fingerprints enrolled yet" if n == 0 else
            f"{n} fingerprint{'s' if n != 1 else ''} enrolled")
        self.delete_all_row.set_sensitive(n > 0)
        self.test_any_row.set_sensitive(n > 0)
        self.stack.set_visible_child_name("fingers")

    def confirm(self, heading, body, action_label, then):
        alert = Adw.AlertDialog(heading=heading, body=body)
        alert.add_response("cancel", "_Cancel")
        alert.add_response("ok", action_label)
        alert.set_response_appearance("ok", Adw.ResponseAppearance.DESTRUCTIVE)
        alert.set_default_response("cancel")
        alert.set_close_response("cancel")
        alert.connect("response", lambda _a, response: then() if response == "ok" else None)
        alert.present(self)

    def enroll(self, finger):
        if finger in self.enrolled:
            self.confirm(f"Re-enroll your {finger_label(finger)}?",
                         "The fingerprint stored for this finger will be replaced.",
                         "_Re-enroll", lambda: self._enroll(finger))
        else:
            self._enroll(finger)

    def _enroll(self, finger):
        def done(message):
            if message:
                self.toast(message)
            self.refresh()

        dlg = EnrollDialog(self.device, finger, done)
        dlg.connect("closed", lambda _d: self.refresh())
        dlg.present(self)
        dlg.begin()

    def verify(self, finger):
        dlg = VerifyDialog(self.device, finger)
        dlg.present(self)
        dlg.begin()

    def _after_delete(self, err, ok_text):
        self.set_sensitive(True)
        self.toast(err.friendly() if err else ok_text)
        self.refresh()

    def delete_finger(self, finger):
        def go():
            self.set_sensitive(False)
            self.device.run_claimed(
                "DeleteEnrolledFinger", GLib.Variant("(s)", (finger,)),
                lambda err: self._after_delete(err, f"Your {finger_label(finger)} was deleted"))

        self.confirm(f"Delete your {finger_label(finger)}?",
                     "You won't be able to use this finger to unlock or log in "
                     "until you enroll it again.", "_Delete", go)

    def delete_all(self):
        def go():
            self.set_sensitive(False)
            self.device.run_claimed("DeleteEnrolledFingers2", None,
                                    lambda err: self._after_delete(err, "All fingerprints deleted"))

        self.confirm("Delete all your fingerprints?",
                     "Fingerprint unlock and login will stop working until you "
                     "enroll a finger again.", "_Delete All", go)


def gtk_theme_name():
    """The desktop's GTK theme (e.g. XFCE's Adwaita-dark). Must be read before
    libadwaita initializes: it replaces the setting with 'Adwaita-empty'.
    Returns None if there is no display to connect to."""
    settings = Gtk.Settings.get_default() if Gtk.init_check() else None
    if settings is None:
        return None
    return settings.props.gtk_theme_name or ""


def follow_dark_gtk_theme(theme):
    """Desktops like XFCE pick dark mode through a '*-dark' GTK theme rather
    than the color-scheme setting libadwaita follows. Honour the theme unless
    the system already asks for dark (or explicitly for light)."""
    manager = Adw.StyleManager.get_default()
    if theme.lower().endswith(("-dark", ":dark")) and not manager.get_dark():
        manager.set_color_scheme(Adw.ColorScheme.PREFER_DARK)


class App(Adw.Application):
    def __init__(self, theme=""):
        super().__init__(application_id=APP_ID)
        self.window = None
        self.theme = theme

    def do_startup(self):
        Adw.Application.do_startup(self)
        follow_dark_gtk_theme(self.theme)

    def do_activate(self):
        if self.window is None:
            self.window = MainWindow(self)
        self.window.present()


def main():
    theme = gtk_theme_name()
    if theme is None:
        print("fingerprint-manager: cannot open a display", file=sys.stderr)
        return 1
    return App(theme).run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
