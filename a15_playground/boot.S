#include "platform.h"
 
    .section .vectors, "ax"
    .arm
    .global _start
_start:
    b reset_handler

reset_handler:
    ldr r0, =_stack_top
    mov sp, r0
    msr CPSR_c, #(MODE_FIQ | CPSR_I | CPSR_F)
    sub r0, r0, #(STACK_SIZE)
    mov sp, r0
    msr CPSR_c, #(MODE_IRQ | CPSR_I | CPSR_F)
    sub r0, r0, #(STACK_SIZE)
    mov sp, r0
    msr CPSR_c, #(MODE_ABT | CPSR_I | CPSR_F)
    sub r0, r0, #(STACK_SIZE)
    mov sp, r0
    msr CPSR_c, #(MODE_UND | CPSR_I | CPSR_F)
    sub r0, r0, #(STACK_SIZE)
    mov sp, r0
    msr CPSR_c, #(MODE_SYS | CPSR_I | CPSR_F)
    sub r0, r0, #(STACK_SIZE)
    mov sp, r0
    msr CPSR_c, #(MODE_SVC | CPSR_I | CPSR_F)
    bl copy_data_to_ram     @ C needs .data/.bss ready before main runs
    bl main
    mov r0, #(MODE_USR | CPSR_I | CPSR_F)
    mrc p15, 0, r1, c0, c0, 5
    msr spsr_cxsf, r0
    adr lr, usermode
    movs pc, lr
hang:
    b hang                  @ main returned: park the CPU

usermode:
    mrc p15, 0, r1, c0, c0, 5
    b usermode
/*
 * copy_data_to_ram - prepare RAM for C code
 *   1. copy .data from its load address in FLASH (_data_load)
 *      to its run address in RAM (_data_start.._data_end)
 *   2. zero .bss (_bss_start.._bss_end)
 * The linker script ALIGN(4)s both ranges, so word copies are safe.
 * Leaf function: clobbers r0-r3, returns via lr.
 */
copy_data_to_ram:
    ldr r0, =_data_load     @ r0 = src  (FLASH)
    ldr r1, =_data_start    @ r1 = dst  (RAM)
    ldr r2, =_data_end      @ r2 = end of dst
copy_loop:
    cmp r1, r2              @ dst < end ?
    ldrlo r3, [r0], #4      @   r3 = *src++
    strlo r3, [r1], #4      @   *dst++ = r3
    blo copy_loop

    ldr r1, =_bss_start     @ r1 = dst
    ldr r2, =_bss_end       @ r2 = end
    mov r3, #0
zero_loop:
    cmp r1, r2              @ dst < end ?
    strlo r3, [r1], #4      @   *dst++ = 0
    blo zero_loop

    bx lr
