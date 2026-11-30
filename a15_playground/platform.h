#ifndef PLATFORM_H
#define PLATFORM_H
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

/* ---------------- Stacks ---------------- */
#define STACK_SIZE      0x1000  
#endif