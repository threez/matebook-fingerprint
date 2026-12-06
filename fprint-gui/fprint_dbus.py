# SPDX-License-Identifier: GPL-3.0-or-later
"""fprintd D-Bus client: toolkit-independent part of Fingerprint Manager.

Set FPRINT_GUI_BUS=session to talk to a mock fprintd on the session bus.
"""
import os

from gi.repository import Gio, GLib

BUS_NAME = "net.reactivated.Fprint"
MANAGER_PATH = "/net/reactivated/Fprint/Manager"
MANAGER_IFACE = "net.reactivated.Fprint.Manager"
DEVICE_IFACE = "net.reactivated.Fprint.Device"
ERROR_PREFIX = "net.reactivated.Fprint.Error."
CALL_TIMEOUT_MS = 10 * 60 * 1000  # a polkit password prompt can sit there a while

HANDS = [
    ("Left hand", ["left-thumb", "left-index-finger", "left-middle-finger",
                   "left-ring-finger", "left-little-finger"]),
    ("Right hand", ["right-thumb", "right-index-finger", "right-middle-finger",
                    "right-ring-finger", "right-little-finger"]),
]


def finger_label(finger, with_hand=True):
    """'right-index-finger' -> 'right index finger' (or 'Index finger')."""
    hand, _, rest = finger.partition("-")
    rest = rest.replace("-", " ")
    return f"{hand} {rest}" if with_hand else rest.capitalize()


ENROLL_MESSAGES = {
    "enroll-stage-passed": "Good. Lift your finger, then touch the sensor again.",
    "enroll-retry-scan": "That didn't read well. Touch the sensor again.",
    "enroll-swipe-too-short": "Swipe was too short. Try again.",
    "enroll-too-fast": "Too fast. Rest your finger on the sensor a little longer.",
    "enroll-finger-not-centered": "Finger not centered. Try again.",
    "enroll-remove-and-retry": "Lift your finger completely, then try again.",
    "enroll-completed": "Fingerprint enrolled.",
    "enroll-failed": "Enrollment failed. Please try again.",
    "enroll-data-full": "The reader has no room for more fingerprints.",
    "enroll-duplicate": "This finger is already enrolled as a different finger.",
    "enroll-disconnected": "The reader was disconnected.",
    "enroll-unknown-error": "The reader reported an error (details: journalctl -u fprintd).",
}

VERIFY_MESSAGES = {
    "verify-retry-scan": "That didn't read well. Touch the sensor again.",
    "verify-swipe-too-short": "Swipe was too short. Try again.",
    "verify-too-fast": "Too fast. Rest your finger on the sensor a little longer.",
    "verify-finger-not-centered": "Finger not centered. Try again.",
    "verify-remove-and-retry": "Lift your finger completely, then try again.",
    "verify-disconnected": "The reader was disconnected.",
    "verify-unknown-error": "The reader reported an error (details: journalctl -u fprintd).",
}

ERROR_MESSAGES = {
    "PermissionDenied": "Not authorized. The password prompt was cancelled or failed.",
    "AlreadyInUse": "The reader is busy (another program, e.g. the lock screen, "
                    "is using it). Try again in a moment.",
    "ClaimDevice": "Could not get access to the reader.",
    "NoSuchDevice": "The fingerprint reader is no longer available.",
    "NoEnrolledPrints": "No fingerprints are enrolled.",
    "PrintsNotDeleted": "The fingerprints could not be deleted.",
}


class FprintError(Exception):
    def __init__(self, name, message):
        super().__init__(message)
        self.name = name  # short error name, e.g. "AlreadyInUse"

    def friendly(self):
        # Anything else (notably "Internal") carries the driver's own message,
        # e.g. that the sensor needs a full power-off: show it verbatim.
        return ERROR_MESSAGES.get(self.name) or str(self) or self.name


def to_fprint_error(err):
    remote = Gio.DBusError.get_remote_error(err) or ""
    Gio.DBusError.strip_remote_error(err)
    name = remote[len(ERROR_PREFIX):] if remote.startswith(ERROR_PREFIX) else remote
    return FprintError(name, err.message)


def fprint_bus():
    if os.environ.get("FPRINT_GUI_BUS") == "session":
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    return Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


class Device:
    """Thin async wrapper around one fprintd device object.

    A Claim must not overtake a Release this process has already promised
    (e.g. a dialog that is closing but still waits for EnrollStop), or fprintd
    answers AlreadyInUse. Claims therefore wait until all promised releases
    have been processed. Shared by all instances: one fprintd per process.
    """

    _pending_releases = 0
    _deferred_claims = []

    def __init__(self, bus, path):
        self.proxy = Gio.DBusProxy.new_sync(
            bus, Gio.DBusProxyFlags.NONE, None, BUS_NAME, path, DEVICE_IFACE, None)

    def _prop(self, name, default):
        value = self.proxy.get_cached_property(name)
        if value is not None:
            return value.unpack()
        # fprintd exits when idle and the proxy's cache goes with it; asking
        # directly starts it again.
        try:
            ret = self.proxy.get_connection().call_sync(
                BUS_NAME, self.proxy.get_object_path(), "org.freedesktop.DBus.Properties",
                "Get", GLib.Variant("(ss)", (DEVICE_IFACE, name)), GLib.VariantType("(v)"),
                Gio.DBusCallFlags.NONE, 10000, None)
        except GLib.Error:
            return default
        return ret.unpack()[0]

    @property
    def name(self):
        return self._prop("name", "Fingerprint reader")

    @property
    def num_stages(self):
        return self._prop("num-enroll-stages", -1)

    @property
    def is_swipe(self):
        return self._prop("scan-type", "press") == "swipe"

    def call(self, method, args, done):
        """Async call; done(result_tuple_or_None, FprintError_or_None)."""
        def finish(proxy, res):
            try:
                ret = proxy.call_finish(res)
            except GLib.Error as e:
                done(None, to_fprint_error(e))
                return
            done(ret.unpack() if ret is not None else (), None)

        self.proxy.call(method, args, Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION,
                        CALL_TIMEOUT_MS, None, finish)

    def claim(self, done):
        if Device._pending_releases:
            Device._deferred_claims.append(lambda: self.claim(done))
            return
        self.call("Claim", GLib.Variant("(s)", ("",)), done)

    def promise_release(self, done=None):
        """Registers a Release that will be sent later; returns the function
        that sends it (idempotent). Claims wait until it has completed."""
        Device._pending_releases += 1
        sent = False

        def send():
            nonlocal sent
            if sent:
                return
            sent = True

            def finished(r, e):
                Device._pending_releases -= 1
                if not Device._pending_releases:
                    waiting, Device._deferred_claims = Device._deferred_claims, []
                    for claim in waiting:
                        claim()
                if done:
                    done(r, e)
            self.call("Release", None, finished)
        return send

    def release(self, done=None):
        self.promise_release(done)()

    def list_fingers(self):
        try:
            ret = self.proxy.call_sync("ListEnrolledFingers", GLib.Variant("(s)", ("",)),
                                       Gio.DBusCallFlags.NONE, 10000, None)
        except GLib.Error as e:
            err = to_fprint_error(e)
            if err.name == "NoEnrolledPrints":
                return []
            raise err
        return list(ret.unpack()[0])

    def run_claimed(self, method, args, done):
        """Claim, run one method, release; done(FprintError_or_None)."""
        def after_claim(_r, err):
            if err:
                done(err)
                return
            self.call(method, args, after_op)

        def after_op(_r, err):
            self.release(lambda _r2, _e2: done(err))

        self.claim(after_claim)


def find_device():
    """Returns (Device or None, problem text or None)."""
    try:
        bus = fprint_bus()
        manager = Gio.DBusProxy.new_sync(bus, Gio.DBusProxyFlags.NONE, None, BUS_NAME,
                                         MANAGER_PATH, MANAGER_IFACE, None)
        path = manager.call_sync("GetDefaultDevice", None, Gio.DBusCallFlags.NONE,
                                 10000, None).unpack()[0]
        return Device(bus, path), None
    except GLib.Error as e:
        err = to_fprint_error(e)
        if err.name == "NoSuchDevice":
            return None, ("fprintd doesn't see any fingerprint reader. Make sure the "
                          "reader's driver is installed, then click Refresh.")
        return None, f"Could not talk to fprintd: {err}"
