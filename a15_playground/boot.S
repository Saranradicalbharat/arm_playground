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
    
    @ Disable MMU
    mrc p15, 0, r1, c1, c0, 0
    bic r1, r1, #0x1
    mcr p15, 0, r1, c1, c0, 0

    @ Diable L1 Caches
    mrc p15, 0, r1, c1, c0, 0
    bic r1, r1, #(0x1 << 12)
    bic r1, r1, #(0x1 << 2)
    mcr p15, 0, r1, c1, c0, 0

    @ Invalidate L1 Instruction Caches
    mov r1, #0
    mcr p15, 0, r1, c7, c5, 0

    @ 1. Select L1 Data Cache in CSSELR (Level = 0, InD = 0)
    mov r0, #0
    mcr p15, 2, r0, c0, c0, 0   @ Write CSSELR
    isb                             @ Ensure CSSELR write takes effect

    @ 2. Read CCSIDR for L1 Data Cache
    mrc p15, 1, r0, c0, c0, 0   @ r0 = CCSIDR
    
    mov r8, #0
clear_cache:
    @ 3. Calculate LineSize shift: log2(LineSize in bytes) = (CCSIDR[2:0] + 4)
    and r1, r0, #0x7            @ r1 = CCSIDR[2:0]
    add r4, r1, #4              @ r4 = Set shift (e.g., 2 + 4 = 6 for 64-byte line)

    @ 4. Extract MaxWay (Associativity - 1) and calculate Way shift
    ubfx r1, r0, #3, #10         @ r1 = MaxWay (CCSIDR[12:3], e.g., 1 for 2-way)
    ubfx r7, r0, #3, #10
    clz r5, r1                  @ r5 = Way shift (32 - number of way bits, e.g., 31 for 2-way)

    @ 5. Extract MaxSet (NumSets - 1)
    ubfx r7, r0, #3, #10         @ Keep MaxWay in r7
    ubfx r6, r0, #13, #15        @ r6 = MaxSet (CCSIDR[27:13], e.g., 255 for 256 sets)

    @ 6. Loop through all Ways and Sets
    mov r1, #0                  @ r1 = current way counter
way_loop:
    mov r3, #0                  @ r3 = current set counter
set_loop:
    lsl r2, r1, r5              @ r2 = Way << WayShift
    orr r2, r2, r3, lsl r4      @ r2 |= (Set << SetShift) [Level bits 3:1 are 0 for L1]
    mcr p15, 0, r2, c7, c6, 2   @ DCISW: Invalidate line by Set/Way

    add r3, r3, #1              @ Increment set counter
    cmp r3, r6                  @ Reached MaxSet?
    ble set_loop                @ Loop while r3 <= MaxSet (fixes off-by-one bug)

    add r1, r1, #1              @ Increment way counter
    cmp r1, r7
    ble way_loop

    cmp r8, #0
    bne invalidate_tlb

    @ do it again for L2 unified Cache
    mov r0, #2
    mcr p15, 2, r0, c0, c0, 0   @ Write CSSELR
    isb                         @ Ensure CSSELR write takes effect

    @ 2. Read CCSIDR for L2 Data Cache
    mrc p15, 1, r0, c0, c0, 0   @ r0 = CCSIDR
    mov r8, #1
    bl clear_cache

invalidate_tlb:
    @ Invalidate TLB
    mcr p15, 0, r1, c8, c7, 0

mmu_set:
    @ Branch prediction Enable
    mov r1, #0
    mrc p15, 0, r1, c1, c0, 0
    orr r1, r1, #(0x1 << 11)
    mcr p15, 0, r1, c1, c0, 0
    
    @ Enable D side prefetch
    mrc p15, 0, r1, c1, c0, 1
    orr r1, r1, #(0x1 << 2)
    mcr p15, 0, r1, c1, c0, 1
    dsb
    isb

    @setting up MMU page table
    mov r0, #0xDE2 @ r0 = non-address part of the descriptor
    ldr r1, =_ttb_address
    mov r3, #4095
write_pte:
    orr r2, r0, r3, lsl #20
    str r2, [r1, r3, lsl #2]
    subs r3, r3, #1
    bne write_pte

    @ first PTE = cacheable, normal, write-back, write allocate
    bic r0, r0, #0b1100
    orr r0, r0, #0b0100
    bic r0, r0, #0b111000000000000
    orr r0, r0, #0b101000000000000
    orr r0, r0, #0b10000000000000000
    str r0, [r1]

    @Initialize MMU
    mov r1, #0x0
    mcr p15, 0, r1, c2, c0, 2 @ write translation table base control register
    ldr r1, =_ttb_address
    mcr p15, 0, r1, c2, c0, 0 @ write translation table base register 0

    ldr r1, =#0x55555555
    mcr p15, 0, r1, c3, c0, 0

    @enable MMU
    mrc p15, 0, r1, c1, c0, 0
    orr r1, r1, #0x1
    mcr p15, 0, r1, c1, c0, 0


    @ data section from flash to RAM
    bl copy_data_to_ram

    bl main
    mrc p15, 0, r1, c0, c0, 5
    mrc p15, 1, r2, c0, c0, 0
    mov r0, #(MODE_USR | CPSR_I | CPSR_F)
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
