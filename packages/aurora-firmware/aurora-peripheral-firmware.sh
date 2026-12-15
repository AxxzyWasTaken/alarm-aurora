#!/bin/sh
# SPDX-License-Identifier: MIT
# Never reset a running device. Repeated modprobe of a loaded module is inert.
set -eu
firmware_root=${AURORA_FIRMWARE_ROOT:-/lib/firmware}
dt=${AURORA_DT_ROOT:-/sys/firmware/devicetree/base}
modprobe_command=${AURORA_MODPROBE:-modprobe}
pci_root=${AURORA_PCI_ROOT:-/sys/bus/pci}

has_firmware() {
  [ -s "$firmware_root/vendor/$1" ] || [ -s "$firmware_root/$1" ]
}

has_any_firmware() {
  for candidate in "$@"; do
    has_firmware "$candidate" && return 0
  done
  return 1
}

# Print every device-tree node whose compatible list has the entry $1.
dt_nodes() {
  find "$dt" -name compatible -type f -exec grep -lzxF -e "$1" {} + |
    while read -r path; do echo "${path%/compatible}"; done
}

# xhci-pci requests asmedia/asm2214a-apple.bin while it probes the ASMedia
# controller behind the Mac Studio's and Mac mini's back USB-A and front USB-C
# ports; after a cold boot that chip runs its ROM until it gets the file. Its
# autoload is held back (aurora-firmware-order.conf), so load it here, once
# the firmware is reachable, and every PCI xHCI probes once. A Mac without the
# file probes the same way it would have at autoload. This comes first: under
# set -e, a failed optional load below would otherwise leave the ports unbound.
"$modprobe_command" xhci-pci

# LEGACY-BUILTIN-XHCI(2027-03-15): a kernel with xhci-pci built in probed the
# controller long before this handoff and nothing retried it. Such a kernel
# has /sys/module/xhci_pci without initstate (a loaded module has one); bind
# a controller it left without a driver once the file is reachable.
xhci_module=${AURORA_SYS_MODULE:-/sys/module}/xhci_pci
if [ -d "$xhci_module" ] && [ ! -e "$xhci_module/initstate" ] &&
    has_firmware asmedia/asm2214a-apple.bin; then
  for device in "$pci_root"/devices/*; do
    [ -e "$device/vendor" ] || continue
    [ "$(cat "$device/vendor"):$(cat "$device/device")" = 0x1b21:0x2142 ] || continue
    [ -e "$device/driver" ] && continue
    name=${device##*/}
    if echo "$name" > "$pci_root/drivers/xhci_hcd/bind" 2>/dev/null; then
      echo "Aurora: ASMedia xHCI $name probed with vendor firmware" >&2
    else
      echo "Aurora: ASMedia xHCI $name probe failed" >&2
    fi
  done
fi

# An AOP ambient light sensor whose node names a calibration file reads it
# while aop probes, and aop does not probe again. Hold aop back until the
# file is in place.
aop_ready=true
for node in $(dt_nodes apple,aop-als); do
  [ -r "$node/firmware-name" ] || continue
  calibration=$(tr -d '\000' < "$node/firmware-name")
  if ! has_firmware "$calibration"; then
    echo "Aurora: ALS calibration $calibration missing; AOP probe deferred" >&2
    aop_ready=false
  fi
done

# A MediaTek MT7932 radio (Wi-Fi and Bluetooth, the PCI function behind the
# wifi0 alias) is held back from autoload: its drivers read these files
# while probing and do not probe again.
radio_ready=false
wifi=
if [ -r "$dt/aliases/wifi0" ]; then
  wifi=$(tr -d '\000' < "$dt/aliases/wifi0")
fi
if [ -n "$wifi" ] && tr '\000' '\n' < "$dt$wifi/compatible" | grep -qxF pci14c3,7932; then
  radio_ready=true
  for name in \
    mediatek/mt7932/IZUBA_WIFI_MT7932_patch_mcu_1_2_hdr.bin \
    mediatek/mt7932/IZUBA_W7932_2.bin \
    mediatek/mt7932/ppr.bin mediatek/mt7932/oca2.bin \
    mediatek/mt7932/wcal.bin mediatek/mt7932/config-original.bin \
    mediatek/j700-mt7932-btcal.bin mediatek/j700-mt7932-bdaddr.bin \
    mediatek/mt7932/policy/world-XZ.bin; do
    if ! has_firmware "$name"; then
      echo "Aurora: required firmware is missing: $name; peripheral probe deferred" >&2
      radio_ready=false
    fi
  done
  if ! has_any_firmware \
    mediatek/mt7932/bt-b0.bin \
    mediatek/MT7932B0_OS_TypeB_0.1.44.0_241001003711.bin; then
    echo "Aurora: required firmware is missing: mediatek/mt7932/bt-b0.bin; peripheral probe deferred" >&2
    radio_ready=false
  fi
  if ! has_any_firmware \
    mediatek/mt7932/bt-b1.bin \
    mediatek/MT7932B1_OS_TypeB_2.0.177.0_260706180356.bin \
    mediatek/MT7932B1_OS_TypeB_0.1.133.0_260128190103.bin; then
    echo "Aurora: required firmware is missing: mediatek/mt7932/bt-b1.bin; peripheral probe deferred" >&2
    radio_ready=false
  fi
  if ! has_any_firmware \
    mediatek/mt7932/bt-ptb.ptx \
    mediatek/MT7932_PTB_IzubaA_0.1.0.0_20251021141303.ptx; then
    echo "Aurora: required firmware is missing: mediatek/mt7932/bt-ptb.ptx; peripheral probe deferred" >&2
    radio_ready=false
  fi
fi

# A built-in trackpad on the keyboard's DockChannel reads the file that its
# multi-touch node names in firmware-name while it probes. Without the
# property the driver sends no firmware, so there is nothing to check.
for node in $(dt_nodes apple,dockchannel-hid); do
  [ -r "$node/multi-touch/firmware-name" ] || continue
  trackpad=$(tr -d '\000' < "$node/multi-touch/firmware-name")
  if ! has_firmware "$trackpad"; then
    echo "Aurora: trackpad firmware $trackpad missing; keyboard probe continues" >&2
  fi
done
# The Neo and M2 and later MacBooks share this keyboard and trackpad driver.
# Its autoload waits for firmware, so load it on every Mac; a Mac without
# the device only loads the module.
"$modprobe_command" dockchannel-hid

if "$aop_ready"; then
  "$modprobe_command" aop
fi
if "$radio_ready"; then
  "$modprobe_command" mt7932-fullmac
  if [ "${AURORA_ADMIT_BLUETOOTH:-0}" = 1 ]; then
    "$modprobe_command" mt7932_bt_pcie
  fi
fi
# Bluetooth is deliberately admitted later by its existing gated PCI service,
# after root firmware extraction. It is not necessary to unlock the root disk.
