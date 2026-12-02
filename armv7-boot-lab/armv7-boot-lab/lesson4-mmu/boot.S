/*
 * Lesson 4 - Page tables, MMU and caches
 *
 * Goal: build a first-level translation table by hand, turn the MMU on,
 * and watch translation happen.
 *
 * ARMv7 short-descriptor format, simplest form: 4096 entries x 1 MB
 * "sections" = the whole 4 GB. Entry N translates VA N*1MB..N*1MB+1MB-1.
 *
 * Our map (VA -> PA):
 *   0x0000_0000 (64 MB)  -> same    Normal, cacheable   flash (code)
 *   0x0900_0000 (1 MB)   -> same    Device, never exec  UART
 *   0x4000_0000 (128 MB) -> same    Normal, cacheable   RAM
 *   0x8000_0000 (1 MB)   -> 0x4000_0000                 ALIAS of RAM
 *   0xB000_0000 (1 MB)   -> RAM, but AP = no access      permission fault demo
 *   everything else      -> invalid (entry = 0)          translation fault
 *
 * Code, stacks, UART and vectors are IDENTITY mapped (VA == PA). That is
 * what lets execution continue at the instruction right after the MMU
 * switches on.
 *
 * Try in GDB:  (gdb) break mmu_now_on
 *              (gdb) continue
 *              (gdb) p/x $SCTLR              <- bit 0 (M) now 1
 *              (gdb) monitor gva2gpa 0x80000000
 *              (gdb) x/4wx 0x80000000        <- GDB reads through the MMU too
 */
#include "platform.h"

/* Section descriptor = PA[31:20] | attributes. Bits:
 *   [1:0]=0b10 section   B=bit2  C=bit3  XN=bit4  domain=[8:5]
 *   AP[1:0]=[11:10]      TEX=[14:12]     AP[2]=bit15
 */
#define SECT_NORMAL     0x00001C0E  /* TEX=001 C=1 B=1: write-back cacheable, AP=11 full access */
#define SECT_DEVICE     0x00000C16  /* TEX=000 C=0 B=1: shareable device, XN, AP=11 */
#define SECT_NOACCESS   0x0000100E  /* normal memory, but AP=00: no access at all */

    .section .vectors, "ax"
    .arm
    .global _start
_start:
    b       reset_handler           @ 0x00 Reset
    b       .                       @ 0x04 Undefined
    b       .                       @ 0x08 SVC
    b       .                       @ 0x0C Prefetch abort
    b       .                       @ 0x10 Data abort
    b       .                       @ 0x14 (unused)
    b       .                       @ 0x18 IRQ
    b       .                       @ 0x1C FIQ

    .text
reset_handler:
    ldr     r0, =msg_banner
    bl      uart_puts

    bl      init_stacks
    bl      init_ram                @ also zeroes the page table (in .bss)
    bl      install_vectors

    mrc     p15, 0, r1, c1, c0, 0
    ldr     r0, =lbl_sctlr_before
    bl      uart_print_reg

    /* ---------------- 1. build the translation table ---------------- */
    ldr     r0, =msg_build
    bl      uart_puts

    mov     r0, #0x000              @ flash: VA index, PA index, count, attrs
    mov     r1, #0x000
    mov     r2, #64
    ldr     r3, =SECT_NORMAL
    bl      map_sections

    mov     r0, #0x090              @ UART
    mov     r1, #0x090
    mov     r2, #1
    ldr     r3, =SECT_DEVICE
    bl      map_sections

    mov     r0, #0x400              @ RAM
    mov     r1, #0x400
    mov     r2, #128
    ldr     r3, =SECT_NORMAL
    bl      map_sections

    mov     r0, #0x800              @ ALIAS: VA 0x8000_0000 -> PA 0x4000_0000
    mov     r1, #0x400
    mov     r2, #1
    ldr     r3, =SECT_NORMAL
    bl      map_sections

    mov     r0, #0xB00              @ VA 0xB000_0000 -> RAM, but no access
    mov     r1, #0x400
    mov     r2, #1
    ldr     r3, =SECT_NOACCESS
    bl      map_sections

    ldr     r1, =ttb
    ldr     r0, =lbl_ttb
    bl      uart_print_reg
    ldr     r2, =ttb
    add     r2, r2, #(0x800 * 4)    @ offset 8192 is too big for one ldr
    ldr     r1, [r2]                @ show the alias entry itself
    ldr     r0, =lbl_entry800
    bl      uart_print_reg

    /* ---------------- 2. point the MMU at it and switch on ---------------- */
    ldr     r0, =msg_enable
    bl      uart_puts
    bl      enable_mmu

    .global mmu_now_on
mmu_now_on:
    mrc     p15, 0, r1, c1, c0, 0
    ldr     r0, =lbl_sctlr_after
    bl      uart_print_reg          @ M, C, Z, I bits now set

    /* run the tests in SYS mode, like Lesson 3 */
    msr     cpsr_c, #(MODE_SYS | CPSR_I | CPSR_F)

    /* ---------------- 3. translation demo: the alias ---------------- */
    ldr     r0, =msg_alias
    bl      uart_puts
    ldr     r4, =shared_word        @ VA == PA, somewhere in 0x4000_0000+
    add     r5, r4, #0x40000000     @ same offset in the 0x8000_0000 alias

    ldr     r1, =0x12345678
    str     r1, [r4]                @ write through the normal address
    mov     r1, r4
    ldr     r0, =lbl_va_real
    bl      uart_print_val
    ldr     r1, [r4]
    ldr     r0, =lbl_holds
    bl      uart_print_reg

    mov     r1, r5
    ldr     r0, =lbl_va_alias
    bl      uart_print_val
    ldr     r1, [r5]                @ read through the alias: same RAM!
    ldr     r0, =lbl_holds
    bl      uart_print_reg

    ldr     r1, =0xABCD0123
    str     r1, [r5]                @ write through the alias...
    ldr     r1, [r4]                @ ...and read through the real address
    ldr     r0, =lbl_back
    bl      uart_print_reg

    /* Ask the hardware to translate for us: ATS1CPR = "stage 1, current
     * state, privileged read". The result lands in PAR. */
    mcr     p15, 0, r5, c7, c8, 0   @ ATS1CPR(alias VA)
    isb
    mrc     p15, 0, r1, c7, c4, 0   @ PAR: PA[31:12] + attributes, bit 0 = fault
    ldr     r0, =lbl_par
    bl      uart_print_reg

    /* ---------------- 4. faults ---------------- */
    ldr     r0, =msg_fault1
    bl      uart_puts
    ldr     r1, =0xA0000000         @ entry 0xA00 was left as 0 (invalid)
    .global test_translation_fault
test_translation_fault:
    ldr     r2, [r1]

    ldr     r0, =msg_fault2
    bl      uart_puts
    ldr     r1, =0xB0000000         @ mapped, but AP = no access
    .global test_permission_fault
test_permission_fault:
    ldr     r2, [r1]

    ldr     r0, =msg_done
    bl      uart_puts
    b       hang

/* ------------------------------------------------------------------
 * map_sections(r0 = first VA index, r1 = first PA index,
 *              r2 = count, r3 = attribute bits)
 * Index = address >> 20 (one entry per MB).
 * ------------------------------------------------------------------ */
map_sections:
    push    {r4}
    ldr     r12, =ttb
1:  orr     r4, r3, r1, lsl #20     @ descriptor = PA base | attributes
    str     r4, [r12, r0, lsl #2]   @ ttb[VA index] = descriptor
    add     r0, r0, #1
    add     r1, r1, #1
    subs    r2, r2, #1
    bne     1b
    pop     {r4}
    bx      lr

/* ------------------------------------------------------------------
 * enable_mmu: the classic sequence. Every line matters.
 * ------------------------------------------------------------------ */
enable_mmu:
    ldr     r0, =ttb
    mcr     p15, 0, r0, c2, c0, 0   @ TTBR0 = table base (16 KB aligned)
    mov     r0, #0
    mcr     p15, 0, r0, c2, c0, 2   @ TTBCR = 0: TTBR0 covers all 4 GB
    ldr     r0, =0x55555555
    mcr     p15, 0, r0, c3, c0, 0   @ DACR: all 16 domains = "client"
                                    @ (client = check the AP bits)

    /* Throw away anything stale. On Cortex-A15 the hardware invalidates
     * the L1 caches at reset; on e.g. Cortex-A9 you must also invalidate
     * the data cache by set/way here. QEMU does not model caches. */
    mov     r0, #0
    mcr     p15, 0, r0, c8, c7, 0   @ TLBIALL: invalidate entire TLB
    mcr     p15, 0, r0, c7, c5, 0   @ ICIALLU: invalidate I-cache
    mcr     p15, 0, r0, c7, c5, 6   @ BPIALL: invalidate branch predictor
    dsb                             @ table writes + invalidations complete
    isb

    mrc     p15, 0, r0, c1, c0, 0
    orr     r0, r0, #SCTLR_M        @ MMU on
    orr     r0, r0, #SCTLR_C        @ data cache on
    orr     r0, r0, #SCTLR_Z        @ branch prediction on
    orr     r0, r0, #SCTLR_I        @ instruction cache on
    mcr     p15, 0, r0, c1, c0, 0
    isb                             @ next fetch goes through the MMU
    bx      lr                      @ works because this code is identity mapped

    .ltorg

/* ------------------------------------------------------------------ */
    .section .rodata
msg_banner:     .asciz "\r\n=== Lesson 4: page tables and MMU ===\r\n"
lbl_sctlr_before: .asciz "SCTLR before = "
msg_build:      .asciz "\r\n[1] Building the translation table\r\n"
lbl_ttb:        .asciz "  table base (TTBR0)   = "
lbl_entry800:   .asciz "  entry for VA 0x80000000 = "
msg_enable:     .asciz "\r\n[2] Enabling MMU + caches...\r\n"
lbl_sctlr_after: .asciz "  MMU is ON. SCTLR    = "
msg_alias:      .asciz "\r\n[3] Two virtual addresses, one physical location:\r\n"
lbl_va_real:    .asciz "  VA "
lbl_va_alias:   .asciz "  VA "
lbl_holds:      .asciz "holds "
lbl_back:       .asciz "  after writing via alias, real VA holds "
lbl_par:        .asciz "  hardware translation of alias (PAR) = "
msg_fault1:     .asciz "\r\n[4a] Reading unmapped VA 0xA0000000..."
msg_fault2:     .asciz "\r\n[4b] Reading no-access VA 0xB0000000..."
msg_done:       .asciz "\r\nDone. Press Ctrl-A then X to quit QEMU.\r\n"

    .data
    .align 2
shared_word:    .word 0             @ in the first MB of RAM, so the alias reaches it

    .section .bss.ttb, "aw", %nobits
    .align 14                       @ the table must be 16 KB aligned
    .global ttb
ttb:            .space 4096 * 4     @ 4096 entries, zeroed = all invalid
