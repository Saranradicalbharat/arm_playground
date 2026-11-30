/*
 * uart.S - minimal print routines for the PL011 UART (assembly only)
 *
 * Every routine here is a LEAF function: it never calls another function
 * and never touches the stack. That matters because Lesson 1 runs before
 * any stack exists. They only use r0-r3 and r12, which the ARM calling
 * convention (AAPCS) says a function may freely clobber.
 *
 * On real hardware the PL011 must first be configured (clock, baud rate,
 * GPIO pin functions). QEMU's model works without that, which keeps the
 * lessons focused on the CPU.
 */
#include "platform.h"

    .text
    .arm

/* Wait until the TX FIFO has room. Needs r12 = UART0_BASE, uses r3. */
.macro WAIT_TX
wait\@:
    ldr     r3, [r12, #UART_FR]
    tst     r3, #UART_FR_TXFF
    bne     wait\@
.endm

/* ------------------------------------------------------------------
 * uart_putc(r0 = character)
 * ------------------------------------------------------------------ */
    .global uart_putc
uart_putc:
    ldr     r12, =UART0_BASE
    WAIT_TX
    str     r0, [r12, #UART_DR]
    bx      lr

/* ------------------------------------------------------------------
 * uart_puts(r0 = pointer to 0-terminated string)
 * ------------------------------------------------------------------ */
    .global uart_puts
uart_puts:
    ldr     r12, =UART0_BASE
1:  WAIT_TX                         @ wait first, so r3 is free afterwards
    ldrb    r3, [r0], #1            @ next character, post-increment pointer
    cmp     r3, #0
    bxeq    lr                      @ end of string
    str     r3, [r12, #UART_DR]
    b       1b

/* ------------------------------------------------------------------
 * uart_print_kv(r0 = label string, r1 = value, r2 = suffix string)
 * Prints: <label>0xXXXXXXXX<suffix>
 * ------------------------------------------------------------------ */
    .global uart_print_kv
uart_print_kv:
    ldr     r12, =UART0_BASE

    /* label */
1:  WAIT_TX
    ldrb    r3, [r0], #1
    cmp     r3, #0
    beq     2f
    str     r3, [r12, #UART_DR]
    b       1b

    /* "0x" */
2:  WAIT_TX
    mov     r3, #'0'
    str     r3, [r12, #UART_DR]
    WAIT_TX
    mov     r3, #'x'
    str     r3, [r12, #UART_DR]

    /* 8 hex digits, most significant first. r0 = shift amount. */
    mov     r0, #28
3:  WAIT_TX
    lsr     r3, r1, r0
    and     r3, r3, #0xF
    cmp     r3, #10
    addlo   r3, r3, #'0'
    addhs   r3, r3, #('A' - 10)
    str     r3, [r12, #UART_DR]
    subs    r0, r0, #4
    bpl     3b

    /* suffix */
4:  WAIT_TX
    ldrb    r3, [r2], #1
    cmp     r3, #0
    bxeq    lr
    str     r3, [r12, #UART_DR]
    b       4b

/* ------------------------------------------------------------------
 * uart_print_reg(r0 = label, r1 = value)   -> "<label>0x........\r\n"
 * uart_print_val(r0 = label, r1 = value)   -> "<label>0x........   "
 * Tail calls (b, not bl), so they stay leaf functions.
 * ------------------------------------------------------------------ */
    .global uart_print_reg
uart_print_reg:
    ldr     r2, =str_crlf
    b       uart_print_kv

    .global uart_print_val
uart_print_val:
    ldr     r2, =str_gap
    b       uart_print_kv

    .global uart_newline
uart_newline:
    ldr     r0, =str_crlf
    b       uart_puts

/* ------------------------------------------------------------------
 * print_mode(r0 = a CPSR/SPSR value) -> prints the mode name, e.g. "SVC"
 * Looks up the low 5 bits (M[4:0]) in a table, then tail-calls uart_puts.
 * ------------------------------------------------------------------ */
    .global print_mode
print_mode:
    and     r0, r0, #MODE_MASK
    ldr     r1, =mode_table
1:  ldr     r2, [r1], #4            @ mode number (or -1 = end of table)
    ldr     r3, [r1], #4            @ its name
    cmp     r2, r0
    cmnne   r2, #1                  @ not a match: is this the end marker?
    bne     1b
    mov     r0, r3
    b       uart_puts

    .ltorg                          @ literal pool here: after a branch, never executed

    .section .rodata
    .global str_crlf
str_crlf:   .asciz "\r\n"
str_gap:    .asciz "   "

    .align 2
mode_table:
    .word MODE_USR, s_usr, MODE_FIQ, s_fiq, MODE_IRQ, s_irq, MODE_SVC, s_svc
    .word MODE_ABT, s_abt, MODE_UND, s_und, MODE_SYS, s_sys, -1, s_unk
s_usr:  .asciz "USR (user)"
s_fiq:  .asciz "FIQ (fast interrupt)"
s_irq:  .asciz "IRQ (interrupt)"
s_svc:  .asciz "SVC (supervisor)"
s_abt:  .asciz "ABT (abort)"
s_und:  .asciz "UND (undefined)"
s_sys:  .asciz "SYS (system)"
s_unk:  .asciz "unknown/MON/HYP"
