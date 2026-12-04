/*
 * linker.ld - where every section goes on the QEMU virt board
 *
 * Code and constants live in FLASH (non-volatile, the CPU starts there).
 * Writable data lives in RAM. Initialised data (.data) is STORED in flash
 * but RUNS from RAM, so startup code must copy it (see common/startup.S).
 */
ENTRY(_start)

MEMORY
{
    FLASH (rx)  : ORIGIN = 0x00000000, LENGTH = 64M
    RAM   (rwx) : ORIGIN = 0x40000000, LENGTH = 128M
}

STACK_SIZE = 0x1000; 

SECTIONS
{
    /* The reset vector table MUST be first: the CPU fetches 0x0 at reset. */
    .vectors : {
        KEEP(*(.vectors))
    } > FLASH

    .text : {
        *(.text*)
    } > FLASH

    .rodata : {
        *(.rodata*)
        . = ALIGN(4);
    } > FLASH

    /* .data: VMA (run address) in RAM, LMA (load address) in FLASH */

    .L1_ttb : {
        . = ALIGN(16384);
        _ttb_address = .;
        . = . + 16384;
    } > RAM

    .data : {
        _data_start = .;
        *(.data*)
        . = ALIGN(4);
        _data_end = .;
    } > RAM AT > FLASH
    _data_load = LOADADDR(.data);

    /* .bss: zero-filled at startup, takes no space in the flash image */
    .bss (NOLOAD) : {
        . = ALIGN(4);
        _bss_start = .;
        *(.bss*)
        *(COMMON)
        . = ALIGN(4);
        _bss_end = .;
    } > RAM

    /* One stack per CPU mode: FIQ, IRQ, ABT, UND, SYS, SVC */
    .stacks (NOLOAD) : {
        . = ALIGN(8);
        _stack_bottom = .;
        . = . + 6 * STACK_SIZE;
        _stack_top = .;
    } > RAM
}
