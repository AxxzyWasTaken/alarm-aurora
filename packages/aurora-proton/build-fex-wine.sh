#!/bin/bash
# SPDX-License-Identifier: MIT
# Build the matching FEX ARM64EC/WOW64 Wine DLLs and Unix libraries purely from source.
set -euo pipefail
[[ $# == 4 || $# == 5 ]] || {
  echo 'usage: build-fex-wine WORK FEX_SRC FEX_COMMIT LLVM_MINGW [UNIX_CXX]' >&2
  exit 2
}
work=$(realpath -m "$1")
fex_src=$(realpath "$2")
commit=$3
llvm_mingw=$(realpath "$4")
unix_cxx=${5:-g++}
jobs=${AURORA_BUILD_JOBS:-$(nproc)}

export GIT_NO_LAZY_FETCH=1
export PATH="$llvm_mingw/bin:$PATH"

# Distro hardening/LTO flags must not alter the Wine Unix or PE DLL ABI.
unset CFLAGS CXXFLAGS CPPFLAGS LDFLAGS OBJCFLAGS OBJCXXFLAGS

arm64ec-w64-mingw32-clang --version
aarch64-w64-mingw32-clang --version

rm -rf "$work"
mkdir -p "$work/install"

# Build the Unix libraries with MinSizeRel so libstdc++ stays within GE's
# GLIBCXX symbol floor (Release introduces newer GLIBCXX symbols on newer GCC).
cmake -S "$fex_src/Source/Windows/UnixLib" -B "$work/unix" -G Ninja \
  -DCMAKE_BUILD_TYPE=MinSizeRel \
  -DCMAKE_CXX_FLAGS="-fno-stack-protector" \
  -DCMAKE_SHARED_LINKER_FLAGS="-Wl,--as-needed" \
  -DCMAKE_SYSTEM_NAME=Linux \
  -DCMAKE_SYSTEM_PROCESSOR=aarch64 \
  -DCMAKE_CXX_COMPILER="$unix_cxx" \
  -DCMAKE_INSTALL_PREFIX=/usr \
  -DCMAKE_INSTALL_LIBDIR=/usr/lib/wine/aarch64-unix
cmake --build "$work/unix" --parallel "$jobs"
DESTDIR="$work/install" cmake --install "$work/unix"

for cpu in arm64ec aarch64; do
  cmake -S "$fex_src" -B "$work/$cpu" -G Ninja \
    -DCMAKE_BUILD_TYPE=Release \
    -DCMAKE_TOOLCHAIN_FILE="$fex_src/Data/CMake/toolchain_mingw.cmake" \
    -DMINGW_TRIPLE="${cpu}-w64-mingw32" \
    -DCMAKE_INSTALL_LIBDIR=/usr/lib/wine/aarch64-windows \
    -DENABLE_LTO=False \
    -DENABLE_ASSERTIONS=False \
    -DENABLE_JEMALLOC_GLIBC_ALLOC=False \
    -DBUILD_TESTING=False \
    -DCMAKE_INSTALL_PREFIX=/usr \
    -DTUNE_ARCH=generic \
    -DTUNE_CPU=none \
    -DRANGES_NATIVE=OFF \
    -DOVERRIDE_HASH="$commit" \
    -DOVERRIDE_VERSION="FEX-aurora-g${commit:0:7}" \
    -DCMAKE_CXX_SCAN_FOR_MODULES=OFF \
    -DFMT_MODULE=OFF
  cmake --build "$work/$cpu" --parallel "$jobs"
  DESTDIR="$work/install" cmake --install "$work/$cpu"
done
