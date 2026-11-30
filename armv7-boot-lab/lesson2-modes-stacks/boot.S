/*
 * Lesson 2 - CPU modes, banked registers, stacks and RAM setup
 *
 * Goal: build everything C code (or any real program) expects:
 *   1. a stack for every CPU mode       -> common/startup.S: init_stacks
 *   2. .data copied from flash to RAM   -> common/startup.S: init_ram
 *   3. .bss cleared to zero             -> common/startup.S: init_ram
 *
 * Then prove it works:
 *   - print each mode's SP: the same register name "sp" holds a different
 *     value in every mode (banked registers)
 *   - read a .data variable (initial value came from flash)
 *   - read a .bss variable (must be 0)
 *   - call a recursive function that needs a real stack
 *
 * Try in GDB:  (gdb) break after_setup
 *              (gdb) continue
 *              (gdb) banked          <- custom command: SP/LR of every mode
 *              (gdb) x/4wx &magic    <- .data variable now in RAM
 */
#include "platform.h"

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

    bl      init_stacks             @ every mode gets its own SP
    bl      init_ram                @ .data copied, .bss zeroed

    .global after_setup
after_setup:
    /* ---- 1. banked SP: switch into each mode, read SP, switch back ---- */
    ldr     r0, =msg_banked
    bl      uart_puts
    ldr     r4, =mode_list
1:  ldr     r5, [r4], #4            @ mode bits (0 = end of list)
    cmp     r5, #0
    beq     2f
    ldr     r6, [r4], #4            @ label
    orr     r5, r5, #(CPSR_I | CPSR_F)
    msr     cpsr_c, r5              @ enter that mode
    mov     r7, sp                  @ read ITS sp
    msr     cpsr_c, #(MODE_SVC | CPSR_I | CPSR_F)   @ back to SVC
    mov     r0, r6
    mov     r1, r7
    bl      uart_print_reg
    b       1b

    /* ---- 2. .data and .bss ---- */
2:  ldr     r0, =msg_ram
    bl      uart_puts
    ldr     r1, =magic
    ldr     r0, =lbl_magic_addr
    bl      uart_print_val
    ldr     r1, =magic
    ldr     r1, [r1]                @ 0xCAFEF00D: copied from flash by init_ram
    ldr     r0, =lbl_value
    bl      uart_print_reg

    ldr     r1, =zeroed
    ldr     r1, [r1]                @ 0: cleared by init_ram
    ldr     r0, =lbl_zeroed
    bl      uart_print_reg

    ldr     r2, =magic              @ RAM is writable: change the variable
    ldr     r1, [r2]
    add     r1, r1, #1
    str     r1, [r2]
    ldr     r1, [r2]
    ldr     r0, =lbl_after_inc
    bl      uart_print_reg

    /* ---- 3. a function that NEEDS the stack: factorial(10) ---- */
    ldr     r0, =msg_stack
    bl      uart_puts
    mov     r0, sp
    mov     r1, r0
    ldr     r0, =lbl_sp_before
    bl      uart_print_reg

    mov     r0, #10
    bl      factorial               @ recursion: 10 nested stack frames
    mov     r1, r0
    ldr     r0, =lbl_fact
    bl      uart_print_reg          @ 10! = 3628800 = 0x00375F00

    mov     r1, sp
    ldr     r0, =lbl_sp_after
    bl      uart_print_reg          @ same as before: every push was popped

    ldr     r0, =msg_done
    bl      uart_puts
halt:
    wfi
    b       halt

/* ------------------------------------------------------------------
 * factorial(r0 = n) -> r0 = n!
 * Each call pushes r4 and LR. Set a breakpoint on "fact_base" and run
 * "bt" or "x/24wx $sp" in GDB to see the stacked frames.
 * ------------------------------------------------------------------ */
factorial:
    push    {r4, lr}                @ save n's register and return address
    cmp     r0, #1
    bls     fact_base
    mov     r4, r0                  @ keep n
    sub     r0, r0, #1
    bl      factorial               @ r0 = (n-1)!
    mul     r0, r4, r0              @ n * (n-1)!
    pop     {r4, pc}                @ restore r4 and return in one instruction
fact_base:
    mov     r0, #1
    pop     {r4, pc}

    .ltorg

/* ------------------------------------------------------------------ */
    .section .rodata
    .align 2
mode_list:
    .word MODE_FIQ, l_fiq, MODE_IRQ, l_irq, MODE_ABT, l_abt
    .word MODE_UND, l_und, MODE_SYS, l_sys, MODE_SVC, l_svc, 0
l_fiq:  .asciz "  FIQ sp = "
l_irq:  .asciz "  IRQ sp = "
l_abt:  .asciz "  ABT sp = "
l_und:  .asciz "  UND sp = "
l_sys:  .asciz "  SYS sp = "
l_svc:  .asciz "  SVC sp = "

msg_banner:     .asciz "\r\n=== Lesson 2: modes, stacks, RAM ===\r\n"
msg_banked:     .asciz "\r\n[1] Same register 'sp', different value in every mode:\r\n"
msg_ram:        .asciz "\r\n[2] .data and .bss in RAM:\r\n"
lbl_magic_addr: .asciz "  'magic' lives at "
lbl_value:      .asciz "value = "
lbl_zeroed:     .asciz "  'zeroed' (.bss) = "
lbl_after_inc:  .asciz "  magic + 1       = "
msg_stack:      .asciz "\r\n[3] Recursive factorial(10) using the SVC stack:\r\n"
lbl_sp_before:  .asciz "  sp before  = "
lbl_fact:       .asciz "  10!        = "
lbl_sp_after:   .asciz "  sp after   = "
msg_done:       .asciz "\r\nDone. Press Ctrl-A then X to quit QEMU.\r\n"

/* ------------------------------------------------------------------ */
    .data
    .global magic
magic:  .word 0xCAFEF00D            @ initial value is stored in flash

    .bss
    .global zeroed
zeroed: .space 4                    @ must read as 0 after init_ram
