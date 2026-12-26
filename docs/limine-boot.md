# Limine as the boot menu

Org decision: Limine on every Mac. `aurora-boot` ships the move from GRUB to Limine as an opt-in command,
`aurora-limine-migrate`, for one release. Automatic migration follows once the packaged scripts have passed
rows on more Macs. GRUB stays installed and its `grub.cfg` current throughout, and stays reachable from
Limine's menu.

Only the `limine` package from Arch's repositories is needed (never pinned). No limine-mkinitcpio-hook, no
limine-entry-tool: alarm-aurora's mkinitcpio and kernel packages are unchanged. UKIs only where a CTXR exec
window needs them (below), built by `aurora-limine-update` itself from the same kernel copies.

## Layout

Limine reads only FAT, so the kernels it boots are copies on the ESP:

```
ESP/limine.conf                              the menu, written by aurora-limine-update
ESP/Aurora/limine/<pkgbase>/Image            copy of /boot/vmlinuz-<pkgbase>
ESP/Aurora/limine/<pkgbase>/initramfs.img    copy of /boot/initramfs-<pkgbase>.img
ESP/Aurora/limine/<pkgbase>/linux.efi        the two as a UKI, on a Mac with a CTXR exec window only
ESP/Aurora/limine/@previous/                 the previous kernel (below)
ESP/Aurora/limine/state                      pending, switched, or native (absent: not moved)
ESP/EFI/limine/BOOTAA64.EFI                  Limine while the move is pending
ESP/EFI/BOOT/BOOTAA64.EFI                    U-Boot's loader slot: GRUB, then Limine once switched
ESP/EFI/grub/grubaa64.efi                    GRUB once switched, chainloaded from Limine's menu
```

One default boot format per installed kernel (`/usr/lib/modules/*/pkgbase` with its `/boot` files), `linux-aurora` first and
the default. A raw kernel entry is `protocol: linux` with `path` and `module_path` on `boot():`, and **no `dtb_path`**:
the kernel takes the devicetree Aura and U-Boot hand over, with its runtime fixups. A DTB loaded from a file
lacks them (J413: black screen). The last entry, `GRUB (previous boot menu)`, is `protocol: efi`.

### Macs with a CTXR exec window

A monitor-free aura (`/usr/share/aura/monitor-free`) gives M3 and later Macs a CTXR exec window
(`/chosen/aurora,ctxr-exec-window`), the chips `bootchain.py`'s `ctxr_board()` names. The kernel's code must run
from that window; a kernel loaded outside it keeps its secondary CPUs offline (`ctxr-execmem: kernel image
[...] does not fit window`), and on one CPU cpufreq, `macsmc-hwmon` and the GPU driver do not load. U-Boot
places the kernel in the window only for a kernel it loads through `LoadImage` (GRUB) or one a UKI's stub
allocates. Limine's `protocol: linux` loads the kernel itself, outside the window (J704: kernel at
0x10314400000, window at 0x10007400000).

On such a Mac each kernel is also a UKI, `Aurora/limine/<pkgbase>/linux.efi`: systemd's stub
(`linuxaa64.efi.stub`) with `.osrel`, `.uname`, `.cmdline` (the line above), `.linux` and `.initrd` added by
`objcopy` as mkinitcpio does without ukify, and no `.dtb`, so the kernel still takes the handed-over devicetree.
Its `<name> (<pkgbase>, UKI)` entries, `protocol: efi`, come first. The first is the default.
Generic images and migrations keep the raw entries and copies too. Without a devicetree to read, an image
builder assumes a monitor-free aura may need UKIs. On an installed system a refresh with a live
`/chosen/aurora,ctxr-exec-window` property keeps just the UKIs for the kernels. The saved GRUB entry
stays available on migrated installations. Without UKI support the updater retains the raw entries and
removes any old `linux.efi` after publishing the menu.

A live UKI-only refresh checks the kernel package's modules directory as well as its boot files.
If an installed kernel has a missing or empty kernel image or initramfs, the updater stops before
changing the menu or any existing UKI. This protects fallback entries during a partial rebuild.

If a replacement UKI cannot be staged alongside its predecessor, the updater first checks that its
existing menu already points to a nonempty UKI for every remaining kernel. It publishes and flushes the
shorter menu before removing redundant copies and files for uninstalled kernels. It measures free space
again before staging anything. If there is still too little room the update fails and the previous UKIs
remain. Check that the booted kernel and installed modules match before relying on that installation.

The command line comes from the inputs grub-mkconfig reads (`aurora-limine-cmdline`, the same logic as
omarchy-aurora's `limine-cmdline`): `root=UUID=` and the subvolume from fstab's `/` row, `rw`, one `rootflags=`,
then `GRUB_CMDLINE_LINUX` and `GRUB_CMDLINE_LINUX_DEFAULT` after `/etc/default/grub` and every
`/etc/default/grub.d/*.cfg` (aurora-boot's console and MTE drop-ins, aurora-userpages' `user4k=on`), without
repeats. `GRUB_TIMEOUT` becomes Limine's `timeout`, and `GRUB_TIMEOUT_STYLE=hidden` becomes `quiet: yes`
(the menu shows on a key press during the timeout). If the root filesystem cannot be told, the menu is left
as it was.

## The move

> **Not working with current U-Boot ([#866](https://github.com/aurora-silicon/alarm-aurora/issues/866)).** Since U-Boot
> e03891d1 (aurora-silicon/u-boot#145, #146) U-Boot boots only `EFI/BOOT/BOOTAA64.EFI` from its own EFI partition
> and no longer runs the boot manager entries in `ubootefi.var`, so the one-shot that step 1 sets never runs. The
> move fails safe: the next boot is GRUB, `--confirm` keeps GRUB and clears the one-shot. Stay on GRUB until #866
> is fixed. The steps below describe the design.

`aurora-limine-migrate` (run as root):

1. **Stage** (no argument). Puts Limine at `EFI/limine/BOOTAA64.EFI`, copies the kernels, writes
   `limine.conf` (its GRUB entry chainloads `EFI/BOOT/BOOTAA64.EFI`, still GRUB), and sets U-Boot's own
   one-shot in its variable store `ESP/ubootefi.var`: `Boot<NNNN>` = short-form `File(\EFI\limine\BOOTAA64.EFI)`
   at the first unused number, and `BootNext=<NNNN>`. It enables `aurora-limine-confirm.service`.
   U-Boot's boot manager deletes `BootNext` before it loads that option, loads the file from the first
   filesystem that has it, and falls back to `BootOrder` (GRUB) if the load fails. Nothing else changes:
   any later boot is GRUB until the move is confirmed.
2. **Confirm** (`--confirm`, run by the unit after `multi-user.target` on the next boot). If that boot came
   through Limine (`LoaderEntrySelected`, vendor GUID `4a67b082-0a4c-41cf-b6c7-440b29bb8c4f`, is in
   `/sys/firmware/efi/efivars`): GRUB is copied to `EFI/grub/grubaa64.efi`, the menu's GRUB entry is pointed at
   it, and Limine is staged beside `EFI/BOOT/BOOTAA64.EFI` and renamed over it. If not, GRUB stays the
   loader; the move can be staged again or backed out. Either way `Boot<NNNN>` is removed and the unit
   disabled.
3. **Undo** (`--undo`). Puts the saved GRUB back in `EFI/BOOT/BOOTAA64.EFI` (stage and rename), removes any
   pending one-shot, and takes `limine.conf`, `Aurora/limine` and `EFI/limine` off the ESP.

`--status` prints `none`, `pending` or `switched`. Staging refuses an ESP that is not mounted, has no
`ubootefi.var`, or already holds a `limine.conf` it did not write (`ESP/limine.conf`, or one beside a Limine
binary, which Limine reads first).

Every file on the ESP is written beside its target, flushed and renamed. After writing, the ESP is synced,
unmounted, checked with `fsck.vfat -a` and mounted again: the vfat driver sets the FAT dirty bit while the
ESP is mounted read-write.

## Keeping it current

`99-aurora-limine.hook` runs `aurora-limine-update` after every `limine` install or upgrade and after any
change to kernels, initramfs inputs (`usr/lib/initcpio`, firmware, modprobe.d, mkinitcpio config) or GRUB's
drop-ins. It is named to run after `90-mkinitcpio-install` and the `95-*` hooks that rebuild the initramfs.
It refreshes Limine's binary where it lives, the changed kernel copies (after checking the ESP has room), and
`limine.conf`, and removes copies of kernels that are gone. On an install that has not run the migration it
does nothing.

To check the result without writing anything, run `sudo aurora-limine-check` after the first boot and after
updates. It reads `limine.conf` and checks that `default_entry` names the entry `aurora-limine-update`
puts first (linux-aurora, as a UKI under a CTXR window), that its file on the ESP is there and not empty,
and that the UKI's `.linux`, `.initrd`, `.uname` and `.cmdline` are the installed `/boot` kernel and
initramfs, that kernel's release and the current command line. For a `protocol: linux` entry it compares
the copies instead. It also checks that `/boot`'s kernel is its release's `vmlinuz` and that Limine's
binary in U-Boot's slot is the installed one, and reports a pending one-shot and a reboot that would change
the running kernel. Exit 0 means every check passed, 1 that one failed. An install that does not use
Aurora's Limine is skipped with exit 0; `--require` makes that a failure.

## The previous kernel

pacman removes the old kernel when it installs the new one, so if the new one does not start there is nothing else
in the menu to start. So an upgrade that replaces the running kernel keeps it: `aurora-limine-update` copies the files it
started from to `Aurora/limine/@previous/` and lists them as `<name> (previous kernel <release>)`, after the
installed kernels. The default stays the new kernel. `10-aurora-limine-keep.hook` sets the modules aside before the
transaction, and they go back to `/usr/lib/modules/<release>` without `pkgbase`, `vmlinuz` and the device trees, so
`update-aura` and `mkinitcpio` do not take them for an installed kernel.

- Only a kernel that is running is kept. After two upgrades without a restart, the entry is still the kernel that runs.
- The new kernel comes first. When the ESP is short of room, or anything about keeping the old one fails, the old one
  goes, with a message.
- It needs this version of `aurora-boot` to be installed before the upgrade starts. The first `pacman -Syu` that brings
  both does not keep a kernel yet.
- The device trees are the new kernel's: Stage 2 hands them over, and it follows the installed kernel. If the new
  kernel's trees are what fails, this entry does not help. A kernel whose `dtb-abi` generation is lower than every
  installed kernel's could not start with those trees, so it is not kept.
- If its initramfs was rebuilt since the last restart, the copy has the rebuilt one.
- `kernel-modules-hook` deletes modules no package owns at the next boot, so with it installed nothing is kept.

To go back, press a key while Limine counts down and choose the entry. To stay on that kernel, install its packages
from pacman's cache. pacman does not own the kept modules, so it needs to be told to replace them:

```
cd /var/cache/pacman/pkg
sudo pacman -U --overwrite 'usr/lib/modules/*' linux-aurora-<version>-aarch64.pkg.tar.xz \
  aurora-userpages-<version>-aarch64.pkg.tar.xz
```

If `pacman -Q linux-aurora-headers` finds the headers, add `linux-aurora-headers-<version>-aarch64.pkg.tar.xz` to the
same command; otherwise leave them out.

The next `pacman -Syu` would bring the newer kernel again; `IgnorePkg = linux-aurora linux-aurora-headers aurora-userpages`
in `/etc/pacman.conf` holds it back until a fixed one is out.

To switch it off, which also removes the copy and its modules:

```
sudo mkdir -p /etc/aurora && sudo touch /etc/aurora/no-previous-kernel
sudo /usr/lib/aurora/aurora-limine-update
```

## One-shot boots

`aurora-limine-oneshot get | set ID | clear` edits Limine's `LoaderEntryOneShot` in `ubootefi.var`. Limine
boots that entry once and clears it, so any reset falls back to `default_entry`. ID is the entry's name with
spaces and parentheses as `-` (`Aurora-Linux--linux-aurora-`).

Both one-shots go through `aurora-ubootvar`, which rebuilds the store with every other variable, its padding
and its CRC unchanged, reads it back, and renames it over the original.

## Proven so far (J413, Limine 12.11.3, U-Boot 2026.07 Stage 2)

- Limine boots the ESP copies with the handed-over devicetree; a `dtb_path` entry does not.
- The menu keyboard works under U-Boot; `LoaderEntryOneShot` selects an entry once.
- U-Boot's `BootNext` to a short-form `File()` path starts Limine with GRUB not involved; the store editor
  round-trips U-Boot's file byte-identical.
- Previous kernel, in QEMU with edk2 and Limine 12.12.0: with a new kernel that hangs at its first instruction, the
  entry in `@previous` started 7.3 up to its initramfs, as a UKI and as `protocol: linux`. Not yet on a Mac.
- Not yet run on hardware: the packaged scripts themselves, and Limine in `EFI/BOOT/BOOTAA64.EFI` permanently.

## Later

- Automatic migration from the package once rows on more Macs pass; then GRUB is removed a release later.
- Image builds that install Limine directly.
- fedora-aurora and nixos-aurora get the same layout, each in its own PR.
