# Updates: from a source branch to installed Macs

The cross-distribution overview, threat model and key procedures are in
[aurora-distributions/docs/updates.md](https://github.com/aurora-silicon/aurora-distributions/blob/main/docs/updates.md).
This page is the ALARM runbook.

## Installed systems

`scripts/build-image` adds `[aurora]` before `[core]` in `/etc/pacman.conf` with
`SigLevel = Required DatabaseRequired`, builds from the immutable snapshot release, then points the
section at `https://aurorasilicon.org/alarm-aurora/<channel>/aarch64`. `<channel>` is the `images.yml`
input; the default, `testing`, is today's URL. The Aurora key is locally signed in the image and shipped
by `aurora-keyring`, whose install script imports added keys on every upgrade.

On a kernel, aura or U-Boot update (and after a kernel removal), the `95-update-aura-install.hook` pacman hook
that Aurora's `update-aura` ships runs `update-aura` once after the transaction, and mkinitcpio
rebuilds the initramfs with the `aurora` (and legacy `asahi`) and `aurora-vendor` hooks, which read this Mac's firmware from
the ESP at boot. `update-aura` composes aura, the newest installed kernel's device trees
(`/usr/lib/modules/<release>/dtbs`) and U-Boot into the ESP Stage 2. GRUB boots with the device tree
U-Boot hands it, so there is no `/boot/dtb` link to keep.

The updater is fedora-aurora's (aurora-silicon/fedora-aurora#193): `packages/update-aura/bootchain.py`,
its test suite, the units and the preset are Fedora's `packages/update-aura` files byte for byte
(`tests/test_update_m1n1.py` checks their git blob ids). `bootchain_arch.py` gives that code Arch's
paths: flat `dtbs` directories, `/boot/vmlinuz-<pkgbase>` mapped to its package's kernel, no `/boot/dtb`,
and a `pacman -R` refusal. The kernel, aura and U-Boot packages depend on `aurora-stage2-trial`, which
only `update-aura` provides (`provides`/`conflicts`/`replaces` `asahi-scripts`), so a stock asahi-alarm `asahi-scripts` cannot satisfy them.

### Device trees and the next boot

With aura Stage 1 1.0.0b4 or later (`aura,stage1-version` in the live device tree), the updater leaves
the working image in place. It writes `<target>.next` beside it, reads it back, checks every DTB header,
this Mac's root compatible and its display aliases, and records the attempt under
`/var/lib/aurora-stage2/attempts/<candidate sha256>`. It then writes the ESP root file `aura-try` with exactly
`armed\n<ESP-relative .next path>\n` (through `aura-try.tmp`, synced and renamed, then the ESP block
device is flushed). Stage 1 marks the try `spent` before loading the candidate, so any failure boots the
configured image next time. Older Stage 1 installations keep the direct atomic replacement and
`<target>.old` backup.

On the trial boot, `aurora-stage2-commit.service` (after `multi-user.target`) commits only if
`/proc/device-tree/chosen/aurora,trial` names the candidate, the candidate still matches its recorded
SHA-256, root is on NVMe, no DT-described device is still in deferred probe (debugfs must expose
`devices_deferred`), every enabled DCP has a bound driver, and no installed kernel needs an older DT ABI
generation. It saves `<target>.prev`, renames `.next` over the live image, flushes the ESP, verifies the
live SHA-256 and removes the marker; a failed write or read-back restores the previous image and keeps
the candidate. `aurora-stage2-guard.timer` reboots a trial that has not committed after twelve minutes,
covering a boot that feeds the hardware watchdog but never passes the checks.

After a fallback the commit service logs one line, keeps the working image and leaves `.next` and
`.next.json` for inspection; the recorded attempt means that exact candidate is never armed again
automatically. That also happens if a trial boot is powered off or rebooted before root is unlocked
(for example at the LUKS passphrase prompt), because Stage 1 has already marked `aura-try` `spent`
before loading the candidate. To try that exact staged candidate again on the next reboot once the
system is ready, run `sudo update-aura --retry` (it re-verifies the staged candidate, the matching
kernel, the Stage 1 target proof and the DT ABI guard before rearming `aura-try`). Any change to
the Stage 2 inputs (kernel device trees, aura, U-Boot or `/etc/aura.conf` / `/etc/m1n1.conf`)
is a new candidate with its own trial, also on the same kernel release, and the previous candidate is
kept as `.failed-<sha256>`. A commit marks its record `committed`, so reverting to that exact image is
trialled again. Once a trial boot has committed, the rest of that boot is an ordinary boot and pacman
updates can stage the next candidate. Records named after a kernel release (asahi-scripts 20261023-4)
still block the candidate whose hash they contain. `journalctl -u aurora-stage2-commit -u aurora-stage2-guard` shows the outcome.
`update-aura`'s install script applies `90-aurora-stage2.preset` on install and on the upgrade that brings
the units (`systemctl --preset-mode=enable-only preset`), as Fedora's `%systemd_post` and `%triggerun` do.

Nothing is written to the ESP unless this boot shows that Stage 1 loads the target (fedora-aurora#452).
A Stage 1 from aura 1.0.0b12 on records the SHA-256 of the image it loaded in
`/chosen/aurora,boot-security`, and the target must have it. With an older Stage 1 that has aura-try, the
target must exist and carry the running Stage 2's version. A candidate whose aura release is older than
the running Stage 2's is not written either (`sudo env AURORA_STAGE2_ALLOW_DOWNGRADE=1 update-aura` once
to allow it). In both cases pacman's kernel update still completes, and the updater names the file Stage 1
loads, for example `Stage 1 loads aura/stage2.bin, not m1n1/boot-ctxr.bin: not touching the boot chain`.
A trial this updater armed that never booted is withdrawn when it fails either check.

### DT ABI generations

`linux-aurora` ships `/usr/lib/modules/<release>/dtb-abi` (`packages/linux-aurora/dtb-abi`, the same value
as fedora-aurora's `packages/kernel-aurora/dtb-abi`). Trees may change within a generation; only a change
older kernels cannot boot with needs a higher one. A kernel without the file counts as generation 1 (declaring it changed no device tree) and
a malformed value is refused. While any installed kernel (another kernel package, or a
`/boot/vmlinuz-<name>` GRUB still offers whose package is gone) has a lower generation than the newest
kernel's trees, `update-aura` refuses: Stage 2 stays as it is, and the message lists those kernels with a
`sudo pacman -R $(pacman -Qqo ...)` command. Nothing is removed automatically; removing them runs the hook
again and the new trees go in. A kernel that has no `dtbs` directory is refused the same way.

### Checking updater changes

`.github/workflows/stage2.yml` runs on changes to the updater, the boot-chain recipes and these tests.
One job runs the shared and Arch suites with dtc, plus shellcheck. The other builds `update-aura` in
the signed ALARM root (its `check()` runs both suites) and runs `scripts/test-stage2-transactions` there:
real pacman transactions install synthetic kernels built with `linux-aurora`'s own install lines and
synthetic aura/U-Boot inputs, and check the first write, the `.old` backup, the generation refusal while
older kernels stay installed, the hook on removal and the input upgrade; the installed helper then runs
both suites against synthetic proc/sys trees for the trial, commit, fallback and guard states. No host
device or ESP is used. The workflow stays out of `packages.yml`, whose changes retire every earlier build
from publication.

### CTXR Stage 2 slots

The aura package ships `/usr/share/aura/monitor-free` once its pinned source has no monitor. The recipe
declares that in `_monitor_free`, and `prepare()` refuses a source that disagrees (`src/ctxr_exec.c`, or no
`src/monitor.c`). aura 1.0.0b7 is the first pin without the monitor (aura#77), so `_monitor_free` is 1.

Such an aura moves the kernel into the CTXR window, which only a kernel built with
`CONFIG_ARM64_CTXR_EXECMEM` keeps its code inside. With `_monitor_free=1`, aura depends on
`aurora-ctxr-execmem`, which `linux-aurora` provides when its `_ctxr_execmem=1`. Its `prepare()` checks
that flag against the resolved configuration, so it can be set only with a kernel pin that has
aurora-silicon/linux#985. `tests/test_update_m1n1.py` fails if `_monitor_free` is set without it.
Every kernel pin since 4731456 has it, and `packages/linux-aurora/config` turns it on, so `_ctxr_execmem` is 1.

With the marker, a Mac that boots a Mach-O Stage 1 (`/proc/device-tree/compatible` names one of the chips
in the installer's `AuraStage1Format.usesMachO`: T8130 and later, T6040 and later) gets
`m1n1/boot-ctxr.bin` instead, with only this board's DTBs. A trial uses `boot-ctxr.bin.next` and a `.prev`
backup on commit; an older Stage 1 gets a direct replacement and `boot-ctxr.bin.old`. It never touches
`m1n1/boot.bin`, because the padded Stage 1 these Macs enroll chainloads `boot-ctxr.bin`. M1 to M3 Macs
only ever use `boot.bin`. A missing board tree or a candidate over aura's 16 MiB slot is refused before
either live image changes.

Image builds set `AURORA_DEVICE_TREE_COMPATIBLE=/nonexistent`, so `update-m1n1` writes `boot.bin` as before
whichever Mac builds the image. If the image's aura has the marker, `scripts/prepare-ctxr-stage2.py` then
adds `boot-ctxr.bin`, a copy of it, to the image's ESP, and `boot-ctxr-<board>.bin`, a copy of
`boot-<board>.bin`, for each Mach-O board. The installer picks the board's file over the combined one. The
script fails the image if any of them is over 16 MiB. Without the marker the image has no `boot-ctxr.bin`,
and the installer refuses it on Mach-O Macs, so no Mac gets a `boot-ctxr.bin` that updates don't refresh.

### Swapping a stock package for its Aurora build

`upower-aurora`, `networkmanager-aurora` and `gnome-settings-daemon-aurora` conflict with Arch's `upower`,
`networkmanager` and `gnome-settings-daemon`, so moving between them (either way) is a conflict removal and
a fresh install, not an upgrade. pacman then saves an edited `/etc/UPower/UPower.conf`,
`/etc/NetworkManager/NetworkManager.conf` or `/etc/xdg/Xwayland-session.d/00-xrdb` as `.pacsave` and
installs the default. All three depend on `aurora-keep-config`, whose PostTransaction hook puts the edited file
back when the new package's copy is unmodified and the `.pacsave` was made in that transaction; the new
default is left as `.pacnew`, as after an in-place upgrade (and as dnf does on Fedora). An older
`.pacsave` is left alone. `scripts/test-upower-upgrade`, `scripts/test-networkmanager-upgrade` and
`scripts/test-gnome-settings-daemon-upgrade` swap,
roll back and check the edit stays active; `tests/test_keep_config.py` fails when another package gains
backup files and a conflict without being listed.

## Workflows

| Workflow | Trigger | Does |
|---|---|---|
| `track-sources.yml` | every 30 min (`TRACK_SOURCES`), manual | Moves `aura`, `kernel-aurora`, `mesa-aurora` (see `tracking.json`) to their branch tips in one PR on `auto/track-sources`, dispatches `packages.yml` on it, merges when green (`AUTO_MERGE_SOURCES`), mirrors pinned archives to the `source-cache` release, and runs `publish-health` (`scripts/check-publish-health.py`) so a failed, skipped, or stalled `publish.yml` run turns the workflow red |
| `packages.yml` | push, PR, manual | Native builds; attests every package |
| `publish.yml` | after a main build (passed or failed) and every 6 h (`AUTO_PUBLISH_TESTING`), manual | Resolves the newest qualifying build of every recipe (no run list), carries unchanged recipes from the newest snapshot, refuses version regressions and any depend that neither the set nor asahi-alarm/core/extra/alarm/aur meets (`check-feed-depends.py`), signs in `testing-signing`, releases `testing-YYYYMMDD.N` with an attestation; deploys to testing if `AUTO_DEPLOY_TESTING` or `deploy=yes` |
| `deploy-snapshot.yml` | manual or called | Serves a snapshot on `testing`, `stable`, or `edge`; assembles the whole site, verifies every signature and attestation, enforces release tags on `stable` (`aurora-stable/v*` for `kernel-aurora`, `v*` for `aura`) when `STABLE_REQUIRE_RELEASE_TAGS=true`, compares with the live database, records `channels.json` on the `channels` branch |
| `promote.yml` | manual | One click: `stable` gets what `testing` serves, after a `stable-promotion` reviewer approves (and `channel-site.py` verifies `kernel-aurora` `aurora-stable/v*` and `aura` `v*` release tags once `STABLE_REQUIRE_RELEASE_TAGS=true` is enabled) |
| `images.yml` | manual | Builds an image from a snapshot; `channel` sets the feed it follows |
| `publish-payload.yml` | manual | Signed payload release from an image build; catalog adoption stays manual |

### Rebuilding a package

Pacman skips an installed version even if the package archive has changed.
Before signing, `check-feed-versions.py` compares the input archives with the
newest snapshot. Deployment repeats the comparison against the live channel.
For versions that compare equal under pacman's rules, both checks require
the same archive SHA-256, including build metadata. Reuse the published
archive for unchanged packages. For a changed build, advance `pkgrel` or
`pkgver` and rebuild. Rollback approval permits a lower version and still
rejects different archives at the same version.

## Common tasks

```sh
# Publish whatever main has built (dry run first: throwaway key, no release)
gh workflow run publish.yml -R aurora-silicon/alarm-aurora --ref main -f dry-run=true
gh workflow run publish.yml -R aurora-silicon/alarm-aurora --ref main -f deploy=no

# Serve a snapshot to testing users, then promote it
gh workflow run deploy-snapshot.yml -R aurora-silicon/alarm-aurora --ref main -f channel=testing -f release-tag=testing-YYYYMMDD.N
gh workflow run promote.yml -R aurora-silicon/alarm-aurora --ref main

# Roll testing back (needs a stable-promotion approval)
gh workflow run deploy-snapshot.yml -R aurora-silicon/alarm-aurora --ref main -f channel=testing \
  -f release-tag=<older tag> -f allow-downgrade=true

# See what a source update would look like, without touching anything
gh workflow run track-sources.yml -R aurora-silicon/alarm-aurora --ref main -f dry-run=true
```

The old manual inputs still work: `publish.yml -f build-run='<ids>' -f release-tag=<tag>`.

## Notes

- Changing `packages.yml`, `scripts/ci-build-package`, `scripts/fetch-base.py`, `images/base.json` or the
  build-system key makes every earlier build ineligible. The next publication then requests a full main
  build before it can complete.
- A publication that is missing builds requests only the recipes no active build makes from today's
  recipe (`scripts/request-builds.py`), and requests nothing while a build has not planned yet. A run that
  failed only in builds of today's recipes has just its failed jobs re-run (up to three attempts), so its
  other builds count. Otherwise a recipe whose last build failed is requested in a run of its own; after
  two failures in a row it is named in the
  run summary with its failed jobs, the publication run fails, and it is not requested again until its
  recipe changes or those jobs are re-run.
- A tracker PR is left alone once anyone but the bot pushes to it.
- `channels.json` on the `channels` branch is the record of what each channel serves; the deployed site
  carries a copy.
- `channel-site.py assemble --channel stable` fails closed unless `sources.json` pins `kernel-aurora` to an
  `aurora-stable/v*` release tag and `aura` to a `v*` release tag. In `deploy-snapshot.yml`, enforcement is
  sequenced behind the repository variable `STABLE_REQUIRE_RELEASE_TAGS=true` until `aurora-silicon/linux`
  publishes its first `aurora-stable/v*` tag (every `stable` deploy still requires `stable-promotion`
  environment approval).
- `fex-emu` snapshots `glibc`, `gcc-libs` (`libstdc++`, `libgcc_s`), `fmt` (`libfmt`), `xxhash`
  (`libxxhash`), and the other shared libraries FEX links from the build root into
  `/usr/lib/x86_64-linux-gnu/GL/aurora/fex` (via `fex-bundle`) so FEX starts inside x86_64 Flatpak
  sandboxes too. Rebuild `fex-emu` (bump `pkgrel`) whenever Arch Linux ARM updates `glibc`,
  `gcc-libs`, `fmt`, or `xxhash`, including security fixes.

## Edge

Edge is offered to the Macs whose chip family the adopted Edge train's rows qualify, one named machine per family; every other Mac stays on Nightly. The [Edge train document](https://github.com/aurora-silicon/aurora-distributions/blob/main/docs/edge-train.md) lists the families and machines. ALARM is rolling, so Edge is an overlay, not a frozen snapshot: `[aurora-edge]` (`https://aurorasilicon.org/alarm-aurora/edge/aarch64`) carries only the kernel and Mesa of the train's aurora-edge pair, and sits before `[aurora]` (Testing), so pacman takes those packages from it and everything else from Testing, which follows the Arch base. A third full copy would also not fit the Pages budget.

| Step | How |
|---|---|
| Edge packages | `edge-staging/<pair>` branch changing only `sources.json` and the `linux-aurora`, `mesa-aurora`, `mesa-aurora-fex-guest` and `aurora-flatpak-gl` recipes (never merged), `packages.yml` dispatched on it |
| Edge overlay | `publish-edge.yml -f build-run=<that run>`: checks the staging diff, the packaged aurora-edge pair and every package attestation; signs the packages and `aurora-edge.db` in `testing-signing` (`sign-repository.py --repository-name aurora-edge`); release `edge-YYYYMMDD.N` with `edge-sources.json` |
| Images | `images.yml -f channel=edge -f release-tag=testing-… -f edge-snapshot=edge-…`: authenticates the overlay and requires `release-tag` to match `edge-sources.json`'s `base` record (and verifies its signed digests) when present; installs `[aurora-edge]` ahead of `[aurora]` while building and after sealing; `edge-image-proof.json` (schema 2) is attested and shipped |
| Payloads | `publish-edge-payload.yml` per profile, after the train record is on aurora-distributions main |
| Feed | `deploy-snapshot.yml -f channel=edge -f release-tag=edge-…`: serves only the overlay the adopted aurora-distributions Edge train names |

For a future GCP kernel cut, review the staging commit (including the recipes) and pin
`AURORA_ALARM_GCP_EDGE_REVISION` to `refs/heads/edge-staging/<pair>@<full-packaging-sha>`.
Restrict the runner group to the exact reviewed `packages.yml` revision. Keep the pin
through overlay signing, then retire that admission. Dispatch the normal four-package
staging build once. Only the kernel can use the pool. The publisher matches the live
package job, runner group and label, run attempt, signer digest and source ref before
accepting its self-hosted attestation. An unset pin uses hosted staging and the
existing hosted-only verification path.

**What ALARM Edge qualifies.** ALARM Edge qualifies only the kernel and Mesa: `[aurora-edge]` carries `linux-aurora`, `linux-aurora-headers`, `aurora-userpages`, the four `mesa-aurora` split packages, `mesa-aurora-fex-guest` and `aurora-flatpak-gl` (every split package their recipes declare; `publish-edge.yml` refuses an overlay missing one). The boot chain (`aura`, `uboot-aurora`, `aurora-boot`, `aurora-firmware`, `avd-fw`) and the rest of Aurora's userspace follow Testing, as Arch's own repositories do; they are not frozen at the train's Stage 2 the way the Fedora Edge snapshot freezes them.

**Closure.** Every deploy that serves both channels (`channel=edge`, and `channel=testing` while an overlay is served) runs `scripts/check-edge-closure.py` against the two databases it would publish. It fails the deploy when:

- an overlay package needs an Aurora name (any `pkgname` or provide of `packages/*`, or anything either feed serves) that Testing does not serve at that version, including an Aurora package Testing has dropped;
- an overlay package needs any other name that Arch Linux ARM's core, extra, alarm and aur and asahi-alarm do not serve (the same libalpm rules as `check-feed-depends.py`);
- a Testing package needs a version of an overlay package the overlay does not have (libalpm would install the Testing copy);
- the two conflict;
- a database is missing or unreadable.

**Rollback.** pacman does not downgrade on `-Syu`, so an overlay with older versions never reaches installed Macs. A rollback train bumps the affected recipes' `epoch` or `pkgrel` above the overlay it replaces, and is adopted like any other train.
