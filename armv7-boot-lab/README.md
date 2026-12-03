# ARMv7 Boot Lab

Learn how an ARMv7-A processor boots by writing every instruction yourself,
in assembly, and watching every register in GDB.

Everything runs on **QEMU's `virt` board with a Cortex-A15**. It behaves like
a real ARMv7 chip: the CPU wakes up at address `0x0` in flash, in SVC mode,
with the MMU and caches off and no stack. Nothing runs before your code.

> **Two editions.** This is the **standard edition**: QEMU runs with
> `-M virt`, so the CPU starts in SVC mode, as most ARMv7 boot code expects.
> The **hypervisor edition** (`armv7-boot-lab-hyp`) turns on the A15's
> Virtualization Extensions (`-M virt,virtualization=on`). There the CPU starts
> in Hyp mode, lessons 1-4 drop to SVC with `leave_hyp`, and it adds Lesson 5
> (Hyp mode, HVC, HSR, ERET). Do this edition first.

| Lesson | Topic | You will see |
|---|---|---|
| 1 | Reset | The first instruction at `0x0`, the reset vector table, CPSR/SCTLR/MIDR at power-on, why PC reads as `+8` |
| 2 | Modes and stacks | Six different `sp` registers (banked), copying `.data` to RAM, zeroing `.bss`, a recursive function on the stack |
| 3 | Exceptions | VBAR, a vector table in RAM, catching SVC / undefined / data abort with a full register dump |
| 4 | MMU | Building a page table by hand, enabling the MMU and caches, one RAM location at two virtual addresses, translation and permission faults |

---

## 1. Install the tools

You need an ARM cross-assembler, QEMU, GDB and `make`.

**Ubuntu / Debian / Windows (WSL with Ubuntu):**

```sh
sudo apt install gcc-arm-none-eabi qemu-system-arm gdb-multiarch make
```

**macOS (Homebrew):**

```sh
brew install --cask gcc-arm-embedded     # includes arm-none-eabi-gdb
brew install qemu make
```

**Any Linux without root:** download the xPack builds of
`arm-none-eabi-gcc` and `qemu-arm` from github.com/xpack-dev-tools, unpack
them, and add their `bin/` folders to your `PATH`. The lab was tested with
GCC 14.2.1 and QEMU 8.2.6.

Check:

```sh
arm-none-eabi-gcc --version
qemu-system-arm --version
gdb-multiarch --version      # or arm-none-eabi-gdb --version
```

---

## 2. Quick start

```sh
make              # builds build/lesson1..4.elf and .bin
make run L=1      # run lesson 1. Quit QEMU with Ctrl-A then X
```

Debugging needs two terminals:

```sh
# terminal 1: start the CPU frozen at the reset vector
make debug L=1

# terminal 2: attach GDB
make gdb L=1
(gdb) stepi       # execute one instruction
(gdb) regs        # all core registers + decoded CPSR
```

Other targets: `make dis L=N` (disassembly), `make clean`.
`build/lessonN.map` shows where the linker put every symbol.

### Live register viewer (one terminal, no typing `regs`)

```sh
make view L=1
```

![armview](tools/armview-screenshot.png)

`tools/armview.py` starts QEMU (paused at reset) and GDB together and shows
every register on one screen. Each time the CPU stops (`si`, `ni`, a
breakpoint, Ctrl-C) all panels refresh by themselves, and anything that
changed since the previous stop is shown in **yellow**.

| Panel | Shows |
|---|---|
| Core registers | r0-r15 |
| CPSR / banked | decoded flags and masks, current mode (`>`), SP and LR of every mode. User and System mode share one SP and LR, so they share a row: it reads `SYS`, or `USR` while the CPU is in User mode. On terminals 130+ wide, also each mode's SPSR (`--` for USR/SYS, which have none) |
| System registers | SCTLR decoded (MMU, caches, alignment), VBAR, TTBR0, TTBCR, DACR, PAR, fault registers with the fault decoded |
| Disassembly | instructions around PC (green row), each one's raw encoding (hex or binary), breakpoints (`*`), the source line |
| Stack | memory from SP upward; `:mem EXPR` shows any other address |
| GDB console / UART | GDB output and what your program prints |

Type any GDB command at the `(gdb)` prompt at the bottom. Pressing Enter on an
empty line repeats the last command, so `si` then Enter, Enter, Enter steps
through the code.

| Key | Action |
|---|---|
| F7 / F8 | `stepi` / `nexti` |
| F5 | `continue` |
| F6 or Ctrl-C | stop a running CPU |
| F9 | reset the board (CPU back to `0x0`) |
| F3 | encoding column: hex → binary → hidden (or `:raw hex`, `:raw bin`, `:raw off`) |
| F4 | auto-step: one `stepi` every 300 ms (`:speed 100` to change) |
| F12 | full explanation of the next instruction plus its cheat-sheet entry, in the console |
| F2 | reload after you rebuild (`make` in another terminal, then F2). Breakpoints are kept |
| Tab | page with *every* register GDB knows (all CP15, d0-d31 ...) |
| PgUp / PgDn | scroll the console, or the all-registers page |
| F1 | help, F10 or `quit` exits |

The encoding column shows each instruction exactly as the CPU fetches it, in
the same form as `objdump -d`: one 32-bit word for ARM (`E59F0080`), 16-bit
halfwords for Thumb (`2105`, or `F8DF 200C` for a 32-bit Thumb-2
instruction). Memory is little-endian, so these are the bytes in memory read
backwards: `E59F0080` is stored as `80 00 9F E5`. In binary mode
(`1110 0101 1001 1111 ...`) the first nibble of an ARM instruction is its
condition code, so `1110` = AL (always) for almost every line.

When the CPU changes mode, the status bar says so, for example
`mode SYS -> ABT (data abort: alignment fault at 0x40000001)`.

#### What the next instruction will do

Under the highlighted row, armview spells out what the instruction is about
to do, using the **current** register and memory values:

```
=> 0x00000108 E3500001  <factorial+4>   cmp r0, #1
   ↳ flags ← r0 − 1 = 0xA − 1 = 9
     N=0 Z=0 C=1 V=0  →  r0 > 1 (signed and unsigned)
     CMP: Sets NZCV from Rn − Op2. Follow with BEQ, BHI, BLT...
```

| Line | Shows |
| --- | --- |
| first (bold) | the operation as a formula, then with the real values, then the result |
| second (green) | side effects: flags, write-back, SP, where a branch goes |
| third (magenta) | the matching line from the cheat sheet |
| red | warnings: a condition that is false (`SKIPPED: LS needs C=0 or Z=1, but C=1 Z=0`), an alignment fault, an unreadable address, divide by zero |

It covers arithmetic, logic, shifts and compares (with the exact NZCV result),
multiply/divide, DSP and saturating instructions, packed byte/halfword maths,
bit fields, loads and stores (address, value read or written, write-back),
`LDM`/`STM`/`PUSH`/`POP`, branches (taken or not, return address), mode
changes and banked registers, CP15 access (register name, SCTLR bit changes),
exceptions, and VFP floating point. NEON instructions get a per-lane formula.

The predictions were checked against QEMU: about 20,000 single-steps of random
ARM and Thumb programs plus all four lessons, comparing every register, the
flags, memory and the next PC.

- `F12` or `:ref` prints everything into the console: the full explanation plus
  the cheat-sheet syntax, description and example.
- `:ref smlad` looks up any instruction.
- `:explain off` hides the lines (`--no-explain` starts that way).

The reference text comes from `tools/isa-reference.md`, the cheat sheet as
Markdown. Edit it and your changes show up the next time armview starts. Use
`--ref FILE` or `$ARMVIEW_REF` to point at another copy. Without the file,
the formula lines still work; only the reference line is missing.

**Use it on your own programs.** Give it any ARMv7 ELF. It makes the `.bin`
for QEMU itself, so the ELF/BIN mix-up can't happen:

```sh
python3 tools/armview.py ~/my_project/boot.elf
python3 tools/armview.py boot.elf --cpu cortex-a7 --mem 256M
python3 tools/armview.py boot.elf --pc-color cyan    # next-instruction row colour: green (default), cyan, yellow, white, magenta, orange
```

To run it from anywhere as `armview`:

```sh
mkdir -p ~/.local/bin ~/.local/share/armview
cp tools/armview.py ~/.local/bin/armview
cp tools/isa-reference.md ~/.local/share/armview/    # the cheat sheet for the reference lines
cp tools/armcache.c tools/qemu-plugin.h ~/.local/share/armview/   # the cache model (--cache)
chmod +x ~/.local/bin/armview      # open a new terminal, then: armview boot.elf
```

Notes:

- Needs only Python 3 (already in WSL Ubuntu), `qemu-system-arm`,
  `gdb-multiarch` and `arm-none-eabi-objcopy`. No pip packages.
- Use a terminal of at least 120x30 (maximise Windows Terminal). It works down
  to 90x24 with less detail; at 40+ rows it also shows FIQ r8-r12 and the decoded fault.
- The VS Code terminal grabs F1 and some other F-keys. There, type the commands
  instead (`si`, `ni`, `c`, `reset`, `reload`), or use Windows Terminal.
- Registers can only be read while the CPU is stopped, so during `continue`
  the panels show the last stop. Use F4 auto-step to watch code run.
- The banked SP/LR column is read by briefly switching CPSR.mode from the
  debugger and switching it back. `--no-banked` (or `:banked off`) turns that off.
- QEMU's GDB connection has no SPSR register. To show it anyway, armview has
  the CPU run one `mrs r0, spsr` at each stop, in each mode that has an SPSR:
  it writes that instruction over the one at PC, single-steps it, reads r0, and
  puts back the instruction, PC and r0. GDB never sees that step, so
  breakpoints and `continue` behave as usual. It adds about 20 ms per stop.
  `:spsr off` (or `--no-spsr`) turns it off. The column needs a terminal at
  least 130 wide; inside a Thumb IT block it shows the last value read.
  Right after a `wfi` or `wfe` the CPU is asleep and can't step until an
  interrupt arrives, so the column shows `?` there.

#### Cache model (`--cache`)

QEMU doesn't model caches: every access goes straight to memory. With
`--cache`, armview loads a small QEMU plugin (`tools/armcache.c`) that sends
every instruction fetch and data access through a model of the Cortex-A15's
caches, and shows the result in a **Cache model** panel between the console
and the UART:

```sh
python3 tools/armview.py build/lesson4.elf --cache
python3 tools/armview.py boot.elf --cache --l2 1M --l2-ways 16
```

| Cache | Model |
|---|---|
| L1I | 32 KB, 2-way, 64-byte lines (instruction fetches, one lookup per instruction) |
| L1D | 32 KB, 2-way, 64-byte lines (loads and stores by physical address) |
| L2 | unified; the chip maker picks the size, so it's `--l2` (default 2M) and `--l2-ways` (default 16) |

All three use LRU replacement and are write-back with write-allocate. Device
memory such as the UART is never cached.

What you see:

- **The panel:** accesses, hits, misses, hit rate and dirty write-backs per
  level (yellow = changed by the last step), uncached accesses, write-backs to
  memory, and what the **last instruction** did. For example
  `load 0x40000000 L1D miss, L2 hit (set 0 way 1)`, then the line it evicted
  and whether that line was dirty.
- **A prediction under the next instruction's explanation**, for loads and
  stores: `cache: store 0x40000000 will miss L1D (set 0); L2 miss: from memory; evicts ...`.
- `:cache ADDR` shows where an address sits in each cache and what else is in
  its set (`*` = dirty). It follows the MMU, so `:cache 0x80000000` in Lesson 4
  finds the line at physical 0x40000000.
- `:cache on` keeps the caches on whatever SCTLR says (handy in lessons 1-3,
  where the MMU is off). `:cache follow` goes back. `:cache reset` empties them
  and zeroes the counts (F9 does that too: an A15 invalidates its caches at
  reset). `:cache zero` zeroes only the counts.

By default the caches **follow SCTLR**, as on the real chip. Data is cached
only with the MMU and the data cache on (`SCTLR.M = 1`, `SCTLR.C = 1`; with the
MMU off, ARMv7 treats data accesses as Strongly-ordered). Instructions are
cached when `SCTLR.I = 1`. In Hyp mode it's HSCTLR instead; QEMU's GDB doesn't
show HSCTLR, so the model assumes its reset state (off). In Lesson 4 you can
watch every access count as uncached until `enable_mmu` writes SCTLR, and then
the caches start filling.

Cache maintenance is modelled: `ICIALLU`, `DCIMVAC`, `DCCMVAC`, `DCCMVAU`,
`DCCIMVAC`, `ICIMVAU`, and the set/way forms `DCISW`, `DCCSW`, `DCCISW`.
Invalidating a dirty line shows **DIRTY DATA LOST** in red: on a real chip,
that write would never reach memory.

Limits, so you know what the numbers mean:

1. **It counts; it doesn't change what the program reads.** The model runs
   beside QEMU's emulation. A missing clean or invalidate still won't give you
   stale data in QEMU; the panel shows where it would matter.
2. **Step over SCTLR writes and maintenance by address or set/way** (F7). QEMU
   8.2's plugin API can't read CPU registers, so armview hands the plugin the
   register value just before each step. If one of these instructions runs
   during a `continue`, the panel says so: the maintenance op isn't applied,
   or the counts used the old SCTLR until the next stop. `ICIALLU`/`ICIALLUIS`
   need no register and always work.
3. **No timing.** A miss doesn't slow anything down.
4. **Approximate.** The real A15 has prefetchers, and its replacement policy
   isn't exactly LRU, so real hit rates differ somewhat. Single core only.

Setup: the plugin is compiled the first time you use `--cache`, into
`~/.cache/armview/`. That needs:

- **A C compiler:** `sudo apt install gcc`.
- **A QEMU built with plugin support.** armview checks this first and tells you
  if yours isn't. The xPack QEMU 8.2.6 (section 1) has it. If your distribution's
  `qemu-system-arm` doesn't, keep it for everything else and point armview at
  the xPack one:
  `armview boot.elf --cache --qemu ~/xpack-qemu-arm-8.2.6-1/bin/qemu-system-arm`
- **The plugin header `qemu-plugin.h`.** A copy for QEMU 8.x ships in `tools/`.
  armview prefers the one that came with your QEMU, if it has one. For a QEMU
  9 or newer whose plugin API has moved on, put that QEMU's own header next to
  `armview.py`.

If something is missing, armview says what and runs without the model. You can
also use the plugin without armview:
`qemu-system-arm ... -plugin armcache.so,out=FILE,l2=2097152:16:64`.

---

## 3. The board

```
Address        What                       Used for
-------------  -------------------------  ------------------------------------
0x0000_0000    Flash, 64 MB (read-only)   vector table, code, constants, .data initial values
0x0900_0000    PL011 UART                 printing (our only output)
0x4000_0000    RAM, 128 MB                .data, .bss, stacks, RAM vector table, page table
```

How the image is laid out (`common/linker.ld`):

```
FLASH 0x0000_0000                    RAM 0x4000_0000
┌────────────────────┐               ┌─────────────────────┐
│ .vectors (reset)   │               │ .data  ◄──── copied │──┐
│ .text  (code)      │               │ .bss   (zeroed)     │  │ init_ram
│ .rodata (strings)  │               │ page table (L4)     │  │
│ .data load image ──┼───────────────┘                     │  │
└────────────────────┘               │ stacks: SVC SYS UND │◄─┘
                                     │         ABT IRQ FIQ │ init_stacks
                                     └─────────────────────┘
```

---

## 4. Project layout

```
common/platform.h     addresses, mode numbers, SCTLR bits
common/linker.ld      memory regions and section placement
common/uart.S         print routines (leaf functions, no stack needed)
common/startup.S      init_stacks, init_ram          <- read in Lesson 2
common/exceptions.S   RAM vector table, VBAR, handlers, register dump <- Lesson 3
lessonN-*/boot.S      each lesson's reset vector table and main code
gdb/debug.gdb         GDB setup + custom commands
tools/armview.py      live register viewer (QEMU + GDB in one screen)
tools/isa-reference.md  the instruction cheat sheet armview quotes
tools/armcache.c      cache model plugin for armview --cache
tools/qemu-plugin.h   QEMU's plugin API header (GPL-2.0-or-later), to build armcache.c
```

Every lesson links all of `common/`. Each lesson's `boot.S` starts with a
comment block explaining its goal and what to try in GDB.

---

## 5. Lessons

### Lesson 1: Reset (`lesson1-reset/boot.S`)

The vector table sits at `0x0`. Only the reset slot does anything; the other
seven are `b .` (branch to self), because no exceptions are expected yet.
There is no RAM setup and no stack, so the code only calls leaf routines.

Expected output (abridged):

```
CPSR  = 0x600001D3   mode: SVC (supervisor)
MIDR  = 0x414FC0F0
SCTLR = 0x00C50078
VBAR  = 0x00000000
address of 'here' = 0x0000007C   PC read at 'here' = 0x00000084
```

What it tells you:

- `CPSR ... 0x1D3`: mode `0x13` = SVC, I and F bits set (IRQ and FIQ masked). This is the reset state.
- `SCTLR` bit 0 = 0: MMU off. Bits 2 and 12 = 0: caches off.
- `PC` reads 8 bytes ahead of the instruction in ARM state.

**In GDB:** `make debug L=1`, then `make gdb L=1`:

```
(gdb) info registers pc       # 0x0: the very first instruction
(gdb) stepi                   # the branch to reset_handler
(gdb) cpsr                    # decoded reset state
(gdb) sctlr                   # MMU/caches off
(gdb) stepi 20                # keep stepping and watch registers change
```

**Exercises:**

1. Change the first vector to `b .` and run in GDB. Where does the CPU sit?
2. Print `CTR` (`mrc p15, 0, r1, c0, c0, 1`) and work out the cache line size from it.
3. Switch `.arm` to `.thumb` for one routine and see what `mov r5, pc` reports.

### Lesson 2: Modes, banked registers, stacks (`lesson2-modes-stacks/boot.S`)

Read `common/startup.S` first. It sets a stack for each mode by switching
CPSR into that mode and writing `sp`, then copies `.data` and clears `.bss`.

Expected output (abridged):

```
  FIQ sp = 0x40006080
  IRQ sp = 0x40005080
  ...
  SVC sp = 0x40001080
  'magic' lives at 0x40000000   value = 0xCAFEF00D
  'zeroed' (.bss) = 0x00000000
  10!        = 0x00375F00
```

**In GDB:**

```
(gdb) break after_setup
(gdb) continue
(gdb) banked                  # SP and LR of every mode at once
(gdb) x/wx &magic             # .data variable, now in RAM
(gdb) break fact_base
(gdb) continue
(gdb) x/24wx $sp              # 10 saved {r4, lr} pairs: the recursion on the stack
```

**Exercises:**

1. Comment out `bl init_ram`. What does `magic` read as now, and why?
2. Shrink `STACK_SIZE` to `0x40` (in both `platform.h` and `linker.ld`) and
   run `factorial(10)`. The SVC stack is the lowest one, so watch `$sp` in GDB
   walk below `_stack_bottom` and over your `.bss` variables. Nothing stops it.
3. Make `init_stacks` leave IRQ and FIQ unmasked. Why is that dangerous before
   handlers exist?

### Lesson 3: Exceptions (`lesson3-exceptions/boot.S`)

Read `common/exceptions.S` first. `install_vectors` copies a table of
`ldr pc, [pc, #24]` slots plus handler addresses into RAM, then points VBAR
at it. The main code switches to SYS mode, loads `0x11111111`,
`0x22222222`, ... into r1-r12, and triggers three exceptions.

Expected output (one of the three):

```
>>> DATA ABORT exception
  instruction at     = 0x0000012C
  DFSR (fault status)= 0x00000001   (alignment fault)
  DFAR (fault addr)  = 0x40000001
  r0  = 0x00000000   r1  = 0x40000001   r2  = 0x22222222   r3  = 0x33333333
  ...
  SPSR = 0x600001DF   interrupted mode: SYS (system)
  CPSR = 0x600001D7   handler mode:     ABT (abort)
```

Things to notice:

- The register values survive: the handler saves them, prints them, restores them.
- **SPSR** holds the CPSR of the interrupted code (SYS, `0x1F`).
- Each handler fixes up LR differently before returning (table in `exceptions.S`).
- The main code runs in SYS mode so that `svc` doesn't overwrite its own LR.

**In GDB:**

```
(gdb) break test_svc
(gdb) continue
(gdb) regs                    # SYS mode, patterns in r1-r12
(gdb) stepi                   # take the exception
(gdb) cpsr                    # now SVC mode, I masked
(gdb) p/x $lr                 # address after the svc
(gdb) x/2i $VBAR+8            # the RAM vector slot that was used
(gdb) break exc_dabt
(gdb) continue
(gdb) fault                   # DFSR/DFAR before the handler prints them
```

**Exercises:**

1. Change the data abort return from `sub lr, lr, #4` to `#8`. What happens and why?
2. Execute a floating-point instruction: put `.fpu neon-vfpv4` above it, then
   `vadd.f32 s0, s0, s1`. The FPU is off at reset, so it raises Undefined
   Instruction. Then enable it (CPACR bits 20-23, then FPEXC.EN via `vmsr fpexc`)
   and run it again.
3. Make the SVC handler return a value: put `svc_number * 2` into the saved r0
   slot in the frame (`str rX, [r4]`) and print r0 after the `svc`.

### Lesson 4: Page tables and MMU (`lesson4-mmu/boot.S`)

Builds a 4096-entry table of 1 MB sections, enables the MMU and caches, then:

- maps VA `0x8000_0000` to the same physical RAM as VA `0x4000_0000`,
- writes through one address and reads through the other,
- asks the hardware to translate (`ATS1CPR` → `PAR`),
- takes a translation fault (unmapped VA) and a permission fault (AP = no access).

Expected output (abridged):

```
  MMU is ON. SCTLR    = 0x00C5187D
  VA 0x40000000   holds 0x12345678
  VA 0x80000000   holds 0x12345678
  hardware translation of alias (PAR) = 0x40000200
  DFSR (fault status)= 0x00000005   (translation fault, section)
  DFSR (fault status)= 0x0000000D   (permission fault, section)
```

**In GDB:**

```
(gdb) break mmu_now_on
(gdb) continue
(gdb) sctlr                   # M, C, Z, I now ON
(gdb) sysregs                 # TTBR0, TTBCR, DACR, VBAR ...
(gdb) va2pa 0x80000000        # → 0x40000000
(gdb) x/4wx 0x80000000        # GDB reads through the MMU
(gdb) x/wx (int)&ttb + 0x800*4   # the raw descriptor for VA 0x80000000
```

To see the identity-mapping requirement for yourself, break on `enable_mmu`
and `stepi` across the `mcr ... c1, c0, 0` that sets SCTLR.M.

**Exercises:**

1. Remove the flash mapping (0x000-0x03F). Predict the result, then run it.
   (Hint: what does the very next instruction fetch need?)
2. Map VA `0xC000_0000` to the UART and print through that address instead.
3. Make the flash sections read-only (set AP[2], bit 15) and try writing to `0x0`.
4. Jump to the unmapped VA: `ldr pc, =0xA0000000`. This time it is a
   *prefetch* abort (the fetch failed, not a load). Use `fault` to see IFSR/IFAR.
5. Replace one 1 MB section with a second-level table of 4 KB pages.

---

## 6. GDB cheat sheet

Custom commands from `gdb/debug.gdb` (`help user-defined` lists them):

| Command | Shows |
|---|---|
| `regs` | r0-r15 + decoded CPSR |
| `cpsr` | flags N Z C V, masks A I F, ARM/Thumb, mode name |
| `banked` | SP and LR of every mode, plus FIQ's private r8-r12 |
| `sysregs` | MIDR, SCTLR, VBAR, TTBR0, TTBCR, DACR, PAR, CPACR, CTR, CLIDR + fault registers |
| `sctlr` | MMU, alignment, caches, branch prediction, vector location |
| `fault` | DFSR, DFAR, IFSR, IFAR |
| `va2pa ADDR` | virtual → physical through the current page tables |

Built-in commands worth knowing:

| Command | Does |
|---|---|
| `stepi` / `si` | one instruction (follows `bl`) |
| `nexti` / `ni` | one instruction (steps over `bl`) |
| `break label` / `hbreak label` | software / hardware breakpoint |
| `continue` / `c` | run to the next breakpoint |
| `info registers` | core registers |
| `info all-registers` | everything, including VFP/NEON and every CP15 register |
| `p/x $SCTLR` | any system register by name |
| `p/t $cpsr` | CPSR in binary |
| `x/8wx ADDR` | 8 words of memory in hex |
| `x/10i $pc` | disassemble the next 10 instructions |
| `layout regs` | split screen with live registers (if your GDB has TUI) |
| `monitor info registers` | QEMU's own register view |
| `monitor info mtree` | QEMU's physical memory map |

`banked` works by changing CPSR.mode from GDB and switching it back. Use it
only after `init_stacks` has run, otherwise every SP is just 0.

---

## 7. Troubleshooting

| Symptom | Likely cause |
|---|---|
| `--cache`: "built without plugin support" or "didn't load the cache plugin" | Download the xPack QEMU 8.2.6 and add `--qemu PATH/bin/qemu-system-arm`. "no C compiler": `sudo apt install gcc` |
| No output at all | Wrong board flags. Use `-M virt -cpu cortex-a15 -bios file.bin` (the Makefile does this) |
| `make gdb` says "Connection refused" | Start `make debug L=N` in the other terminal first |
| GDB shows `??` instead of labels | You loaded the `.bin`. Use the `.elf` (the Makefile does) |
| `Error: bad immediate value for offset` | Offset too big for one instruction. Add it with `add` first |
| `invalid literal constant: pool needs to be closer` | Add `.ltorg` after a nearby `b` or `bx lr` |
| Hangs after enabling the MMU | The code you are running is not identity mapped |

---

## 8. From QEMU to real hardware

The same ARMv7 concepts apply to real boards, with differences you'll have to
handle yourself:

- **UART:** must be configured (clocks, baud rate, pin functions). QEMU's works
  out of the box.
- **RAM:** on real SoCs, DDR must be initialised before use, usually by a boot
  ROM or first-stage loader.
- **Where you start:** a Raspberry Pi 2 (Cortex-A7) is started by GPU firmware,
  which loads your image into RAM (in 32-bit mode, `kernel7.img`). You never
  see the true reset. A BeagleBone Black (Cortex-A8) runs a ROM bootloader first.
- **Caches:** QEMU doesn't model them. On hardware, the invalidation and barrier
  sequence in `enable_mmu` really matters; Cortex-A9 also needs a data-cache
  invalidate by set/way before enabling.
- **Debugging:** use JTAG + OpenOCD + GDB instead of QEMU's GDB server. The
  custom GDB commands that read system registers by name depend on QEMU, so on
  hardware read them with `mrc` in your code or through OpenOCD.

## References

- ARM Architecture Reference Manual, ARMv7-A and ARMv7-R edition (ARM DDI 0406):
  the definitive source for every register and instruction used here.
- ARM Cortex-A Series Programmer's Guide (ARM DEN 0013): the readable companion.
- Cortex-A15 Technical Reference Manual: reset values and implementation details.
