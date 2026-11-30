/*
 * exceptions.S - the "real" vector table and exception handlers
 *
 * Used by Lessons 3 and 4. The idea is the classic one:
 *   1. At reset the CPU uses the tiny table at address 0x0 (in flash),
 *      where everything except reset is "b ." (hang).
 *   2. Once RAM and stacks exist, copy a proper table into RAM and point
 *      VBAR (Vector Base Address Register) at it. From then on every
 *      exception goes through the RAM table.
 *
 * Reset itself never uses VBAR: on ARMv7 it always starts at 0x0
 * (or 0xFFFF0000 with high vectors).
 */
#include "platform.h"

    .text
    .arm

/* ------------------------------------------------------------------
 * The vector table that gets copied to RAM.
 *
 * Each slot is "ldr pc, [pc, #24]": load the handler ADDRESS from the
 * word 32 bytes later (PC reads as slot + 8, and 8 + 24 = 32). Unlike
 * "b handler", this reaches any address and still works after copying,
 * because both the instruction and its address word move together.
 * ------------------------------------------------------------------ */
    .align 5                                @ VBAR needs 32-byte alignment
vector_table_src:
    ldr     pc, [pc, #24]                   @ 0x00 reset (never taken via VBAR)
    ldr     pc, [pc, #24]                   @ 0x04 undefined instruction
    ldr     pc, [pc, #24]                   @ 0x08 supervisor call (svc)
    ldr     pc, [pc, #24]                   @ 0x0C prefetch abort
    ldr     pc, [pc, #24]                   @ 0x10 data abort
    ldr     pc, [pc, #24]                   @ 0x14 (unused, hyp trap)
    ldr     pc, [pc, #24]                   @ 0x18 IRQ
    ldr     pc, [pc, #24]                   @ 0x1C FIQ
    .word   exc_unexpected, exc_undef, exc_svc, exc_pabt
    .word   exc_dabt, exc_unexpected, exc_irq, exc_fiq

/* ------------------------------------------------------------------
 * install_vectors: copy the 16 words above into RAM, then set VBAR.
 * Leaf function. Caches are off when this runs, so no cache maintenance
 * is needed after writing instructions into RAM.
 * ------------------------------------------------------------------ */
    .global install_vectors
install_vectors:
    ldr     r0, =vector_table_src
    ldr     r1, =ram_vector_table
    mov     r2, #16
1:  ldr     r3, [r0], #4
    str     r3, [r1], #4
    subs    r2, r2, #1
    bne     1b

    ldr     r0, =ram_vector_table
    mcr     p15, 0, r0, c12, c0, 0          @ VBAR = ram_vector_table
    isb                                     @ make the new VBAR take effect
    bx      lr

/* ------------------------------------------------------------------
 * Handlers.
 *
 * Every handler starts with  stmfd sp!, {r0-r12, lr}  which saves a
 * 14-word "frame" on that mode's own stack:
 *
 *   sp + 0  : r0        ...       sp + 48 : r12        sp + 52 : lr
 *
 * and ends with  ldmfd sp!, {r0-r12, pc}^  where the "^" also copies
 * SPSR back into CPSR, returning to the interrupted mode and state.
 *
 * Where LR points on entry (ARM state):
 *   SVC          LR = svc instruction + 4      -> return to LR
 *   Undefined    LR = undefined instruction + 4 -> return to LR (skips it)
 *   Data abort   LR = faulting instruction + 8  -> LR-8 retries, LR-4 skips
 *   Prefetch     LR = faulting instruction + 4
 *   IRQ / FIQ    LR = next instruction + 4      -> return to LR-4
 * ------------------------------------------------------------------ */

    .global exc_svc
exc_svc:
    stmfd   sp!, {r0-r12, lr}
    mov     r4, sp                          @ r4 = frame (r4 is saved in it)
    ldr     r0, =msg_svc
    bl      uart_puts

    ldr     r1, [r4, #52]                   @ saved LR = address after svc
    ldr     r1, [r1, #-4]                   @ the svc instruction itself
    bic     r1, r1, #0xFF000000             @ its 24-bit immediate
    ldr     r0, =lbl_svcnum
    bl      uart_print_reg

    mov     r0, r4
    bl      dump_frame
    ldmfd   sp!, {r0-r12, pc}^              @ return after the svc

    .global exc_undef
exc_undef:
    stmfd   sp!, {r0-r12, lr}
    mov     r4, sp
    ldr     r0, =msg_undef
    bl      uart_puts

    ldr     r1, [r4, #52]
    sub     r1, r1, #4                      @ address of the bad instruction
    ldr     r0, =lbl_at
    bl      uart_print_val
    ldr     r1, [r4, #52]
    ldr     r1, [r1, #-4]                   @ its encoding
    ldr     r0, =lbl_instr
    bl      uart_print_reg

    mov     r0, r4
    bl      dump_frame
    ldmfd   sp!, {r0-r12, pc}^              @ resume at the NEXT instruction

    .global exc_dabt
exc_dabt:
    sub     lr, lr, #4                      @ LR-4 = instruction after the fault
    stmfd   sp!, {r0-r12, lr}
    mov     r4, sp
    ldr     r0, =msg_dabt
    bl      uart_puts

    ldr     r1, [r4, #52]
    sub     r1, r1, #4                      @ the faulting instruction
    ldr     r0, =lbl_at
    bl      uart_print_reg

    mrc     p15, 0, r5, c5, c0, 0           @ DFSR: why it faulted
    mov     r1, r5
    ldr     r0, =lbl_dfsr
    bl      uart_print_val
    mov     r0, r5
    bl      print_fault_status
    bl      uart_newline

    mrc     p15, 0, r1, c6, c0, 0           @ DFAR: which address faulted
    ldr     r0, =lbl_dfar
    bl      uart_print_reg

    mov     r0, r4
    bl      dump_frame
    ldmfd   sp!, {r0-r12, pc}^              @ skip the faulting instruction

    .global exc_pabt
exc_pabt:
    stmfd   sp!, {r0-r12, lr}
    mov     r4, sp
    ldr     r0, =msg_pabt
    bl      uart_puts
    mrc     p15, 0, r5, c5, c0, 1           @ IFSR
    mov     r1, r5
    ldr     r0, =lbl_ifsr
    bl      uart_print_val
    mov     r0, r5
    bl      print_fault_status
    bl      uart_newline
    mrc     p15, 0, r1, c6, c0, 2           @ IFAR
    ldr     r0, =lbl_ifar
    bl      uart_print_reg
    mov     r0, r4
    bl      dump_frame
    b       hang                            @ can't skip: the code itself is bad

exc_irq:
    ldr     r0, =msg_irq
    b       report_and_hang
exc_fiq:
    ldr     r0, =msg_fiq
    b       report_and_hang
exc_unexpected:
    ldr     r0, =msg_unexpected
report_and_hang:
    bl      uart_puts
    .global hang
hang:
    wfi
    b       hang

/* ------------------------------------------------------------------
 * dump_frame(r0 = frame pointer)
 * Prints r0-r12 and lr from a saved frame, 4 per line, then SPSR,
 * which holds the CPSR of the code that was interrupted.
 * Not a leaf: it calls the uart routines, so it saves LR on the stack.
 * ------------------------------------------------------------------ */
    .global dump_frame
dump_frame:
    push    {r4-r6, lr}
    mov     r4, r0                          @ frame
    ldr     r5, =reg_labels
    mov     r6, #0                          @ register index 0..13
1:  ldr     r0, [r5, r6, lsl #2]            @ label
    ldr     r1, [r4, r6, lsl #2]            @ saved value
    and     r2, r6, #3
    cmp     r2, #3                          @ 4th in the row?
    cmpne   r6, #13                         @ or the last one?
    beq     2f
    bl      uart_print_val
    b       3f
2:  bl      uart_print_reg
3:  add     r6, r6, #1
    cmp     r6, #14
    blo     1b

    mrs     r5, spsr                        @ CPSR at the moment of the exception
    mov     r1, r5
    ldr     r0, =lbl_spsr
    bl      uart_print_val
    ldr     r0, =lbl_from
    bl      uart_puts
    mov     r0, r5
    bl      print_mode
    bl      uart_newline
    mrs     r5, cpsr                        @ and the mode we are in now
    mov     r1, r5
    ldr     r0, =lbl_cpsr
    bl      uart_print_val
    ldr     r0, =lbl_now
    bl      uart_puts
    mov     r0, r5
    bl      print_mode
    bl      uart_newline
    pop     {r4-r6, pc}

/* ------------------------------------------------------------------
 * print_fault_status(r0 = DFSR or IFSR), short-descriptor format.
 * Fault status FS = {bit 10, bits 3:0}. Leaf (tail-calls uart_puts).
 * ------------------------------------------------------------------ */
print_fault_status:
    and     r1, r0, #0xF
    tst     r0, #(1 << 10)
    orrne   r1, r1, #0x10                   @ r1 = FS[4:0]
    ldr     r2, =fault_table
1:  ldr     r3, [r2], #4                    @ status code (or -1)
    ldr     r0, [r2], #4                    @ its description
    cmp     r3, r1
    cmnne   r3, #1
    bne     1b
    b       uart_puts

    .ltorg

/* ------------------------------------------------------------------ */
    .section .rodata
    .align 2
reg_labels:
    .word l_r0, l_r1, l_r2, l_r3, l_r4, l_r5, l_r6, l_r7
    .word l_r8, l_r9, l_r10, l_r11, l_r12, l_lr
l_r0:   .asciz "  r0  = "
l_r1:   .asciz "r1  = "
l_r2:   .asciz "r2  = "
l_r3:   .asciz "r3  = "
l_r4:   .asciz "  r4  = "
l_r5:   .asciz "r5  = "
l_r6:   .asciz "r6  = "
l_r7:   .asciz "r7  = "
l_r8:   .asciz "  r8  = "
l_r9:   .asciz "r9  = "
l_r10:  .asciz "r10 = "
l_r11:  .asciz "r11 = "
l_r12:  .asciz "  r12 = "
l_lr:   .asciz "lr  = "

    .align 2
fault_table:
    .word 0x01, f_align, 0x05, f_trans_s, 0x07, f_trans_p
    .word 0x03, f_af_s, 0x06, f_af_p, 0x09, f_dom_s, 0x0B, f_dom_p
    .word 0x0D, f_perm_s, 0x0F, f_perm_p, 0x08, f_ext, 0x02, f_debug
    .word -1, f_other
f_align:    .asciz "(alignment fault)"
f_trans_s:  .asciz "(translation fault, section)"
f_trans_p:  .asciz "(translation fault, page)"
f_af_s:     .asciz "(access flag fault, section)"
f_af_p:     .asciz "(access flag fault, page)"
f_dom_s:    .asciz "(domain fault, section)"
f_dom_p:    .asciz "(domain fault, page)"
f_perm_s:   .asciz "(permission fault, section)"
f_perm_p:   .asciz "(permission fault, page)"
f_ext:      .asciz "(synchronous external abort)"
f_debug:    .asciz "(debug event)"
f_other:    .asciz "(see ARM ARM table B3-23)"

msg_svc:        .asciz "\r\n>>> SVC exception (supervisor call)\r\n"
msg_undef:      .asciz "\r\n>>> UNDEFINED INSTRUCTION exception\r\n"
msg_dabt:       .asciz "\r\n>>> DATA ABORT exception\r\n"
msg_pabt:       .asciz "\r\n>>> PREFETCH ABORT exception (halting)\r\n"
msg_irq:        .asciz "\r\n>>> IRQ (no handler yet, halting)\r\n"
msg_fiq:        .asciz "\r\n>>> FIQ (no handler yet, halting)\r\n"
msg_unexpected: .asciz "\r\n>>> unexpected exception, halting\r\n"
lbl_svcnum:     .asciz "  svc number         = "
lbl_at:         .asciz "  instruction at     = "
lbl_instr:      .asciz "encoding = "
lbl_dfsr:       .asciz "  DFSR (fault status)= "
lbl_dfar:       .asciz "  DFAR (fault addr)  = "
lbl_ifsr:       .asciz "  IFSR (fault status)= "
lbl_ifar:       .asciz "  IFAR (fault addr)  = "
lbl_spsr:       .asciz "  SPSR = "
lbl_cpsr:       .asciz "  CPSR = "
lbl_from:       .asciz "interrupted mode: "
lbl_now:        .asciz "handler mode:     "

/* ------------------------------------------------------------------ */
    .section .bss
    .align 5                                @ 32-byte aligned for VBAR
    .global ram_vector_table
ram_vector_table:
    .space  64                              @ 8 instructions + 8 addresses
