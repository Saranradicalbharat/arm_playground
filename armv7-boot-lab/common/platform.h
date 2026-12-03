/*
 * platform.h - constants for the QEMU "virt" board with a Cortex-A15 (ARMv7-A)
 *
 * This header is included by every .S file (gcc runs the C preprocessor on
 * files ending in capital .S, so #define and #include work in assembly).
 *
 * QEMU virt memory map (32-bit):
 *   0x0000_0000  Flash (64 MB)  <- the CPU fetches its first instruction here
 *   0x0900_0000  PL011 UART     <- our "printf"
 *   0x4000_0000  RAM (128 MB)   <- stacks, .data, .bss, page tables
 */
#ifndef PLATFORM_H
#define PLATFORM_H

/* ---------------- Memory map ---------------- */
#define FLASH_BASE      0x00000000
#define RAM_BASE        0x40000000
#define RAM_SIZE        0x08000000      /* 128 MB, must match "-m 128M" */

/* ---------------- PL011 UART ---------------- */
#define UART0_BASE      0x09000000
#define UART_DR         0x00            /* data register: write a byte to send it */
#define UART_FR         0x18            /* flag register */
#define UART_FR_TXFF    (1 << 5)        /* transmit FIFO full: wait while set */

/* ---------------- CPSR fields ---------------- */
#define MODE_USR        0x10
#define MODE_FIQ        0x11
#define MODE_IRQ        0x12
#define MODE_SVC        0x13            /* the core resets into this mode */
#define MODE_ABT        0x17
#define MODE_UND        0x1B
#define MODE_SYS        0x1F            /* privileged, but shares SP/LR with USR */
#define MODE_MASK       0x1F

#define CPSR_T          (1 << 5)        /* Thumb state */
#define CPSR_F          (1 << 6)        /* FIQ masked */
#define CPSR_I          (1 << 7)        /* IRQ masked */
#define CPSR_A          (1 << 8)        /* asynchronous abort masked */

/* ---------------- SCTLR bits ---------------- */
#define SCTLR_M         (1 << 0)        /* MMU enable */
#define SCTLR_A         (1 << 1)        /* alignment checking */
#define SCTLR_C         (1 << 2)        /* data cache enable */
#define SCTLR_Z         (1 << 11)       /* branch prediction enable */
#define SCTLR_I         (1 << 12)       /* instruction cache enable */
#define SCTLR_V         (1 << 13)       /* high vectors (0xFFFF0000) */

/* ---------------- Stacks ---------------- */
#define STACK_SIZE      0x1000          /* 4 KB per mode, see linker.ld */

#endif
