# SPDX-License-Identifier: GPL-3.0-or-later
# Fingerprint unlock for the HUAWEI MateBook X (2017): Goodix GXFP3288 SPI sensor.
#
#   make                 build libfprint 1.94.100 with the goodixtls driver (patches/)
#   sudo make install    install the driver for fprintd, plus the Fingerprints app
#   sudo make uninstall  undo the install (enrolled prints in /var/lib/fprint are kept)
#   make check           headless GUI tests against a mock fprintd
#   make screenshots     regenerate docs/screenshot.png (needs ImageMagick)
#   make clean           remove the build tree
#
# The patched library goes to $(LIBDIR) and only fprintd loads it (a systemd
# drop-in sets LD_LIBRARY_PATH). Fedora's libfprint package stays untouched, so
# dnf updates neither conflict with nor undo this install.

PREFIX     ?= /usr/local
LIBDIR     ?= $(PREFIX)/lib64
BINDIR     ?= $(PREFIX)/bin
DATADIR    ?= $(PREFIX)/share
SYSCONFDIR ?= /etc
DESTDIR    ?=

LIBFPRINT_TAG ?= v1.94.100
# Reuse the local checkout if there is one, so no network is needed.
LIBFPRINT_GIT ?= $(if $(wildcard libfprint/.git),$(CURDIR)/libfprint,https://gitlab.freedesktop.org/libfprint/libfprint.git)

SRC     := _build/libfprint
BUILD   := _build/libfprint-build
PATCHES := $(sort $(wildcard patches/0*.patch))
LIB     := $(BUILD)/libfprint/libfprint-2.so.2.0.0

SPI_DEV       := spi-GXFP3288:00
UDEV_RULE     := $(SYSCONFDIR)/udev/rules.d/60-goodixtls-spidev.rules
MODPROBE_CONF := $(SYSCONFDIR)/modprobe.d/goodixtls-spidev.conf
DROPIN        := $(SYSCONFDIR)/systemd/system/fprintd.service.d/goodixtls.conf
APPDIR        := $(DATADIR)/fingerprint-manager
DESKTOP       := $(DATADIR)/applications/local.FingerprintManager.desktop

.PHONY: all install install-driver install-app uninstall check screenshots clean

all: $(BUILD)/build.ninja
	ninja -C $(BUILD)

$(SRC)/.patched: $(PATCHES)
	rm -rf $(SRC)
	git -c advice.detachedHead=false clone -q $(if $(findstring ://,$(LIBFPRINT_GIT)),--depth 1) \
		--branch $(LIBFPRINT_TAG) $(LIBFPRINT_GIT) $(SRC)
	set -e; for p in $(PATCHES); do echo "  apply $$p"; git -C $(SRC) apply $(CURDIR)/$$p; done
	touch $@

$(BUILD)/build.ninja: $(SRC)/.patched
	rm -rf $(BUILD)
	meson setup $(BUILD) $(SRC) --prefix=$(PREFIX) --libdir=$(LIBDIR) \
		-Ddrivers=default -Ddoc=false -Dinstalled-tests=false -Dgtk-examples=false \
		-Dudev_rules=disabled -Dudev_hwdb=disabled

install: install-driver install-app

install-driver:
	@test -f $(LIB) || { echo "Nothing built yet: run 'make' (as your user) first."; exit 1; }
	DESTDIR="$(DESTDIR)" meson install -C $(BUILD) --no-rebuild --tags runtime --quiet
	install -Dm644 data/60-goodixtls-spidev.rules $(DESTDIR)$(UDEV_RULE)
	install -Dm644 data/goodixtls-spidev.conf $(DESTDIR)$(MODPROBE_CONF)
	install -d $(DESTDIR)$(dir $(DROPIN))
	sed 's|@LIBDIR@|$(LIBDIR)|' data/fprintd-goodixtls.conf.in > $(DESTDIR)$(DROPIN)
	chmod 644 $(DESTDIR)$(DROPIN)
ifeq ($(DESTDIR),)
	systemctl daemon-reload
	udevadm control --reload
	@if [ -e /sys/bus/spi/devices/$(SPI_DEV) ]; then \
		udevadm trigger --action=add /sys/bus/spi/devices/$(SPI_DEV); udevadm settle; \
		ls /sys/bus/spi/devices/$(SPI_DEV)/spidev/ >/dev/null 2>&1 \
			&& echo "sensor bound to spidev" || echo "WARNING: sensor not bound to spidev"; \
	else echo "WARNING: $(SPI_DEV) not present"; fi
	systemctl stop fprintd.service  # next start (on demand) loads the new library
endif

install-app:
	install -Dm644 fprint-gui/fprint_dbus.py $(DESTDIR)$(APPDIR)/fprint_dbus.py
	install -Dm755 fprint-gui/fingerprint_manager.py $(DESTDIR)$(APPDIR)/fingerprint_manager.py
	install -d $(DESTDIR)$(BINDIR)
	ln -sf $(APPDIR)/fingerprint_manager.py $(DESTDIR)$(BINDIR)/fingerprint-manager
	install -d $(DESTDIR)$(dir $(DESKTOP))
	sed 's|@BINDIR@|$(BINDIR)|' fprint-gui/local.FingerprintManager.desktop.in > $(DESTDIR)$(DESKTOP)
	chmod 644 $(DESTDIR)$(DESKTOP)
ifeq ($(DESTDIR),)
	-update-desktop-database -q $(DATADIR)/applications
endif

uninstall:
	rm -f $(DESTDIR)$(LIBDIR)/libfprint-2.so.2 $(DESTDIR)$(LIBDIR)/libfprint-2.so.2.0.0
	rm -f $(DESTDIR)$(UDEV_RULE) $(DESTDIR)$(MODPROBE_CONF) $(DESTDIR)$(DROPIN)
	-rmdir $(DESTDIR)$(dir $(DROPIN)) 2>/dev/null
	rm -rf $(DESTDIR)$(APPDIR)
	rm -f $(DESTDIR)$(BINDIR)/fingerprint-manager $(DESTDIR)$(DESKTOP)
ifeq ($(DESTDIR),)
	systemctl daemon-reload
	-systemctl stop fprintd.service
	udevadm control --reload
	@if [ -e /sys/bus/spi/drivers/spidev/$(SPI_DEV) ]; then \
		echo $(SPI_DEV) > /sys/bus/spi/drivers/spidev/unbind; fi
	@if [ -e /sys/bus/spi/devices/$(SPI_DEV)/driver_override ]; then \
		echo > /sys/bus/spi/devices/$(SPI_DEV)/driver_override; fi
	-update-desktop-database -q $(DATADIR)/applications
endif

check:
	bash fprint-gui/tests/run.sh

screenshots:
	bash fprint-gui/tests/run.sh $(CURDIR)/_build/shots docs
	mkdir -p docs
	magick _build/shots/main.png \( -size 32x1 xc:none \) _build/shots/enroll.png \
		-background none +append -strip -define png:exclude-chunks=date,time docs/screenshot.png

clean:
	rm -rf _build
