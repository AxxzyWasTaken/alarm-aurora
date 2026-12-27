# Aurora Proton for native ARM64 Steam

`aurora-proton` ships rebuilt ARM64X `ntdll.dll`, ARM64 `ntdll.so`, `winepulse.so` and `win32u.so`, the matching Aurora
FEX Wine libraries (`libarm64ecfex.{dll,so}` and `libwow64fex.{dll,so}`) built
purely from the pinned `fex-emu` fork sources, ARM64X `d3d12.dll` and
`d3d12core.dll` built from vkd3d-proton with Aurora's Borealis patches, patched ARM64X DXVK, the
attributed LGPL SVE/SME signal-record guard, licences and pinned GE-Proton11-9
metadata. It rebuilds
`ntdll.dll`, `ntdll.so`, `winepulse.so` and `win32u.so` after GE's complete Wine-Staging and Wine patch preparation (including the `win32u` Vulkan VR extension NULL-`getenv` guard from `aurora-steam-native`), and
builds the FEX Wine DLL + Unix library pairs from the same FEX commit and
submodule pins as the host `fex-emu` package.

Both halves of ntdll come from the same prepared tree. The Unix side adds
the alert futex and adaptive spin, slim syscall dispatcher, virtual query
cache and uninterrupted-section abort fix. Sustained explicit yields back off
after 32 tight calls. Internal wait yields keep their original behaviour.
The PE side adds EL0 performance
counter reads, the GE-Proton11-9 fast-wake queue variant and the unwind
cache. GE's ARM64EC and x64 exception dispatchers already agree on the
`0xcd0` frame size. The installed manifest records the patch order.

The build verifies every replacement against GE's original libraries before
packaging:
- `ntdll.dll`: both ARM64X and ARM64EC views must retain CHPE metadata and
  GE's export names, adding only `__wine_qpc_arm64_info` in each view.
  Neither view may introduce imports or delay imports.
- `ntdll.so`, `winepulse.so` and `win32u.so`: refuses exported-symbol changes, additional NEEDED libraries or a
  GLIBC requirement above GE's original library, and retains its RPATH/RUNPATH
  (`win32u.so` also verifies all GE runtime dlopen SONAMEs).
- `libarm64ecfex.dll` and `libwow64fex.dll`: verifies PE export names and
  ordinals match GE's originals and every imported symbol resolves against GE's
  provider DLLs.
- `libarm64ecfex.so` and `libwow64fex.so`: verifies exported GLOBAL dynamic
  symbols match GE's originals, refuses new NEEDED libraries or symbol version
  requirements (including GLIBCXX), and retains original RPATH/RUNPATH.
- DXVK DLLs match GE's PE machine, export names and ordinals, including the
  ordinal-only D3D9 exports. Imports must resolve against the replacement
  DLLs or GE's Wine providers.
- `d3d12.dll` and `d3d12core.dll`: verifies the PE machine (ARM64X) and export
  names match GE's `vkd3d-proton/aarch64-windows` originals and every imported
  symbol resolves against GE's Wine DLLs (API sets through `ucrtbase.dll` and
  `kernelbase.dll`).

All source hashes and exact GE, Wine, Wine-Staging and FEX commits are recorded
in `sources.json` and the installed manifest.

`aurora-proton` is optional: `aurora-steam-native` lists it as an optional
dependency, so Steam and Play only prepare it after `pacman -S aurora-proton`.

The package is small: GE's full runtime is downloaded on first use, not included
in the pacman archive. Before starting Steam or Play, the launcher verifies the
pinned archive SHA256, extracts safely in a private staging directory, verifies
every packaged replacement digest against `manifest.json`, replaces `ntdll.dll`, `ntdll.so`, `winepulse.so`, `win32u.so`,
`libarm64ecfex.{dll,so}`, `libwow64fex.{dll,so}`, the five DXVK DLLs, vkd3d-proton's `d3d12.dll`,
`d3d12core.dll` and the compatibility-tool identifier, patches ARM64X import thunks, and atomically publishes a writable
revision. GE's other release files and bundled licences remain. Preparation
never writes into the system package tree.

The system manifest is under
`/usr/share/aurora-proton/Aurora-Proton11-9-<pkgrel>.alarm`, selected by `current`.
The writable tool lives under
`${XDG_DATA_HOME:-$HOME/.local/share}/aurora-proton/<revision>`; the verified
archive is cached under `${XDG_CACHE_HOME:-$HOME/.cache}/aurora-proton`.
Allow about 620 MiB for the download plus roughly 2 GiB for the writable tool.
Preparation is serialized between Steam and Play. Download and extraction
progress appears on stderr and in a desktop notification when available. If
preparation fails, Steam and Play can still start without Aurora Proton.
Failed downloads/extractions never publish a partial tool, and the next launch
can retry. Older revisions and personal `user_settings.py` are retained for
clean rollback; unmanaged targets are not replaced.

Nonempty `STEAM_EXTRA_COMPAT_TOOLS_PATHS` takes precedence.
`AURORA_STEAM_PROTON=0` disables default download/preparation and path injection
without removing custom tools. For offline preparation, set
`AURORA_PROTON_ARCHIVE=/path/to/GE-Proton11-9-aarch64.tar.gz`; its checksum must
still match the installed manifest. No URL or checksum override is accepted.

Aurora Play discovers native compatibility tools by their ARM64 Wine ELF,
including custom GE tools, and changes only settings files it owns. Stats is
available only with a native MangoHud Vulkan layer; MangoHud is optional on
ALARM and is not bundled here. Personal settings remain untouched.

Use `/usr/bin/steam` and `/usr/bin/aurora-play`. A manual upstream installation
may have older overrides in `~/.local/bin` or a desktop file in
`~/.local/share/applications`; review those if they shadow packaged launchers,
preserving personal modifications. Normal package installations already use
the private per-user client prefix and need no launcher migration.

## DXVK for Direct3D 8 through 11

Aurora builds DXVK from `aurora-silicon/dxvk` (`33b1a491`) with the same
llvm-mingw toolchain as vkd3d-proton. That fork includes Aurora's Borealis
optimizations (direct swapchain present, D3D11 event-query routing and
`GetData` flush, explicit WAR barriers and TBDR render-pass load/store
elision, storage allocation OOM reporting) and GE's Wine-Wayland swapchain
acquire-backpressure and HDR auto-detection fixes. The recipe applies GE's
seven remaining active DXVK patches in upstream order on top.

Preparation replaces only `d3d8.dll`, `d3d9.dll`, `d3d10core.dll`, `d3d11.dll`
and `dxgi.dll` under `files/lib/wine/dxvk/aarch64-windows`. These come from
one ARM64X build. GE's 32-bit libraries and OpenVR bridge stay unchanged.

## vkd3d-proton with Borealis patches

This package builds vkd3d-proton at upstream `bfdb811c` (v3.1-65, 2026-11-17),
the base of the vkd3d-proton patches carried in
[aurora-steam-native](https://github.com/aurora-silicon/aurora-steam-native/tree/main/proton)
(`proton/vkd3d-*.patch` at the commit pinned in the recipe, applied in the order
listed there with `patch -F0`): separate compute and copy queues, render-pass
continuations, descriptor, CBV and memory paths for Borealis, fence and thread
latency fixes, and rasterizer ordered views through sample interlock
(`proton/rov-sample-interlock.md`). GE-Proton11-9 itself pins vkd3d-proton
`22307558` (2026-10-06), so D3D12 games get 97 upstream commits that GE's build
does not have. GE's own vkd3d-proton patches (`patches/vkd3d-proton/` in GE's
source tree, today one that bounds present waits during swapchain teardown) are
applied after Aurora's, as GE applies them. Rasterizer ordered views need a
vulkan-aurora build with aurora-silicon/mesa#2922 (on rtb-1 as mesa#2930), and
the package depends on one: older Borealis builds lose the device on the
multisample passes without attachments that this path makes. It is an ARM64X build with the
pinned llvm-mingw, so one `d3d12.dll`/`d3d12core.dll` pair serves native ARM64 and
x86-64 (ARM64EC) games: Proton copies `vkd3d-proton/aarch64-windows` into each
prefix's `system32` on every launch. GE's `i386-windows` copy, used by 32-bit
D3D12 games, stays as GE ships it.

Each patch's documentation in aurora-steam-native describes what it changes.
Borealis-specific behaviour is gated on the Borealis driver and turned off by
`VKD3D_CONFIG=skip_driver_workarounds`.

## ARM64X import thunks

Some games, including Forza Horizon 6, reject a bare indirect jump at an
export entry. During first use, the helper adds Wine's eight-byte x86-64
hotpatch prologue to 2,334 import thunks across 31 staged GE DLLs. It reads
the ARM64X relocations to find the x64 exports and import tables. The build
checks the jump targets and a second pass, then records per-DLL counts and
output SHA256 digests in the schema 2 manifest. A mismatch stops publication.
The cached archive stays unchanged. The rebuilt `ntdll.dll` must remain
outside the thunk inventory. ARM64EC calls
through these exports may take the emulator path.

See [Wine bug 48938](https://bugs.winehq.org/show_bug.cgi?id=48938),
[TimmyTurner51's research](https://github.com/TimmyTurner51/fh6-wine-fex)
and the [DroidDeck-Proton winebuild patch](https://github.com/Droid-Deck/DroidDeck-Proton/blob/HEAD/patches/wine-hotfixes/pending/winebuild-arm64x-import-thunk-hotpatch.patch).

## Corresponding source

The package ships `ntdll.dll`, `ntdll.so`, `winepulse.so`, `win32u.so` and `wineserver` built from Wine (LGPL-2.1-or-later),
the matching FEX Wine libraries (`libarm64ecfex.{dll,so}`,
`libwow64fex.{dll,so}`) built from Aurora's FEX fork and its pinned submodules,
and `d3d12.dll`/`d3d12core.dll` built from vkd3d-proton (LGPL-2.1-or-later) with
dxil-spirv and dxbc-spirv (MIT). It also ships modified DXVK (Zlib) with
libdisplay-info and dxbc-spirv (MIT).
Its complete corresponding source is published next to the package as the
release asset
[`aurora-proton-11.9-25-source.tar`](https://github.com/aurora-silicon/alarm-aurora/releases/download/source-cache/aurora-proton-11.9-25-source.tar):
this recipe with every file it uses (`build-ntdll.sh`, `build-fex-wine.sh`,
`verify-proton.py`, `arm64x.py`, `prepare-proton.py`, `wine-sve-guard.patch`,
`wine-pulse-cap-8ch.patch`, the vendored `e813ca57` reversal) and the exact upstream inputs (Valve Wine 981e2f0b,
GE-Proton11-9's source tree, Wine-Staging 6cc805ea, Vulkan-Docs v1.4.357
`vk.xml`/`video.xml`, Aurora FEX 2fa46412 plus its ten pinned submodules,
Aurora vkd3d-proton 57b8d0ef with its pinned SPIRV-Headers, Vulkan-Headers,
dxil-spirv and dxbc-spirv, Aurora DXVK fb4a2e5c with its own header,
libdisplay-info and dxbc-spirv pins, and the aurora-steam-native 46c1b9a2 tree
with the GE-Proton11-9 Wine and graphics patches (including fast emulation
return, yield backoff, win32u message-poll yield, and unaligned image section
sharing), verifier, tests and ARM64X cross file (GE's patches are in GE's
source tree),
with a `SHA256SUMS` list. `makepkg` in the extracted directory rebuilds the
package; it fetches only GE's binary release archive (used for ABI and thunk checks and
downloaded by each user from GE's release page) and the pinned upstream
`llvm-mingw` cross-compiler archive.

The build helpers derive from `nixos-aurora/pkgs/proton`; packaging follows this
repository's MIT licence. The Wine guard retains Ryan Murray's attribution
and LGPL licence. Building and ABI checks do not qualify games or hardware.
