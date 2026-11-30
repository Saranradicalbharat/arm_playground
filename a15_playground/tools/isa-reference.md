# ARMv7-A Instruction Set Cheat Sheet (Cortex-A15)

Nov 21, 2026 · @Sarankumar Palaniappan

Every ARMv7-A instruction a Cortex-A15 runs, grouped by job: syntax, what it does, flags it changes, and the gotchas. Covers ARM (A32) and Thumb-2 (T32), plus the A15 extensions: integer divide, Virtualization, Security, LPAE, VFPv4 and NEON.

## 1. How to read this sheet

Each row gives an instruction's syntax, what it does, and a real example. Every example was assembled with GNU as (`arm-none-eabi-as -mcpu=cortex-a15 -mfpu=neon-vfpv4`, `.syntax unified`) in both ARM and Thumb mode. **ARM only** or **Thumb only** marks an instruction missing from one instruction set; everything unmarked exists in both.

### Notation

| Symbol | Meaning |
| --- | --- |
| `{S}` | Optional: update the NZCV flags from the result (`adds`, `subs`, `movs`) |
| `{cond}` | Optional condition suffix (`addeq`, `bne`). See the table below |
| `Rd`, `Rn`, `Rm` | Destination, first source, second source register |
| `Rt`, `Rt2` | Register transferred by a load or store |
| `Ra`, `RdLo`, `RdHi` | Accumulator; low and high halves of a 64-bit result |
| `Rs` | Register holding a shift amount |
| `Op2` | Flexible second operand: immediate, register, or shifted register (below) |
| `#imm` | Immediate constant. `<label>` is a PC-relative address |
| `{...}` in a register list | Register list, e.g. `{r4-r7, lr}` |

### Condition codes

In ARM code almost every instruction can carry a condition. In Thumb code only `B<cond>` can; everything else needs an `IT` block (section 8).

| Suffix | Meaning | True when |
| --- | --- | --- |
| `EQ` | Equal | Z = 1 |
| `NE` | Not equal | Z = 0 |
| `CS` / `HS` | Carry set / unsigned higher or same | C = 1 |
| `CC` / `LO` | Carry clear / unsigned lower | C = 0 |
| `MI` | Negative | N = 1 |
| `PL` | Positive or zero | N = 0 |
| `VS` | Overflow | V = 1 |
| `VC` | No overflow | V = 0 |
| `HI` | Unsigned higher | C = 1 and Z = 0 |
| `LS` | Unsigned lower or same | C = 0 or Z = 1 |
| `GE` | Signed greater or equal | N = V |
| `LT` | Signed less than | N ≠ V |
| `GT` | Signed greater than | Z = 0 and N = V |
| `LE` | Signed less or equal | Z = 1 or N ≠ V |
| `AL` | Always (the default, never written) | always |

### Flags in the APSR

| Flag | Set to |
| --- | --- |
| N | Bit 31 of the result (negative when read as signed) |
| Z | 1 if the result is zero |
| C | Add: carry out (unsigned overflow). Subtract and compare: NOT borrow, so C = 1 means Rn ≥ Op2 unsigned. Logical ops and moves with a shifted Op2: the last bit shifted out |
| V | Signed overflow of an add or subtract |
| Q | Sticky saturation flag. Set by `QADD`, `SSAT`, `SMLAxy` etc. Never cleared by hardware; clear it with `msr APSR_nzcvq, Rn` |
| GE\[3:0\] | Per-lane results of parallel add/subtract (section 6), consumed by `SEL` |

Only instructions with `S` (and compares, which always set flags) change NZCV. Logical instructions leave V alone.

### Operand2: what the second operand can be

| Form | Example | Notes |
| --- | --- | --- |
| Immediate | `#0xFF` | ARM: an 8-bit value rotated right by an even amount, so `0x3FC` and `0xF000000F` work but `0x101` doesn't. Thumb: an 8-bit value shifted left by any amount, or the patterns `0x00XY00XY`, `0xXY00XY00`, `0xXYXYXYXY` |
| Register | `r2` | Plain register |
| Shift by constant | `r2, lsl #2` | `LSL #0-31`, `LSR #1-32`, `ASR #1-32`, `ROR #1-31`, `RRX` (rotate right 1 through carry) |
| Shift by register | `r2, lsl r3` | **ARM only.** Uses the bottom byte of `Rs` |

If an immediate doesn't fit, the assembler quietly flips `MOV`↔`MVN`, `ADD`↔`SUB`, `AND`↔`BIC` or `CMP`↔`CMN` when that makes it fit (`mov r0, #-1` becomes `mvn r0, #0`). Otherwise use `MOVW`/`MOVT` or `ldr r0, =value`.

### Reading and writing PC

- Reading PC as an operand gives the current instruction's address **+ 8 in ARM**, **+ 4 in Thumb**. Thumb literal loads and `ADR` first round that down to a multiple of 4.
- `BX`, `BLX`, and loads into PC (`LDR pc`, `LDM`/`POP` with pc) switch instruction set using bit 0 of the address: 1 = Thumb, 0 = ARM. In ARM state, data-processing writes to PC (`mov pc, r0`) switch too; in Thumb state they don't.

### Register roles (AAPCS calling convention)

| Register | Alias | Role |
| --- | --- | --- |
| r0-r3 | a1-a4 | Arguments and return value (r0, or r0:r1 for 64-bit). Caller-saved |
| r4-r8, r10 | v1-v5, v7 | Callee-saved: a function must restore them |
| r9 | v6, sb | Platform register (TLS or static base) or callee-saved |
| r11 | fp, v8 | Frame pointer in ARM code; callee-saved |
| r12 | ip | Scratch, used by linker veneers between functions |
| r13 | sp | Stack pointer, full-descending, 8-byte aligned at every public call |
| r14 | lr | Return address written by `BL`/`BLX` |
| r15 | pc | Program counter |
| s0-s15 / d0-d7 |  | FP arguments and return value (hard-float ABI). Caller-saved |
| d8-d15 |  | Callee-saved |
| d16-d31 |  | Caller-saved |

### ARM vs Thumb-2 on the Cortex-A15

- **ARM (A32)**: every instruction 32 bits, every instruction conditional, register-specified shifts available.
- **Thumb-2 (T32)**: a mix of 16- and 32-bit instructions with almost the same power, typically 25-30% smaller code. Conditions need `IT`, and some registers (SP, PC) are restricted in many instructions.
- Switch between them with `BX`/`BLX` (bit 0 of the target). Write `.syntax unified` and one source file assembles for either. The A15 runs both at full speed.

## 2. Data processing

These do the everyday arithmetic and logic on registers. All of them take an `Op2` (section 1), and all except compares take an optional `S` to set flags.

### Arithmetic

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `ADD` | `ADD{S}{cond} Rd, Rn, Op2` | Rd = Rn + Op2. With S: N, Z, C (unsigned carry), V (signed overflow). Thumb also has `ADDW Rd, Rn, #0-4095` for a plain 12-bit constant | `add r0, r1, r2, lsl #2` (r0 = r1 + r2×4) |
| `ADC` | `ADC{S}{cond} Rd, Rn, Op2` | Rd = Rn + Op2 + C. Chains a carry from the previous add: `adds` the low words, then `adc` the high words for 64-bit math | `adc r1, r1, r3` |
| `SUB` | `SUB{S}{cond} Rd, Rn, Op2` | Rd = Rn − Op2. With S, C = 1 means no borrow. Thumb also has `SUBW` with a 12-bit constant | `subs r0, r0, #1` (count down, sets Z at 0) |
| `SBC` | `SBC{S}{cond} Rd, Rn, Op2` | Rd = Rn − Op2 − NOT(C). High word of a 64-bit subtract after `subs` on the low word | `sbc r1, r1, r3` |
| `RSB` | `RSB{S}{cond} Rd, Rn, Op2` | Reverse subtract: Rd = Op2 − Rn. Useful because only Op2 can be a constant or shifted register | `rsb r0, r0, #0` (negate) · `rsb r0, r1, r1, lsl #3` (r1×7) |
| `RSC` | `RSC{S}{cond} Rd, Rn, Op2` | **ARM only.** Rd = Op2 − Rn − NOT(C). High word of a 64-bit negate after `rsbs` | `rsc r1, r1, #0` |
| `ADR` | `ADR{cond} Rd, <label>` | Rd = address of label, computed from PC at run time (assembles to `ADD`/`SUB Rd, pc, #imm`), so it is position-independent. Range about ±4 KB in Thumb-2, less in ARM where the offset must fit Op2 | `adr r0, label` |

### Logical

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `AND` | `AND{S}{cond} Rd, Rn, Op2` | Rd = Rn AND Op2. Keeps only the bits set in Op2. With S: N, Z, and C from the shifter | `and r0, r0, #0xFF` (low byte) |
| `ORR` | `ORR{S}{cond} Rd, Rn, Op2` | Rd = Rn OR Op2. Sets bits | `orr r0, r0, #0x80000000` |
| `EOR` | `EOR{S}{cond} Rd, Rn, Op2` | Rd = Rn XOR Op2. Toggles bits | `eor r0, r0, r1` |
| `BIC` | `BIC{S}{cond} Rd, Rn, Op2` | Bit clear: Rd = Rn AND NOT Op2. Clears the bits set in Op2 | `bic r0, r0, #0x1F` (clear mode bits) |
| `ORN` | `ORN{S}{cond} Rd, Rn, Op2` | **Thumb only.** Rd = Rn OR NOT Op2 | `orn r0, r1, r2` |

### Moves and constants

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `MOV` | `MOV{S}{cond} Rd, Op2` | Rd = Op2. `MOV` with a shifted register is the same as `LSL`/`LSR`/etc., which is the preferred spelling | `mov r0, #42` · `mov r0, r1` |
| `MVN` | `MVN{S}{cond} Rd, Op2` | Rd = NOT Op2 (bitwise invert) | `mvn r0, #0` (r0 = 0xFFFFFFFF) |
| `MOVW` | `MOVW{cond} Rd, #imm16` | Rd = 16-bit constant, top half cleared. Never sets flags | `movw r0, #0x5678` |
| `MOVT` | `MOVT{cond} Rd, #imm16` | Writes the top 16 bits, keeps the bottom 16. `MOVW` + `MOVT` builds any 32-bit constant in two instructions with no literal pool; for a symbol use `#:lower16:sym` and `#:upper16:sym` | `movt r0, #0x1234` (with the line above: r0 = 0x12345678) |

### Shifts and rotates

These are aliases of `MOV` with a shifted operand. With S, C receives the last bit shifted out. The amount is a constant or, in both ARM and Thumb, a register (bottom byte used: LSL and LSR by 32 or more give 0, ASR gives all copies of the sign bit, ROR wraps around).

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `LSL` | `LSL{S}{cond} Rd, Rm, #0-31` or `Rs` | Logical shift left, zeros in at the bottom. Multiplies by 2^n | `lsl r0, r1, #3` (r1×8) |
| `LSR` | `LSR{S}{cond} Rd, Rm, #1-32` or `Rs` | Logical shift right, zeros in at the top. Unsigned divide by 2^n | `lsr r0, r1, #8` |
| `ASR` | `ASR{S}{cond} Rd, Rm, #1-32` or `Rs` | Arithmetic shift right, copies of the sign bit in at the top. Signed divide by 2^n, rounding toward −∞ | `asr r0, r1, #31` (0 or −1: a sign mask) |
| `ROR` | `ROR{S}{cond} Rd, Rm, #1-31` or `Rs` | Rotate right: bits out at the bottom come back in at the top | `ror r0, r1, #16` (swap halfwords) |
| `RRX` | `RRX{S}{cond} Rd, Rm` | Rotate right by one through carry: Rd = C in bit 31, Rm\[31:1\] below it. With S, C = old Rm bit 0. Used for multi-word right shifts | `rrx r0, r1` |

### Compares (always set flags, write no register)

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `CMP` | `CMP{cond} Rn, Op2` | Sets NZCV from Rn − Op2. Follow with `BEQ`, `BHI`, `BLT`... | `cmp r0, #10` |
| `CMN` | `CMN{cond} Rn, Op2` | Compare negative: sets flags from Rn + Op2. Compares against a negative constant | `cmn r0, #1` (Z = 1 when r0 = −1) |
| `TST` | `TST{cond} Rn, Op2` | Sets N, Z (and C from the shifter) from Rn AND Op2. Tests whether bits are set | `tst r0, #0x80` then `bne` = bit 7 set |
| `TEQ` | `TEQ{cond} Rn, Op2` | Sets N, Z from Rn XOR Op2, leaving V alone. Equality test; also, N = 1 when two values differ in sign | `teq r0, r1` |

In Thumb, 16-bit encodings only reach r0-r7; the assembler picks a 32-bit encoding automatically when you use r8-r12 or a larger constant.

## 3. Multiply and divide

The Cortex-A15 has hardware divide in both ARM and Thumb, plus 32×32 multiplies with 32- or 64-bit results. The low 32 bits of a product are the same for signed and unsigned inputs, so `MUL`, `MLA` and `MLS` have no signed variants.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `MUL` | `MUL{S}{cond} Rd, Rn, Rm` | Rd = low 32 bits of Rn × Rm. With S: N and Z only (C and V unchanged). The 16-bit Thumb `MULS` needs Rd = Rm | `mul r0, r1, r2` |
| `MLA` | `MLA{S}{cond} Rd, Rn, Rm, Ra` | Multiply-accumulate: Rd = Ra + Rn × Rm (low 32 bits). The S form is ARM only | `mla r0, r1, r2, r3` |
| `MLS` | `MLS{cond} Rd, Rn, Rm, Ra` | Multiply-subtract: Rd = Ra − Rn × Rm. Gives a remainder after a divide | `mls r0, r1, r2, r3` |
| `UMULL` | `UMULL{S}{cond} RdLo, RdHi, Rn, Rm` | Unsigned 32×32 → 64: RdHi:RdLo = Rn × Rm. The S form (N, Z) is ARM only | `umull r0, r1, r2, r3` |
| `UMLAL` | `UMLAL{S}{cond} RdLo, RdHi, Rn, Rm` | Unsigned 64-bit accumulate: RdHi:RdLo += Rn × Rm | `umlal r0, r1, r2, r3` |
| `SMULL` | `SMULL{S}{cond} RdLo, RdHi, Rn, Rm` | Signed 32×32 → 64: RdHi:RdLo = Rn × Rm | `smull r0, r1, r2, r3` |
| `SMLAL` | `SMLAL{S}{cond} RdLo, RdHi, Rn, Rm` | Signed 64-bit accumulate: RdHi:RdLo += Rn × Rm | `smlal r0, r1, r2, r3` |
| `UMAAL` | `UMAAL{cond} RdLo, RdHi, Rn, Rm` | RdHi:RdLo = Rn × Rm + RdLo + RdHi, all unsigned. The result always fits in 64 bits, which makes it the core step of multi-precision (bignum, crypto) multiplication | `umaal r0, r1, r2, r3` |
| `SDIV` | `SDIV{cond} Rd, Rn, Rm` | Signed divide: Rd = Rn / Rm, rounded toward zero. Dividing by 0 gives 0 (no exception on ARMv7-A); 0x80000000 / −1 gives 0x80000000. No remainder output | `sdiv r0, r1, r2` |
| `UDIV` | `UDIV{cond} Rd, Rn, Rm` | Unsigned divide: Rd = Rn / Rm, rounded toward zero; divide by 0 gives 0 | `udiv r0, r1, r2` |

Remainder: `sdiv r0, r1, r2` then `mls r3, r0, r2, r1` leaves r3 = r1 − (r1 / r2) × r2. No multiply or divide instruction takes `Op2`: every operand is a register.

## 4. Signed DSP multiplies

These work on 16-bit halves of registers or keep the top of a 64-bit product, which is what fixed-point audio, filters and complex math need. In the names, `B` = bottom halfword (bits 15:0), `T` = top halfword (bits 31:16), `X` = swap the halves of Rm first, `R` = round. None set NZCV; the accumulating forms set the sticky **Q** flag if the 32-bit result overflows.

### Halfword multiplies

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `SMULxy` | `SMUL<B/T><B/T>{cond} Rd, Rn, Rm` | 16×16 → 32 signed: Rd = Rn.x × Rm.y, where x picks Rn's half and y picks Rm's half. Cannot overflow | `smultb r0, r1, r2` (top of r1 × bottom of r2) |
| `SMLAxy` | `SMLA<B/T><B/T>{cond} Rd, Rn, Rm, Ra` | Rd = Ra + Rn.x × Rm.y. Sets Q if the add overflows (the result still wraps) | `smlabb r0, r1, r2, r3` |
| `SMULWy` | `SMULW<B/T>{cond} Rd, Rn, Rm` | 32×16: Rd = top 32 bits of the 48-bit product Rn × Rm.y, i.e. (Rn × Rm.y) >> 16. Scales a 32-bit value by a Q15 coefficient | `smulwb r0, r1, r2` |
| `SMLAWy` | `SMLAW<B/T>{cond} Rd, Rn, Rm, Ra` | Rd = Ra + (Rn × Rm.y) >> 16. Sets Q on overflow | `smlawt r0, r1, r2, r3` |
| `SMLALxy` | `SMLAL<B/T><B/T>{cond} RdLo, RdHi, Rn, Rm` | 64-bit accumulate: RdHi:RdLo += Rn.x × Rm.y. No Q (wraps) | `smlalbb r0, r1, r2, r3` |

### Dual 16-bit multiplies (two products per instruction)

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `SMUAD{X}` | `SMUAD{X}{cond} Rd, Rn, Rm` | Rd = Rn.B × Rm.B + Rn.T × Rm.T. With X: Rn.B × Rm.T + Rn.T × Rm.B. Sets Q on overflow (only −32768² + −32768² can) | `smuadx r0, r1, r2` |
| `SMUSD{X}` | `SMUSD{X}{cond} Rd, Rn, Rm` | Rd = Rn.B × Rm.B − Rn.T × Rm.T (X swaps Rm's halves). Cannot overflow | `smusd r0, r1, r2` |
| `SMLAD{X}` | `SMLAD{X}{cond} Rd, Rn, Rm, Ra` | Rd = Ra + both products added. Two MACs of a 16-bit FIR filter in one instruction. Sets Q on overflow | `smlad r0, r1, r2, r3` |
| `SMLSD{X}` | `SMLSD{X}{cond} Rd, Rn, Rm, Ra` | Rd = Ra + Rn.B × Rm.B − Rn.T × Rm.T. Sets Q on overflow | `smlsd r0, r1, r2, r3` |
| `SMLALD{X}` | `SMLALD{X}{cond} RdLo, RdHi, Rn, Rm` | RdHi:RdLo += sum of both products (64-bit accumulator, no overflow worries) | `smlald r0, r1, r2, r3` |
| `SMLSLD{X}` | `SMLSLD{X}{cond} RdLo, RdHi, Rn, Rm` | RdHi:RdLo += Rn.B × Rm.B − Rn.T × Rm.T | `smlsld r0, r1, r2, r3` |

### Most-significant-word multiplies (Q31 fixed point)

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `SMMUL{R}` | `SMMUL{R}{cond} Rd, Rn, Rm` | Rd = top 32 bits of the signed 64-bit product Rn × Rm. R adds 0x80000000 first, rounding instead of truncating | `smmulr r0, r1, r2` |
| `SMMLA{R}` | `SMMLA{R}{cond} Rd, Rn, Rm, Ra` | Rd = top 32 bits of (Ra × 2^32 + Rn × Rm) | `smmla r0, r1, r2, r3` |
| `SMMLS{R}` | `SMMLS{R}{cond} Rd, Rn, Rm, Ra` | Rd = top 32 bits of (Ra × 2^32 − Rn × Rm) | `smmls r0, r1, r2, r3` |

Complex multiply with packed 16-bit values (real in the bottom half, imaginary in the top): `smusd r0, r1, r2` gives the real part ac − bd, and `smuadx r3, r1, r2` gives the imaginary part ad + bc.

## 5. Saturating arithmetic

Saturating instructions clamp a result to the largest or smallest representable value instead of wrapping around, the behaviour you want for audio samples and pixel values. When clamping happens they set the sticky **Q** flag (APSR bit 27), which stays set until you clear it.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `QADD` | `QADD{cond} Rd, Rm, Rn` | Rd = Rm + Rn, clamped to 0x7FFFFFFF (max) or 0x80000000 (min). Note the operand order: Rm comes first | `qadd r0, r1, r2` |
| `QSUB` | `QSUB{cond} Rd, Rm, Rn` | Rd = Rm − Rn, clamped | `qsub r0, r1, r2` |
| `QDADD` | `QDADD{cond} Rd, Rm, Rn` | Rd = Rm + clamp(2 × Rn), clamped again. The doubling turns a Q15 × Q15 product from `SMULxy` into Q31 | `qdadd r0, r1, r2` |
| `QDSUB` | `QDSUB{cond} Rd, Rm, Rn` | Rd = Rm − clamp(2 × Rn), clamped again | `qdsub r0, r1, r2` |
| `SSAT` | `SSAT{cond} Rd, #n, Rm{, LSL #s or ASR #s}` | Optionally shift Rm, then clamp it to a signed n-bit range (n = 1-32): −2^(n−1) to 2^(n−1) − 1 | `ssat r0, #16, r1` (clamp to −32768..32767) · `ssat r0, #8, r1, asr #4` |
| `USAT` | `USAT{cond} Rd, #n, Rm{, LSL #s or ASR #s}` | Optionally shift, then clamp to an unsigned n-bit range (n = 0-31): 0 to 2^n − 1. Negative inputs become 0 | `usat r0, #8, r1` (clamp to a 0-255 pixel) |
| `SSAT16` | `SSAT16{cond} Rd, #n, Rm` | Clamp both halfwords independently to signed n bits (n = 1-16) | `ssat16 r0, #8, r1` |
| `USAT16` | `USAT16{cond} Rd, #n, Rm` | Clamp both halfwords to unsigned n bits (n = 0-15) | `usat16 r0, #8, r1` |

The 8- and 16-bit saturating adds (`QADD8`, `UQADD16`, ...) are in section 6.

**Reading and clearing Q:** `mrs r0, apsr` puts the flags in r0 (Q is bit 27). To clear it: `mrs r0, apsr`, `bic r0, r0, #0x08000000`, `msr APSR_nzcvq, r0`. Check Q once after a whole loop rather than after every instruction.

## 6. Parallel add and subtract (SIMD in a core register)

These treat one 32-bit register as two 16-bit or four 8-bit lanes and operate on all lanes at once. Each name is a **prefix** plus an **operation**, so `UQADD8` = unsigned saturating add of four bytes. Syntax for all: `<name>{cond} Rd, Rn, Rm`.

| Prefix | Lanes are | On overflow |
| --- | --- | --- |
| `S` | Signed | Wraps; sets the GE flags |
| `Q` | Signed | Saturates (no Q flag, no GE) |
| `SH` | Signed | Halving: result is (a ± b) / 2, so it never overflows |
| `U` | Unsigned | Wraps; sets the GE flags |
| `UQ` | Unsigned | Saturates |
| `UH` | Unsigned | Halving |

| Operation | What it does to each lane | All six names | Example |
| --- | --- | --- | --- |
| `ADD16` | Rd.T = Rn.T + Rm.T, Rd.B = Rn.B + Rm.B | `SADD16` `QADD16` `SHADD16` `UADD16` `UQADD16` `UHADD16` | `sadd16 r0, r1, r2` |
| `SUB16` | Rd.T = Rn.T − Rm.T, Rd.B = Rn.B − Rm.B | `SSUB16` `QSUB16` `SHSUB16` `USUB16` `UQSUB16` `UHSUB16` | `ssub16 r0, r1, r2` |
| `ADD8` | Four byte adds | `SADD8` `QADD8` `SHADD8` `UADD8` `UQADD8` `UHADD8` | `uqadd8 r0, r1, r2` (brighten 4 pixels without wrap) |
| `SUB8` | Four byte subtracts | `SSUB8` `QSUB8` `SHSUB8` `USUB8` `UQSUB8` `UHSUB8` | `usub8 r0, r1, r2` |
| `ASX` | Add-subtract with exchange: Rd.T = Rn.T + Rm.B, Rd.B = Rn.B − Rm.T. Old name `ADDSUBX` | `SASX` `QASX` `SHASX` `UASX` `UQASX` `UHASX` | `sasx r0, r1, r2` |
| `SAX` | Subtract-add with exchange: Rd.T = Rn.T − Rm.B, Rd.B = Rn.B + Rm.T. Old name `SUBADDX` | `SSAX` `QSAX` `SHSAX` `USAX` `UQSAX` `UHSAX` | `ssax r0, r1, r2` |

**GE flags** (set only by the `S` and `U` prefixes): one bit per byte, two per halfword lane. A signed lane sets its GE bits when its result is ≥ 0. An unsigned add sets them on carry out; an unsigned subtract sets them when there is no borrow (Rn lane ≥ Rm lane).

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `USAD8` | `USAD8{cond} Rd, Rn, Rm` | Sum of absolute differences: Rd = abs(Rn.b0 − Rm.b0) + abs(Rn.b1 − Rm.b1) + abs(Rn.b2 − Rm.b2) + abs(Rn.b3 − Rm.b3), unsigned bytes. The core of motion estimation and block matching | `usad8 r0, r1, r2` |
| `USADA8` | `USADA8{cond} Rd, Rn, Rm, Ra` | Rd = Ra + the same sum. Accumulate over a whole block | `usada8 r0, r1, r2, r3` |
| `SEL` | `SEL{cond} Rd, Rn, Rm` | Builds Rd byte by byte: byte i comes from Rn if GE\[i\] = 1, otherwise from Rm. Branch-free per-lane choice | `sel r0, r1, r2` |

Per-byte maximum without branches: `usub8 r3, r1, r2` (GE = 1 where r1's byte ≥ r2's) then `sel r0, r1, r2`. Swap the `SEL` operands for the minimum.

## 7. Bit fields, reversing, extending and packing

These replace multi-instruction mask-and-shift sequences with one instruction. None of them change the flags.

### Bit fields and bit counting

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `BFC` | `BFC{cond} Rd, #lsb, #width` | Bit field clear: zero `width` bits of Rd starting at bit `lsb`; other bits unchanged | `bfc r0, #4, #8` (clear bits 11:4) |
| `BFI` | `BFI{cond} Rd, Rn, #lsb, #width` | Bit field insert: copy the low `width` bits of Rn into Rd at bit `lsb`; other bits of Rd unchanged. Writing a register field in one step | `bfi r0, r1, #4, #8` |
| `SBFX` | `SBFX{cond} Rd, Rn, #lsb, #width` | Signed bit field extract: Rd = bits lsb..lsb+width−1 of Rn, sign-extended | `sbfx r0, r1, #4, #8` |
| `UBFX` | `UBFX{cond} Rd, Rn, #lsb, #width` | Unsigned extract: same field, zero-extended. Reads a register field in one step | `ubfx r0, r1, #4, #8` (r0 = (r1 >> 4) AND 0xFF) |
| `CLZ` | `CLZ{cond} Rd, Rm` | Count leading zeros: 0-32 (32 when Rm = 0). Highest set bit = 31 − CLZ; also used to normalise values | `clz r0, r1` |
| `RBIT` | `RBIT{cond} Rd, Rm` | Reverse the order of all 32 bits. `RBIT` then `CLZ` counts trailing zeros (lowest set bit) | `rbit r0, r1` |

### Byte reversal (endianness)

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `REV` | `REV{cond} Rd, Rm` | Reverse the 4 bytes: 0x11223344 becomes 0x44332211. Converts big-endian network data | `rev r0, r1` |
| `REV16` | `REV16{cond} Rd, Rm` | Reverse the bytes inside each halfword: 0x11223344 becomes 0x22114433 | `rev16 r0, r1` |
| `REVSH` | `REVSH{cond} Rd, Rm` | Reverse the bytes of the low halfword, then sign-extend to 32 bits. Reads a big-endian signed 16-bit value | `revsh r0, r1` |

### Sign and zero extension

All take an optional `ROR #8`, `#16` or `#24` that rotates Rm first, so you can pick any byte or the top halfword.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `SXTB` | `SXTB{cond} Rd, Rm{, ROR #n}` | Sign-extend the low byte to 32 bits | `sxtb r0, r1, ror #8` (sign-extend byte 1) |
| `SXTH` | `SXTH{cond} Rd, Rm{, ROR #n}` | Sign-extend the low halfword | `sxth r0, r1` |
| `UXTB` | `UXTB{cond} Rd, Rm{, ROR #n}` | Zero-extend the low byte (like `AND #0xFF`, but it can rotate first) | `uxtb r0, r1` |
| `UXTH` | `UXTH{cond} Rd, Rm{, ROR #n}` | Zero-extend the low halfword | `uxth r0, r1` |
| `SXTB16` | `SXTB16{cond} Rd, Rm{, ROR #n}` | Sign-extend bytes 0 and 2 into two 16-bit lanes. Unpacks bytes for the parallel instructions of section 6 | `sxtb16 r0, r1` |
| `UXTB16` | `UXTB16{cond} Rd, Rm{, ROR #n}` | Zero-extend bytes 0 and 2 into two 16-bit lanes; with `ROR #8` it takes bytes 1 and 3 | `uxtb16 r0, r1` |
| `SXTAB` | `SXTAB{cond} Rd, Rn, Rm{, ROR #n}` | Rd = Rn + sign-extended byte of Rm (extend and add in one step) | `sxtab r0, r1, r2` |
| `SXTAH` | `SXTAH{cond} Rd, Rn, Rm{, ROR #n}` | Rd = Rn + sign-extended halfword of Rm | `sxtah r0, r1, r2` |
| `SXTAB16` | `SXTAB16{cond} Rd, Rn, Rm{, ROR #n}` | Each 16-bit lane of Rn + the sign-extended byte 0 or 2 of Rm | `sxtab16 r0, r1, r2` |
| `UXTAB` | `UXTAB{cond} Rd, Rn, Rm{, ROR #n}` | Rd = Rn + zero-extended byte of Rm. Indexing an array with a byte | `uxtab r0, r1, r2` |
| `UXTAH` | `UXTAH{cond} Rd, Rn, Rm{, ROR #n}` | Rd = Rn + zero-extended halfword of Rm | `uxtah r0, r1, r2` |
| `UXTAB16` | `UXTAB16{cond} Rd, Rn, Rm{, ROR #n}` | Each 16-bit lane of Rn + the zero-extended byte 0 or 2 of Rm | `uxtab16 r0, r1, r2` |

### Packing halfwords

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `PKHBT` | `PKHBT{cond} Rd, Rn, Rm{, LSL #n}` | Pack bottom-top: Rd bottom half = Rn bottom half; Rd top half = top half of (Rm LSL n) | `pkhbt r0, r1, r2, lsl #16` (r0 = r2.B : r1.B) |
| `PKHTB` | `PKHTB{cond} Rd, Rn, Rm{, ASR #n}` | Pack top-bottom: Rd top half = Rn top half; Rd bottom half = bottom half of (Rm ASR n) | `pkhtb r0, r1, r2, asr #16` (r0 = r1.T : r2.T) |

## 8. Branches and Thumb control flow

Branches change PC. The `X` in `BX` and `BLX` means "exchange": bit 0 of the target address picks the instruction set (1 = Thumb, 0 = ARM). The assembler and linker fill in labels and usually choose `BL` vs `BLX` for you.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `B` | `B{cond} <label>` | Branch to label. Range: ARM ±32 MB. Thumb: conditional ±256 B (16-bit) or ±1 MB (32-bit), unconditional ±2 KB (16-bit) or ±16 MB (32-bit) | `bne loop` |
| `BL` | `BL{cond} <label>` | Call: LR = address of the next instruction (bit 0 = 1 when called from Thumb), then branch. Range ±32 MB ARM, ±16 MB Thumb. Save LR before making another call | `bl func` |
| `BX` | `BX{cond} Rm` | Branch to the address in Rm, switching to Thumb if bit 0 = 1. `bx lr` is the standard function return | `bx lr` |
| `BLX` (label) | `BLX <label>` | Call and always switch instruction set (ARM→Thumb or Thumb→ARM). Unconditional | `blx func` |
| `BLX` (register) | `BLX{cond} Rm` | Call the address in Rm, state chosen by bit 0. LR = return address. Function pointers and vtables | `blx r3` |
| `BXJ` | `BXJ{cond} Rm` | Branch to Jazelle (Java bytecode) state. The A15 has only the trivial Jazelle implementation, so it behaves exactly like `BX`. Don't use it | `bxj r0` |
| `CBZ` | `CBZ Rn, <label>` | **Thumb only.** Branch if Rn = 0. Forward only, 0-126 bytes, Rn must be r0-r7, flags unchanged, not allowed inside an IT block | `cbz r0, done` |
| `CBNZ` | `CBNZ Rn, <label>` | **Thumb only.** Branch if Rn ≠ 0, same limits as `CBZ` | `cbnz r1, done` |
| `TBB` | `TBB [Rn, Rm]` | **Thumb only.** Table branch byte: PC = PC + 2 × byte at (Rn + Rm). With Rn = pc the table sits right after the instruction. Forward jumps up to 510 bytes: a compact `switch` | `tbb [pc, r0]` |
| `TBH` | `TBH [Rn, Rm, LSL #1]` | **Thumb only.** Table branch halfword: PC = PC + 2 × halfword at (Rn + 2×Rm). Forward jumps up to 128 KB | `tbh [pc, r0, lsl #1]` |
| `IT` | `IT{x{y{z}}} cond` | **Thumb instruction.** Makes the next 1-4 instructions conditional: the first uses `cond`, each `T` uses `cond` and each `E` uses the opposite. Each instruction inside must be written with its matching suffix. A branch may only be last; no `CBZ` or nested `IT` inside. In ARM code the assembler accepts `IT` and emits nothing, so unified source works for both | `ite eq` / `moveq r0, #1` / `movne r0, #0` |

### Returning from a function

| Pattern | Use when |
| --- | --- |
| `bx lr` | Leaf function that never saved LR |
| `push {r4-r7, lr}` ... `pop {r4-r7, pc}` | Function that called others: popping straight into PC returns, and switches state by bit 0 |
| `ldr pc, [sp], #4` | Return when only LR was pushed |

### A switch statement with TBB (Thumb)

```asm
    cmp   r0, #2          @ r0 = case number
    bhi   default
    tbb   [pc, r0]        @ jump by table[r0] * 2
table:
    .byte (case0 - table) / 2
    .byte (case1 - table) / 2
    .byte (case2 - table) / 2
    .align 1
case0: ...
```

## 9. Load and store (single register)

ARM is a load/store architecture: only these instructions touch memory, and arithmetic works on registers. Every load and store uses one of the addressing modes below.

### Addressing modes

| Mode | Syntax | Address used | Base register afterwards |
| --- | --- | --- | --- |
| Offset | `[Rn, #off]` | Rn + off | Unchanged |
| Pre-indexed | `[Rn, #off]!` | Rn + off | Rn = Rn + off |
| Post-indexed | `[Rn], #off` | Rn | Rn = Rn + off |
| Register offset | `[Rn, Rm]` or `[Rn, Rm, LSL #n]` | Rn + (Rm shifted) | Unchanged (pre- and post-indexed register forms also exist) |
| Literal | `<label>` or `[pc, #off]` | PC + off | Nothing is written back |

**Offset limits.** ARM: ±4095 for `LDR`/`STR`/`LDRB`/`STRB`; ±255 for the halfword, signed-byte and doubleword forms; a register offset can be subtracted (`[r1, -r2]`) and shifted by any shift type. Thumb-2: +4095 or −255 in offset mode, ±255 pre/post-indexed, `LDRD`/`STRD` ±1020 in multiples of 4; a register offset can only be added and shifted `LSL #0-3`. The 16-bit Thumb encodings have smaller ranges and need r0-r7; the assembler picks for you.

### Loads and stores

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `LDR` | `LDR{cond} Rt, <addr>` | Load a 32-bit word. Loading into PC branches (and switches state by bit 0) | `ldr r0, [r1, #4]!` |
| `LDRB` | `LDRB{cond} Rt, <addr>` | Load a byte, zero-extended to 32 bits | `ldrb r0, [r1, #1]` |
| `LDRH` | `LDRH{cond} Rt, <addr>` | Load a halfword, zero-extended | `ldrh r0, [r1, #2]` |
| `LDRSB` | `LDRSB{cond} Rt, <addr>` | Load a byte, sign-extended | `ldrsb r0, [r1]` |
| `LDRSH` | `LDRSH{cond} Rt, <addr>` | Load a halfword, sign-extended | `ldrsh r0, [r1, #2]` |
| `LDRD` | `LDRD{cond} Rt, Rt2, <addr>` | Load two consecutive words (a 64-bit value: Rt = low word). ARM: Rt must be even and Rt2 = Rt + 1. Thumb: any two registers. The address must be word-aligned | `ldrd r0, r1, [r2, #8]!` |
| `STR` | `STR{cond} Rt, <addr>` | Store a 32-bit word | `str r0, [r1, #-4]` |
| `STRB` | `STRB{cond} Rt, <addr>` | Store the low byte of Rt | `strb r0, [r1], #1` (store and advance) |
| `STRH` | `STRH{cond} Rt, <addr>` | Store the low halfword of Rt | `strh r0, [r1, #2]` |
| `STRD` | `STRD{cond} Rt, Rt2, <addr>` | Store two consecutive words, same register rules as `LDRD` | `strd r0, r1, [sp, #-8]!` |
| `LDR` (literal) | `LDR{cond} Rt, <label>` | Load the word at a PC-relative label, ±4095 bytes away | `ldr r0, label` |
| `LDR =` (pseudo) | `LDR{cond} Rt, =value` | Put any constant or symbol address in Rt. The assembler emits `MOV`/`MVN` if the value fits, otherwise a literal load from the nearest literal pool (`.ltorg`) | `ldr r0, =0x12345678` |

### Unprivileged loads and stores (the T forms)

These perform the access with User-mode permissions even when the CPU is privileged, so a kernel can read a user-supplied pointer and still get a fault if the user couldn't access it. ARM: post-indexed forms only (`[Rn]` or `[Rn], #off`). Thumb: only `[Rn, #0-255]`.

| Instruction | What it accesses | Example |
| --- | --- | --- |
| `LDRT` / `STRT` | Word | `ldrt r0, [r1]` |
| `LDRBT` / `STRBT` | Byte (load zero-extends) | `ldrbt r0, [r1]` |
| `LDRHT` / `STRHT` | Halfword (load zero-extends) | `ldrht r0, [r1]` |
| `LDRSBT` / `LDRSHT` | Signed byte / halfword, sign-extended | `ldrsbt r0, [r1]` |

### Alignment

- `LDR`, `STR`, `LDRH`, `STRH`, `LDRSH` handle unaligned addresses in hardware when `SCTLR.A` = 0 (normal memory only, and slower).
- `LDRD`, `STRD`, `LDM`, `STM`, `LDREX`/`STREX`, `VLDR`/`VLDM` always need natural alignment; unaligned addresses raise an alignment fault.
- Device memory (peripheral registers) must always be accessed aligned. With `SCTLR.A` = 1 every unaligned access faults.

## 10. Load and store multiple, and the stack

`LDM` and `STM` move any set of registers to or from consecutive words in one instruction. The lowest-numbered register always goes to the lowest address, whatever order you write the list in. `!` after the base register writes the final address back.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `LDM` / `LDMIA` | `LDM{IA}{cond} Rn{!}, {reglist}` | Load registers from Rn, Rn+4, ... (increment after). Including PC makes it a branch that switches state by bit 0 | `ldmia r0!, {r1-r4}` |
| `LDMDB` | `LDMDB{cond} Rn{!}, {reglist}` | Decrement before: loads from Rn−4×count up to Rn−4 | `ldmdb r0!, {r1, r2}` |
| `LDMIB` | `LDMIB{cond} Rn{!}, {reglist}` | **ARM only.** Increment before: starts at Rn+4 | `ldmib r0, {r1, r2}` |
| `LDMDA` | `LDMDA{cond} Rn{!}, {reglist}` | **ARM only.** Decrement after: ends at Rn | `ldmda r0, {r1, r2}` |
| `STM` / `STMIA` | `STM{IA}{cond} Rn{!}, {reglist}` | Store registers to Rn, Rn+4, ... | `stmia r0!, {r1-r4}` |
| `STMDB` | `STMDB{cond} Rn{!}, {reglist}` | Store below Rn; with `sp!` this is exactly `PUSH` | `stmdb sp!, {r4-r6, lr}` |
| `STMIB` / `STMDA` | `STMIB` / `STMDA{cond} Rn{!}, {reglist}` | **ARM only.** The other two directions | `stmib r0, {r1, r2}` |
| `PUSH` | `PUSH{cond} {reglist}` | Push onto the full-descending stack (= `STMDB sp!`). Push LR on entry to any function that calls others | `push {r4-r7, lr}` |
| `POP` | `POP{cond} {reglist}` | Pop from the stack (= `LDMIA sp!`). Popping PC returns from the function | `pop {r4-r7, pc}` |
| `LDM ... ^` (with PC) | `LDM{mode}{cond} Rn{!}, {..., pc}^` | **ARM only, privileged.** Load registers and PC, and also copy SPSR into CPSR: returns from an exception and restores the interrupted mode | `ldmfd sp!, {r0-r12, pc}^` |
| `LDM` / `STM ... ^` (no PC) | `STM{mode}{cond} Rn, {reglist}^` | **ARM only, privileged.** Transfer the *User-mode* registers (e.g. user SP and LR) instead of the current mode's banked ones. No write-back allowed | `stmia r0, {r13, r14}^` |

**Stack-style names.** `FD` (full descending, what ARM uses) = `LDMIA`/`STMDB`, so `ldmfd sp!, {r4, pc}` and `stmfd sp!, {r4, lr}` work. `FA`, `ED` and `EA` name the other stack types.

**Thumb restrictions.** The list may not contain SP. `STM` may not contain PC. `LDM` may contain PC or LR but not both. In ARM code, avoid write-back when the base register is also in the list (the stored or final base value is unpredictable).

Memory copy, 16 bytes per pair: `ldmia r1!, {r3-r6}` then `stmia r0!, {r3-r6}`.

## 11. Exclusive access, barriers and synchronization

The A15 is multi-core and executes memory accesses out of order, so shared data needs two tools: **exclusive** load/store pairs for atomic read-modify-write, and **barriers** to force ordering.

### Exclusive load and store

`LDREX` marks the address in the exclusive monitor; the matching `STREX` stores only if nobody else wrote that location in between, and reports success in a register. Wrap the pair in a retry loop.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `LDREX` | `LDREX{cond} Rt, [Rn{, #imm}]` | Load a word and claim exclusive access. The offset (0-1020, multiple of 4) is Thumb only; ARM has none | `ldrex r0, [r1]` |
| `STREX` | `STREX{cond} Rd, Rt, [Rn{, #imm}]` | Store Rt only if the claim still holds. Rd = 0 on success, 1 on failure. Rd must differ from Rt and Rn | `strex r2, r0, [r1]` |
| `LDREXB` / `LDREXH` | `LDREXB{cond} Rt, [Rn]` | Byte / halfword exclusive load, zero-extended | `ldrexb r0, [r1]` |
| `STREXB` / `STREXH` | `STREXB{cond} Rd, Rt, [Rn]` | Byte / halfword exclusive store | `strexb r2, r0, [r1]` |
| `LDREXD` | `LDREXD{cond} Rt, Rt2, [Rn]` | 64-bit exclusive load (ARM: Rt even, Rt2 = Rt + 1). Address must be 8-byte aligned | `ldrexd r0, r1, [r2]` |
| `STREXD` | `STREXD{cond} Rd, Rt, Rt2, [Rn]` | 64-bit exclusive store | `strexd r3, r0, r1, [r2]` |
| `CLREX` | `CLREX` | Clear this core's exclusive claim. Call it on a context switch so a half-finished `LDREX` in one thread can't make another thread's `STREX` succeed | `clrex` |

Use exclusives on Normal memory. Exclusive access to Device or Strongly-ordered memory (for example, with the MMU off) is implementation-defined, so turn on the MMU and caches before relying on multi-core locks. `SWP` and `SWPB`, the old atomic swaps, are deprecated and not available on the Cortex-A15: use `LDREX`/`STREX`.

### Barriers

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `DMB` | `DMB {option}` | Data memory barrier: every memory access before it is observed before any access after it. Use between writing data and writing the flag that publishes it, and in locks | `dmb ish` |
| `DSB` | `DSB {option}` | Data synchronization barrier: stronger. No later instruction executes until all earlier memory accesses, cache and TLB maintenance have **completed**. Use after page-table writes, before `WFI`, after cache maintenance | `dsb sy` |
| `ISB` | `ISB {SY}` | Instruction synchronization barrier: flush the pipeline so later instructions are fetched again and see new context. Use after writing `SCTLR`, `TTBR`, `VBAR`, `CPACR`, after enabling the MMU, and after writing code into memory | `isb` |

| Option | Scope |
| --- | --- |
| `SY` (default) | Full system, all access types |
| `ST` | Full system, stores only |
| `ISH` / `ISHST` | Inner shareable: all cores of the cluster. The usual choice for SMP locks |
| `OSH` / `OSHST` | Outer shareable: also other masters such as DMA or a GPU |
| `NSH` / `NSHST` | This core only |

### Spinlock (works in ARM and Thumb)

```asm
lock:   ldrex   r1, [r0]        @ r0 = address of the lock word
        cmp     r1, #0
        it      ne
        wfene                   @ sleep while someone else holds it
        bne     lock
        mov     r1, #1
        strex   r2, r1, [r0]    @ try to take it
        cmp     r2, #0
        bne     lock            @ lost the race: retry
        dmb     ish             @ acquire: nothing below moves above here
        bx      lr

unlock: dmb     ish             @ release: everything above completes first
        mov     r1, #0
        str     r1, [r0]
        dsb     ishst           @ make the store visible
        sev                     @ wake cores waiting in WFE
        bx      lr
```

## 12. System instructions: modes, status registers, exceptions and hints

Most of these only work in a privileged mode (anything but User). In User mode they are UNDEFINED, ignored, or restricted to the APSR flags.

### Processor modes and the CPSR

| Mode | M\[4:0\] | Entered by |
| --- | --- | --- |
| User (USR) | `0x10` | Dropping privilege; applications |
| FIQ | `0x11` | Fast interrupt (banks r8-r12, SP, LR, SPSR) |
| IRQ | `0x12` | Interrupt |
| Supervisor (SVC) | `0x13` | Reset, `SVC` |
| Monitor (MON) | `0x16` | `SMC`, secure-world entry (Security Extensions) |
| Abort (ABT) | `0x17` | Prefetch abort, data abort |
| Hyp (HYP) | `0x1A` | `HVC`, hypervisor traps (Virtualization Extensions) |
| Undefined (UND) | `0x1B` | Undefined instruction |
| System (SYS) | `0x1F` | Only by writing CPSR. Privileged, but shares User's SP and LR |

CPSR layout: N Z C V Q at bits 31-27, IT bits at 26:25 and 15:10, J at 24, GE\[3:0\] at 19:16, E (big-endian data) at 9, then A, I, F (1 = asynchronous abort, IRQ, FIQ masked) at 8, 7, 6, T (Thumb) at 5, and M\[4:0\].

### Status registers and mode changes

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `MRS` | `MRS{cond} Rd, CPSR` / `APSR` / `SPSR` | Copy a status register into Rd. `SPSR` is the saved CPSR of the interrupted code in an exception mode | `mrs r0, cpsr` |
| `MSR` | `MSR{cond} CPSR_<fields>, Rm` | Write fields of the CPSR: `c` = bits 7:0 (mode, I, F), `x` = 15:8, `s` = 23:16, `f` = 31:24. User mode can only write `APSR_nzcvq` and `APSR_g` | `msr cpsr_c, r0` |
| `MSR` (immediate) | `MSR{cond} CPSR_<fields>, #imm` | **ARM only.** Same, from a constant | `msr cpsr_c, #0xd3` (SVC mode, IRQ+FIQ off) |
| `MSR` (SPSR) | `MSR{cond} SPSR_<fields>, Rm` | Write the SPSR, e.g. to set the mode an exception return goes back to | `msr spsr_cxsf, r0` |
| `MRS` / `MSR` (banked) | `MRS Rd, <reg>_<mode>` / `MSR <reg>_<mode>, Rn` | Read or write another mode's banked register (`sp_usr`, `lr_irq`, `spsr_svc`, `elr_hyp`, ...) without switching mode. Virtualization Extensions; privileged. You can't name your *own* mode: in Hyp mode `msr spsr_hyp, r0` is ignored, so use plain `msr spsr_cxsf, r0` (SPSR_hyp is Hyp's own SPSR); `elr_hyp` is the exception and is allowed from Hyp | `mrs r0, sp_usr` |
| `CPS` | `CPSIE <aif>` / `CPSID <aif>{, #mode}` / `CPS #mode` | Change processor state: enable (IE) or disable (ID) asynchronous aborts, IRQ, FIQ, and/or switch mode. Does nothing in User mode | `cpsid i` (mask IRQs) · `cps #0x13` |

### Exceptions: causing them and returning

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `SVC` | `SVC{cond} #imm` | Supervisor call: enter SVC mode through vector 0x08. The immediate (24 bits ARM, 8 bits Thumb) is ignored by hardware; the handler reads it from the instruction. Used for system calls. Old name `SWI` | `svc #0` |
| `SMC` | `SMC{cond} #imm4` | Secure monitor call: enter Monitor mode (Security Extensions). Privileged only. Used to call secure firmware such as PSCI | `smc #0` |
| `HVC` | `HVC #imm16` | Hypervisor call: enter Hyp mode (Virtualization Extensions) from non-secure PL1. UNDEFINED unless `SCR.HCE` = 1 | `hvc #0` |
| `ERET` | `ERET{cond}` | Exception return. In Hyp mode: PC = `ELR_hyp`, CPSR = `SPSR_hyp`. In other modes it behaves like `SUBS PC, LR, #0` | `eret` |
| `SUBS PC, LR` | `SUBS{cond} PC, LR, #imm` | The standard exception return: PC = LR − imm and CPSR = SPSR in one step. Thumb allows imm 0-255 only. `MOVS PC, LR` is the #0 case | `subs pc, lr, #4` (return from IRQ) |
| `SRS` | `SRS{DB/IA} SP{!}, #mode` | Store return state: push the current mode's LR and SPSR onto the stack of another mode. Lets IRQ handlers run on the SVC stack (nested interrupts). ARM also has `IB`/`DA` | `srsdb sp!, #0x13` |
| `RFE` | `RFE{IA/DB} Rn{!}` | Return from exception: load PC and CPSR from two words at Rn. The partner of `SRS`. ARM also has `IB`/`DA` | `rfeia sp!` |

**Return addresses.** On entry LR holds an address related to the interrupted instruction; return with `subs pc, lr, #n`:

| Exception | Return with | Resumes at |
| --- | --- | --- |
| SVC, Undefined instruction | `movs pc, lr` | The instruction after |
| IRQ, FIQ | `subs pc, lr, #4` | The interrupted instruction |
| Prefetch abort | `subs pc, lr, #4` | Retries the aborted instruction |
| Data abort | `subs pc, lr, #8` | Retries the faulting access (`#4` skips it) |

### Hints, breakpoints and preloads

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `NOP` | `NOP{cond}` | No operation (not guaranteed to take time; use for padding, not delays) | `nop` |
| `YIELD` | `YIELD{cond}` | Hint that this is a spin-wait loop. Executes as a NOP on the A15 | `yield` |
| `WFE` | `WFE{cond}` | Wait for event: low-power sleep until an event (`SEV` from any core, an interrupt, or the exclusive monitor being cleared). Use in spinlocks | `wfe` |
| `WFI` | `WFI{cond}` | Wait for interrupt: sleep until an interrupt arrives. It wakes even when IRQs are masked in CPSR (the interrupt is then taken only after unmasking). Execute `DSB` first | `wfi` |
| `SEV` | `SEV{cond}` | Send an event to every core, waking those in `WFE` | `sev` |
| `DBG` | `DBG{cond} #0-15` | Debug hint for trace tools. NOP on the A15 | `dbg #0` |
| `PLD` | `PLD [<addr>]` | Preload data: start fetching that cache line now. A hint: never faults, even on a bad address | `pld [r0, #64]` |
| `PLDW` | `PLDW [<addr>]` | Preload with intent to write (Multiprocessing Extensions), so the line arrives ready to modify | `pldw [r0]` |
| `PLI` | `PLI [<addr>]` | Preload instructions into the instruction cache | `pli [r0]` |
| `BKPT` | `BKPT #imm` | Software breakpoint: halts into an attached debugger, or raises a prefetch abort if none. Always unconditional | `bkpt #0` |
| `UDF` | `UDF #imm` | Permanently undefined: always raises an Undefined Instruction exception. Use to trap "can't happen" paths | `udf #0` |
| `SETEND` | `SETEND BE` / `SETEND LE` | Switch data accesses to big- or little-endian (CPSR.E). Works on the A15, deprecated in ARMv8 | `setend be` |

## 13. Coprocessor access and the CP15 system registers

On the A15 the "coprocessors" are register spaces: CP15 is system control (MMU, caches, IDs, timers), CP14 is debug, and CP10/CP11 are the FPU and NEON, which you reach with the `V` instructions instead. Each CP15 register is addressed by four numbers: `op1`, `CRn`, `CRm`, `op2`.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `MRC` | `MRC{cond} p15, op1, Rt, CRn, CRm{, op2}` | Read a 32-bit coprocessor register into Rt | `mrc p15, 0, r0, c1, c0, 0` (read SCTLR) |
| `MCR` | `MCR{cond} p15, op1, Rt, CRn, CRm{, op2}` | Write Rt to a coprocessor register, or trigger an operation (cache, TLB). Follow with `ISB` when it changes how code runs | `mcr p15, 0, r0, c1, c0, 0` (write SCTLR) |
| `MRRC` | `MRRC{cond} p15, op1, Rt, Rt2, CRm` | Read a 64-bit register: Rt = low word, Rt2 = high word | `mrrc p15, 0, r0, r1, c14` (physical counter) |
| `MCRR` | `MCRR{cond} p15, op1, Rt, Rt2, CRm` | Write a 64-bit register (LPAE page-table bases, timer compare values) | `mcrr p15, 0, r0, r1, c2` (64-bit TTBR0) |
| `LDC` / `STC` | `LDC{cond} p14, CRd, [Rn], #off` | Load/store a coprocessor register from memory. On the A15 only the CP14 debug data-transfer register uses them | `ldc p14, c5, [r0], #4` |
| `CDP`, `MRC2`, `MCR2`, `MRRC2`, `MCRR2`, `LDC2`, `STC2` |  | Exist in the instruction set for other coprocessors; nothing on the A15 implements them, so they are UNDEFINED |  |

### CP15 quick reference (Cortex-A15)

Read with `mrc p15, op1, Rt, CRn, CRm, op2` and write with `mcr` using the same numbers. For cache and TLB *operations* the value written is ignored unless stated. The common encodings below were checked against QEMU's Cortex-A15 model.

| Register | op1, CRn, CRm, op2 | Purpose |
| --- | --- | --- |
| `MIDR` | 0, c0, c0, 0 | Main ID: implementer 0x41 (ARM), part 0xC0F = Cortex-A15, plus revision |
| `CTR` | 0, c0, c0, 1 | Cache type: minimum I- and D-cache line sizes |
| `MPIDR` | 0, c0, c0, 5 | Multiprocessor ID: bits 7:0 = core number in the cluster, 15:8 = cluster. Used to park secondary cores |
| `CCSIDR` | 1, c0, c0, 0 | Size and geometry of the cache selected by `CSSELR` |
| `CLIDR` | 1, c0, c0, 1 | Which cache levels exist |
| `CSSELR` | 2, c0, c0, 0 | Select the cache level (and I or D) that `CCSIDR` describes |
| `SCTLR` | 0, c1, c0, 0 | System control: M (bit 0) MMU, A (1) alignment check, C (2) data cache, Z (11) branch prediction, I (12) instruction cache, V (13) high vectors, TE (30) exceptions in Thumb |
| `ACTLR` | 0, c1, c0, 1 | Auxiliary control. On the A15, bit 6 (SMP) must be set before turning on caches and MMU in a multi-core system. Writable from Secure PL1 |
| `CPACR` | 0, c1, c0, 2 | Coprocessor access: set bits 23:20 to 0xF to allow CP10/CP11 (FPU and NEON) |
| `SCR` | 0, c1, c1, 0 | Secure configuration (Secure state only): NS bit, `HCE` (enable `HVC`), IRQ/FIQ routing to Monitor |
| `NSACR` | 0, c1, c1, 2 | Which coprocessors the Non-secure world may use |
| `HSCTLR` / `HCR` | 4, c1, c0, 0 / 4, c1, c1, 0 | Hyp-mode system control / hypervisor configuration (traps, stage-2 translation) |
| `TTBR0` | 0, c2, c0, 0 | Translation table base 0 (usually the per-process tables). 64-bit LPAE form: `mcrr p15, 0, Rt, Rt2, c2` |
| `TTBR1` | 0, c2, c0, 1 | Translation table base 1 (usually kernel tables). 64-bit form: `mcrr p15, 1, Rt, Rt2, c2` |
| `TTBCR` | 0, c2, c0, 2 | Translation table control: N (the TTBR0/TTBR1 split); EAE (bit 31) = 1 selects the LPAE long-descriptor format |
| `DACR` | 0, c3, c0, 0 | Domain access control, 2 bits per domain (short-descriptor format only): 01 = check permissions |
| `DFSR` / `IFSR` | 0, c5, c0, 0 / 0, c5, c0, 1 | Data / instruction fault status: why the last abort happened |
| `DFAR` / `IFAR` | 0, c6, c0, 0 / 0, c6, c0, 2 | Data / instruction fault address |
| `PAR` | 0, c7, c4, 0 | Result of an address translation operation (bit 0 = 1 means it faulted). 64-bit form with LPAE: `mrrc p15, 0, Rt, Rt2, c7` |
| `ATS1CPR` / `ATS1CPW` | 0, c7, c8, 0 / 0, c7, c8, 1 | Write a VA: translate it as a privileged read / write; result in `PAR` |
| `ICIALLU` | 0, c7, c5, 0 | Invalidate the whole instruction cache (`ICIALLUIS` = 0, c7, c1, 0 broadcasts to all cores) |
| `BPIALL` | 0, c7, c5, 6 | Invalidate the branch predictor |
| `ICIMVAU` | 0, c7, c5, 1 | Invalidate the I-cache line holding this VA |
| `DCIMVAC` / `DCISW` | 0, c7, c6, 1 / 0, c7, c6, 2 | Invalidate a D-cache line by VA / by set and way |
| `DCCMVAC` / `DCCSW` | 0, c7, c10, 1 / 0, c7, c10, 2 | Clean (write back) a D-cache line by VA / by set and way |
| `DCCMVAU` | 0, c7, c11, 1 | Clean by VA to the point of unification: before invalidating the I-cache after writing code |
| `DCCIMVAC` / `DCCISW` | 0, c7, c14, 1 / 0, c7, c14, 2 | Clean and invalidate by VA / by set and way |
| `TLBIALL` | 0, c8, c7, 0 | Invalidate the whole TLB (`TLBIALLIS` = 0, c8, c3, 0 broadcasts) |
| `TLBIMVA` / `TLBIASID` | 0, c8, c7, 1 / 0, c8, c7, 2 | Invalidate TLB entries for one VA+ASID / one ASID |
| `PRRR` / `NMRR` | 0, c10, c2, 0 / 0, c10, c2, 1 | Memory region remap (short-descriptor with `SCTLR.TRE` = 1). With LPAE the same encodings are `MAIR0` / `MAIR1` |
| `VBAR` | 0, c12, c0, 0 | Vector base address (32-byte aligned). Not used for reset or when `SCTLR.V` = 1 |
| `MVBAR` / `HVBAR` | 0, c12, c0, 1 / 4, c12, c0, 0 | Vector base for Monitor mode / Hyp mode |
| `CONTEXTIDR` | 0, c13, c0, 1 | Current ASID and process ID, used by the TLB and trace |
| `TPIDRURW` | 0, c13, c0, 2 | Thread ID, read/write from User mode |
| `TPIDRURO` | 0, c13, c0, 3 | Thread ID, read-only from User mode (Linux keeps the TLS pointer here) |
| `TPIDRPRW` | 0, c13, c0, 4 | Thread ID, privileged modes only (per-CPU data pointer) |
| `CNTFRQ` | 0, c14, c0, 0 | Generic timer frequency in Hz (writable only from Secure PL1; firmware sets it) |
| `CNTKCTL` | 0, c14, c1, 0 | Which timer registers User mode may access |
| `CNTP_TVAL` / `CNTP_CTL` | 0, c14, c2, 0 / 0, c14, c2, 1 | Physical timer: countdown value / control (bit 0 enable, bit 1 mask interrupt, bit 2 fired) |
| `CNTV_TVAL` / `CNTV_CTL` | 0, c14, c3, 0 / 0, c14, c3, 1 | Virtual timer, same layout |
| `CNTPCT` / `CNTVCT` | `mrrc p15, 0` / `mrrc p15, 1`, c14 | 64-bit physical / virtual counter |
| `CNTP_CVAL` / `CNTV_CVAL` | `mcrr p15, 2` / `mcrr p15, 3`, c14 | 64-bit compare value: the timer fires when the counter reaches it |
| `CBAR` | 4, c15, c0, 0 | A15-specific: base address of the private peripherals, including the GIC |

```asm
    mrc   p15, 0, r0, c0, c0, 5    @ MPIDR
    and   r0, r0, #0xFF            @ r0 = this core's number (0-3)
    mrc   p15, 0, r1, c1, c0, 2    @ CPACR
    orr   r1, r1, #(0xF << 20)     @ full access to CP10 and CP11
    mcr   p15, 0, r1, c1, c0, 2
    isb
```

## 14. Floating point (VFPv4)

The A15's FPU handles IEEE 754 single (`.F32`) and double (`.F64`) precision, with fused multiply-add. It is off after reset: enable it before the first `V` instruction or you get an Undefined Instruction exception.

### Registers and setup

- **s0-s31** (32-bit) and **d0-d31** (64-bit). They overlap: d0 = s1:s0, d1 = s3:s2 ... d15 = s31:s30. d16-d31 have no single-precision view. NEON's q0-q15 are pairs of d registers (q0 = d1:d0).
- **FPSCR**: compare flags N Z C V (bits 31-28), QC (27, NEON saturation), DN (25, default NaN), FZ (24, flush denormals to zero), RMode (23:22: 00 nearest, 01 toward +∞, 10 toward −∞, 11 toward zero), and cumulative exception flags IOC, DZC, OFC, UFC, IXC, IDC (bits 0-4 and 7). The A15 doesn't trap FP exceptions; check these flags instead.
- **FPEXC**: bit 30 (EN) must be 1 for the FPU to work.
- In ARM code the condition goes before the type: `vaddeq.f32 s0, s1, s2`.

```asm
    mrc   p15, 0, r0, c1, c0, 2    @ CPACR
    orr   r0, r0, #(0xF << 20)     @ allow CP10 + CP11
    mcr   p15, 0, r0, c1, c0, 2
    isb
    mov   r0, #0x40000000          @ FPEXC.EN
    vmsr  fpexc, r0                @ FPU and NEON now usable
```

### Arithmetic

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VADD` | `VADD{cond}.F32 Sd, Sn, Sm` (or `.F64 Dd, Dn, Dm`) | d = n + m | `vadd.f64 d0, d1, d2` |
| `VSUB` | `VSUB{cond}.F32 Sd, Sn, Sm` | d = n − m | `vsub.f32 s0, s1, s2` |
| `VMUL` | `VMUL{cond}.F64 Dd, Dn, Dm` | d = n × m | `vmul.f64 d0, d1, d2` |
| `VNMUL` | `VNMUL{cond}.F32 Sd, Sn, Sm` | d = −(n × m) | `vnmul.f32 s0, s1, s2` |
| `VDIV` | `VDIV{cond}.F64 Dd, Dn, Dm` | d = n / m. Much slower than multiply: multiply by a reciprocal in hot loops | `vdiv.f64 d0, d1, d2` |
| `VSQRT` | `VSQRT{cond}.F64 Dd, Dm` | d = √m | `vsqrt.f64 d0, d1` |
| `VABS` | `VABS{cond}.F32 Sd, Sm` | d = abs(m) (clears the sign bit) | `vabs.f32 s0, s1` |
| `VNEG` | `VNEG{cond}.F64 Dd, Dm` | d = −m (flips the sign bit) | `vneg.f64 d0, d1` |

### Multiply-accumulate

The `VML*` forms round the product and then the sum (two roundings). The `VF*` forms (new in VFPv4) are **fused**: one rounding, more accurate, and the same speed.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VMLA` | `VMLA{cond}.F32 Sd, Sn, Sm` | d = d + n × m (two roundings) | `vmla.f32 s0, s1, s2` |
| `VMLS` | `VMLS{cond}.F64 Dd, Dn, Dm` | d = d − n × m | `vmls.f64 d0, d1, d2` |
| `VNMLA` | `VNMLA{cond}.F32 Sd, Sn, Sm` | d = −d − n × m | `vnmla.f32 s0, s1, s2` |
| `VNMLS` | `VNMLS{cond}.F32 Sd, Sn, Sm` | d = −d + n × m | `vnmls.f32 s0, s1, s2` |
| `VFMA` | `VFMA{cond}.F32 Sd, Sn, Sm` | d = d + n × m, fused | `vfma.f32 s0, s1, s2` |
| `VFMS` | `VFMS{cond}.F64 Dd, Dn, Dm` | d = d − n × m, fused | `vfms.f64 d0, d1, d2` |
| `VFNMA` | `VFNMA{cond}.F32 Sd, Sn, Sm` | d = −d − n × m, fused | `vfnma.f32 s0, s1, s2` |
| `VFNMS` | `VFNMS{cond}.F32 Sd, Sn, Sm` | d = −d + n × m, fused | `vfnms.f32 s0, s1, s2` |

### Compare

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VCMP` | `VCMP{cond}.F32 Sd, Sm` or `Sd, #0` | Compare and set the FPSCR flags. Quiet NaNs give "unordered" without raising Invalid | `vcmp.f32 s0, #0` |
| `VCMPE` | `VCMPE{cond}.F64 Dd, Dm` or `Dd, #0` | Same, but any NaN raises the Invalid Operation flag | `vcmpe.f64 d0, d1` |
| `VMRS APSR_nzcv` | `VMRS{cond} APSR_nzcv, FPSCR` | Copy the FP compare flags to the CPU flags, so normal conditional branches can use them. Always needed between `VCMP` and the branch | `vmrs APSR_nzcv, fpscr` |

| After `VCMP` + `VMRS` | Branch with |
| --- | --- |
| equal | `beq` (Z = 1) |
| not equal or unordered | `bne` |
| greater than | `bgt` |
| greater or equal | `bge` |
| less than | `bmi` (`blt` would also be true for unordered) |
| less or equal | `bls` (`ble` would also be true for unordered) |
| unordered (a NaN was involved) | `bvs` |

### Conversions

The two types are written destination first: `.S32.F32` converts F32 to S32.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VCVT` (float to int) | `VCVT{cond}.S32.F32 Sd, Sm` (also `.U32`, from `.F64 Dm`) | Convert to a 32-bit integer, rounding toward zero (like a C cast). Out-of-range values saturate. The result stays in an S register: move it out with `vmov` | `vcvt.s32.f32 s0, s1` |
| `VCVTR` | `VCVTR{cond}.S32.F32 Sd, Sm` | Same, but rounding with the FPSCR mode (round-to-nearest by default) | `vcvtr.s32.f32 s0, s1` |
| `VCVT` (int to float) | `VCVT{cond}.F32.S32 Sd, Sm` (or `.U32`, to `.F64 Dd`) | Convert a 32-bit integer held in an S register to floating point | `vcvt.f32.u32 s0, s1` |
| `VCVT` (precision) | `VCVT{cond}.F64.F32 Dd, Sm` / `.F32.F64 Sd, Dm` | Widen single to double, or narrow double to single (rounding with FPSCR) | `vcvt.f64.f32 d0, s1` |
| `VCVT` (fixed point) | `VCVT{cond}.S32.F32 Sd, Sd, #fbits` (also `.U32`, `.S16`, `.U16`, and the reverse) | Convert between float and fixed point with `fbits` fraction bits, in place (same source and destination) | `vcvt.s32.f32 s0, s0, #16` (to Q16.16) |
| `VCVTB` / `VCVTT` | `VCVTB{cond}.F32.F16 Sd, Sm` / `VCVTT{cond}.F16.F32 Sd, Sm` | Half precision: convert between F32 and the F16 in the bottom (B) or top (T) half of the S register | `vcvtb.f32.f16 s0, s1` |

### Moving data

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VMOV` (immediate) | `VMOV{cond}.F32 Sd, #const` | Load a small constant: ±(16-31)/16 × 2^n with n from −3 to 4, e.g. 0.5, 1.0, 2.5, 10.0, 31.0. Other constants: `vldr` from a literal | `vmov.f32 s0, #1.0` |
| `VMOV` (FP register) | `VMOV{cond}.F32 Sd, Sm` / `.F64 Dd, Dm` | Copy between FP registers | `vmov.f32 s0, s1` |
| `VMOV` (core to/from S) | `VMOV{cond} Rt, Sn` / `VMOV{cond} Sn, Rt` | Move 32 raw bits between a core register and an S register (no conversion) | `vmov r0, s0` |
| `VMOV` (core pair to/from D) | `VMOV{cond} Rt, Rt2, Dm` / `VMOV{cond} Dm, Rt, Rt2` | Move 64 bits: Rt = low word, Rt2 = high word. How doubles are passed in the soft-float ABI | `vmov r0, r1, d0` |
| `VMOV` (two S) | `VMOV{cond} Rt, Rt2, Sm, Sm1` | Move two consecutive S registers to or from two core registers | `vmov r0, r1, s0, s1` |
| `VMOV` (scalar) | `VMOV{cond}.32 Rt, Dn[x]` / `.U8`, `.S16`, ... | Move one lane of a D register to or from a core register (8- and 16-bit lanes zero- or sign-extend) | `vmov.32 r0, d0[1]` |
| `VMRS` | `VMRS{cond} Rt, FPSCR` (also `FPEXC`, `FPSID`, `MVFR0`, `MVFR1`) | Read an FP system register | `vmrs r0, fpscr` |
| `VMSR` | `VMSR{cond} FPSCR, Rt` (also `FPEXC`) | Write an FP system register, e.g. change the rounding mode or enable flush-to-zero | `vmsr fpscr, r0` |

### Loads and stores

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VLDR` | `VLDR{cond} Sd/Dd, [Rn{, #off}]` or `<label>` | Load one S or D register. Offset ±1020, a multiple of 4. Address must be word-aligned | `vldr d0, [r0]` |
| `VSTR` | `VSTR{cond} Sd/Dd, [Rn{, #off}]` | Store one S or D register | `vstr d0, [r0, #8]` |
| `VLDM` | `VLDM{IA/DB}{cond} Rn{!}, {list}` | Load consecutive S or D registers (up to 16 D registers) | `vldmia r0!, {d0-d3}` |
| `VSTM` | `VSTM{IA/DB}{cond} Rn{!}, {list}` | Store consecutive registers | `vstmdb sp!, {d8-d15}` |
| `VPUSH` | `VPUSH{cond} {list}` | Push FP registers (= `VSTMDB sp!`). Save d8-d15 in any function that uses them | `vpush {d8-d15}` |
| `VPOP` | `VPOP{cond} {list}` | Pop FP registers (= `VLDMIA sp!`) | `vpop {d8-d15}` |

## 15. NEON (Advanced SIMD): basics and add/subtract

NEON runs one operation on every lane of a 64-bit D register or a 128-bit Q register at once: 16 bytes, 8 halfwords, 4 words or 4 floats per Q register. It shares registers with the FPU and needs the same enable sequence (section 14).

### Registers, types and name suffixes

- **q0-q15** (128-bit) are pairs of D registers: q0 = d1:d0 ... q15 = d31:d30. A D register holds 8×8, 4×16, 2×32 or 1×64-bit lanes; a Q register holds twice as many.
- **Data type** after the dot: `.I8`-`.I64` integer when sign doesn't matter, `.S8`-`.S64` signed, `.U8`-`.U64` unsigned, `.F32` single-precision float, `.P8` 8-bit polynomial (carry-less). Some instructions just give a size: `.8`, `.16`, `.32`, `.64`.
- **Scalar**: `Dm[x]` is lane x of Dm, used by the "by scalar" multiply forms.
- NEON floating point is single precision only, and always flushes denormals to zero and rounds to nearest, whatever FPSCR says.
- NEON data-processing instructions are unconditional in ARM code.

| Suffix in the name | Meaning | Shapes |
| --- | --- | --- |
| `L` (long) | Result lanes are twice as wide | D, D → Q |
| `W` (wide) | Second operand is widened first | Q, D → Q |
| `N` (narrow) | Result lanes are half as wide | Q → D |
| `Q` (prefix) | Saturating; sets the sticky FPSCR.QC flag when it clamps |  |
| `R` | Rounding instead of truncating |  |
| `H` | Halving: (a ± b) / 2, never overflows |  |
| `P` | Pairwise: combines adjacent lanes |  |

### Add, subtract, average

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VADD` | `VADD.<I8-I64/F32> Qd, Qn, Qm` (or D) | Lane-by-lane add, wrapping on overflow | `vadd.i32 q0, q1, q2` |
| `VADDL` | `VADDL.<S/U 8-32> Qd, Dn, Dm` | Widen both inputs, then add (no overflow possible) | `vaddl.s16 q0, d2, d3` |
| `VADDW` | `VADDW.<S/U 8-32> Qd, Qn, Dm` | Add widened Dm lanes to Qn. Accumulates bytes into 16-bit sums | `vaddw.u8 q0, q1, d4` |
| `VADDHN` | `VADDHN.<I16-I64> Dd, Qn, Qm` | Add, then keep the high half of each lane | `vaddhn.i32 d0, q1, q2` |
| `VRADDHN` | `VRADDHN.<I16-I64> Dd, Qn, Qm` | Same, rounded | `vraddhn.i32 d0, q1, q2` |
| `VQADD` | `VQADD.<S/U 8-64> Qd, Qn, Qm` | Saturating add | `vqadd.s16 q0, q1, q2` |
| `VHADD` | `VHADD.<S/U 8-32> Dd, Dn, Dm` | (a + b) >> 1, truncated | `vhadd.u8 d0, d1, d2` |
| `VRHADD` | `VRHADD.<S/U 8-32> Dd, Dn, Dm` | (a + b + 1) >> 1: the rounded average of two pixels | `vrhadd.u8 d0, d1, d2` |
| `VSUB` | `VSUB.<I8-I64/F32> Qd, Qn, Qm` | Lane-by-lane subtract | `vsub.i16 q0, q1, q2` |
| `VSUBL` | `VSUBL.<S/U 8-32> Qd, Dn, Dm` | Widen, then subtract | `vsubl.u8 q0, d2, d3` |
| `VSUBW` | `VSUBW.<S/U 8-32> Qd, Qn, Dm` | Subtract widened Dm lanes from Qn | `vsubw.s16 q0, q1, d4` |
| `VSUBHN` / `VRSUBHN` | `VSUBHN.<I16-I64> Dd, Qn, Qm` | Subtract, keep the high half (R = rounded) | `vsubhn.i16 d0, q1, q2` |
| `VQSUB` | `VQSUB.<S/U 8-64> Qd, Qn, Qm` | Saturating subtract (unsigned clamps at 0) | `vqsub.u8 q0, q1, q2` |
| `VHSUB` | `VHSUB.<S/U 8-32> Dd, Dn, Dm` | (a − b) >> 1 | `vhsub.s16 d0, d1, d2` |

### Absolute difference, min/max, pairwise

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VABD` | `VABD.<S/U 8-32/F32> Qd, Qn, Qm` | abs(a − b) per lane | `vabd.u8 q0, q1, q2` |
| `VABDL` | `VABDL.<S/U 8-32> Qd, Dn, Dm` | Absolute difference, widened | `vabdl.u8 q0, d2, d3` |
| `VABA` | `VABA.<S/U 8-32> Qd, Qn, Qm` | d += abs(a − b): sum of absolute differences for block matching | `vaba.u8 q0, q1, q2` |
| `VABAL` | `VABAL.<S/U 8-32> Qd, Dn, Dm` | Widened version of `VABA` | `vabal.u8 q0, d2, d3` |
| `VMAX` / `VMIN` | `VMAX.<S/U 8-32/F32> Qd, Qn, Qm` | Lane-wise maximum / minimum | `vmax.s32 q0, q1, q2` |
| `VPADD` | `VPADD.<I8-I32/F32> Dd, Dn, Dm` | Pairwise add: adjacent lanes of Dn, then of Dm, into Dd. D registers only | `vpadd.i16 d0, d1, d2` |
| `VPADDL` | `VPADDL.<S/U 8-32> Qd, Qm` | Add adjacent pairs into lanes twice as wide. Repeat to sum a whole vector | `vpaddl.u8 q0, q1` |
| `VPADAL` | `VPADAL.<S/U 8-32> Qd, Qm` | Pairwise add long and accumulate into Qd | `vpadal.s16 q0, q1` |
| `VPMAX` / `VPMIN` | `VPMAX.<S/U 8-32/F32> Dd, Dn, Dm` | Max / min of adjacent pairs. D registers only | `vpmax.u8 d0, d1, d2` |

### Single-operand integer operations

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VABS` | `VABS.<S8-S32/F32> Qd, Qm` | Absolute value (−128 stays −128 for .S8) | `vabs.s16 q0, q1` |
| `VNEG` | `VNEG.<S8-S32/F32> Qd, Qm` | Negate | `vneg.s32 d0, d1` |
| `VQABS` / `VQNEG` | `VQABS.<S8-S32> Qd, Qm` | Saturating abs / negate: −128 becomes 127 | `vqabs.s8 q0, q1` |
| `VCLS` | `VCLS.<S8-S32> Qd, Qm` | Count leading sign bits per lane | `vcls.s8 q0, q1` |
| `VCLZ` | `VCLZ.<I8-I32> Qd, Qm` | Count leading zeros per lane | `vclz.i32 q0, q1` |
| `VCNT` | `VCNT.8 Qd, Qm` | Count set bits in each byte (population count) | `vcnt.8 d0, d1` |

Summing 16 bytes in q0: `vpaddl.u8 q0, q0`, `vpaddl.u16 q0, q0`, `vpaddl.u32 q0, q0` leaves two 64-bit partial sums in d0 and d1.

## 16. NEON multiply, compare and logic

### Multiply

"By scalar" forms multiply every lane by one lane `Dm[x]`. For 16-bit lanes that scalar must come from d0-d7; for 32-bit lanes, from d0-d15.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VMUL` | `VMUL.<I8-I32/F32/P8> Qd, Qn, Qm` or `Qd, Qn, Dm[x]` | Lane-by-lane multiply, keeping the low half of integer products. `.P8` is carry-less (polynomial) multiply | `vmul.f32 q0, q1, d4[1]` |
| `VMULL` | `VMULL.<S/U 8-32/P8> Qd, Dn, Dm` or `Qd, Dn, Dm[x]` | Long multiply: full double-width products. `.P8` gives 16-bit polynomial products for CRC and GCM | `vmull.s16 q0, d2, d3` |
| `VMLA` / `VMLS` | `VMLA.<I8-I32/F32> Qd, Qn, Qm` or `Qd, Qn, Dm[x]` | d = d + n × m / d = d − n × m. For floats this rounds twice (not fused) | `vmla.f32 q0, q1, d4[0]` |
| `VMLAL` / `VMLSL` | `VMLAL.<S/U 8-32> Qd, Dn, Dm` or `Qd, Dn, Dm[x]` | Widening multiply-accumulate: the workhorse of integer filters | `vmlal.s16 q0, d2, d3` |
| `VFMA` / `VFMS` | `VFMA.F32 Qd, Qn, Qm` | Fused multiply-add / subtract, one rounding (NEONv2, new on the A15). No by-scalar form | `vfma.f32 q0, q1, q2` |
| `VQDMULH` | `VQDMULH.<S16/S32> Qd, Qn, Qm` or `Qd, Qn, Dm[x]` | Saturating doubling multiply, high half: (2 × a × b) >> 16 or 32. Q15 × Q15 → Q15 fixed point | `vqdmulh.s16 q0, q1, q2` |
| `VQRDMULH` | `VQRDMULH.<S16/S32> Qd, Qn, Qm` or `Qd, Qn, Dm[x]` | Same, rounded | `vqrdmulh.s32 q0, q1, d4[1]` |
| `VQDMULL` | `VQDMULL.<S16/S32> Qd, Dn, Dm` or `Qd, Dn, Dm[x]` | Saturating doubling multiply long: 2 × a × b at double width | `vqdmull.s16 q0, d2, d3` |
| `VQDMLAL` / `VQDMLSL` | `VQDMLAL.<S16/S32> Qd, Dn, Dm` or `Qd, Dn, Dm[x]` | Saturating doubling multiply, then add to / subtract from Qd | `vqdmlal.s16 q0, d2, d3` |

### Compare

Each result lane is all ones (true) or all zeros (false): a mask for `VBSL` and the logic instructions.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VCEQ` | `VCEQ.<I8-I32/F32> Qd, Qn, Qm` or `Qd, Qm, #0` | Lanes equal | `vceq.i8 d0, d1, #0` (find zero bytes) |
| `VCGE` | `VCGE.<S/U 8-32/F32> Qd, Qn, Qm` or `Qd, Qm, #0` | n ≥ m. The `#0` form is signed or float only | `vcge.s16 q0, q1, q2` |
| `VCGT` | `VCGT.<S/U 8-32/F32> Qd, Qn, Qm` or `Qd, Qm, #0` | n > m | `vcgt.u8 d0, d1, d2` |
| `VCLE` / `VCLT` | `VCLE.<S8-S32/F32> Qd, Qm, #0` | n ≤ 0 / n < 0. With two registers the assembler turns them into `VCGE` / `VCGT` with the operands swapped | `vclt.s32 q0, q1, #0` (mask of negative lanes) |
| `VACGE` / `VACGT` | `VACGE.F32 Qd, Qn, Qm` | abs(n) ≥ abs(m) / abs(n) > abs(m) | `vacge.f32 q0, q1, q2` |
| `VTST` | `VTST.<8/16/32> Qd, Qn, Qm` | True where (n AND m) ≠ 0: test bits in every lane | `vtst.8 d0, d1, d2` |

### Bitwise logic and select

These ignore lane boundaries, so they take no data type (or any).

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VAND` | `VAND Qd, Qn, Qm` | d = n AND m | `vand q0, q1, q2` |
| `VORR` | `VORR Qd, Qn, Qm` or `VORR.<I16/I32> Qd, #imm` | d = n OR m. The immediate form ORs an 8-bit value (in any byte position) into every lane | `vorr.i32 q0, #0xff00` |
| `VORN` | `VORN Qd, Qn, Qm` | d = n OR NOT m | `vorn d0, d1, d2` |
| `VEOR` | `VEOR Qd, Qn, Qm` | d = n XOR m | `veor q0, q1, q2` |
| `VBIC` | `VBIC Qd, Qn, Qm` or `VBIC.<I16/I32> Qd, #imm` | d = n AND NOT m (clear bits) | `vbic.i16 q0, #0xff` |
| `VMVN` | `VMVN Qd, Qm` | d = NOT m (immediate form in section 18) | `vmvn q0, q1` |
| `VBSL` | `VBSL Qd, Qn, Qm` | Bitwise select with Qd as the mask: where a bit of d is 1 take n's bit, else m's. d = (d AND n) OR (NOT d AND m) | `vbsl q0, q1, q2` |
| `VBIT` | `VBIT Qd, Qn, Qm` | Insert n's bits into d where m is 1 | `vbit q0, q1, q2` |
| `VBIF` | `VBIF Qd, Qn, Qm` | Insert n's bits into d where m is 0 | `vbif d0, d1, d2` |

Branch-free per-lane maximum: `vcgt.s32 q2, q0, q1` (mask where q0 > q1), then `vbsl q2, q0, q1` (q2 = q0 there, q1 elsewhere).

## 17. NEON shifts, narrowing, widening and conversions

### Shifts

Immediate shifts use the same amount for every lane. Register shifts (`VSHL Qd, Qn, Qm`) shift each lane by the signed value in the bottom byte of the matching lane of Qm: positive = left, negative = right.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VSHL` | `VSHL.<I8-I64> Qd, Qm, #imm` / `VSHL.<S/U 8-64> Qd, Qn, Qm` | Shift left by a constant, or by a per-lane signed amount | `vshl.i32 q0, q1, #3` |
| `VSHR` | `VSHR.<S/U 8-64> Qd, Qm, #1-size` | Shift right: arithmetic for `.S`, logical for `.U` | `vshr.u8 q0, q1, #2` |
| `VRSHR` | `VRSHR.<S/U 8-64> Qd, Qm, #imm` | Rounding shift right (adds half before shifting) | `vrshr.s16 q0, q1, #4` |
| `VSRA` / `VRSRA` | `VSRA.<S/U 8-64> Qd, Qm, #imm` | Shift right and accumulate: d += m >> imm (R = rounded) | `vsra.u32 q0, q1, #8` |
| `VQSHL` | `VQSHL.<S/U 8-64> Qd, Qm, #imm` or `Qd, Qn, Qm` | Saturating shift left | `vqshl.s8 q0, q1, #3` |
| `VQSHLU` | `VQSHLU.<S8-S64> Qd, Qm, #imm` | Signed input, saturating left shift to an unsigned result (negatives become 0) | `vqshlu.s16 q0, q1, #2` |
| `VRSHL` / `VQRSHL` | `VRSHL.<S/U 8-64> Qd, Qn, Qm` | Per-lane register shift with rounding (Q = also saturating) | `vrshl.s32 q0, q1, q2` |
| `VSLI` | `VSLI.<8-64> Qd, Qm, #imm` | Shift left and insert: d = (m << imm) with d's low imm bits kept. Packs bit fields | `vsli.32 q0, q1, #8` |
| `VSRI` | `VSRI.<8-64> Qd, Qm, #imm` | Shift right and insert: d's top imm bits kept. Builds RGB565 pixels | `vsri.16 d0, d1, #4` |

### Narrowing and widening

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VMOVL` | `VMOVL.<S/U 8-32> Qd, Dm` | Widen each lane (sign- or zero-extend) | `vmovl.u8 q0, d2` (bytes to halfwords) |
| `VMOVN` | `VMOVN.<I16-I64> Dd, Qm` | Narrow, keeping the low half of each lane | `vmovn.i32 d0, q1` |
| `VQMOVN` | `VQMOVN.<S/U 16-64> Dd, Qm` | Narrow with saturation | `vqmovn.s32 d0, q1` |
| `VQMOVUN` | `VQMOVUN.<S16-S64> Dd, Qm` | Signed input, saturate to unsigned narrow (e.g. 16-bit math back to 0-255 pixels) | `vqmovun.s16 d0, q1` |
| `VSHLL` | `VSHLL.<S/U 8-32> Qd, Dm, #imm` | Widen, then shift left (imm up to the lane size; `.I8 #8` etc. for exactly the lane size) | `vshll.u8 q0, d2, #4` |
| `VSHRN` / `VRSHRN` | `VSHRN.<I16-I64> Dd, Qm, #imm` | Shift right, then narrow (truncate). R = rounded | `vshrn.i32 d0, q1, #16` |
| `VQSHRN` / `VQRSHRN` | `VQSHRN.<S/U 16-64> Dd, Qm, #imm` | Shift right, narrow with saturation (R = rounded). Fixed-point results back to smaller lanes | `vqshrn.s32 d0, q1, #8` |
| `VQSHRUN` / `VQRSHRUN` | `VQSHRUN.<S16-S64> Dd, Qm, #imm` | Signed input, shift right, saturate to unsigned narrow | `vqshrun.s16 d0, q1, #4` |

### Conversions

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VCVT` (float/int) | `VCVT.<S32/U32>.F32 Qd, Qm` / `VCVT.F32.<S32/U32> Qd, Qm` | Convert every lane. Float to integer rounds toward zero and saturates | `vcvt.s32.f32 q0, q1` |
| `VCVT` (fixed point) | `VCVT.F32.<S32/U32> Qd, Qm, #fbits` (and the reverse) | Convert with `fbits` fraction bits (1-32) | `vcvt.f32.s32 q0, q1, #16` |
| `VCVT` (half) | `VCVT.F16.F32 Dd, Qm` / `VCVT.F32.F16 Qd, Dm` | Pack four floats into four halves, or unpack | `vcvt.f16.f32 d0, q1` |

### Reciprocal and square-root estimates

NEON has no divide or square root. Instead, take a fast \~8-bit estimate and refine it with Newton-Raphson steps; each step roughly doubles the number of correct bits.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VRECPE` | `VRECPE.<F32/U32> Qd, Qm` | Estimate of 1/m | `vrecpe.f32 q0, q1` |
| `VRSQRTE` | `VRSQRTE.<F32/U32> Qd, Qm` | Estimate of 1/√m | `vrsqrte.f32 q0, q1` |
| `VRECPS` | `VRECPS.F32 Qd, Qn, Qm` | Newton step for 1/x: d = 2 − n × m | `vrecps.f32 q0, q1, q2` |
| `VRSQRTS` | `VRSQRTS.F32 Qd, Qn, Qm` | Newton step for 1/√x: d = (3 − n × m) / 2 | `vrsqrts.f32 q0, q1, q2` |

```asm
    @ q0 = a / q1, four lanes at once
    vrecpe.f32  q2, q1          @ x0 ~ 1/b (about 8 bits)
    vrecps.f32  q3, q1, q2      @ 2 - b*x0
    vmul.f32    q2, q2, q3      @ x1 (about 16 bits)
    vrecps.f32  q3, q1, q2
    vmul.f32    q2, q2, q3      @ x2 (close to full single precision)
    vmul.f32    q0, q0, q2      @ a * (1/b)
```

## 18. NEON constants, permutes, table lookup and structured load/store

### Constants and broadcasting

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VMOV` (immediate) | `VMOV.<I8/I16/I32/I64/F32> Qd, #imm` | Set every lane to a constant. .I16/.I32 take an 8-bit value in one byte position; .I64 takes bytes that are each 0x00 or 0xFF; .F32 takes the same small set as VFP | `vmov.i8 q0, #0x55` · `vmov.i32 q0, #0` |
| `VMVN` (immediate) | `VMVN.<I16/I32> Qd, #imm` | Set every lane to NOT imm | `vmvn.i32 q0, #0xff` (0xFFFFFF00 in each lane) |
| `VMOV` (register) | `VMOV Qd, Qm` | Copy a whole register | `vmov q0, q1` |
| `VDUP` (core) | `VDUP.<8/16/32> Qd, Rt` | Copy a core register into every lane | `vdup.32 q0, r0` |
| `VDUP` (scalar) | `VDUP.<8/16/32> Qd, Dm[x]` | Copy one lane into every lane | `vdup.16 d0, d1[2]` |

### Rearranging lanes

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VEXT` | `VEXT.<8/16/32/64> Qd, Qn, Qm, #imm` | Extract: take lanes from position imm of the concatenation (n's lanes, then m's). A sliding window across two vectors | `vext.8 q0, q1, q2, #3` |
| `VREV16` / `VREV32` / `VREV64` | `VREV64.<8/16/32> Qd, Qm` | Reverse the order of lanes inside each 16-, 32- or 64-bit group. `VREV32.8` byte-swaps every word | `vrev64.32 q0, q1` |
| `VSWP` | `VSWP Qd, Qm` | Swap two registers | `vswp d0, d1` |
| `VTRN` | `VTRN.<8/16/32> Qd, Qm` | Transpose: treat the pair as 2×2 blocks and swap the off-diagonal lanes. Building block for matrix transposes | `vtrn.16 d0, d1` |
| `VUZP` | `VUZP.<8/16/32> Qd, Qm` | Unzip (de-interleave): even lanes of both into d, odd lanes into m | `vuzp.8 q0, q1` |
| `VZIP` | `VZIP.<8/16/32> Qd, Qm` | Zip (interleave): the inverse of `VUZP` | `vzip.32 d0, d1` |
| `VTBL` | `VTBL.8 Dd, {Dn-Dn+3}, Dm` | Table lookup: each byte of Dm selects a byte from a table of 1-4 D registers (up to 32 bytes). Out-of-range indexes give 0. Any byte shuffle | `vtbl.8 d0, {d2, d3}, d4` |
| `VTBX` | `VTBX.8 Dd, {list}, Dm` | Same, but out-of-range indexes leave the byte of Dd unchanged | `vtbx.8 d0, {d2}, d4` |

### Structured loads and stores

`VLDn` loads structures of n elements and de-interleaves them, one element type per register; `VSTn` interleaves on store. Write-back: `[Rn]!` advances by the bytes transferred, `[Rn], Rm` advances by Rm. An alignment hint (`[r0:128]`) makes the access faster and faults if the address isn't aligned.

| Instruction | Syntax | What it does | Example |
| --- | --- | --- | --- |
| `VLD1` | `VLD1.<8-64> {Dd-Dd+3}, [Rn{:align}]{!}` | Load 1-4 registers of contiguous elements (no de-interleaving) | `vld1.32 {d0, d1}, [r0]!` |
| `VLD1` (one lane) | `VLD1.<8-32> {Dd[x]}, [Rn]` | Load one element into one lane, others unchanged | `vld1.16 {d0[2]}, [r0]` |
| `VLD1` (all lanes) | `VLD1.<8-32> {Dd[]}, [Rn]` | Load one element and replicate it into every lane | `vld1.32 {d0[]}, [r0]` |
| `VLD2` | `VLD2.<8-32> {Dd, Dd+1}, [Rn]` or `{Dd, Dd+2}` | De-interleave pairs: element 0 of each pair into the first register, element 1 into the second. Stereo left/right, complex real/imaginary | `vld2.16 {d0, d1}, [r0]!` |
| `VLD3` | `VLD3.<8-32> {Dd, Dd+1, Dd+2}, [Rn]` | De-interleave triples: RGB pixels into separate R, G, B registers | `vld3.8 {d0, d1, d2}, [r0]!` |
| `VLD4` | `VLD4.<8-32> {Dd-Dd+3}, [Rn]` | De-interleave quadruples: RGBA pixels | `vld4.8 {d0-d3}, [r0]` |
| `VST1` | `VST1.<8-64> {list}, [Rn{:align}]{!}` | Store 1-4 registers contiguously (also a one-lane form) | `vst1.32 {q0}, [r1]!` |
| `VST2` / `VST3` / `VST4` | `VST3.<8-32> {Dd, Dd+1, Dd+2}, [Rn]` | Interleave the registers back into 2-, 3- or 4-element structures | `vst3.8 {d0, d1, d2}, [r1]!` |

`VLD2`-`VLD4` and `VST2`-`VST4` also have one-lane forms (`{d0[1], d1[1]}`) and `VLD2`-`VLD4` have all-lanes forms (`{d0[], d1[], d2[]}`).

```asm
    @ c[i] = a[i] + b[i] for r3 floats (a multiple of 4)
loop:
    vld1.32   {q0}, [r0]!
    vld1.32   {q1}, [r1]!
    vadd.f32  q0, q0, q1
    vst1.32   {q0}, [r2]!
    subs      r3, r3, #4
    bgt       loop
```

## 19. Pseudo-instructions and GNU assembler directives

Pseudo-instructions look like instructions but the assembler turns them into one or more real ones. Directives (starting with `.`) control the assembler itself. All examples here assemble with GNU as.

### Pseudo-instructions

| Pseudo | Becomes | Example |
| --- | --- | --- |
| `LDR Rd, =expr` | `MOV`/`MVN` if the value fits, else a PC-relative load from a literal pool. Works for symbols too (gives the link-time address) | `ldr r0, =0x12345678` · `ldr r0, =label` |
| `ADR Rd, label` | `ADD`/`SUB Rd, pc, #offset`: the run-time address, position-independent | `adr r0, label` |
| `ADRL Rd, label` | **ARM only.** Two instructions, for labels beyond `ADR`'s range | `adrl r0, label` |
| `NEG Rd, Rm` | `RSB Rd, Rm, #0` | `neg r0, r1` |
| `PUSH` / `POP` | `STMDB sp!` / `LDMIA sp!` (or a single `STR`/`LDR` for one register) | `push {r4, lr}` |
| `NOP` | The architected `NOP` hint | `nop` |
| Immediate flipping | `mov r0, #-1` becomes `mvn r0, #0`; `cmp r0, #-1` becomes `cmn r0, #1`; `and r0, r1, #0xFFFFFF00` becomes `bic r0, r1, #0xFF` | `mov r0, #-1` |
| `#:lower16:sym` / `#:upper16:sym` | The low and high 16 bits of an address, for `MOVW`/`MOVT` | `movw r2, #:lower16:msg` |

### Directives

| Directive | What it does | Example |
| --- | --- | --- |
| `.syntax unified` | Use unified ARM/Thumb syntax. Put it at the top of every file | `.syntax unified` |
| `.arm` / `.thumb` | Assemble what follows as ARM or Thumb (also `.code 32` / `.code 16`) | `.thumb` |
| `.thumb_func` | Mark the next label as a Thumb function, so its address gets bit 0 set and `BX`/`BLX` to it switch state. Needed on every Thumb function label | `.thumb_func` |
| `.cpu` / `.arch` / `.fpu` | Select the target, which decides which instructions are accepted | `.cpu cortex-a15` · `.fpu neon-vfpv4` |
| `.arch_extension` | Enable an optional extension: `idiv`, `virt` (HVC, ERET), `sec` (SMC), `mp` (PLDW) | `.arch_extension virt` |
| `.section` | Switch to a named section with flags (`"ax"` = allocatable + executable, `"aw"` = writable) | `.section .text.boot, "ax", %progbits` |
| `.text` / `.data` / `.bss` | Shortcuts for the standard sections | `.data` |
| `.global` / `.weak` | Export a symbol to the linker / export it as overridable | `.global _start` |
| `.type` / `.size` | Mark a symbol as a function or object and record its size (for debuggers and `objdump`) | `.type _start, %function` · `.size _start, . - _start` |
| `.align` / `.balign` / `.p2align` | Pad to a boundary. On ARM `.align n` means 2^n bytes; `.balign n` means n bytes | `.align 2` (4-byte boundary) |
| `.word` / `.hword` / `.byte` / `.quad` | Emit 32-, 16-, 8-, 64-bit data (`.long` = `.word`, `.short` = `.hword`) | `.word 1, 2, 3` |
| `.float` / `.double` | Emit IEEE single / double constants | `.float 1.5` |
| `.ascii` / `.asciz` | Emit a string, without / with a terminating zero (`.string` = `.asciz`) | `.asciz "hello\n"` |
| `.space` / `.skip` / `.fill` | Reserve bytes (optionally filled); `.fill` repeats a value of a given size | `.space 16, 0xff` · `.fill 4, 2, 0xabcd` |
| `.equ` / `.set` | Define a named constant | `.equ UART0, 0x09000000` |
| `name .req reg` / `.unreq` | Give a register a readable alias, and remove it | `acc .req r4` |
| `.macro` / `.endm` | Define a macro; refer to arguments as `\name` | `.macro delay n` ... `mov r0, #\n` ... `.endm` |
| `.rept` / `.endr` | Repeat a block n times | `.rept 2` |
| `.if` / `.ifdef` / `.else` / `.endif` | Conditional assembly | `.if COUNT > 5` |
| `.include` | Insert another file | `.include "regs.inc"` |
| `.ltorg` / `.pool` | Dump the pending `LDR =` literals here. Place it after an unconditional branch or return so it is never executed, and within about 4 KB of the loads | `.ltorg` |
| `.inst` | Emit a raw instruction encoding (`.inst.n` / `.inst.w` for 16- / 32-bit Thumb) | `.inst 0xe1a00000` |
| Local labels | `1:` can be defined many times; `1b` jumps to the nearest one before, `1f` after | `subs r0, r0, #1` / `bne 1b` |
| `.` | The current address | `.size f, . - f` |

## 20. Common idioms and gotchas

### Idioms

Each line works in both ARM and Thumb (`IT` is ignored in ARM code).

| Task | Code |
| --- | --- |
| 64-bit add (r1:r0 += r3:r2) | `adds r0, r0, r2` / `adc r1, r1, r3` |
| 64-bit subtract | `subs r0, r0, r2` / `sbc r1, r1, r3` |
| 64-bit unsigned compare, then `blo`, `bhi`, `beq`... | `cmp r1, r3` / `it eq` / `cmpeq r0, r2` |
| Absolute value without a branch | `eor r1, r0, r0, asr #31` / `sub r0, r1, r0, asr #31` |
| Signed minimum | `cmp r0, r1` / `it gt` / `movgt r0, r1` |
| Clamp to 0-255 | `usat r0, #8, r0` |
| Multiply by 5 / by 15 | `add r0, r0, r0, lsl #2` / `rsb r0, r0, r0, lsl #4` |
| Round up to a multiple of 8 | `add r0, r0, #7` / `bic r0, r0, #7` |
| Is r0 a power of two (or zero)? Z = 1 if so | `sub r1, r0, #1` / `tst r0, r1` |
| Write a 3-bit field at bit 4 of a register in memory | `ldr r1, [r0]` / `bfi r1, r2, #4, #3` / `str r1, [r0]` |
| Zero memory 8 bytes at a time | `mov r2, #0` / `mov r3, #0` / `strd r2, r3, [r0], #8` (ARM needs an even first register) |
| Index of the lowest set bit | `rbit r1, r0` / `clz r1, r1` |
| Count-down loop | `subs r2, r2, #1` / `bne loop` |

### Gotchas

1. **PC reads ahead**: + 8 in ARM, + 4 in Thumb. Let `ADR`, `LDR =` and labels compute offsets for you.
2. **Thumb addresses need bit 0 set.** Mark every Thumb function with `.thumb_func`. A `BX` to an even address from Thumb code switches to ARM and usually crashes a few instructions later.
3. **Flags change only when asked**: `ADDS`, not `ADD`, plus `CMP`/`CMN`/`TST`/`TEQ`. Write the `S` when you mean it and let the assembler pick the encoding.
4. **The FPU is off at reset.** Compilers using the hard-float ABI may emit `VPUSH` or `VMOV` even in integer-looking code, so enable CP10/CP11 and `FPEXC.EN` early in boot.
5. **`SDIV`/`UDIV` by zero silently return 0.** Check the divisor yourself.
6. **Alignment**: `LDRD`, `STRD`, `LDM`, `STM`, `LDREX` and `VLDR` fault on unaligned addresses even when `LDR` would cope.
7. **Barriers are your job**: `ISB` after CP15 writes and after enabling the MMU; `DSB` after page-table writes, after cache maintenance and before `WFI`; `DMB` between writing shared data and publishing it.
8. **Stack alignment**: SP must be a multiple of 8 at every public call (AAPCS). An odd number of pushed registers breaks code that uses `LDRD` or doubles on the stack.
9. **Literal pool out of range**: add `.ltorg` after a nearby unconditional branch or return.
10. **Exception return**: use `SUBS PC, LR, #n` or `LDM ... ^`, which restore CPSR from SPSR. A plain `BX LR` from an exception handler leaves the CPU in the exception mode.
11. **IT blocks**: at most 4 instructions, a branch only as the last one, and never branch into the middle of one.
