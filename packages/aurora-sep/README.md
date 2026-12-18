# Aurora SEP integration

The shared kernel builds SEP as a module. The root filesystem supplies the
identity state, boot-container device link and per-device calibration, so an
early built-in probe cannot initialize the driver reliably.

The boot timer starts the loader after local filesystems are available, without
holding up the desktop. fprintd also joins initialization when requested. The
modprobe alias blacklist only defers automatic probing: the service explicitly
loads SEP on every supported boot. The loader skips an older running
kernel with SEP built in, and starts normally after reboot into the module-based
kernel. The package conflicts with an older `linux-aurora`, so it holds the packaged
kernel to one with the module-based driver and still installs beside a kernel
from outside pacman; the units then run only where `apple_sep` is a loadable
module.

## Touch ID calibration: aurora-touchid-setup

The sensor's driver loads per-device factory data that no package can ship:
the calibration and, on sensors with a nonce session (MacBook Neo, M4 Pro),
the sensor's signed root key. The fingerprint node's `firmware-name` list in
the device tree names both, in that order; the driver falls back to
`apple/mesa_calibration.bin` and `apple/msrk-j700.bin`.

`aurora-touchid-setup` builds these files from this Mac's own data, read-only:

- Where the factory cache holds an FSC2 calibration (J700, J713, J616s), each
  file is rebuilt from the factory records on the Hardware volume of the iBoot
  System Container, sealed for this Mac. The seal must name the running Mac's
  chip, ECID and serial number and cover the record. This needs no macOS.
- Elsewhere (M1, M2) the container holds a comb record, which is installed as
  carved.

No calibration data is distributed or reused across machines. The enclave
alone verifies the signatures; the tool checks provenance and structure.

It runs in three cases, and never as routine boot work:

1. **A file is missing.** `aurora-touchid-setup.service` runs once at boot,
   before Touch ID starts. Its condition only checks that the files it
   installed or checked before still exist, so a boot with Touch ID in place
   skips it. It also runs on the first boot after installation, to record
   what is there.
2. **The enclave refused an installed file.** When the sensor does not
   attach, `aurora-sep-ready` looks in this boot's kernel log for a refused
   `LOAD_CALIBRATION` or `SENSOR_ROOT_KEY`, or a missing file. It then starts
   the service, which replaces the file. The driver loads it again at its own
   retry about 10 s later, or at the next enrolment or verify. There is at
   most one automatic rebuild per boot, and a second refusal is only logged.
3. **The owner runs it.** `sudo aurora-touchid-setup --check` reports what it
   would do and writes nothing. `sudo aurora-touchid-setup` sets up what is
   missing. `sudo aurora-touchid-setup --force-rebuild` rebuilds and replaces
   what differs. Add `--json` for a machine-readable result.

A file the tool did not install is never replaced, unless the enclave refused
it this boot or `--force-rebuild` asks for it. Every replacement keeps the old
bytes in `/var/lib/aurora-sep/rollback`. The new file is written atomically
with mode 0600 and read back. The last result is in
`/var/lib/aurora-sep/touchid-setup.json`, with one JSON line per run in
`touchid-setup.log`. Models without a fingerprint reader record that once and
are not checked again; SEP trusted keys start either way. After the files are
in place, enrol with `fprintd-enroll -f right-index-finger USER` (the last word
is the user name) or the desktop's fingerprint settings.

The factory-record reader and the sealed-record rebuild are Erik Bourget's
work. Read XART-SAFETY.md for persistent identity ownership constraints and
OS-IDENTITY.md for running Linux beside macOS.

## Readiness

On a Mac with a reader, `aurora-sep-ready.service` opens `/dev/sep-bio` before
fprintd starts, which restores the enrolled fingerprints. It reports Touch ID
ready only when the driver says the sensor attached, the fingerprints were
restored and a match can save its state past the xART guard. When matching is
blocked it logs the reason and the documented `xart_guard=0` opt-out and fails
the unit; when that cannot be told yet it logs "matching UNVERIFIED".

The Aurora libfprint build keeps the full upstream driver set and adds the SEP
biometric interface. Module reload cannot repeat the secure enclave handoff;
driver updates take effect after a full reboot.

## Starting Touch ID over: aurora-xart

`aurora-xart status` shows what the SEP driver reports and explains a stuck
keybag in plain words; `aurora-xart list` shows Linux's xART records and state
files. When the keybag is stuck or no longer loads, for example on an M1 Mac
whose Touch ID setup began on a kernel that guarded it and never finished
("identity keybag state is ambiguous: EEXIST" at every boot), start Touch ID
over:

    sudo aurora-xart reset-touchid

It refuses when the driver reports xART writes disabled this boot, when the
driver is not running and when the keybag works, asks you to type RESET, and
moves the Touch ID state and every user's prints for the Apple sensor into
`/var/lib/aurora-sep-touchid-reset-<time>/`. It keeps the xART guard's files
and the calibration. Reboot, then enrol every finger again; kernel trusted keys
sealed before the reset can no longer be unsealed.

## Where Touch ID is used

Enrol a finger in GNOME Settings > Users or in KDE System Settings > Users
(or with `fprintd-enroll`). Touch ID is then offered here:

| Where | Accepts |
|---|---|
| Lock screen | a fingerprint or the password |
| `sudo`, polkit authentication dialogs | a fingerprint or the password |
| Login screen (GDM, Plasma Login) | the password |
| Text console login, `su`, ssh | the password |

The lock screens use GDM's `gdm-fingerprint` and Plasma's `kde-fingerprint`
stacks as their packages ship them. The login screen asks for the password
because a session started with a fingerprint cannot unlock the keyring or
KWallet. GNOME can offer fingerprint there as well:
`sudo systemctl enable aurora-sep-greeter-fingerprint.service` does it from
the next boot (it needs `gresource` from glib2-devel).

For `sudo` and polkit, a pacman hook runs `/usr/libexec/aurora/touchid-pam`,
which puts `-auth sufficient pam_fprintd.so` in front of their own auth
lines: a fingerprint that is refused or not given falls through to the
password. `/etc/pam.d/sudo` belongs to the sudo package, so the line is
added to it once, and pacman keeps it across sudo updates (a changed
upstream file arrives as `sudo.pacnew`). polkit ships its stack in
`/usr/lib/pam.d`, so `/etc/pam.d/polkit-1` is written from it with the line
added, and rewritten when polkit's changes. A line you remove, or a file you
edit or delete, is left as you made it. `system-auth`, `system-login`,
`login`, `su` and `sshd` are not touched.

## Power button

The Touch ID sensor is the power button. The logind default from
`/usr/lib/systemd/logind.conf.d/05-aurora-sep.conf` makes a short press suspend
and a 5 s press power off, where logind handles the button. The early filename
lets later distribution or administrator policy take precedence: logind sorts
the drop-ins of `/etc` and `/usr/lib` together by filename, and the last setting
wins. Omarchy's `10-ignore-power-button.conf` can therefore keep
`HandlePowerKey=ignore` for its compositor's power menu. GNOME sessions
handle the button themselves (power-button-action, suspend by default). In
Plasma sessions PowerDevil handles it, and `/etc/xdg/powerdevilrc` makes a
short press suspend; holding the button for a second opens the logout screen.
To change logind's choice, add a file of the same name, or one that sorts
after it, to `/etc/systemd/logind.conf.d/`; a same-name file replaces the vendor
file entirely. In Plasma, change it per user in
System Settings > Power Management.

This is the ALARM packaging follow-up to
[linux#1877](https://github.com/aurora-silicon/linux/issues/1877) and the existing
[linux#2254](https://github.com/aurora-silicon/linux/pull/2254).

## OS identity for aura Stage 2: aurora-sep-identity-mirror

aura Stage 2 can attach to the enclave before Linux starts, and it then
answers the enclave's request for the OS identity itself (OS-IDENTITY.md).
It cannot see kernel parameters. On an install that sets
`apple_sep.os_uuid_hi`/`_lo` (on the command line or in modprobe.d), it would
give the enclave `/chosen/apfs-preboot-uuid` instead, and the enclave would
refuse the enrolled fingerprints.

`aurora-sep-identity-mirror.service` runs after `aurora-sep.service` and
follows the driver's `diag/os_identity`:

- `explicit`: it writes the parameters' identity to `aurora/sep-os-identity`
  on the system ESP (the partition `/chosen` names, mounted at `/boot/efi` or
  `/boot`). Stage 2 serves that identity.
- `chosen` or `unavailable`: it removes that file, if there is one.
- Anything else: it does nothing. That covers no SEP, an undecided attach, and
  parameters set to more than one value.

The file holds the same value as the parameters, so the lane does not
change. The helper never adds, removes or changes the parameters, and it never
prints the identity.

## SELinux

Arch Linux ARM does not ship SELinux, so this package carries no policy
module. The Fedora package's `aurora-sep-selinux` labels `/dev/sep-bio` and
lets fprintd read the lid switch; here the fprintd drop-ins from this package
and `libfprint-aurora` are all the access control there is.

## Kernel interface compatibility

The sensor gate accepts SEP interface v4 and v5 with a physical reader;
unknown interface versions and absent readers remain disabled. Both versions
use the same readiness diagnostics. libfprint uses the legacy enrolment request
on v4, and the account-bound request and persistence checks on v5. A failed
v5 enrolment never retries the v4 request. Install the companion patched
fprintd to retain host records when deleting from the device fails.
Keep the existing SEP OS identity and persistent state across this update.

See the [controller-approved v4/v5 qualification plan](https://github.com/aurora-silicon/aurora-sep-userspace/blob/2799b51243708d0a551b67d902472319f132c417/docs/sep-v5-test-plan.md) before removing the kernel hold.

## Suspend policy

The common SEP integration also supplies the suspend policy, whether or not a
fingerprint reader is present or SEP initialization succeeds. A suspend requests
only `mem`; a refused request fails visibly instead of trying `standby` or
`freeze`. Empty `MemorySleepMode=` preserves the kernel-selected mode, including
`mem_sleep_default=s2idle` and a runtime selection in `/sys/power/mem_sleep`.
No mode is forced to `deep` and no loader is started or retried by a sleep.
The three suspend units retain only `After=aurora-sep.service`: they wait for
an already queued load, including its existing timeout, without requiring success.

This policy does not add a deep-sleep provider. The consolidated Linux sleep
provider currently matches T8140 only; M5 experimental sleep is separate.
Production delivery still requires a qualified kernel and matching released
Stage 2. Merely installing this configuration does not establish hardware support
or successful refusal recovery.

The vendor file is `/usr/lib/systemd/sleep.conf.d/20-aurora-suspend.conf`.
For an explicit service-level s2idle choice on systemd >=256, create
`/etc/systemd/sleep.conf.d/90-local-suspend.conf` containing:

```ini
[Sleep]
MemorySleepMode=s2idle
```

Remove that local override to return to kernel mode selection. An `/etc` file
with the vendor file's name can also replace it. On systemd <256,
`MemorySleepMode` is unknown and ignored; `SuspendState=mem` still prevents the
state-list retry. Use the kernel command line or runtime selection for explicit
s2idle on those older versions. Current distro systemd versions support both keys.
