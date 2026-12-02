/*
 * Lesson 3 - Exceptions: vector table in RAM, VBAR, and register dumps
 *
 * Goal: take three different exceptions on purpose, catch each one, print
 * every register at the moment it happened, and return safely.
 *
 *   1. SVC (supervisor call)  - "svc #42", how an OS system call starts
 *   2. Undefined instruction  - "udf #18", an instruction the CPU rejects
 *   3. Data abort             - an unaligned load with alignment checks on
 *
 * Setup follows the classic boot sequence:
 *   - the table at 0x0 (flash) only handles reset, others hang ("b .")
 *   - after RAM/stacks exist, install_vectors copies the real table into
 *     RAM and sets VBAR to it (see common/exceptions.S)
 *
 * The main code runs in SYS mode, not SVC. Why: an SVC exception enters
 * SVC mode and overwrites LR_svc. If the caller were also in SVC mode, its
 * own return address in LR would be destroyed.
 *
 * Try in GDB:  (gdb) break exc_svc
 *              (gdb) continue
 *              (gdb) info registers     <- now in SVC mode, look at lr and cpsr
 *              (gdb) p/x $VBAR
 */
#include "platform.h"

/* Load recognisable values into r0-r12 so they are easy to spot in dumps */
.macro LOAD_PATTERNS
    ldr     r0,  =0x00000000
    ldr     r1,  =0x11111111
    ldr     r2,  =0x22222222
    ldr     r3,  =0x33333333
    ldr     r4,  =0x44444444
    ldr     r5,  =0x55555555
    ldr     r6,  =0x66666666
    ldr     r7,  =0x77777777
    ldr     r8,  =0x88888888
    ldr     r9,  =0x99999999
    ldr     r10, =0xAAAAAAAA
    ldr     r11, =0xBBBBBBBB
    ldr     r12, =0xCCCCCCCC
.endm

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
    bl      init_ram
    bl      install_vectors         @ real table -> RAM, VBAR -> RAM

    mrc     p15, 0, r1, c12, c0, 0
    ldr     r0, =lbl_vbar
    bl      uart_print_reg

    /* leave SVC mode: run the rest in SYS mode (privileged, own LR) */
    msr     cpsr_c, #(MODE_SYS | CPSR_I | CPSR_F)
    ldr     r0, =msg_sys
    bl      uart_puts

    /* ---------------- Test 1: SVC ---------------- */
    ldr     r0, =msg_t1
    bl      uart_puts
    LOAD_PATTERNS
    .global test_svc
test_svc:
    svc     #42
    ldr     r0, =msg_back
    bl      uart_puts

    /* ---------------- Test 2: undefined instruction ---------------- */
    ldr     r0, =msg_t2
    bl      uart_puts
    LOAD_PATTERNS
    .global test_undef
test_undef:
    udf     #18                     @ permanently undefined encoding
    ldr     r0, =msg_back
    bl      uart_puts

    /* ---------------- Test 3: data abort (alignment) ---------------- */
    ldr     r0, =msg_t3
    bl      uart_puts
    mrc     p15, 0, r0, c1, c0, 0
    orr     r0, r0, #SCTLR_A        @ turn alignment checking ON
    mcr     p15, 0, r0, c1, c0, 0
    isb

    LOAD_PATTERNS
    ldr     r1, =(RAM_BASE + 1)     @ not a multiple of 4
    .global test_dabt
test_dabt:
    ldr     r2, [r1]                @ word load from an odd address -> abort

    mrc     p15, 0, r0, c1, c0, 0
    bic     r0, r0, #SCTLR_A        @ alignment checking OFF again
    mcr     p15, 0, r0, c1, c0, 0
    isb
    ldr     r0, =msg_back
    bl      uart_puts

    ldr     r0, =msg_done
    bl      uart_puts
    b       hang

    .ltorg

    .section .rodata
msg_banner: .asciz "\r\n=== Lesson 3: exceptions ===\r\n"
lbl_vbar:   .asciz "VBAR now points to the RAM vector table: "
msg_sys:    .asciz "Switched to SYS mode for the tests.\r\n"
msg_t1:     .asciz "\r\n--- Test 1: svc #42 ---"
msg_t2:     .asciz "\r\n--- Test 2: undefined instruction ---"
msg_t3:     .asciz "\r\n--- Test 3: unaligned load with SCTLR.A = 1 ---"
msg_back:   .asciz "<<< returned to SYS mode, program continues\r\n"
msg_done:   .asciz "\r\nAll three exceptions handled. Press Ctrl-A then X to quit QEMU.\r\n"
