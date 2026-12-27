# ART builds both Arm code generators on aarch64. The simulator and
# debugger are only needed when targeting Arm from a different host.
sources := $(wildcard src/*.cc src/aarch32/*.cc src/aarch64/*.cc)
sources := $(filter-out src/aarch64/simulator-aarch64.cc src/aarch64/debugger-aarch64.cc,$(sources))
CPPFLAGS += -Isrc -DVIXL_INCLUDE_TARGET_A32 -DVIXL_INCLUDE_TARGET_T32 \
            -DVIXL_INCLUDE_TARGET_A64 -DVIXL_CODE_BUFFER_MMAP
CXXFLAGS += -std=c++17 -fPIC

libvixl.a: $(sources:.cc=.o)
	$(AR) rcs $@ $^
