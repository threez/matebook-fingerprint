#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal fprintd stand-in on the SESSION bus, for testing the GUI.

Behaviour (env):
  MOCK_NO_DEVICE=1         GetDefaultDevice fails with NoSuchDevice
  MOCK_ENROLLED=a,b        initially enrolled fingers
  MOCK_NAME=...            device name
  MOCK_IDENTIFY=1          reader can identify: verifying "any" stays "any"
  MOCK_STAGES=15           enroll stages
  MOCK_STAGE_MS=80         delay between simulated touches
  MOCK_VERIFY_MS=350       verify: retry hint after this, result after twice this
  MOCK_BUSY_CLAIM=N        the N-th Claim fails with AlreadyInUse
Verify results alternate: match, no-match, match, ...
Every call is logged to stderr as "CALL <method> <args>" for assertions.
"""
import os
import sys

from gi.repository import Gio, GLib

BUS_NAME = "net.reactivated.Fprint"
MGR_PATH = "/net/reactivated/Fprint/Manager"
DEV_PATH = "/net/reactivated/Fprint/Device/0"
ERR = "net.reactivated.Fprint.Error."

XML = """
<node>
 <interface name="net.reactivated.Fprint.Manager">
  <method name="GetDevices"><arg type="ao" direction="out"/></method>
  <method name="GetDefaultDevice"><arg type="o" direction="out"/></method>
 </interface>
 <interface name="net.reactivated.Fprint.Device">
  <method name="Claim"><arg type="s" direction="in"/></method>
  <method name="Release"/>
  <method name="ListEnrolledFingers"><arg type="s" direction="in"/><arg type="as" direction="out"/></method>
  <method name="DeleteEnrolledFinger"><arg type="s" direction="in"/></method>
  <method name="DeleteEnrolledFingers2"/>
  <method name="EnrollStart"><arg type="s" direction="in"/></method>
  <method name="EnrollStop"/>
  <method name="VerifyStart"><arg type="s" direction="in"/></method>
  <method name="VerifyStop"/>
  <signal name="EnrollStatus"><arg type="s"/><arg type="b"/></signal>
  <signal name="VerifyStatus"><arg type="s"/><arg type="b"/></signal>
  <signal name="VerifyFingerSelected"><arg type="s"/></signal>
  <property name="name" type="s" access="read"/>
  <property name="num-enroll-stages" type="i" access="read"/>
  <property name="scan-type" type="s" access="read"/>
  <property name="finger-present" type="b" access="read"/>
  <property name="finger-needed" type="b" access="read"/>
 </interface>
</node>
"""

NODE = Gio.DBusNodeInfo.new_for_xml(XML)
STAGES = int(os.environ.get("MOCK_STAGES", "15"))
STAGE_MS = int(os.environ.get("MOCK_STAGE_MS", "80"))
VERIFY_MS = int(os.environ.get("MOCK_VERIFY_MS", "350"))
BUSY_CLAIM = int(os.environ.get("MOCK_BUSY_CLAIM", "0"))
NO_DEVICE = os.environ.get("MOCK_NO_DEVICE") == "1"
IDENTIFY = os.environ.get("MOCK_IDENTIFY") == "1"


class State:
    enrolled = [f for f in os.environ.get("MOCK_ENROLLED", "").split(",") if f]
    claimed_by = None
    action = None        # None, "enroll", "verify"
    action_done = False  # action finished but Stop not called yet
    timers = []
    claims = 0
    verifies = 0


S = State()
conn = None


def log(*a):
    print("CALL", *a, file=sys.stderr, flush=True)


def emit(name, sig, *values):
    conn.emit_signal(None, DEV_PATH, "net.reactivated.Fprint.Device", name,
                     GLib.Variant(sig, values))


def later(ms, fn):
    def run():
        S.timers.remove(tid)
        fn()
        return False
    tid = GLib.timeout_add(ms, run)
    S.timers.append(tid)


def cancel_timers():
    for t in S.timers:
        GLib.source_remove(t)
    S.timers.clear()


def run_enroll(finger):
    steps = []
    for i in range(1, STAGES + 1):
        if i == 3:
            steps.append(("enroll-retry-scan", False))
        steps.append(("enroll-stage-passed", False))
    steps[-1] = ("enroll-completed", True)

    def step(k):
        result, done = steps[k]
        if done:
            if finger not in S.enrolled:
                S.enrolled.append(finger)
            S.action_done = True
        emit("EnrollStatus", "(sb)", result, done)
        if not done:
            later(STAGE_MS, lambda: step(k + 1))
    later(STAGE_MS, lambda: step(0))


def run_verify():
    S.verifies += 1
    result = "verify-match" if S.verifies % 2 == 1 else "verify-no-match"
    later(VERIFY_MS, lambda: emit("VerifyStatus", "(sb)", "verify-retry-scan", False))

    def finish():
        S.action_done = True
        emit("VerifyStatus", "(sb)", result, True)
    later(2 * VERIFY_MS, finish)


def on_device_call(c, sender, path, iface, method, params, inv):
    args = params.unpack()
    log(method, *args)

    def err(name, msg=""):
        print("ERROR", method, name, file=sys.stderr, flush=True)
        inv.return_dbus_error(ERR + name, msg or name)

    def ok(sig=None, *values):
        inv.return_value(GLib.Variant(sig, values) if sig else None)

    if method == "ListEnrolledFingers":
        if not S.enrolled:
            return err("NoEnrolledPrints", "No fingerprints enrolled")
        return ok("(as)", list(S.enrolled))
    if method == "Claim":
        S.claims += 1
        if S.claims == BUSY_CLAIM or S.claimed_by is not None:
            return err("AlreadyInUse", "Device was already claimed")
        S.claimed_by = sender
        return ok()
    if S.claimed_by != sender:
        return err("ClaimDevice", "Device was not claimed before use")
    if method == "Release":
        if S.action is not None:
            return err("AlreadyInUse", "Release with action in progress")
        S.claimed_by = None
        return ok()
    if method in ("EnrollStop", "VerifyStop"):
        want = "enroll" if method == "EnrollStop" else "verify"
        if S.action != want:
            return err("NoActionInProgress", "No action in progress")
        cancel_timers()
        S.action, S.action_done = None, False
        return ok()
    if S.action is not None:
        return err("AlreadyInUse", f"{S.action} in progress")
    if method == "DeleteEnrolledFinger":
        if args[0] not in S.enrolled:
            return err("NoEnrolledPrints", "Finger not enrolled")
        S.enrolled.remove(args[0])
        return ok()
    if method == "DeleteEnrolledFingers2":
        S.enrolled.clear()
        return ok()
    if method == "EnrollStart":
        if args[0] in S.enrolled:
            return err("FingerAlreadyEnrolled", "Finger already enrolled")
        S.action = "enroll"
        ok()
        run_enroll(args[0])
        return None
    if method == "VerifyStart":
        if not S.enrolled:
            return err("NoEnrolledPrints", "No fingerprints enrolled")
        S.action = "verify"
        finger = args[0]
        if finger == "any" and not IDENTIFY:
            finger = S.enrolled[0]  # fprintd falls back to the first print
        # Like fprintd: the selection signal goes out before the reply.
        emit("VerifyFingerSelected", "(s)", finger)
        ok()
        run_verify()
        return None
    return err("Internal", "unknown method")


def on_device_prop(c, sender, path, iface, prop):
    return {
        "name": GLib.Variant("s", os.environ.get("MOCK_NAME", "Mock Goodix Reader")),
        "num-enroll-stages": GLib.Variant("i", STAGES),
        "scan-type": GLib.Variant("s", "press"),
        "finger-present": GLib.Variant("b", False),
        "finger-needed": GLib.Variant("b", False),
    }[prop]


def on_manager_call(c, sender, path, iface, method, params, inv):
    log(method)
    if NO_DEVICE:
        inv.return_dbus_error(ERR + "NoSuchDevice", "No devices available")
    elif method == "GetDefaultDevice":
        inv.return_value(GLib.Variant("(o)", (DEV_PATH,)))
    else:
        inv.return_value(GLib.Variant("(ao)", ([DEV_PATH],)))


def on_bus(c, _name):
    global conn
    conn = c
    c.register_object(MGR_PATH, NODE.lookup_interface("net.reactivated.Fprint.Manager"),
                      on_manager_call, None, None)
    c.register_object(DEV_PATH, NODE.lookup_interface("net.reactivated.Fprint.Device"),
                      on_device_call, on_device_prop, None)


def on_name(_c, _name):
    print("READY", file=sys.stderr, flush=True)


Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.NONE,
                 on_bus, on_name, lambda *_: sys.exit("name lost"))
GLib.MainLoop().run()
