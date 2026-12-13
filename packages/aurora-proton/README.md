# Aurora Proton for native ARM64 Steam

`aurora-proton` ships rebuilt ARM64 `ntdll.so` and `winepulse.so`, the matching Aurora
FEX Wine libraries (`libarm64ecfex.{dll,so}` and `libwow64fex.{dll,so}`) built
purely from the pinned `fex-emu` fork sources, the attributed LGPL SVE/SME
signal-record guard, licences and pinned GE-Proton11-9 metadata. It rebuilds
`ntdll.so` and `winepulse.so` after GE's complete Wine-Staging and Wine patch preparation, and
builds the FEX Wine DLL + Unix library pairs from the same FEX commit and
submodule pins as the host `fex-emu` package.

The build verifies every replacement against GE's original libraries before
packaging:
- `ntdll.so` and `winepulse.so`: refuses exported-symbol changes, additional NEEDED libraries or a
  GLIBC requirement above GE's original library, and retains its RPATH/RUNPATH.
- `libarm64ecfex.dll` and `libwow64fex.dll`: verifies PE export names and
  ordinals match GE's originals and every imported symbol resolves against GE's
  provider DLLs.
- `libarm64ecfex.so` and `libwow64fex.so`: verifies exported GLOBAL dynamic
  symbols match GE's originals, refuses new NEEDED libraries or symbol version
  requirements (including GLIBCXX), and retains original RPATH/RUNPATH.

All source hashes and exact GE, Wine, Wine-Staging and FEX commits are recorded
in `sources.json` and the installed manifest.

`aurora-proton` is optional: `aurora-steam-native` lists it as an optional
dependency, so Steam and Play only prepare it after `pacman -S aurora-proton`.

The package is small: GE's full runtime is downloaded on first use, not included
in the pacman archive. Before starting Steam or Play, the launcher verifies the
pinned archive SHA256, extracts safely in a private staging directory, verifies
every packaged replacement digest against `manifest.json`, replaces `ntdll.so`, `winepulse.so`,
`libarm64ecfex.{dll,so}`, `libwow64fex.{dll,so}` and the compatibility-tool
identifier, patches ARM64X import thunks, and atomically publishes a writable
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

## ARM64X import thunks

Some games, including Forza Horizon 6, reject a bare indirect jump at an
export entry. During first use, the helper adds Wine's eight-byte x86-64
hotpatch prologue to 2,334 import thunks across 31 staged GE DLLs. It reads
the ARM64X relocations to find the x64 exports and import tables. The build
checks the jump targets and a second pass, then records per-DLL counts and
output SHA256 digests in the schema 2 manifest. A mismatch stops publication.
The cached archive and GE's Windows `ntdll.dll` stay unchanged. ARM64EC calls
through these exports may take the emulator path.

See [Wine bug 48938](https://bugs.winehq.org/show_bug.cgi?id=48938),
[TimmyTurner51's research](https://github.com/TimmyTurner51/fh6-wine-fex)
and the [DroidDeck-Proton winebuild patch](https://github.com/Droid-Deck/DroidDeck-Proton/blob/HEAD/patches/wine-hotfixes/pending/winebuild-arm64x-import-thunk-hotpatch.patch).

## Corresponding source

The package ships `ntdll.so` and `winepulse.so` built from Wine (LGPL-2.1-or-later) and
the matching FEX Wine libraries (`libarm64ecfex.{dll,so}`,
`libwow64fex.{dll,so}`) built from Aurora's FEX fork and its pinned submodules.
Its complete corresponding source is published next to the package as the
release asset
[`aurora-proton-11.9-4-source.tar`](https://github.com/aurora-silicon/alarm-aurora/releases/download/source-cache/aurora-proton-11.9-4-source.tar):
this recipe with every file it uses (`build-ntdll.sh`, `build-fex-wine.sh`,
`verify-proton.py`, `arm64x.py`, `prepare-proton.py`, `wine-sve-guard.patch`,
`wine-pulse-cap-8ch.patch`, the vendored `e813ca57` reversal) and the exact upstream inputs (Valve Wine 981e2f0b,
GE-Proton11-9's source tree, Wine-Staging 6cc805ea, Vulkan-Docs v1.4.357
`vk.xml`/`video.xml`, and Aurora FEX 83f95809 plus its ten pinned submodules),
with a `SHA256SUMS` list. `makepkg` in the extracted directory rebuilds the
package; it fetches only GE's binary release archive (used for ABI and thunk checks and
downloaded by each user from GE's release page) and the pinned upstream
`llvm-mingw` cross-compiler archive.

The build helpers derive from `nixos-aurora/pkgs/proton`; packaging follows this
repository's MIT licence. The Wine guard retains Ryan Murray's attribution
and LGPL licence. Building and ABI checks do not qualify games or hardware.
