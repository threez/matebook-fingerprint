# Fingerprint unlock for the HUAWEI MateBook X (2017)

The MateBook X (2017) has a Goodix SPI fingerprint sensor (ACPI ID `GXFP3288`)
that no released libfprint supports. This repository gets it working with
fprintd, so you can unlock the lock screen, log in and use `sudo` with your
finger. It also includes **Fingerprints**, a small libadwaita app for enrolling,
testing and deleting fingerprints.

![The Fingerprints app: fingers of both hands, and an enrollment in progress](docs/screenshot.png)

It builds on the community `goodixtls` driver for the MateBook X Pro's sensor,
adding support for the MateBook X's sensor and its older firmware. It also adds
identification, so any enrolled finger unlocks, not just the first one.

> [!WARNING]
> This is an experimental, reverse-engineered driver, not part of libfprint.
> It has been tested on one machine: MateBook X (2017), Fedora 44, XFCE, sensor
> firmware `GF3288_ST411SEC_APP_10021`. Enrollment through fprintd works;
> identification (patch 0008) is new and still being tested.

## What gets installed

`make install` leaves your distribution's libfprint package alone:

| What | Where |
| --- | --- |
| libfprint 1.94.100 with all default drivers plus `goodixtls` | `/usr/local/lib64` |
| systemd drop-in: makes **only fprintd** load that library, pins the sensor's GPIO lines and lets fprintd open `/dev/gpiochip0` | `/etc/systemd/system/fprintd.service.d/goodixtls.conf` |
| udev rule: binds the sensor to `spidev` | `/etc/udev/rules.d/60-goodixtls-spidev.rules` |
| `spidev` buffer size for whole sensor frames | `/etc/modprobe.d/goodixtls-spidev.conf` |
| the Fingerprints app | `/usr/local/bin/fingerprint-manager`, `/usr/local/share/…` |

Package updates neither conflict with this nor undo it. Should a future fprintd
update need a newer libfprint than 1.94.100, fprintd won't start until the
patches are rebased. `sudo make uninstall` returns to the stock setup.

## Install (Fedora)

```sh
sudo dnf builddep libfprint
sudo dnf install git openssl-devel fprintd fprintd-pam python3-gobject gtk4 libadwaita

make                   # as your user: clones libfprint, applies patches/, builds
sudo make install
```

`make install` should print `sensor bound to spidev`. Then:

1. Turn on fingerprint authentication, if it isn't on already:
   `sudo authselect enable-feature with-fingerprint`. This covers the lock
   screen, the display manager, `sudo` and `su`.
2. Open **Fingerprints** from the menu, or run `fingerprint-manager`. Enroll a
   finger, then use **Test**. Enrolling asks for your password once and takes
   16 touches: the first one is fprintd checking that the finger isn't
   enrolled already.
3. **Test Any Finger** does what the lock screen does. Then lock the screen
   and touch the sensor with any enrolled finger.

To undo everything: `sudo make uninstall`. Enrolled prints in
`/var/lib/fprint` are kept.

On other distributions the steps are the same, but the package names differ,
and `LIBDIR` may need to be `/usr/local/lib` (`make LIBDIR=…`). Enabling
pam_fprintd differs too.

## Troubleshooting

- **Logs:** `journalctl -u fprintd -b` shows warnings and errors. For the
  driver's details (GPIO lines, firmware, the match score of every touch), turn
  on its debug output with `sudo systemctl edit fprintd`:

  ```ini
  [Service]
  Environment=G_MESSAGES_DEBUG=libfprint-goodixtls
  ```

  Then run `sudo systemctl restart fprintd`. A score of 12 or more is a match.
  Debug output logs status codes and scores, never key material.
- **The sensor stops answering:** its microcontroller can get stuck, and a
  reboot does not reset it. Shut down, unplug the charger, wait two minutes,
  then power on.
- **The lock screen asks for one particular finger:** the installed driver
  lacks identification (patch 0008), and fprintd then checks only the first
  enrolled finger. Re-run `sudo make install`.
- **Fingerprint login at the display manager** does not unlock password-based
  keyrings (GNOME Keyring, KWallet). Log in with your password if you need
  them unlocked.

## Other hardware

- **MateBook X Pro (`GXFP5187`):** use
  [andmarios/libfprint-gxfp5187](https://github.com/andmarios/libfprint-gxfp5187)
  instead. Patch 0007 switches the driver to the `GXFP3288` ID.
- **A `GXFP3288` in another laptop:** the drop-in pins the MateBook X's reset
  and IRQ lines (`GOODIXTLS_RESET_LINE=58 GOODIXTLS_IRQ_LINE=23`). Don't use
  them on other hardware. Delete that line, and the driver reads the lines
  from ACPI (`_CRS` of the sensor) or refuses to start.
  `GOODIXTLS_GPIO_DRYRUN=1` logs the lines it would use and stops before
  touching any GPIO.
- **Other firmware versions:** the driver logs the firmware name. Unknown
  versions fall back to the 11033 key layout and say so in the log.

## The Fingerprints app

[`fprint-gui/`](fprint-gui/) works with any reader fprintd supports, not just
this one. It talks to fprintd over D-Bus, so prints land where pam_fprintd
looks for them. It needs Python 3, PyGObject, GTK 4 and libadwaita ≥ 1.6. It
follows a dark GTK theme on desktops like XFCE that don't set libadwaita's
color scheme. To try it without installing:

```sh
python3 fprint-gui/fingerprint_manager.py
```

`make check` runs the app headless against a mock fprintd: claim and release
races, enroll, verify, delete and a busy reader. It needs `gtk4-broadwayd`
(gtk4) and `dbus-run-session` (dbus-daemon). `make screenshots` regenerates
the image above (needs ImageMagick).

## Layout

| Path | Contents |
| --- | --- |
| `patches/0001`–`0006` | the `goodixtls` driver on top of libfprint v1.94.100, from [andmarios/libfprint-gxfp5187](https://github.com/andmarios/libfprint-gxfp5187) |
| `patches/0007` | this repository: `GXFP3288` ID, firmware 10021, explicit GPIO lines (no MateBook X Pro fallback), GPIO dry run |
| `patches/0008` | this repository: identification, so any enrolled finger unlocks |
| `data/` | udev rule, modprobe option, fprintd drop-in |
| `fprint-gui/` | the Fingerprints app and its tests |

## Credits

- [Benjamin Allègre (Sigfrodr)](https://github.com/Sigfrodr/libfprint-goodixtls)
  reverse-engineered the sensor protocol and wrote the `goodixtls` driver.
- [Marios Andreopoulos (andmarios)](https://github.com/andmarios/libfprint-gxfp5187)
  turned it into the patch series 0001–0006. The udev rule is adapted from
  that repository.
- [libfprint and fprintd](https://fprint.freedesktop.org/).

## License

- `patches/`: LGPL-2.1-or-later, like libfprint and the `goodixtls` driver
  (see [`patches/LICENSE`](patches/LICENSE)).
- Everything else: GPL-3.0-or-later (see [`LICENSE`](LICENSE)).

Not affiliated with HUAWEI or Goodix. Product names are trademarks of their
owners.
