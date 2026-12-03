# debug.gdb - loaded by "make gdb L=N"
#
# Extra commands (type "help user-defined" inside GDB to list them):
#   regs        core registers + decoded CPSR
#   cpsr        decode CPSR: flags, interrupt masks, state, mode
#   banked      SP and LR of EVERY mode (+ FIQ's private r8-r12)
#   sysregs     CP15 system registers: SCTLR, VBAR, TTBR0, DACR, fault regs ...
#   sctlr       decode SCTLR bits (MMU, caches, alignment, vectors)
#   fault       fault status/address registers after an abort
#   va2pa ADDR  translate a virtual address through the MMU (QEMU monitor)

set confirm off
set pagination off
set print pretty on
target remote localhost:1234

# Show the next instruction every time execution stops
display/i $pc

define modename
  if $arg0 == 0x10
    printf "USR"
  end
  if $arg0 == 0x11
    printf "FIQ"
  end
  if $arg0 == 0x12
    printf "IRQ"
  end
  if $arg0 == 0x13
    printf "SVC"
  end
  if $arg0 == 0x16
    printf "MON"
  end
  if $arg0 == 0x17
    printf "ABT"
  end
  if $arg0 == 0x1a
    printf "HYP"
  end
  if $arg0 == 0x1b
    printf "UND"
  end
  if $arg0 == 0x1f
    printf "SYS"
  end
end
document modename
Print the name of a CPSR mode number (internal helper).
end

define cpsr
  set $__c = $cpsr
  printf "CPSR = 0x%08x\n", $__c
  printf "  flags : N=%d Z=%d C=%d V=%d Q=%d\n", ($__c>>31)&1, ($__c>>30)&1, ($__c>>29)&1, ($__c>>28)&1, ($__c>>27)&1
  printf "  masks : A(async abort)=%d I(IRQ)=%d F(FIQ)=%d   (1 = masked)\n", ($__c>>8)&1, ($__c>>7)&1, ($__c>>6)&1
  printf "  state : %s, %s-endian\n", (($__c>>5)&1) ? "Thumb" : "ARM", (($__c>>9)&1) ? "big" : "little"
  set $__m = $__c & 0x1f
  printf "  mode  : 0x%02x = ", $__m
  modename $__m
  printf "\n"
end
document cpsr
Decode the CPSR: condition flags, interrupt masks, ARM/Thumb state and mode.
end

define regs
  info registers r0 r1 r2 r3 r4 r5 r6 r7 r8 r9 r10 r11 r12 sp lr pc
  cpsr
end
document regs
Show r0-r15 and the decoded CPSR.
end

define __bankrow
  set $cpsr = ($__save & ~0x1f) | $arg0
  printf "  "
  modename $arg0
  printf "      0x%08x  0x%08x\n", $sp, $lr
end

define banked
  set $__save = $cpsr
  printf "  mode     sp          lr\n"
  __bankrow 0x13
  __bankrow 0x12
  __bankrow 0x17
  __bankrow 0x1b
  __bankrow 0x1f
  __bankrow 0x11
  printf "  FIQ also banks r8-r12: %08x %08x %08x %08x %08x\n", $r8, $r9, $r10, $r11, $r12
  set $cpsr = $__save
  set $__m = $cpsr & 0x1f
  printf "  (USR shares SP/LR with SYS. Back in mode "
  modename $__m
  printf ".)\n"
end
document banked
Show the banked SP and LR of every mode by briefly switching CPSR.mode
from GDB, then restoring it. Only meaningful once the stacks are set up.
end

define sysregs
  printf "MIDR    = 0x%08x   CPU id\n", $MIDR
  printf "SCTLR   = 0x%08x   system control (type 'sctlr' to decode)\n", $SCTLR
  printf "VBAR    = 0x%08x   vector base\n", $VBAR
  printf "TTBR0   = 0x%08x   translation table base 0\n", $TTBR0
  printf "TTBCR   = 0x%08x   translation table control\n", $TTBCR
  printf "DACR    = 0x%08x   domain access control\n", $DACR
  printf "PAR     = 0x%08x   result of last address translation op\n", $PAR
  printf "CPACR   = 0x%08x   coprocessor (FPU/NEON) access\n", $CPACR
  printf "CTR     = 0x%08x   cache type\n", $CTR
  printf "CLIDR   = 0x%08x   cache levels\n", $CLIDR
  fault
end
document sysregs
Show the main CP15 system registers. "info all-registers" lists every one.
end

define sctlr
  set $__s = $SCTLR
  printf "SCTLR = 0x%08x\n", $__s
  printf "  M  (bit 0)  MMU            : %s\n", ($__s & 1)        ? "ON" : "off"
  printf "  A  (bit 1)  alignment check: %s\n", ($__s & 2)        ? "ON" : "off"
  printf "  C  (bit 2)  data cache     : %s\n", ($__s & 4)        ? "ON" : "off"
  printf "  Z  (bit 11) branch predict : %s\n", ($__s & 0x800)    ? "ON" : "off"
  printf "  I  (bit 12) instr cache    : %s\n", ($__s & 0x1000)   ? "ON" : "off"
  printf "  V  (bit 13) vectors at     : %s\n", ($__s & 0x2000)   ? "0xFFFF0000 (high)" : "0x00000000 / VBAR"
  printf "  TE (bit 30) exceptions in  : %s\n", ($__s & 0x40000000) ? "Thumb" : "ARM"
end
document sctlr
Decode the important SCTLR bits.
end

define fault
  printf "DFSR    = 0x%08x   data fault status  (0x1 align, 0x5 translation, 0xD permission)\n", $DFSR
  printf "DFAR    = 0x%08x   data fault address\n", $DFAR
  printf "IFSR    = 0x%08x   instruction fault status\n", $IFSR
  printf "IFAR    = 0x%08x   instruction fault address\n", $IFAR
end
document fault
Show the fault status and address registers (set by aborts).
end

define va2pa
  monitor gva2gpa $arg0
end
document va2pa
Translate a virtual address to physical using the current page tables.
Usage: va2pa 0x80000000
end

printf "\nConnected. Try: stepi, regs, banked, sysregs, sctlr, fault, va2pa ADDR\n"
printf "Lesson breakpoints: break after_setup | exc_svc | exc_dabt | mmu_now_on\n\n"
