/*
 * Lesson 1 - Reset: the very first instructions
 *
 * Goal: see exactly what the CPU does at power-on, with NO RAM and NO stack.
 *
 *   - The CPU fetches its first instruction from address 0x0 (flash).
 *   - Address 0x0 holds the vector table: 8 instructions, one per exception.
 *   - Only the reset slot does anything; the rest are "b ." (branch to self),
 *     because no exceptions are expected this early.
 *   - The reset handler reads a few system registers and prints them.
 *
 * Try in GDB:  make debug L=1   (terminal 1)
 *              make gdb L=1     (terminal 2)
 *   (gdb) stepi            <- you are at 0x0, step into reset_handler
 *   (gdb) info registers   <- note CPSR = 0x400001d3: SVC mode, IRQ/FIQ masked
 */
#include "platform.h"

/* ------------------------------------------------------------------
 * Vector table at 0x0 (the linker script puts .vectors first in flash)
 * ------------------------------------------------------------------ */
    .section .vectors, "ax"
    .arm
    .global _start
_start:
    b       reset_handler           @ 0x00 Reset
    b       .                       @ 0x04 Undefined instruction
    b       .                       @ 0x08 Supervisor call
    b       .                       @ 0x0C Prefetch abort
    b       .                       @ 0x10 Data abort
    b       .                       @ 0x14 (unused)
    b       .                       @ 0x18 IRQ
    b       .                       @ 0x1C FIQ

/* ------------------------------------------------------------------
 * reset_handler: no stack exists, so we only call leaf print routines
 * ------------------------------------------------------------------ */
    .text
reset_handler:
    ldr     r0, =msg_banner
    bl      uart_puts

    /* CPSR: current mode, interrupt masks, condition flags */
    mrs     r4, cpsr
    mov     r1, r4
    ldr     r0, =lbl_cpsr
    bl      uart_print_val
    ldr     r0, =lbl_mode
    bl      uart_puts
    mov     r0, r4
    bl      print_mode
    bl      uart_newline

    /* MIDR: which CPU is this? 0x41xFC0Fx = ARM (0x41) Cortex-A15 (0xC0F) */
    mrc     p15, 0, r1, c0, c0, 0
    ldr     r0, =lbl_midr
    bl      uart_print_reg

    /* MPIDR: which core in a cluster (low bits = core number) */
    mrc     p15, 0, r1, c0, c0, 5
    ldr     r0, =lbl_mpidr
    bl      uart_print_reg

    /* SCTLR: system control. Bit 0 (M) = 0, so the MMU is OFF.
     * Bits 2 (C) and 12 (I) = 0, so the caches are OFF. */
    mrc     p15, 0, r1, c1, c0, 0
    ldr     r0, =lbl_sctlr
    bl      uart_print_reg

    /* VBAR: where exceptions go (0 = the table at 0x0 above) */
    mrc     p15, 0, r1, c12, c0, 0
    ldr     r0, =lbl_vbar
    bl      uart_print_reg

    /* Reading PC in ARM state gives "this instruction + 8".
     * Compare it with the instruction's real address from adr. */
here:
    mov     r5, pc                  @ r5 = here + 8
    adr     r1, here                @ r1 = here (assembler computed the offset)
    ldr     r0, =lbl_here
    bl      uart_print_val
    mov     r1, r5
    ldr     r0, =lbl_pc
    bl      uart_print_reg

    ldr     r0, =msg_done
    bl      uart_puts

halt:
    wfi                             @ sleep until an interrupt (none will come)
    b       halt

    .ltorg

    .section .rodata
msg_banner: .asciz "\r\n=== Lesson 1: reset ===\r\nRunning from flash, no RAM, no stack.\r\n\r\n"
lbl_cpsr:   .asciz "CPSR  = "
lbl_mode:   .asciz "mode: "
lbl_midr:   .asciz "MIDR  = "
lbl_mpidr:  .asciz "MPIDR = "
lbl_sctlr:  .asciz "SCTLR = "
lbl_vbar:   .asciz "VBAR  = "
lbl_here:   .asciz "address of 'here' = "
lbl_pc:     .asciz "PC read at 'here' = "
msg_done:   .asciz "\r\nDone. Press Ctrl-A then X to quit QEMU.\r\n"
