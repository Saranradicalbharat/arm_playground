# ARMv7 boot lab - build and run on QEMU's "virt" board (Cortex-A15)
#
#   make                 build all lessons into build/
#   make run   L=1       run lesson 1 (quit QEMU with Ctrl-A then X)
#   make debug L=1       start lesson 1 frozen at the reset vector, wait for GDB
#   make gdb   L=1       (second terminal) attach GDB to it
#   make dis   L=1       show the disassembly with addresses
#   make view  L=1       live register viewer (QEMU + GDB in one screen)
#   make clean

CROSS   ?= arm-none-eabi-
CC      := $(CROSS)gcc
OBJDUMP := $(CROSS)objdump
OBJCOPY := $(CROSS)objcopy
QEMU    ?= qemu-system-arm
GDB     ?= $(shell command -v gdb-multiarch 2>/dev/null || command -v arm-none-eabi-gdb 2>/dev/null || echo gdb-multiarch)

L       ?= 1
BUILD   := build
COMMON  := $(wildcard common/*.S)
LESSONS := $(sort $(wildcard lesson*-*))
NUMS    := $(foreach d,$(LESSONS),$(patsubst lesson%,%,$(firstword $(subst -, ,$(d)))))

# -marm: ARM (not Thumb) instructions. -g: line info so GDB can step the .S source.
CFLAGS  := -mcpu=cortex-a15 -marm -g -Icommon -nostdlib -nostartfiles \
           -T common/linker.ld -Wl,--no-warn-rwx-segments

QEMU_FLAGS = -M virt -cpu cortex-a15 -m 128M -nographic -bios $(BUILD)/lesson$(L).bin

.PHONY: all run debug gdb dis view clean
.SECONDARY:     # keep the .elf files (GDB needs them for symbols)
all: $(foreach n,$(NUMS),$(BUILD)/lesson$(n).elf $(BUILD)/lesson$(n).bin)

.SECONDEXPANSION:
$(BUILD)/lesson%.elf: $$(wildcard lesson$$*-*/*.S) $(COMMON) common/platform.h common/linker.ld | $(BUILD)
	$(CC) $(CFLAGS) -Wl,-Map=$(BUILD)/lesson$*.map -o $@ $(filter %.S,$^)

$(BUILD)/lesson%.bin: $(BUILD)/lesson%.elf
	$(OBJCOPY) -O binary $< $@

$(BUILD):
	mkdir -p $@

run: $(BUILD)/lesson$(L).bin
	$(QEMU) $(QEMU_FLAGS)

# -S: freeze the CPU at reset   -s: GDB server on localhost:1234
debug: $(BUILD)/lesson$(L).bin
	@echo "QEMU is paused at the reset vector. In another terminal: make gdb L=$(L)"
	$(QEMU) $(QEMU_FLAGS) -S -s

gdb: $(BUILD)/lesson$(L).elf
	$(GDB) -q -x gdb/debug.gdb $<

view: $(BUILD)/lesson$(L).elf
	python3 tools/armview.py $<

dis: $(BUILD)/lesson$(L).elf
	$(OBJDUMP) -d $<

clean:
	rm -rf $(BUILD)
