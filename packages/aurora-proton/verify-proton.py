#!/usr/bin/env python3
"""Check Wine, FEX and graphics library ABIs and retain GE runtime paths."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

FEX_WINE_LIBS = ("libarm64ecfex", "libwow64fex")


def output(*arguments):
    return subprocess.check_output(arguments, text=True, env={**os.environ, "LC_ALL": "C"})


def properties(path, require_symbols=True):
    header = output("readelf", "--file-header", "--wide", str(path))
    if not all(value in header for value in ("ELF64", "little endian", "AArch64")):
        raise ValueError(f"not a native little-endian AArch64 ELF64 binary: {path}")
    symbols = {line.split()[0] for line in output(
        "nm", "-D", "--defined-only", "--format=posix", str(path)).splitlines() if line.strip()}
    if require_symbols and not symbols:
        raise ValueError(f"no exported interface in {path}")
    dynamic = output("readelf", "--dynamic", "--wide", str(path))
    needed = set(re.findall(r"\(NEEDED\).*Shared library: \[(.*?)\]", dynamic))
    all_versions = set(re.findall(r"Name: (\S+)", output(
        "readelf", "--version-info", "--wide", str(path))))
    glibc_versions = {v for v in all_versions if v.startswith("GLIBC_")}
    paths = re.findall(r"\((RPATH|RUNPATH)\).*Library (?:rpath|runpath): \[(.*?)\]", dynamic)
    if len(paths) > 1:
        raise ValueError(f"ambiguous runtime path in {path}")
    return symbols, needed, glibc_versions, paths, all_versions


def glibc_floor(versions):
    numeric = [tuple(map(int, version.removeprefix("GLIBC_").split(".")))
               for version in versions if re.fullmatch(r"GLIBC_\d+(?:\.\d+)+", version)]
    return max(numeric, default=())


def restore_rpath(original_paths, replacement, current_paths=None):
    if current_paths == original_paths:
        return
    if original_paths:
        kind, value = original_paths[0]
        arguments = ["--force-rpath"] if kind == "RPATH" else []
        subprocess.run(["patchelf", *arguments, "--set-rpath", value, str(replacement)], check=True)
    else:
        subprocess.run(["patchelf", "--remove-rpath", str(replacement)], check=True)


def verify(original, replacement):
    before = properties(original)
    after = properties(replacement)
    if before[0] != after[0]:
        raise ValueError(f"exported symbols differ: missing={sorted(before[0] - after[0])}, "
                         f"additional={sorted(after[0] - before[0])}")
    if not after[1] <= before[1]:
        raise ValueError(f"replacement adds runtime libraries: {sorted(after[1] - before[1])}")
    if glibc_floor(after[2]) > glibc_floor(before[2]):
        raise ValueError(f"replacement raises GLIBC requirements: {glibc_floor(before[2])} "
                         f"-> {glibc_floor(after[2])}")
    special = lambda values: {value for value in values if not re.fullmatch(r"GLIBC_\d+(?:\.\d+)+", value)}
    if not special(after[2]) <= special(before[2]):
        raise ValueError(f"replacement adds GLIBC ABI requirements: {sorted(special(after[2]) - special(before[2]))}")
    restore_rpath(before[3], replacement, after[3])
    final = properties(replacement)
    if final[:3] != after[:3] or final[3] != before[3]:
        raise ValueError("runtime-path restoration changed the library interface")
    print(f"Verified {len(after[0])} exports, NEEDED={','.join(sorted(after[1]))}, "
          f"GLIBC floor={'.'.join(map(str, glibc_floor(after[2])))}, runtime path={before[3]}")


def verify_executable(original, replacement):
    before = properties(original, require_symbols=False)
    after = properties(replacement, require_symbols=False)
    if not after[1] <= before[1]:
        raise ValueError(f"replacement adds runtime libraries: {sorted(after[1] - before[1])}")
    if glibc_floor(after[2]) > glibc_floor(before[2]):
        raise ValueError(f"replacement raises GLIBC requirements: {glibc_floor(before[2])} "
                         f"-> {glibc_floor(after[2])}")
    special = lambda values: {value for value in values if not re.fullmatch(r"GLIBC_\d+(?:\.\d+)+", value)}
    if not special(after[2]) <= special(before[2]):
        raise ValueError(f"replacement adds GLIBC ABI requirements: {sorted(special(after[2]) - special(before[2]))}")
    restore_rpath(before[3], replacement, after[3])
    final = properties(replacement, require_symbols=False)
    if final[1:3] != after[1:3] or final[3] != before[3]:
        raise ValueError("runtime-path restoration changed the executable interface")
    print(f"Verified executable NEEDED={','.join(sorted(after[1]))}, "
          f"GLIBC floor={'.'.join(map(str, glibc_floor(after[2])))}, runtime path={before[3]}")


def pe_exports(path):
    rows = re.findall(r"Ordinal: (\d+)\s+Name: (\S+)", output("llvm-readobj", "--coff-exports", str(path)))
    if not rows:
        raise ValueError(f"no PE exports in {path}")
    return rows


def unix_global_symbols(path):
    symbols = {
        line.split()[7]
        for line in output("readelf", "--dyn-syms", "-W", str(path)).splitlines()
        if " GLOBAL " in line and " UND " not in line
    }
    if not symbols:
        raise ValueError(f"no GLOBAL dynamic symbols in {path}")
    return symbols


def verify_fex_wine(original_wine_dir, replacement_wine_dir):
    original_wine_dir = Path(original_wine_dir)
    replacement_wine_dir = Path(replacement_wine_dir)
    for name in FEX_WINE_LIBS:
        win = Path("aarch64-windows") / f"{name}.dll"
        orig_dll = original_wine_dir / win
        new_dll = replacement_wine_dir / win
        previous_exports = pe_exports(orig_dll)
        current_exports = pe_exports(new_dll)
        if current_exports != previous_exports:
            raise ValueError(f"{name}.dll PE exports differ from GE original")
        resolved = 0
        for dep in output("llvm-readobj", "--coff-imports", str(new_dll)).split("Import {")[1:]:
            match = re.search(r"Name: (\S+)", dep)
            if not match:
                raise ValueError(f"{name}.dll import block missing provider name")
            provider_name = match.group(1).lower()
            provider_path = orig_dll.parent / provider_name
            if not provider_path.is_file():
                raise ValueError(f"{name}.dll imports unknown GE provider DLL: {provider_name}")
            provided = {sym for _ord, sym in pe_exports(provider_path)}
            imports = set(re.findall(r"Symbol: (\S+)", dep))
            if not imports:
                raise ValueError(f"{name}.dll has empty import list for {provider_name}")
            missing = imports - provided
            if missing:
                raise ValueError(f"{name}.dll unresolved imports from {provider_name}: {sorted(missing)}")
            resolved += len(imports)
        if resolved <= 0:
            raise ValueError(f"{name}.dll resolved zero PE imports")

        native = Path("aarch64-unix") / f"{name}.so"
        orig_so = original_wine_dir / native
        new_so = replacement_wine_dir / native
        before = properties(orig_so)
        after = properties(new_so)
        orig_syms = unix_global_symbols(orig_so)
        new_syms = unix_global_symbols(new_so)
        if new_syms != orig_syms:
            raise ValueError(f"{name}.so Unix exports differ: missing={sorted(orig_syms - new_syms)}, "
                             f"additional={sorted(new_syms - orig_syms)}")
        if not after[1] <= before[1]:
            raise ValueError(f"{name}.so adds runtime libraries: {sorted(after[1] - before[1])}")
        if not after[4] or not after[4] <= before[4]:
            raise ValueError(f"{name}.so adds symbol version requirements: {sorted(after[4] - before[4])}")
        restore_rpath(before[3], new_so, after[3])
        final = properties(new_so)
        if final[1] != after[1] or final[4] != after[4] or final[3] != before[3]:
            raise ValueError(f"{name}.so runtime-path restoration changed the library interface")
        print(f"Verified {name}: {len(previous_exports)} matching PE exports, {resolved} resolved imports, "
              f"{len(new_syms)} Unix exports, NEEDED={','.join(sorted(after[1]))}, runtime path={before[3]}")



VKD3D_DLLS = ("d3d12", "d3d12core")
DXVK_DLLS = ("d3d8", "d3d9", "d3d10core", "d3d11", "dxgi")


def dxvk_exports(path):
    # D3D9 includes ordinal-only exports and thousands of unused slots.
    rows = re.findall(r"Ordinal: (\d+)\s+Name:[ \t]*(\S*)[ \t]*\n\s*RVA: (0x[\da-fA-F]+)",
                      output("llvm-readobj", "--coff-exports", str(path)))
    exports = {(ordinal, name) for ordinal, name, rva in rows if int(rva, 16)}
    if not exports:
        raise ValueError(f"no PE exports in {path}")
    return exports


def verify_graphics(original_dir, replacement_dir, wine_windows_dir, dlls):
    """Verify GE's PE interface and resolve imports within each graphics stack and Wine."""
    original_dir, replacement_dir = Path(original_dir), Path(replacement_dir)
    wine_windows_dir = Path(wine_windows_dir)
    for name in dlls:
        orig_dll = original_dir / f"{name}.dll"
        new_dll = replacement_dir / f"{name}.dll"
        machine = [re.search(r"Machine: (\S+)", output("llvm-readobj", "--file-headers", str(dll)))
                   for dll in (orig_dll, new_dll)]
        if not all(machine) or machine[0].group(1) != machine[1].group(1):
            raise ValueError(f"{name}.dll machine differs from GE original")
        if dlls == DXVK_DLLS:
            previous, current = dxvk_exports(orig_dll), dxvk_exports(new_dll)
        else:
            previous = {sym for _ord, sym in pe_exports(orig_dll)}
            current = {sym for _ord, sym in pe_exports(new_dll)}
        if current != previous:
            raise ValueError(f"{name}.dll PE exports differ from GE original: missing={sorted(previous - current)}, "
                             f"additional={sorted(current - previous)}")
        resolved = 0
        for dep in output("llvm-readobj", "--coff-imports", str(new_dll)).split("Import {")[1:]:
            match = re.search(r"Name: (\S+)", dep)
            if not match:
                raise ValueError(f"{name}.dll import block missing provider name")
            provider_name = match.group(1).lower()
            candidates = [replacement_dir / provider_name, wine_windows_dir / provider_name]
            # Wine resolves API sets through its schema, not files: CRT sets to
            # ucrtbase, core sets to kernelbase.
            if provider_name.startswith("api-ms-win-crt-"):
                candidates.append(wine_windows_dir / "ucrtbase.dll")
            elif provider_name.startswith("api-ms-win-core-"):
                candidates.append(wine_windows_dir / "kernelbase.dll")
            provider_path = next((c for c in candidates if c.is_file()), None)
            if provider_path is None:
                raise ValueError(f"{name}.dll imports unknown provider DLL: {provider_name}")
            provided = {sym for _ord, sym in pe_exports(provider_path)}
            imports = set(re.findall(r"Symbol: (\S+)", dep))
            missing = imports - provided
            if missing:
                raise ValueError(f"{name}.dll unresolved imports from {provider_name}: {sorted(missing)}")
            resolved += len(imports)
        if resolved <= 0:
            raise ValueError(f"{name}.dll resolved zero PE imports")
        print(f"Verified {name}.dll: {len(current)} exports matching GE, {resolved} resolved imports")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--executable", action="store_true",
                        help="Verify a native ELF executable (e.g. wineserver) without requiring exported symbols.")
    mode.add_argument("--fex-wine", action="store_true",
                        help="Verify libarm64ecfex and libwow64fex DLL + Unix pairs between GE and built wine libdirs.")
    mode.add_argument("--arm64x", action="store_true",
                        help="Check GE Windows DLLs and write their hotpatch inventory to JSON.")
    mode.add_argument("--vkd3d", metavar="WINE_WINDOWS_DIR", type=Path,
                        help="Verify rebuilt d3d12/d3d12core DLLs against GE's vkd3d-proton directory; "
                             "imports must resolve against WINE_WINDOWS_DIR or each other.")
    mode.add_argument("--dxvk", metavar="WINE_WINDOWS_DIR", type=Path,
                        help="Verify ARM64X DXVK DLLs against GE, including export ordinals.")
    parser.add_argument("--ntdll", type=Path, help="Check that the replacement ntdll.dll needs no hotpatches.")
    parser.add_argument("original", type=Path)
    parser.add_argument("replacement", type=Path)
    arguments = parser.parse_args()
    if arguments.vkd3d:
        verify_graphics(arguments.original, arguments.replacement, arguments.vkd3d, VKD3D_DLLS)
        return
    if arguments.dxvk:
        verify_graphics(arguments.original, arguments.replacement, arguments.dxvk, DXVK_DLLS)
        return
    if arguments.arm64x:
        import arm64x
        files = arm64x.inventory(arguments.original)
        if arguments.ntdll and arm64x.rewrite(arguments.ntdll.read_bytes())[1]:
            raise ValueError("replacement ntdll.dll adds ARM64X import thunks")
        arguments.replacement.write_text(json.dumps(files, indent=2) + "\n")
        print(f"Verified {len(files)} DLLs, {sum(item['thunks'] for item in files.values())} ARM64X import thunks")
        return
    if arguments.executable:
        verify_executable(arguments.original, arguments.replacement)
    elif arguments.fex_wine:
        verify_fex_wine(arguments.original, arguments.replacement)
    else:
        verify(arguments.original, arguments.replacement)


if __name__ == "__main__":
    main()
