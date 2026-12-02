/*
 * startup.S - the "C runtime" setup every bare-metal program needs
 *
 * Lesson 2 walks through these two routines in detail:
 *   init_stacks : give each CPU mode its own stack
 *   init_ram    : copy .data from flash to RAM, zero .bss
 *
 * Both are leaf functions (no stack use), so they can run before any
 * stack exists.
 */
#include "platform.h"

    .text
    .arm

/* ------------------------------------------------------------------
 * init_stacks
 *
 * ARMv7-A banks SP (and LR, SPSR) per mode: SP in IRQ mode is a different
 * physical register from SP in SVC mode. An exception switches mode, so
 * each mode that can be entered needs its own valid stack, set up by
 * switching into that mode and writing SP.
 *
 * Layout (top of the .stacks region, growing down):
 *   _stack_top  -> FIQ  | IRQ | ABT | UND | SYS | SVC <- _stack_bottom
 *
 * Must be called from SVC mode. Returns in SVC mode with IRQ/FIQ masked.
 * LR is banked too, but only LR_svc is used here (the return address),
 * and we are back in SVC mode before "bx lr".
 * ------------------------------------------------------------------ */
    .global init_stacks
init_stacks:
    ldr     r0, =_stack_top

    msr     cpsr_c, #(MODE_FIQ | CPSR_I | CPSR_F)
    mov     sp, r0
    sub     r0, r0, #STACK_SIZE

    msr     cpsr_c, #(MODE_IRQ | CPSR_I | CPSR_F)
    mov     sp, r0
    sub     r0, r0, #STACK_SIZE

    msr     cpsr_c, #(MODE_ABT | CPSR_I | CPSR_F)
    mov     sp, r0
    sub     r0, r0, #STACK_SIZE

    msr     cpsr_c, #(MODE_UND | CPSR_I | CPSR_F)
    mov     sp, r0
    sub     r0, r0, #STACK_SIZE

    msr     cpsr_c, #(MODE_SYS | CPSR_I | CPSR_F)   @ also sets USR-mode SP
    mov     sp, r0
    sub     r0, r0, #STACK_SIZE

    msr     cpsr_c, #(MODE_SVC | CPSR_I | CPSR_F)   @ back to SVC
    mov     sp, r0
    bx      lr                                      @ LR_svc is still intact

/* ------------------------------------------------------------------
 * init_ram
 *
 * .data  : initialised variables. The linker stored their initial values
 *          in flash (_data_load) but the code addresses them in RAM
 *          (_data_start.._data_end). Copy one to the other.
 * .bss   : uninitialised/zero variables. Just clear the range.
 * ------------------------------------------------------------------ */
    .global init_ram
init_ram:
    /* copy .data: flash -> RAM, one word at a time */
    ldr     r0, =_data_load
    ldr     r1, =_data_start
    ldr     r2, =_data_end
1:  cmp     r1, r2
    bhs     2f
    ldr     r3, [r0], #4
    str     r3, [r1], #4
    b       1b

    /* zero .bss */
2:  ldr     r1, =_bss_start
    ldr     r2, =_bss_end
    mov     r3, #0
3:  cmp     r1, r2
    bxhs    lr
    str     r3, [r1], #4
    b       3b

    .ltorg
