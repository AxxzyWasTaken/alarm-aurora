#!/usr/bin/env python3
"""Check replacement ntdll and FEX Wine library ABIs and retain GE runtime paths."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

FEX_WINE_LIBS = ("libarm64ecfex", "libwow64fex")


def output(*arguments):
    return subprocess.check_output(arguments, text=True, env={**os.environ, "LC_ALL": "C"})


def properties(path):
    header = output("readelf", "--file-header", "--wide", str(path))
    if not all(value in header for value in ("ELF64", "little endian", "AArch64")):
        raise ValueError(f"not a native little-endian AArch64 ELF64 library: {path}")
    symbols = {line.split()[0] for line in output(
        "nm", "-D", "--defined-only", "--format=posix", str(path)).splitlines() if line.strip()}
    if not symbols:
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fex-wine", action="store_true",
                        help="Verify libarm64ecfex and libwow64fex DLL + Unix pairs between GE and built wine libdirs.")
    mode.add_argument("--arm64x", action="store_true",
                        help="Check GE Windows DLLs and write their hotpatch inventory to JSON.")
    parser.add_argument("original", type=Path)
    parser.add_argument("replacement", type=Path)
    arguments = parser.parse_args()
    if arguments.arm64x:
        import arm64x
        files = arm64x.inventory(arguments.original)
        arguments.replacement.write_text(json.dumps(files, indent=2) + "\n")
        print(f"Verified {len(files)} DLLs, {sum(item['thunks'] for item in files.values())} ARM64X import thunks")
        return
    if arguments.fex_wine:
        verify_fex_wine(arguments.original, arguments.replacement)
    else:
        verify(arguments.original, arguments.replacement)


if __name__ == "__main__":
    main()
