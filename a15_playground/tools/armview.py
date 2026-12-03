#!/usr/bin/env python3
"""
armview - live register viewer for ARMv7 bare-metal code on QEMU + GDB

    armview boot.elf                      # starts QEMU (paused at reset) + GDB
    armview build/lesson3.elf --cpu cortex-a15 --machine virt

Every panel refreshes automatically each time the CPU stops (stepi, nexti,
breakpoint, Ctrl-C ...). Values that changed since the last stop are
highlighted. Type normal GDB commands at the bottom prompt.

Keys:
  Enter      run the command (empty line repeats the last one, like GDB)
  F7 / F8    stepi / nexti           F5  continue
  F6/Ctrl-C  interrupt a running CPU  F9  reset the board
  F4         auto-step (animate)      F2  reload after rebuilding the ELF
  Tab        all-registers page       PgUp/PgDn  scroll
  F1         help                     F10 or "quit"  exit

Requires: python3 (standard library only), qemu-system-arm, gdb-multiarch
(or arm-none-eabi-gdb), arm-none-eabi-objcopy.
"""

import argparse
import curses
import hashlib
import math
import mmap
import os
import queue
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import textwrap
import threading
import time

VERSION = "1.1"

MODES = {
    0x10: ("USR", "user"), 0x11: ("FIQ", "fast interrupt"), 0x12: ("IRQ", "interrupt"),
    0x13: ("SVC", "supervisor"), 0x16: ("MON", "monitor"), 0x17: ("ABT", "abort"),
    0x1A: ("HYP", "hypervisor"), 0x1B: ("UND", "undefined"), 0x1F: ("SYS", "system"),
}
# armview's own commands (typed with a leading colon), for a hint when the
# colon is forgotten and GDB rejects the word
ARMVIEW_CMDS = {"cache", "spsr", "banked", "explain", "ref", "raw", "speed", "mem", "help"}
# custom commands from gdb/debug.gdb, which armview doesn't load
DEBUG_GDB_CMDS = {
    "regs": "",
    "cpsr": "",
    "banked": "",
    "sysregs": "; Tab lists every system register",
    "sctlr": "",
    "fault": "",
    "va2pa": "; or type: monitor gva2gpa ADDR",
}
class CacheModel:
    """The shared-memory file of the armcache QEMU plugin (tools/armcache.c):
    the cache model's counts, the last instruction's cache events, the cache
    lines themselves, and a few control fields armview writes. Every field is
    a little-endian uint64; the indexes below follow shm_t in armcache.c."""
    MAGIC = 0x45484341434D5241
    NAMES = ("L1I", "L1D", "L2")
    G0, GW = 3, 6                     # geom_t: size ways line sets line_shift off
    MODE, SCTLR, PAUSED, PEND_PC, PEND_VAL, PEND_VALID = 21, 22, 23, 24, 25, 26
    ST0, STW = 27, 4                  # stats_t: acc hit miss wb
    INSNS, UNC_I, UNC_D, MEM_WB, MAINT_DONE, MAINT_SKIP, SCTLR_STALE = 39, 40, 41, 42, 43, 44, 45
    LAST_PC, NEV, EV0, EVW, MAXEV = 47, 48, 49, 12, 8
    EV_FIELDS = ("kind", "addr", "arg", "l1", "l2", "set1", "way1", "evict1",
                 "set2", "way2", "evict2", "flags")
    NONE = 0xFFFFFFFFFFFFFFFF
    KINDS = {1: "fetch", 2: "load", 3: "store", 4: "maint", 5: "sctlr"}
    RESULTS = {1: "hit", 2: "miss", 3: "uncached", 5: "cleaned", 6: "invalidated",
               7: "clean+inval", 8: "nothing to do", 9: "DIRTY DATA LOST",
               10: "not modelled"}
    OPS = {1: "ICIALLU", 2: "ICIALLUIS", 3: "ICIMVAU", 4: "DCIMVAC", 5: "DCISW", 6: "DCCMVAC",
           7: "DCCSW", 8: "DCCMVAU", 9: "DCCIMVAC", 10: "DCCISW", 11: "BPIALL", 12: "BPIALLIS",
           13: "BPIMVA", 100: "SCTLR write"}
    # (CRn, CRm, opc2) -> op, for MCR p15, 0, Rt, CRn, CRm, opc2
    CP15_OPS = {(1, 0, 0): 100, (7, 5, 0): 1, (7, 1, 0): 2, (7, 5, 1): 3, (7, 5, 6): 11,
                (7, 1, 6): 12, (7, 5, 7): 13, (7, 6, 1): 4, (7, 6, 2): 5, (7, 10, 1): 6,
                (7, 10, 2): 7, (7, 11, 1): 8, (7, 14, 1): 9, (7, 14, 2): 10}
    MVA_D_OPS = {4, 6, 8, 9}          # D-side by address: the plugin wants the physical address

    def __init__(self, path):
        self.path = path
        self.m = None

    def open(self, timeout=5.0, alive=lambda: True):
        """Map the file once the plugin has initialised it."""
        end = time.time() + timeout
        while time.time() < end and alive():
            try:
                if os.path.getsize(self.path) >= 8 * self.EV0:
                    with open(self.path, "r+b") as f:
                        magic, _, total = struct.unpack("<3Q", f.read(24))
                        if magic == self.MAGIC and total:
                            self.m = mmap.mmap(f.fileno(), total)
                            return True
            except (OSError, ValueError, struct.error):
                pass
            time.sleep(0.05)
        return False

    def close(self):
        if self.m:
            try:
                self.m.close()
            except Exception:
                pass
            self.m = None

    def get(self, i):
        return struct.unpack_from("<Q", self.m, 8 * i)[0]

    def put(self, i, v):
        struct.pack_into("<Q", self.m, 8 * i, v & 0xFFFFFFFFFFFFFFFF)

    def geom(self, c):
        v = struct.unpack_from("<6Q", self.m, 8 * (self.G0 + self.GW * c))
        return dict(zip(("size", "ways", "line", "sets", "line_shift", "off"), v))

    def stats(self):
        out = {}
        for c, n in enumerate(self.NAMES):
            out[n] = dict(zip(("acc", "hit", "miss", "wb"),
                              struct.unpack_from("<4Q", self.m, 8 * (self.ST0 + self.STW * c))))
        for k, i in (("insns", self.INSNS), ("unc_i", self.UNC_I), ("unc_d", self.UNC_D),
                     ("mem_wb", self.MEM_WB), ("maint_done", self.MAINT_DONE),
                     ("maint_skipped", self.MAINT_SKIP), ("sctlr_stale", self.SCTLR_STALE),
                     ("last_pc", self.LAST_PC), ("mode", self.MODE)):
            out[k] = self.get(i)
        return out

    def events(self):
        n = min(self.get(self.NEV), self.MAXEV)
        return [dict(zip(self.EV_FIELDS, struct.unpack_from(
            "<12Q", self.m, 8 * (self.EV0 + self.EVW * i)))) for i in range(n)]

    def ways_of(self, c, addr):
        """(set, [(way, line_addr, valid, dirty, lru)]) for the set addr maps to."""
        g = self.geom(c)
        st = (addr >> g["line_shift"]) & (g["sets"] - 1)
        base = g["off"] + st * g["ways"] * 32
        return st, [(w,) + struct.unpack_from("<4Q", self.m, base + 32 * w)
                    for w in range(g["ways"])]

    def lookup(self, c, addr):
        """(set, way or None, dirty, victim) where victim = (way, line_addr, dirty)
        is the line a miss would replace (None if a way is free)."""
        g = self.geom(c)
        line = addr & ~(g["line"] - 1)
        st, ways = self.ways_of(c, addr)
        for w, a, valid, dirty, _ in ways:
            if valid and a == line:
                return st, w, bool(dirty), None
        free = [w for w, a, valid, dirty, lru in ways if not valid]
        if free:
            return st, None, False, None
        w, a, _, dirty, _ = min(ways, key=lambda t: t[4])
        return st, None, False, (w, a, bool(dirty))

    def clear(self, contents=True):
        """Zero the counts (and, with contents, every cache line: the power-on state)."""
        end = 8 * (self.EV0 + self.EVW * self.MAXEV)
        self.m[8 * self.ST0:end] = bytes(end - 8 * self.ST0)
        if contents:
            start = self.geom(0)["off"]
            self.m[start:] = bytes(len(self.m) - start)

    def d_cacheable(self, sctlr):
        return self.get(self.MODE) == 1 or ((sctlr & 1) and (sctlr & 4))

    def i_cacheable(self, sctlr):
        return self.get(self.MODE) == 1 or bool(sctlr & (1 << 12))

    @classmethod
    def decode_mcr(cls, code, thumb):
        """(op, Rt) if code is MCR p15, 0, Rt, ... for a cache op or an SCTLR write."""
        if len(code) != 4:
            return None
        if thumb:
            h1 = code[0] | code[1] << 8
            h2 = code[2] | code[3] << 8
            if (h1 & 0xFF10) != 0xEE00 or (h2 & 0x0F10) != 0x0F10:
                return None
            opc1, crn, rt, crm, opc2 = (h1 >> 5) & 7, h1 & 15, h2 >> 12, h2 & 15, (h2 >> 5) & 7
        else:
            w = int.from_bytes(code, "little")
            if (w & 0x0F100F10) != 0x0E000F10 or (w >> 28) == 0xF:
                return None
            opc1, crn, rt, crm, opc2 = (w >> 21) & 7, (w >> 16) & 15, (w >> 12) & 15, w & 15, (w >> 5) & 7
        op = cls.CP15_OPS.get((crn, crm, opc2)) if opc1 == 0 else None
        return (op, rt) if op else None


def _kb(n):
    return "%d MB" % (n >> 20) if n >= 1 << 20 and not n & 0xFFFFF else "%d KB" % (n >> 10)


def parse_size(text):
    """'2M', '512K', '1048576' -> bytes."""
    t = text.strip().upper().rstrip("B")
    mult = {"K": 1 << 10, "M": 1 << 20}.get(t[-1:], 1)
    return int(t[:-1] if mult > 1 else t) * mult


def qemu_plugin_support(qemu):
    """(True/False/None, description). Asks QEMU to load a plugin that doesn't
    exist: a plugin-enabled QEMU says it can't open the file, one built without
    plugin support rejects the -plugin option itself."""
    path = shutil.which(qemu) or qemu
    try:
        ver = subprocess.run([qemu, "--version"], capture_output=True, text=True,
                             timeout=10).stdout.splitlines()[0].strip()
    except (OSError, IndexError, subprocess.TimeoutExpired):
        ver = "unknown version"
    desc = "%s (%s)" % (path, ver)
    try:
        r = subprocess.run([qemu, "-M", "none", "-display", "none", "-plugin", "/nonexistent/x.so"],
                           capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None, desc
    err = r.stderr + r.stdout
    if "invalid option" in err:
        return False, desc
    return True, desc


def build_cache_plugin(qemu):
    """Compile tools/armcache.c against the qemu-plugin.h that came with this QEMU.
    Returns (path to the .so, None) or (None, reason)."""
    here = os.path.dirname(os.path.realpath(__file__))
    src = next((f for f in (os.path.join(here, "armcache.c"),
                            os.path.expanduser("~/.local/share/armview/armcache.c"))
                if os.path.exists(f)), None)
    if not src:
        return None, ("armcache.c not found. Put it next to armview.py or in "
                      "~/.local/share/armview/")
    incs = []
    qbin = shutil.which(qemu)
    if qbin:
        pre = os.path.dirname(os.path.dirname(os.path.realpath(qbin)))
        incs += [os.path.join(pre, "include"), os.path.join(pre, "include", "qemu")]
    incs += ["/usr/include", "/usr/include/qemu", "/usr/local/include", "/usr/local/include/qemu",
             # a copy ships with armview (QEMU 8.2, plugin API 1), for QEMUs that come without one
             here, os.path.expanduser("~/.local/share/armview")]
    inc = next((d for d in incs if os.path.exists(os.path.join(d, "qemu-plugin.h"))), None)
    if not inc:
        return None, ("qemu-plugin.h not found. It ships with armview in tools/: put it next to "
                      "armview.py or in ~/.local/share/armview/")
    cc = shutil.which("cc") or shutil.which("gcc")
    if not cc:
        return None, "no C compiler for the plugin. Install one: sudo apt install gcc"
    with open(src, "rb") as f1, open(os.path.join(inc, "qemu-plugin.h"), "rb") as f2:
        key = hashlib.sha1(f1.read() + f2.read()).hexdigest()[:12]
    outdir = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "armview")
    os.makedirs(outdir, exist_ok=True)
    so = os.path.join(outdir, "armcache-%s.so" % key)
    if os.path.exists(so):
        return so, None
    r = subprocess.run([cc, "-O2", "-shared", "-fPIC", "-I", inc, "-o", so + ".tmp", src],
                       capture_output=True, text=True)
    if r.returncode:
        return None, "compiling armcache.c failed:\n" + (r.stderr or r.stdout)[-1500:]
    os.replace(so + ".tmp", so)
    return so, None


SPSR_MODES = {0x11, 0x12, 0x13, 0x17, 0x1B}            # modes that have an SPSR
BANKED_ORDER = [0x13, 0x12, 0x17, 0x1B, 0x1F, 0x11]   # SVC IRQ ABT UND SYS FIQ
SAFE_MODES = {0x10, 0x11, 0x12, 0x13, 0x17, 0x1B, 0x1F}

CORE_REGS = ["r0", "r1", "r2", "r3", "r4", "r5", "r6", "r7", "r8", "r9", "r10",
             "r11", "r12", "sp", "lr", "pc", "cpsr"]

# Short-descriptor fault status codes (DFSR/IFSR FS[4:0])
FAULTS = {0x01: "alignment", 0x02: "debug event", 0x03: "access flag (section)",
          0x06: "access flag (page)", 0x05: "translation (section)",
          0x07: "translation (page)", 0x09: "domain (section)", 0x0B: "domain (page)",
          0x0D: "permission (section)", 0x0F: "permission (page)",
          0x08: "synchronous external abort", 0x16: "async external abort"}


# =========================================================================
# GDB/MI output parser
# =========================================================================
class MIParseError(Exception):
    pass


def _cstring(s, i):
    """Parse a C string starting at s[i] == '"'. Returns (text, next_index)."""
    i += 1
    out = []
    esc = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "a": "\a",
           "b": "\b", "f": "\f", "v": "\v", "e": "\x1b"}
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            e = s[i + 1]
            if e in esc:
                out.append(esc[e])
                i += 2
            elif e in "01234567":
                j = i + 1
                while j < len(s) and j < i + 4 and s[j] in "01234567":
                    j += 1
                out.append(chr(int(s[i + 1:j], 8)))
                i = j
            else:
                out.append(e)
                i += 2
        elif c == '"':
            return "".join(out), i + 1
        else:
            out.append(c)
            i += 1
    raise MIParseError("unterminated string")


def _value(s, i):
    c = s[i]
    if c == '"':
        return _cstring(s, i)
    if c == "{":
        i += 1
        d = {}
        if s[i] == "}":
            return d, i + 1
        while True:
            name, val, i = _result(s, i)
            d[name] = val
            if s[i] == ",":
                i += 1
            elif s[i] == "}":
                return d, i + 1
            else:
                raise MIParseError("bad tuple")
    if c == "[":
        i += 1
        lst = []
        if s[i] == "]":
            return lst, i + 1
        while True:
            if s[i] in '"{[':
                v, i = _value(s, i)
            else:
                _, v, i = _result(s, i)
            lst.append(v)
            if s[i] == ",":
                i += 1
            elif s[i] == "]":
                return lst, i + 1
            else:
                raise MIParseError("bad list")
    raise MIParseError("unexpected %r" % c)


def _result(s, i):
    j = s.index("=", i)
    val, k = _value(s, j + 1)
    return s[i:j], val, k


def parse_mi(line):
    """Return (kind, token, class, payload) for one line of GDB/MI output."""
    if line.startswith("(gdb)"):
        return ("prompt", None, None, None)
    m = re.match(r"(\d*)([\^*+=~@&])", line)
    if not m:
        return ("other", None, None, line)
    tok = int(m.group(1)) if m.group(1) else None
    sym, rest = m.group(2), line[m.end():]
    if sym in "~@&":
        try:
            text = _cstring(rest, 0)[0]
        except (MIParseError, IndexError):
            text = rest
        return ({"~": "console", "@": "target", "&": "log"}[sym], tok, None, text)
    k = rest.find(",")
    cls = rest if k < 0 else rest[:k]
    payload = {}
    if k >= 0:
        i = k + 1
        try:
            while i < len(rest):
                name, val, i = _result(rest, i)
                payload[name] = val
                if i < len(rest) and rest[i] == ",":
                    i += 1
        except (MIParseError, ValueError, IndexError):
            pass
    kind = {"^": "result", "*": "exec", "+": "status", "=": "notify"}[sym]
    return (kind, tok, cls, payload)


def opcode_bytes(text):
    """GDB gives opcodes as bytes in memory order, e.g. "06 00 00 ea"."""
    try:
        return bytes(int(b, 16) for b in text.split())
    except ValueError:
        return b""


def raw_units(b, thumb):
    """Split an encoding into the units the CPU reads: one 32-bit word for ARM,
    16-bit halfwords for Thumb (a 32-bit Thumb-2 instruction is two halfwords).
    Memory is little-endian, so each unit's bytes are reversed for display."""
    size = 2 if thumb or len(b) == 2 else 4
    return [int.from_bytes(b[k:k + size], "little") for k in range(0, len(b) - size + 1, size)], size


def fmt_raw(b, thumb, mode):
    if not b or mode == "off":
        return ""
    units, size = raw_units(b, thumb)
    if mode == "bin":
        nb = size * 8
        out = []
        for u in units:
            bits = format(u, "0%db" % nb)
            out.append(" ".join(bits[k:k + 4] for k in range(0, nb, 4)))
        return "  ".join(out)
    return " ".join(("%04X" if size == 2 else "%08X") % u for u in units)


def mi_quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def to_int(v):
    if isinstance(v, int):
        return v
    if not isinstance(v, str):
        return None
    m = re.search(r"(-?0x[0-9a-fA-F]+|-?\d+)", v)
    if not m:
        return None
    try:
        return int(m.group(1), 0) & 0xFFFFFFFFFFFFFFFF
    except ValueError:
        return None


# =========================================================================
# Session: QEMU + GDB processes and target state
# =========================================================================
class GdbError(Exception):
    pass


class Session:
    def __init__(self, args):
        self.args = args
        self.last_banked = {}          # banked regs from the last privileged stop
        self.spsr = True               # read SPSRs by running "mrs r0, spsr" on the CPU
        self.qemu = None
        self.gdb = None
        self.port = None
        self.lines = queue.Queue()     # raw GDB/MI lines
        self.uart = queue.Queue()      # bytes from the board's UART
        self.token = 0
        self.results = {}
        self.events = []               # ("stopped", payload) / ("running", None) / ("exit", msg)
        self.console = []              # (text, kind) lines for the console panel
        self._partial = ""
        self.running = False
        self.reg_names = []
        self.tmpdir = tempfile.mkdtemp(prefix="armview-")
        self.cache = None              # CacheModel while the cache plugin runs
        self.cache_so = None           # the compiled plugin
        self.cache_path = os.path.join(self.tmpdir, "cache.shm")
        self.bin_path = None

    # ---------------------------------------------------------------- setup
    def log(self, text, kind="info"):
        for ln in text.split("\n"):
            self.console.append((ln, kind))
        del self.console[:-2000]

    def make_bin(self):
        a = self.args
        if a.bin:
            self.bin_path = a.bin
            return
        out = os.path.join(self.tmpdir, "image.bin")
        cmd = [a.objcopy, "-O", "binary", a.elf, out]
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if r.returncode != 0:
            raise RuntimeError("objcopy failed:\n" + r.stdout.decode(errors="replace"))
        self.bin_path = out

    def start_qemu(self):
        a = self.args
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        cmd = [a.qemu, "-M", a.machine, "-cpu", a.cpu, "-m", a.mem,
               "-display", "none", "-monitor", "none", "-serial", "stdio",
               "-bios", self.bin_path, "-S", "-gdb", "tcp:127.0.0.1:%d" % self.port]
        if self.cache_so:
            try:
                os.unlink(self.cache_path)
            except OSError:
                pass
            cmd += ["-plugin", "%s,out=%s,l2=%d:%d:64" % (
                self.cache_so, self.cache_path, parse_size(a.l2), a.l2_ways)]
        for extra in a.qemu_arg or []:
            cmd += extra.split()
        self.qemu = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0, start_new_session=True)
        q = self.qemu

        def rd_out():
            while True:
                b = os.read(q.stdout.fileno(), 4096)
                if not b:
                    break
                self.uart.put(b)

        def rd_err():
            for ln in iter(q.stderr.readline, b""):
                self.lines.put("@qemu:" + ln.decode(errors="replace").rstrip())

        threading.Thread(target=rd_out, daemon=True).start()
        threading.Thread(target=rd_err, daemon=True).start()

    def start_gdb(self):
        a = self.args
        cmd = [a.gdb, "-q", "-nx", "--interpreter=mi"]
        if a.elf:
            cmd.append(a.elf)
        self.gdb = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, bufsize=0, start_new_session=True)
        g = self.gdb

        def rd():
            for ln in iter(g.stdout.readline, b""):
                self.lines.put(ln.decode(errors="replace").rstrip("\r\n"))
            self.lines.put(None)

        threading.Thread(target=rd, daemon=True).start()
        for c in ["-gdb-set mi-async off", "-gdb-set pagination off",
                  "-gdb-set confirm off", "-gdb-set width 0", "-gdb-set height 0"]:
            self.mi(c)
        if not a.elf:
            self.mi("-gdb-set architecture arm")

    def connect(self):
        deadline = time.time() + 8
        last = None
        while time.time() < deadline:
            if self.qemu.poll() is not None:
                self.pump()
                raise RuntimeError("QEMU exited (code %s). Check the messages above."
                                   % self.qemu.returncode)
            try:
                self.mi("-target-select remote 127.0.0.1:%d" % self.port, timeout=5)
                self.running = False
                return
            except GdbError as e:
                last = e
                time.sleep(0.2)
        raise RuntimeError("Could not connect GDB to QEMU: %s" % last)

    def start(self):
        self.make_bin()
        if getattr(self.args, "cache", False):
            ok, desc = qemu_plugin_support(self.args.qemu)
            if ok is False:
                self.log("This QEMU was built without plugin support, so --cache can't work with "
                         "it: %s" % desc, "error")
                self.log("Fix: get the xPack QEMU (github.com/xpack-dev-tools/qemu-arm-xpack, "
                         "tested with 8.2.6) and start armview with "
                         "--qemu ~/path/to/xpack-qemu-arm-8.2.6-1/bin/qemu-system-arm", "error")
                self.log("Continuing without the cache model.", "error")
            else:
                self.cache_so, err = build_cache_plugin(self.args.qemu)
                if err:
                    self.log(err, "error")
                    self.log("Continuing without the cache model.", "error")
        self.start_qemu()
        self.open_cache()
        self.start_gdb()
        self.connect()
        self.reg_names = self.mi("-data-list-register-names")[1].get("register-names", [])
        self.log("Connected to QEMU (%s, %s). CPU is paused at reset."
                 % (self.args.machine, self.args.cpu), "ok")

    def reload(self):
        """Restart QEMU from a fresh build of the ELF, keeping GDB and breakpoints."""
        self.last_banked = {}
        if self.running:
            self.interrupt(wait=True)
        try:
            self.mi("-target-disconnect", timeout=3)
        except GdbError:
            pass
        self.stop_qemu()
        self.make_bin()
        self.start_qemu()
        self.open_cache()
        if self.args.elf:
            self.mi("-file-exec-and-symbols " + mi_quote(self.args.elf))
        self.connect()
        self.log("Reloaded %s, CPU paused at reset." % (self.args.elf or self.bin_path), "ok")

    def open_cache(self):
        """Map the cache plugin's file. If QEMU rejected the plugin, restart without it."""
        if self.cache:
            self.cache.close()
            self.cache = None
        if not self.cache_so:
            return
        m = CacheModel(self.cache_path)
        if m.open(timeout=8, alive=lambda: self.qemu.poll() is None):
            self.cache = m
            g = [m.geom(c) for c in range(3)]
            self.log("Cache model on: L1I %s, L1D %s, L2 %s (%d-way). Caches follow SCTLR; "
                     ":cache on keeps them on." % (_kb(g[0]["size"]), _kb(g[1]["size"]),
                                                   _kb(g[2]["size"]), g[2]["ways"]), "ok")
            return
        time.sleep(0.2)
        self.pump(0)
        self.log("QEMU didn't load the cache plugin (see its message above). A QEMU newer than "
                 "8.x may need its own qemu-plugin.h: put it next to armview.py. Or use the xPack "
                 "QEMU 8.2.6 with --qemu PATH. Continuing without the cache model.", "error")
        self.cache_so = None
        self.stop_qemu()
        self.start_qemu()

    def stop_qemu(self):
        if self.qemu and self.qemu.poll() is None:
            self.qemu.terminate()
            try:
                self.qemu.wait(2)
            except subprocess.TimeoutExpired:
                self.qemu.kill()

    def close(self):
        try:
            if self.gdb and self.gdb.poll() is None:
                if self.running:
                    os.kill(self.gdb.pid, signal.SIGINT)
                    time.sleep(0.2)
                self.gdb.stdin.write(b"-gdb-exit\n")
                self.gdb.stdin.flush()
                self.gdb.wait(2)
        except Exception:
            pass
        if self.gdb and self.gdb.poll() is None:
            self.gdb.kill()
        self.stop_qemu()
        if self.cache:
            self.cache.close()
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    # ---------------------------------------------------------- MI plumbing
    def pump(self, timeout=0.0):
        """Process queued GDB output. Waits up to `timeout` for the first line."""
        first = True
        while True:
            try:
                ln = self.lines.get(timeout=timeout if first else 0)
            except queue.Empty:
                return
            first = False
            if ln is None:
                self.events.append(("exit", "GDB exited"))
                continue
            if ln.startswith("@qemu:"):
                if "terminating on signal" not in ln:     # our own restart/exit
                    self.log("[qemu] " + ln[6:], "error")
                continue
            kind, tok, cls, payload = parse_mi(ln)
            if kind in ("console", "target"):
                self._stream(payload, "out")
            elif kind == "log":
                if payload.strip():
                    self.flush_partial()
                    self.log(payload.rstrip("\n"), "error")
            elif kind == "result":
                if tok is not None:
                    self.results[tok] = (cls, payload)
                if cls == "running":
                    self.running = True
            elif kind == "exec":
                if cls == "stopped":
                    self.running = False
                    self.events.append(("stopped", payload))
                elif cls == "running":
                    self.running = True
                    self.events.append(("running", None))
            elif kind == "other" and payload.strip():
                self.log(payload, "out")

    def _stream(self, text, kind):
        text = self._partial + text
        parts = text.split("\n")
        self._partial = parts.pop()
        for p in parts:
            self.console.append((p.replace("\t", "    "), kind))
        del self.console[:-2000]

    def flush_partial(self):
        if self._partial:
            self.console.append((self._partial.replace("\t", "    "), "out"))
            self._partial = ""

    def mi(self, command, timeout=10.0):
        if self.gdb is None or self.gdb.poll() is not None:
            raise GdbError("GDB is not running")
        self.token += 1
        tok = self.token
        self.gdb.stdin.write(("%d%s\n" % (tok, command)).encode())
        self.gdb.stdin.flush()
        deadline = time.time() + timeout
        while tok not in self.results:
            left = deadline - time.time()
            if left <= 0:
                raise GdbError("timeout waiting for: " + command)
            self.pump(min(left, 0.1))
        cls, payload = self.results.pop(tok)
        if cls == "error":
            raise GdbError(payload.get("msg", "error"))
        return cls, payload

    def console_cmd(self, text):
        """Run a CLI command. Returns 'running', 'done' or raises GdbError."""
        cls, _ = self.mi("-interpreter-exec console " + mi_quote(text), timeout=30)
        self.flush_partial()
        return cls

    def interrupt(self, wait=False):
        if self.gdb and self.running:
            os.kill(self.gdb.pid, signal.SIGINT)
            if wait:
                deadline = time.time() + 3
                while self.running and time.time() < deadline:
                    self.pump(0.05)

    def take_events(self):
        ev, self.events = self.events, []
        return ev

    # ------------------------------------------------------------ reading
    def read_regs(self, names=None):
        """Return {name: value_string} for the given register names (default: all useful)."""
        idx = []
        for i, n in enumerate(self.reg_names):
            if not n or n == "DUMMY":
                continue
            if names is None:
                if re.match(r"^[sq]\d+$", n):
                    continue        # s0-s31/q0-q15 are views of d0-d31
            elif n not in names:
                continue
            idx.append(i)
        if not idx:
            return {}
        _, p = self.mi("-data-list-register-values x " + " ".join(map(str, idx)))
        out = {}
        for rv in p.get("register-values", []):
            try:
                v = rv.get("value", "")
                m = re.search(r"u64 = (0x[0-9a-fA-F]+)", v)     # d0-d31 come as a union
                if v.startswith("{") and m:
                    v = m.group(1)
                out[self.reg_names[int(rv["number"])]] = v
            except (KeyError, ValueError, IndexError):
                pass
        return out

    def set_cpsr(self, value):
        self.mi("-data-evaluate-expression " + mi_quote("$cpsr = %d" % value))

    def read_banked(self, cpsr):
        mode = cpsr & 0x1F
        if mode not in SAFE_MODES:
            return None
        if mode == 0x10:
            # QEMU ignores a mode change written by GDB while the CPU is in User
            # mode, so the other modes can't be read from here. They also can't
            # change until an exception leaves User mode, so the values read at
            # the last privileged stop are still exact. Only USR/SYS is live.
            out = {m: dict(d) for m, d in self.last_banked.items()}
            v = self.read_regs(["sp", "lr"])
            out[0x1F] = {k: to_int(x) for k, x in v.items()}
            return out
        out = {}
        probe = self.spsr and not self.after_wfi((self.read_regs(["pc"]).get("pc")), cpsr)
        try:
            for m in BANKED_ORDER:
                self.set_cpsr((cpsr & ~0x1F) | m)
                names = ["sp", "lr"] + (["r8", "r9", "r10", "r11", "r12"] if m == 0x11 else [])
                v = self.read_regs(names)
                out[m] = {k: to_int(x) for k, x in v.items()}
                if self.spsr and m in SPSR_MODES:
                    v = self.read_spsr((cpsr & ~0x1F) | m) if probe else None
                    if v is None and probe:   # inside an IT block: keep the last value
                                              # (asleep after WFI: unknown, shown as ?)
                        v = self.last_banked.get(m, {}).get("spsr")
                    out[m]["spsr"] = v
        finally:
            self.set_cpsr(cpsr)
        self.last_banked = out
        return out

    def raw_packet(self, pkt):
        """Send one GDB remote-protocol packet straight to QEMU and return the reply.
        GDB passes it through without looking, so its own view of the target
        (where it last stopped, its register cache) is untouched."""
        self.flush_partial()
        saved, self.console = self.console, []
        try:
            self.mi("-interpreter-exec console " + mi_quote("maint packet " + pkt), timeout=5)
            self.flush_partial()
            out = self.console
        finally:
            self.console = saved
        for text, _ in out:
            m = re.search(r'received: "(.*)"', text)
            if m:
                return m.group(1)
        raise GdbError("no reply to packet " + pkt)

    def after_wfi(self, pc, cpsr):
        """True if the instruction before pc is WFI or WFE. QEMU leaves pc just
        after it while the CPU sleeps, and a sleeping CPU can't single-step
        until an interrupt arrives, so the SPSR probe must not run then."""
        pc = to_int(pc) if isinstance(pc, str) else pc
        if pc is None:
            return False
        try:
            if cpsr & 0x20:
                b = self.read_bytes(pc - 4, 4) or b""
                if len(b) == 4:
                    h16 = b[2] | b[3] << 8
                    w32 = (b[0] | b[1] << 8) << 16 | h16
                    return h16 in (0xBF20, 0xBF30) or w32 in (0xF3AF8002, 0xF3AF8003)
                return False
            b = self.read_bytes(pc - 4, 4) or b""
            return len(b) == 4 and (int.from_bytes(b, "little") & 0x0FFFFFFE) == 0x0320F002
        except GdbError:
            return False

    def read_spsr(self, cpsr):
        """SPSR of the mode in cpsr. QEMU's GDB connection has no SPSR register,
        so the CPU runs one "mrs r0, spsr": write it over the instruction at pc,
        single-step it, read r0, then put back the instruction, pc and r0.
        Done with raw packets so GDB doesn't see a step (a step it saw would
        change where it thinks it stopped, and break "continue" from a breakpoint)."""
        if cpsr & 0x0600FC00:               # inside an IT block: the probe could be skipped
            return None
        insn = "fff30080" if cpsr & 0x20 else "00004fe1"     # Thumb / ARM  mrs r0, spsr
        le = lambda h: int.from_bytes(bytes.fromhex(h), "little")
        hx32 = lambda v: (v & 0xFFFFFFFF).to_bytes(4, "little").hex()
        try:
            r0, pc = le(self.raw_packet("p0")), le(self.raw_packet("pf"))
            orig = self.raw_packet("m%x,4" % pc)
            if len(orig) != 8 or self.raw_packet("M%x,4:%s" % (pc, insn)) != "OK":
                return None
        except (GdbError, ValueError):
            return None
        val = None
        if self.cache:
            self.cache.put(CacheModel.PAUSED, 1)
        try:
            try:
                reply = self.raw_packet("s")
            except GdbError:
                self.spsr = False
                self.log("The CPU didn't single-step for the SPSR probe (asleep in WFI/WFE?). "
                         "SPSR reading is off now; :spsr on turns it back on.", "error")
                raise
            if reply.startswith(("T", "S")) and \
                    le(self.raw_packet("pf")) == pc + 4:
                val = le(self.raw_packet("p0"))
        except (GdbError, ValueError):
            pass
        finally:
            if self.cache:
                self.cache.put(CacheModel.PAUSED, 0)
            for pkt in ("M%x,4:%s" % (pc, orig), "Pf=" + hx32(pc), "P0=" + hx32(r0)):
                try:
                    self.raw_packet(pkt)
                except GdbError:
                    pass
        return val

    def eval_int(self, expr):
        _, p = self.mi("-data-evaluate-expression " + mi_quote(expr))
        v = to_int(p.get("value", ""))
        if v is None:
            raise GdbError("not a number: %s" % p.get("value"))
        return v & 0xFFFFFFFF

    def read_words(self, addr, count):
        _, p = self.mi("-data-read-memory-bytes 0x%x %d" % (addr, count * 4))
        blocks = p.get("memory", [])
        words = []
        for b in blocks:
            begin = to_int(b.get("begin")) or 0
            data = bytes.fromhex(b.get("contents", ""))
            for k in range(0, len(data) - 3, 4):
                words.append((begin + k, int.from_bytes(data[k:k + 4], "little")))
        return words

    def read_bytes(self, addr, n):
        try:
            _, p = self.mi("-data-read-memory-bytes 0x%x %d" % (addr & 0xFFFFFFFF, n), timeout=3)
            data = bytes.fromhex(p["memory"][0]["contents"])
            return data if len(data) == n else None
        except (GdbError, KeyError, IndexError, ValueError):
            return None

    def disassemble(self, pc, before, after, thumb):
        step = 2 if thumb else 4
        start = max(0, pc - before * step)
        for s in (start, pc):
            try:
                _, p = self.mi("-data-disassemble -s 0x%x -e 0x%x -- 2" % (s, pc + after * step))
                return [(to_int(i.get("address")), i.get("func-name", ""),
                         i.get("offset", ""), i.get("inst", "").replace("\t", " "),
                         opcode_bytes(i.get("opcodes", "")))
                        for i in p.get("asm_insns", [])], None
            except GdbError as e:
                err = str(e)
        return [], err

    def breakpoints(self):
        try:
            _, p = self.mi("-break-list")
        except GdbError:
            return set()
        addrs = set()
        for b in p.get("BreakpointTable", {}).get("body", []):
            if isinstance(b, dict) and b.get("enabled") == "y":
                a = to_int(b.get("addr", ""))
                if a is not None:
                    addrs.add(a)
        return addrs

    def snapshot(self, mem_expr, banked=True):
        """Read everything the UI shows. Only valid while the CPU is stopped."""
        st = {"time": time.time()}
        raw = self.read_regs()
        st["raw"] = raw
        st["regs"] = {k: to_int(v) for k, v in raw.items()}
        regs = st["regs"]
        pc = regs.get("pc") or 0
        cpsr = regs.get("cpsr") or 0
        try:
            st["frame"] = self.mi("-stack-info-frame")[1].get("frame", {})
        except GdbError:
            st["frame"] = {}
        st["disasm"], st["disasm_err"] = self.disassemble(pc, 6, 30, bool(cpsr & 0x20))
        st["bps"] = self.breakpoints()
        # memory panel
        st["mem_title"] = "Stack  sp=0x%08X" % (regs.get("sp") or 0)
        if not regs.get("sp"):
            st["mem_title"] = "Stack  sp=0 (unset)"
        st["mem_base"] = regs.get("sp") or 0
        st["mem_err"] = None
        if mem_expr:
            try:
                st["mem_base"] = self.eval_int(mem_expr) & ~3
                st["mem_title"] = "Memory  %s = 0x%08X" % (mem_expr, st["mem_base"])
            except GdbError as e:
                st["mem_err"] = str(e)
        try:
            st["mem"] = self.read_words(st["mem_base"], 64) if not st["mem_err"] else []
        except GdbError as e:
            st["mem"], st["mem_err"] = [], str(e)
        st["banked"] = None
        if banked:
            try:
                st["banked"] = self.read_banked(cpsr)
            except GdbError:
                st["banked"] = None
        return st


# =========================================================================
# Instruction explainer: what the next instruction will do, with real values
# =========================================================================

M32 = 0xFFFFFFFF
REG_ALIASES = {"sb": "r9", "sl": "r10", "fp": "r11", "ip": "r12", "r13": "sp", "r14": "lr",
               "r15": "pc", "a1": "r0", "a2": "r1", "a3": "r2", "a4": "r3"}
CORE = ["r%d" % i for i in range(13)] + ["sp", "lr", "pc"]

COND_CODES = ["eq", "ne", "cs", "cc", "mi", "pl", "vs", "vc", "hi", "ls", "ge", "lt", "gt", "le", "al", "al"]
CONDS = {
    "eq": ("Z=1", lambda n, z, c, v: z), "ne": ("Z=0", lambda n, z, c, v: not z),
    "cs": ("C=1", lambda n, z, c, v: c), "hs": ("C=1", lambda n, z, c, v: c),
    "cc": ("C=0", lambda n, z, c, v: not c), "lo": ("C=0", lambda n, z, c, v: not c),
    "mi": ("N=1", lambda n, z, c, v: n), "pl": ("N=0", lambda n, z, c, v: not n),
    "vs": ("V=1", lambda n, z, c, v: v), "vc": ("V=0", lambda n, z, c, v: not v),
    "hi": ("C=1 and Z=0", lambda n, z, c, v: c and not z),
    "ls": ("C=0 or Z=1", lambda n, z, c, v: (not c) or z),
    "ge": ("N=V", lambda n, z, c, v: n == v), "lt": ("N≠V", lambda n, z, c, v: n != v),
    "gt": ("Z=0 and N=V", lambda n, z, c, v: (not z) and n == v),
    "le": ("Z=1 or N≠V", lambda n, z, c, v: z or n != v),
    "al": ("always", lambda n, z, c, v: True),
}
COND_WORDS = {"eq": "equal", "ne": "not equal", "cs": "carry set", "hs": "unsigned ≥",
              "cc": "carry clear", "lo": "unsigned <", "mi": "negative", "pl": "positive or zero",
              "vs": "overflow", "vc": "no overflow", "hi": "unsigned >", "ls": "unsigned ≤",
              "ge": "signed ≥", "lt": "signed <", "gt": "signed >", "le": "signed ≤"}

DP3 = {"add", "adc", "sub", "sbc", "rsb", "rsc", "and", "orr", "eor", "bic", "orn"}
SHIFTS = {"lsl", "lsr", "asr", "ror", "rrx"}
CMPS = {"cmp", "cmn", "tst", "teq"}
S_OK = DP3 | SHIFTS | {"mov", "mvn", "mul", "mla", "umull", "umlal", "smull", "smlal"}
LOADS = {"ldr": (4, False), "ldrb": (1, False), "ldrh": (2, False), "ldrsb": (1, True),
         "ldrsh": (2, True), "ldrt": (4, False), "ldrbt": (1, False), "ldrht": (2, False),
         "ldrsbt": (1, True), "ldrsht": (2, True), "ldrex": (4, False), "ldrexb": (1, False),
         "ldrexh": (2, False)}
STORES = {"str": 4, "strb": 1, "strh": 2, "strt": 4, "strbt": 1, "strht": 2}
DSP = (["smul%s%s" % (a, b) for a in "bt" for b in "bt"] + ["smla%s%s" % (a, b) for a in "bt" for b in "bt"]
       + ["smlal%s%s" % (a, b) for a in "bt" for b in "bt"] + ["smulwb", "smulwt", "smlawb", "smlawt"]
       + [n + x for n in ("smuad", "smusd", "smlad", "smlsd", "smlald", "smlsld") for x in ("", "x")]
       + [n + x for n in ("smmul", "smmla", "smmls") for x in ("", "r")])
PAR_OPS = ["add16", "sub16", "add8", "sub8", "asx", "sax"]
PARALLEL = [p + o for p in ("s", "q", "sh", "u", "uq", "uh") for o in PAR_OPS]
OTHER = ["movw", "movt", "mov", "mvn", "mul", "mla", "mls", "umull", "umlal", "smull", "smlal", "umaal",
         "sdiv", "udiv", "clz", "rbit", "rev", "rev16", "revsh", "sxtb", "sxth", "uxtb", "uxth", "sxtb16",
         "uxtb16", "sxtab", "sxtah", "sxtab16", "uxtab", "uxtah", "uxtab16", "bfc", "bfi", "sbfx", "ubfx",
         "ssat", "usat", "ssat16", "usat16", "qadd", "qsub", "qdadd", "qdsub", "usad8", "usada8", "sel",
         "pkhbt", "pkhtb", "b", "bl", "bx", "blx", "bxj", "cbz", "cbnz", "tbb", "tbh", "adr", "ldrd",
         "strd", "ldrexd", "strex", "strexb", "strexh", "strexd", "clrex", "push", "pop", "mrs", "msr",
         "cpsie", "cpsid", "cps", "svc", "swi", "smc", "hvc", "eret", "nop", "yield", "wfe", "wfi", "sev",
         "dbg", "pld", "pldw", "pli", "bkpt", "udf", "setend", "dmb", "dsb", "isb", "mrc", "mcr", "mrrc",
         "mcrr", "ldc", "stc", "cdp", "neg", "rfeia", "rfedb", "rfeib", "rfeda", "rfe", "srsia",
         "srsdb", "srsib", "srsda", "srs"]
HINTS = {"nop", "yield", "wfe", "wfi", "sev", "dbg", "pld", "pldw", "pli", "setend", "clrex", "dmb", "dsb",
         "isb", "ldc", "stc", "cdp"}
BASES = sorted(set(list(DP3) + list(SHIFTS) + list(CMPS) + list(LOADS) + list(STORES) + DSP
                   + PARALLEL + OTHER), key=len, reverse=True)


FMA = getattr(math, "fma", lambda a, b, c: a * b + c)


def sx(v, bits=32):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


def hx(v, bits=32):
    """Compact human number: small values in decimal, others in hex."""
    v &= (1 << bits) - 1
    return str(v) if v < 10 else "0x%X" % v


def sd(v):
    """Signed decimal, e.g. for compares and divides."""
    return str(sx(v))


def f32(bits):
    return struct.unpack("<f", struct.pack("<I", bits & M32))[0]


def f64(bits):
    return struct.unpack("<d", struct.pack("<Q", bits & 0xFFFFFFFFFFFFFFFF))[0]


def fnum(x):
    if x != x:
        return "NaN"
    if x in (float("inf"), float("-inf")):
        return "+inf" if x > 0 else "-inf"
    return ("%.6g" % x)


def to_f32_bits(x):
    try:
        return struct.unpack("<I", struct.pack("<f", x))[0]
    except OverflowError:
        return 0x7F800000 if x > 0 else 0xFF800000


def to_f64_bits(x):
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def shift_c(v, typ, n, c):
    """ARM barrel shifter: returns (result, carry_out)."""
    v &= M32
    if typ == "rrx":
        return ((c << 31) | (v >> 1)) & M32, v & 1
    if n == 0:
        return v, c
    if typ == "lsl":
        if n > 32:
            return 0, 0
        if n == 32:
            return 0, v & 1
        return (v << n) & M32, (v >> (32 - n)) & 1
    if typ == "lsr":
        if n > 32:
            return 0, 0
        if n == 32:
            return 0, v >> 31
        return v >> n, (v >> (n - 1)) & 1
    if typ == "asr":
        if n >= 32:
            s = v >> 31
            return (M32 if s else 0), s
        return (sx(v) >> n) & M32, (v >> (n - 1)) & 1
    if typ == "ror":
        m = n % 32
        if m == 0:
            return v, v >> 31
        r = ((v >> m) | (v << (32 - m))) & M32
        return r, r >> 31
    return v, c


def add_with_carry(x, y, cin):
    x &= M32
    y &= M32
    u = x + y + cin
    r = u & M32
    s = sx(x) + sx(y) + cin
    return r, r >> 31, int(r == 0), int(u > M32), int(sx(r) != s)


def split_ops(s):
    parts, depth, cur = [], 0, ""
    for ch in s:
        if ch in "[{(":
            depth += 1
        elif ch in "]})":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        parts.append(cur.strip())
    return parts


def canon(r):
    r = r.strip().lower()
    return REG_ALIASES.get(r, r)


def is_reg(t):
    return canon(t) in CORE


def parse_imm(t):
    t = t.strip()
    if not t.startswith("#"):
        return None
    try:
        return int(t[1:].strip(), 0)
    except ValueError:
        try:
            return float(t[1:])
        except ValueError:
            return None


def reglist(t):
    t = t.strip().rstrip("^").strip()
    if not (t.startswith("{") and t.endswith("}")):
        return []
    out = []
    for part in t[1:-1].split(","):
        part = part.strip()
        if "-" in part:
            a, b = [canon(x) for x in part.split("-")]
            ka, kb = CORE.index(a), CORE.index(b)
            out += CORE[ka:kb + 1]
        elif part:
            out.append(canon(part))
    return out


def decode_mnemonic(mn):
    """Split e.g. 'addseq', 'ldmia.w', 'vaddeq.f32' into (base, s_flag, cond, types)."""
    mn = mn.lower().replace("<und>", "")
    types = []
    if mn.startswith("v"):
        head, *types = mn.split(".")
    else:
        head = mn.split(".")[0]
    types = [t for t in types if t not in ("w", "n")]
    m = re.match(r"^it([te]{0,3})$", head)
    if m:
        return "it", False, "al", m.group(1)
    m = re.match(r"^(ldm|stm)(ia|ib|da|db|fd|fa|ed|ea)?(eq|ne|cs|hs|cc|lo|mi|pl|vs|vc|hi|ls|ge|lt|gt|le|al)?"
                 r"(ia|ib|da|db|fd|fa|ed|ea)?$", head)
    if m:
        mode = m.group(2) or m.group(4) or "ia"
        mode = {"ldm": {"fd": "ia", "fa": "da", "ed": "ib", "ea": "db"},
                "stm": {"fd": "db", "fa": "ib", "ed": "da", "ea": "ia"}}[m.group(1)].get(mode, mode)
        return m.group(1) + mode, False, m.group(3) or "al", types
    if head.startswith("v"):
        for base in VBASES:
            if head.startswith(base):
                rem = head[len(base):]
                if rem == "" or rem in CONDS:
                    return base, False, rem or "al", types
        return head, False, "al", types
    for base in BASES:
        if not head.startswith(base):
            continue
        rem = head[len(base):]
        if rem == "":
            return base, False, "al", types
        if rem in CONDS:
            return base, False, rem, types
        if base in S_OK or base in CMPS:
            if rem == "s":
                return base, True, "al", types
            if rem[0] == "s" and rem[1:] in CONDS:
                return base, True, rem[1:], types
            if rem[-1] == "s" and rem[:-1] in CONDS:
                return base, True, rem[:-1], types
    return head, False, "al", types


VBASES = sorted(["vadd", "vsub", "vmul", "vnmul", "vdiv", "vmla", "vmls", "vnmla", "vnmls", "vfma", "vfms",
                 "vfnma", "vfnms", "vabs", "vneg", "vsqrt", "vcmp", "vcmpe", "vcvt", "vcvtr", "vcvtb",
                 "vcvtt", "vmov", "vmrs", "vmsr", "vldr", "vstr", "vldm", "vldmia", "vldmdb", "vstm",
                 "vstmia", "vstmdb", "vpush", "vpop", "vaddl", "vaddw", "vaddhn", "vraddhn", "vqadd",
                 "vhadd", "vrhadd", "vsubl", "vsubw", "vsubhn", "vrsubhn", "vqsub", "vhsub", "vabd",
                 "vabdl", "vaba", "vabal", "vmax", "vmin", "vpadd", "vpaddl", "vpadal", "vpmax", "vpmin",
                 "vqabs", "vqneg", "vcls", "vclz", "vcnt", "vmull", "vmlal", "vmlsl", "vqdmulh",
                 "vqrdmulh", "vqdmull", "vqdmlal", "vqdmlsl", "vceq", "vcge", "vcgt", "vcle", "vclt",
                 "vacge", "vacgt", "vtst", "vand", "vorr", "vorn", "veor", "vbic", "vmvn", "vbsl", "vbit",
                 "vbif", "vshl", "vshr", "vrshr", "vsra", "vrsra", "vqshl", "vqshlu", "vrshl", "vqrshl",
                 "vshrn", "vrshrn", "vqshrn", "vqshrun", "vqrshrn", "vqrshrun", "vshll", "vsli", "vsri",
                 "vmovl", "vmovn", "vqmovn", "vqmovun", "vrecpe", "vrsqrte", "vrecps", "vrsqrts",
                 "vdup", "vext", "vrev16", "vrev32", "vrev64", "vswp", "vtrn", "vuzp", "vzip", "vtbl",
                 "vtbx", "vld1", "vld2", "vld3", "vld4", "vst1", "vst2", "vst3", "vst4"],
                key=len, reverse=True)


class Expl:
    """Result of explaining one instruction."""

    def __init__(self):
        self.lines = []        # (text, kind): kind = math | effect | skip | note
        self.writes = {}       # register -> predicted new value
        self.flags = None      # predicted (N, Z, C, V) or None if unchanged
        self.mem = {}          # address -> (size, value) predicted stores
        self.taken = None      # branches: True / False
        self.base = ""         # base mnemonic, for the cheat-sheet lookup
        self.types = []
        self.neon = False
        self.next_pc = None    # where execution goes next, when known
        self.in_it = False
        self.fault = False
        self.mode_change = False

    def add(self, text, kind="math"):
        self.lines.append((text, kind))


class Explainer:
    def __init__(self, regs, mem, thumb, addr, size, cp15=None, code=b""):
        self.r = regs                  # name -> int (core, cpsr, d0-d31, CP15 names)
        self.mem = mem                 # mem(addr, nbytes) -> bytes or None
        self.thumb = thumb
        self.addr = addr
        self.size = size or (2 if thumb else 4)
        self.cp15 = cp15 or {}         # (op1, crn, crm, op2) -> (name, purpose)
        self.code = code or b""        # the instruction's bytes, as stored in memory
        cpsr = regs.get("cpsr") or 0
        self.N, self.Z, self.C, self.V = (cpsr >> 31) & 1, (cpsr >> 30) & 1, (cpsr >> 29) & 1, (cpsr >> 28) & 1

    # ---------------------------------------------------------- helpers
    def rv(self, name):
        name = canon(name)
        if name == "pc":
            return (self.addr + (4 if self.thumb else 8)) & M32
        return (self.r.get(name) or 0) & M32

    def sval(self, n):
        d = self.r.get("d%d" % (n // 2)) or 0
        return (d >> (32 * (n % 2))) & M32

    def read(self, addr, n):
        try:
            b = self.mem(addr & M32, n)
        except Exception:
            b = None
        return b if b and len(b) == n else None

    def word(self, addr, n=4, signed=False):
        b = self.read(addr, n)
        if b is None:
            return None
        v = int.from_bytes(b, "little")
        return sx(v, n * 8) & M32 if signed else v

    def op2(self, ops):
        """Evaluate an Operand2 given as a list of tokens. Returns (value, carry, sym, val_text)."""
        t = ops[0]
        imm = parse_imm(t)
        if imm is not None:
            v = int(imm) & M32
            c = self.C
            if v > 255 and not self._thumb_pattern(v):
                c = v >> 31
            return v, c, hx(v), hx(v)
        name = canon(t)
        v = self.rv(name)
        if len(ops) == 1:
            return v, self.C, name, hx(v)
        sh = ops[1].strip().lower()
        if sh == "rrx":
            res, c = shift_c(v, "rrx", 1, self.C)
            return res, c, "RRX(%s)" % name, "RRX(%s)" % hx(v)
        typ, amt = sh.split(None, 1)
        amt = amt.strip()
        n = parse_imm(amt)
        amt_sym = str(n) if n is not None else canon(amt)
        if n is None:
            n = self.rv(amt) & 0xFF
        res, c = shift_c(v, typ, n, self.C)
        opname = {"lsl": "<<", "lsr": ">>", "asr": "ASR", "ror": "ROR"}[typ]
        return res, c, "(%s %s %s)" % (name, opname, amt_sym), "(%s %s %d)" % (hx(v), opname, n)

    @staticmethod
    def _thumb_pattern(v):
        b = v & 0xFF
        return v in (b * 0x00010001, b * 0x01000100 >> 0, b * 0x01010101) and v == v

    def cond_check(self, e, cond):
        if cond == "al":
            return True
        text, fn = CONDS[cond]
        ok = bool(fn(self.N, self.Z, self.C, self.V))
        vals = {"N": self.N, "Z": self.Z, "C": self.C, "V": self.V}
        used = " ".join("%s=%d" % (f, vals[f]) for f in "NZCV" if f in text)
        if not ok:
            e.add("SKIPPED: %s (%s) needs %s, but %s" % (cond.upper(), COND_WORDS.get(cond, ""), text, used), "skip")
        else:
            e.add("runs: %s (%s) needs %s, and %s" % (cond.upper(), COND_WORDS.get(cond, ""), text, used), "note")
        return ok

    def flags_text(self, n, z, c, v):
        return "flags: N=%d Z=%d C=%d V=%d" % (n, z, c, v)

    def write(self, e, reg, val):
        e.writes[canon(reg)] = val & M32

    def pc_note(self, e, target):
        tbit = target & 1
        if self.thumb and not tbit:
            mode = "  (bit 0 = 0: switches to ARM state)"
        elif not self.thumb and tbit:
            mode = "  (bit 0 = 1: switches to Thumb state)"
        else:
            mode = ""
        return "pc ← %s%s" % (hx(target & ~1), mode)

    # ---------------------------------------------------------- main entry
    def explain(self, text):
        e = Expl()
        text = text.strip()
        comment = ""
        if "@" in text:
            text, comment = text.split("@", 1)
            text = text.strip()
        parts = text.split(None, 1)
        if not parts:
            return e
        mn, rest = parts[0], (parts[1] if len(parts) > 1 else "")
        base, s, cond, types = decode_mnemonic(mn)
        e.base, e.types = base, types
        if self.thumb and base != "it":
            cpsr = self.r.get("cpsr") or 0
            itstate = ((cpsr >> 8) & 0xFC) | ((cpsr >> 25) & 0x3)
            if itstate & 0xF:
                cond = COND_CODES[itstate >> 4]
                e.in_it = True
            elif base != "b":
                cond = "al"          # outside an IT block only B<cond> is conditional
            elif len(self.code) >= 2:
                # GDB may guess a branch's condition wrongly; decode it from the encoding
                hw1 = self.code[0] | (self.code[1] << 8)
                if len(self.code) == 2:
                    cond = COND_CODES[(hw1 >> 8) & 0xF] if (hw1 >> 12) == 0xD else "al"
                else:
                    hw2 = self.code[2] | (self.code[3] << 8)
                    cond = COND_CODES[(hw1 >> 6) & 0xF] if not (hw2 >> 12) & 1 else "al"
        ops = split_ops(rest)
        if base == "it":
            self.x_it(e, types, ops)
            return e
        ok = self.cond_check(e, cond)
        self.cond_ok = ok
        try:
            handler = self.dispatch(base)
            if handler:
                handler(e, base, s, ops, comment, types)
        except Exception as ex:          # never let an odd instruction break the UI
            e.add("(no detailed explanation: %s)" % ex.__class__.__name__, "note")
        if not ok:
            e.writes, e.flags, e.mem = {}, None, {}
            e.taken = False if e.taken is not None else None
            e.next_pc = None
            # show what it would have done, then where execution really goes
            would = [("if it ran: " + t, k) for t, k in e.lines if k == "math"]
            e.lines = [l for l in e.lines if l[1] == "skip"] + would
            e.add("nothing changes; execution continues at %s" % hx(self.addr + self.size), "effect")
        if e.next_pc is None and not e.taken and base not in ("svc", "swi", "smc", "hvc", "udf", "bkpt", "eret") \
                and not base.startswith("rfe"):
            e.next_pc = (self.addr + self.size) & M32
        return e

    def dispatch(self, base):
        if base in DP3:
            return self.x_dp3
        if base in ("mov", "mvn", "neg"):
            return self.x_mov
        if base in SHIFTS:
            return self.x_shift
        if base in CMPS:
            return self.x_cmp
        if base in ("movw", "movt"):
            return self.x_movwt
        if base in ("mul", "mla", "mls", "umull", "umlal", "smull", "smlal", "umaal", "sdiv", "udiv"):
            return self.x_mul
        if base in ("sxtb16", "uxtb16", "sxtab16", "uxtab16", "pkhbt", "pkhtb", "ssat16", "usat16"):
            return self.x_pack16
        if base in ("clz", "rbit", "rev", "rev16", "revsh", "sxtb", "sxth", "uxtb", "uxth", "sxtab",
                    "sxtah", "uxtab", "uxtah", "ubfx", "sbfx", "bfi", "bfc", "ssat", "usat", "qadd",
                    "qsub", "qdadd", "qdsub", "sxtb16", "uxtb16", "sxtab16", "uxtab16", "pkhbt", "pkhtb"):
            return self.x_bits
        if base in LOADS or base in STORES or base in ("ldrd", "strd", "ldrexd"):
            return self.x_ldst
        if base in ("strex", "strexb", "strexh", "strexd"):
            return self.x_strex
        if base.startswith(("ldm", "stm")) or base in ("push", "pop"):
            return self.x_ldm
        if base in ("b", "bl", "bx", "blx", "bxj", "cbz", "cbnz", "tbb", "tbh"):
            return self.x_branch
        if base == "adr":
            return self.x_adr
        if base in ("mrs", "msr", "cpsie", "cpsid", "cps"):
            return self.x_psr
        if base in ("mrc", "mcr", "mrrc", "mcrr"):
            return self.x_cp
        if base in ("svc", "swi", "smc", "hvc", "udf", "bkpt", "eret") or base.startswith(("rfe", "srs")):
            return self.x_exc
        if base in HINTS:
            return self.x_hint
        if base in ("vldm", "vldmia", "vldmdb", "vstm", "vstmia", "vstmdb", "vpush", "vpop"):
            return self.x_vldm
        if base.startswith("v"):
            return self.x_vfp
        if base in DSP or base in PARALLEL or base in ("usad8", "usada8", "sel", "ssat16", "usat16"):
            return self.x_dsp
        return None

    # ---------------------------------------------------------- handlers
    def x_it(self, e, pattern, ops):
        cond = ops[0].lower() if ops else "al"
        inv = {"eq": "ne", "ne": "eq", "cs": "cc", "cc": "cs", "hs": "lo", "lo": "hs", "mi": "pl",
               "pl": "mi", "vs": "vc", "vc": "vs", "hi": "ls", "ls": "hi", "ge": "lt", "lt": "ge",
               "gt": "le", "le": "gt"}
        conds = [cond] + [cond if ch == "t" else inv.get(cond, "?") for ch in pattern]
        n = len(conds)
        text, fn = CONDS.get(cond, ("?", lambda *a: True))
        now = bool(fn(self.N, self.Z, self.C, self.V))
        e.add("the next %d instruction%s run only if: %s" % (n, "s" if n > 1 else "",
              ", ".join(c.upper() for c in conds)))
        e.add("%s (%s) is currently %s, so %s" % (cond.upper(), text, "true" if now else "false",
              "the T instructions run and E are skipped" if now else
              "the T instructions are skipped and E run"), "effect")

    def x_dp3(self, e, base, s, ops, comment, types):
        rd = canon(ops[0])
        if len(ops) == 2 or (len(ops) >= 2 and not is_reg(ops[1]) and parse_imm(ops[1]) is not None
                             and len(ops) == 2):
            rn, rest = rd, ops[1:]
        else:
            rn, rest = canon(ops[1]), ops[2:]
        a = self.rv(rn)
        b, sc, bsym, bval = self.op2(rest)
        C = self.C
        arith = {
            "add": (lambda: add_with_carry(a, b, 0), "%s + %s", ""),
            "adc": (lambda: add_with_carry(a, b, C), "%s + %s + C", " + %d" % C),
            "sub": (lambda: add_with_carry(a, ~b, 1), "%s − %s", ""),
            "sbc": (lambda: add_with_carry(a, ~b, C), "%s − %s − NOT C", " − %d" % (1 - C)),
            "rsb": (lambda: add_with_carry(~a, b, 1), "%s − %s", ""),
            "rsc": (lambda: add_with_carry(~a, b, C), "%s − %s − NOT C", " − %d" % (1 - C)),
        }
        if base in arith:
            fn, fmt, extra = arith[base]
            r, n, z, c, v = fn()
            if base in ("rsb", "rsc"):
                sym = fmt % (bsym, rn)
                vals = "%s − %s%s" % (bval, hx(a), extra)
            else:
                sym = fmt % (rn, bsym)
                op = "+" if base in ("add", "adc") else "−"
                vals = "%s %s %s%s" % (hx(a), op, bval, extra)
            flags = (n, z, c, v)
        else:
            ops_ = {"and": ("AND", a & b), "orr": ("OR", a | b), "eor": ("XOR", a ^ b),
                    "bic": ("AND NOT", a & ~b & M32), "orn": ("OR NOT", (a | ~b) & M32)}
            word, r = ops_[base]
            sym = "%s %s %s" % (rn, word, bsym)
            vals = "%s %s %s" % (hx(a), word, bval)
            flags = (r >> 31, int(r == 0), sc, self.V)
        self.result(e, rd, r, sym, vals, s, flags)

    def result(self, e, rd, r, sym, vals, s, flags):
        r &= M32
        rhs = "%s = %s" % (sym, hx(r)) if vals == hx(r) else "%s = %s = %s" % (sym, vals, hx(r))
        if rd == "pc":
            e.add("pc ← %s" % rhs)
            e.add("writes PC: branch to %s" % hx(r & ~1), "effect")
            e.taken = True
            e.next_pc = r & ~1
        else:
            e.add("%s ← %s" % (rd, rhs))
            self.write(e, rd, r)
        if s and rd != "pc":
            e.flags = tuple(flags)
            e.add(self.flags_text(*flags), "effect")
        elif s and rd == "pc":
            e.add("and CPSR ← SPSR (exception return)", "effect")
        else:
            e.add("flags unchanged (no S suffix)", "effect")

    def x_mov(self, e, base, s, ops, comment, types):
        rd = canon(ops[0])
        if base == "neg":
            a = self.rv(ops[1])
            r, n, z, c, v = add_with_carry(~a, 0, 1)
            return self.result(e, rd, r, "0 − %s" % canon(ops[1]), "0 − %s" % hx(a), s, (n, z, c, v))
        b, sc, bsym, bval = self.op2(ops[1:])
        if base == "mvn":
            r = ~b & M32
            sym, vals = "NOT %s" % bsym, "NOT %s" % bval
        else:
            r = b
            sym, vals = bsym, bval
        if sym == vals:
            e.add("%s ← %s" % (rd, hx(r)) if rd != "pc" else self.pc_note(e, r))
            if rd != "pc":
                self.write(e, rd, r)
            else:
                e.taken = True
            if s:
                e.flags = (r >> 31, int(r == 0), sc, self.V)
                e.add(self.flags_text(*e.flags), "effect")
            else:
                e.add("flags unchanged", "effect")
            return
        self.result(e, rd, r, sym, vals, s, (r >> 31, int(r == 0), sc, self.V))

    def x_shift(self, e, base, s, ops, comment, types):
        rd = canon(ops[0])
        if base == "rrx":
            rm = canon(ops[1]) if len(ops) > 1 else rd
            r, c = shift_c(self.rv(rm), "rrx", 1, self.C)
            return self.result(e, rd, r, "(C << 31) | (%s >> 1)" % rm,
                               "(%d << 31) | (%s >> 1)" % (self.C, hx(self.rv(rm))), s,
                               (r >> 31, int(r == 0), c, self.V))
        if len(ops) == 2:
            rm, amt = rd, ops[1]
        else:
            rm, amt = canon(ops[1]), ops[2]
        v = self.rv(rm)
        n = parse_imm(amt)
        amt_sym = str(n) if n is not None else canon(amt)
        if n is None:
            n = self.rv(amt) & 0xFF
        r, c = shift_c(v, base, n, self.C)
        word = {"lsl": "<<", "lsr": ">>", "asr": "ASR", "ror": "ROR"}[base]
        hint = {"lsl": "  (×%d)" % (1 << n) if n < 31 else "", "lsr": "  (unsigned ÷%d)" % (1 << n) if n < 31 else "",
                "asr": "  (signed ÷%d, rounds down)" % (1 << n) if n < 31 else "", "ror": ""}[base]
        self.result(e, rd, r, "%s %s %s%s" % (rm, word, amt_sym, hint), "%s %s %d" % (hx(v), word, n), s,
                    (r >> 31, int(r == 0), c if n else self.C, self.V))

    def x_cmp(self, e, base, s, ops, comment, types):
        rn = canon(ops[0])
        a = self.rv(rn)
        b, sc, bsym, bval = self.op2(ops[1:])
        if base == "cmp":
            r, n, z, c, v = add_with_carry(a, ~b, 1)
            e.add("flags ← %s − %s = %s − %s = %s" % (rn, bsym, hx(a), bval, hx(r)))
            if z:
                rel = "%s == %s" % (rn, bsym)
            else:
                ur = "<" if a < b else ">"
                sr = "<" if sx(a) < sx(b) else ">"
                if ur == sr:
                    rel = "%s %s %s (signed and unsigned)" % (rn, ur, bsym)
                else:
                    rel = "unsigned: %s %s %s, signed: %s %s %s" % (rn, ur, bsym, rn, sr, bsym)
            e.add("N=%d Z=%d C=%d V=%d  →  %s" % (n, z, c, v, rel), "effect")
            e.flags = (n, z, c, v)
        elif base == "cmn":
            r, n, z, c, v = add_with_carry(a, b, 0)
            e.add("flags ← %s + %s = %s + %s = %s" % (rn, bsym, hx(a), bval, hx(r)))
            e.add("N=%d Z=%d C=%d V=%d  →  %s" % (n, z, c, v, "%s == −%s" % (rn, bsym) if z
                                                       else "%s ≠ −%s" % (rn, bsym)), "effect")
            e.flags = (n, z, c, v)
        else:
            word = "AND" if base == "tst" else "XOR"
            r = (a & b) if base == "tst" else (a ^ b)
            e.add("flags ← %s %s %s = %s %s %s = %s" % (rn, word, bsym, hx(a), word, bval, hx(r)))
            meaning = ("none of those bits are set" if r == 0 else "some of those bits are set") \
                if base == "tst" else ("equal" if r == 0 else "different")
            e.flags = (r >> 31, int(r == 0), sc, self.V)
            e.add("N=%d Z=%d C=%d V=%d  →  %s" % (e.flags + (meaning,)), "effect")

    def x_movwt(self, e, base, s, ops, comment, types):
        rd = canon(ops[0])
        imm = int(parse_imm(ops[1])) & 0xFFFF
        if base == "movw":
            e.add("%s ← %s  (top half cleared)" % (rd, hx(imm)))
            self.write(e, rd, imm)
        else:
            old = self.rv(rd)
            r = (imm << 16) | (old & 0xFFFF)
            e.add("%s ← (%s << 16) | (%s AND 0xFFFF) = %s" % (rd, hx(imm), rd, hx(r)))
            self.write(e, rd, r)
        e.add("flags unchanged", "effect")

    def x_mul(self, e, base, s, ops, comment, types):
        R = [canon(o) for o in ops]
        if base in ("mul",):
            rd, rn, rm = (R + [R[0]])[:3] if len(R) == 2 else R[:3]
            a, b = self.rv(rn), self.rv(rm)
            r = (a * b) & M32
            e.add("%s ← %s × %s = %s × %s = %s  (low 32 bits)" % (rd, rn, rm, hx(a), hx(b), hx(r)))
            self.write(e, rd, r)
            if s:
                e.flags = (r >> 31, int(r == 0), self.C, self.V)
                e.add("flags: N=%d Z=%d (C, V unchanged)" % e.flags[:2], "effect")
            else:
                e.add("flags unchanged", "effect")
        elif base in ("mla", "mls"):
            rd, rn, rm, ra = R[:4]
            a, b, c = self.rv(rn), self.rv(rm), self.rv(ra)
            r = (c + a * b) & M32 if base == "mla" else (c - a * b) & M32
            op = "+" if base == "mla" else "−"
            e.add("%s ← %s %s %s × %s = %s %s %s × %s = %s" % (rd, ra, op, rn, rm, hx(c), op, hx(a), hx(b), hx(r)))
            self.write(e, rd, r)
            e.add("flags unchanged" if not s else "flags: N=%d Z=%d" % (r >> 31, int(r == 0)), "effect")
            if s:
                e.flags = (r >> 31, int(r == 0), self.C, self.V)
        elif base in ("umull", "smull", "umlal", "smlal", "umaal"):
            lo, hi, rn, rm = R[:4]
            a, b = self.rv(rn), self.rv(rm)
            signed = base[0] == "s"
            p = (sx(a) * sx(b)) if signed else (a * b)
            acc = (self.rv(hi) << 32) | self.rv(lo)
            if base in ("umlal", "smlal"):
                p = p + (sx(acc, 64) if signed else acc)
                what = "%s:%s + %s × %s" % (hi, lo, rn, rm)
            elif base == "umaal":
                p = a * b + self.rv(lo) + self.rv(hi)
                what = "%s × %s + %s + %s" % (rn, rm, lo, hi)
            else:
                what = "%s × %s" % (rn, rm)
            p &= 0xFFFFFFFFFFFFFFFF
            e.add("%s:%s ← %s (%s 64-bit) = %s × %s → 0x%016X" % (
                hi, lo, what, "signed" if signed else "unsigned", sd(a) if signed else hx(a),
                sd(b) if signed else hx(b), p))
            self.write(e, lo, p & M32)
            self.write(e, hi, p >> 32)
            e.add("%s = 0x%08X (low word), %s = 0x%08X (high word)" % (lo, p & M32, hi, p >> 32), "effect")
        else:  # sdiv / udiv
            rd, rn, rm = R[:3]
            a, b = self.rv(rn), self.rv(rm)
            if base == "sdiv":
                sa, sb = sx(a), sx(b)
                q = 0 if sb == 0 else int(abs(sa) // abs(sb)) * (1 if (sa < 0) == (sb < 0) else -1)
                r = q & M32
                e.add("%s ← %s ÷ %s = %s ÷ %s = %s  (signed, rounds toward zero)" % (
                    rd, rn, rm, sa, sb, sd(r)))
            else:
                r = 0 if b == 0 else a // b
                e.add("%s ← %s ÷ %s = %d ÷ %d = %d  (unsigned)" % (rd, rn, rm, a, b, r))
            self.write(e, rd, r)
            e.add("divide by zero gives 0!" if b == 0 else "flags unchanged; no remainder (use MLS)",
                  "skip" if b == 0 else "effect")

    def x_bits(self, e, base, s, ops, comment, types):
        R = ops
        rd = canon(R[0])

        def ror_of(rest):
            if rest and rest[0].lower().startswith("ror"):
                return int(parse_imm(rest[0].split(None, 1)[1]))
            return 0
        if base in ("clz", "rbit", "rev", "rev16", "revsh"):
            rm = canon(R[1])
            v = self.rv(rm)
            if base == "clz":
                r = 32 - v.bit_length()
                desc = "number of leading zero bits in %s (%s)" % (rm, hx(v))
            elif base == "rbit":
                r = int("{:032b}".format(v)[::-1], 2)
                desc = "%s with its 32 bits reversed (%s)" % (rm, hx(v))
            elif base == "rev":
                r = int.from_bytes(v.to_bytes(4, "little"), "big")
                desc = "bytes of %s reversed (%s)" % (rm, hx(v))
            elif base == "rev16":
                r = ((v & 0x00FF00FF) << 8 | (v >> 8) & 0x00FF00FF) & M32
                desc = "bytes swapped in each halfword of %s (%s)" % (rm, hx(v))
            else:
                r = sx(((v & 0xFF) << 8) | ((v >> 8) & 0xFF), 16) & M32
                desc = "low halfword of %s byte-swapped, sign-extended (%s)" % (rm, hx(v))
            e.add("%s ← %s = %s" % (rd, desc, hx(r)))
        elif base in ("sxtb", "sxth", "uxtb", "uxth", "sxtab", "sxtah", "uxtab", "uxtah"):
            acc = base[3] == "a"
            if acc:
                rn, rm, rest = canon(R[1]), canon(R[2]), R[3:]
            else:
                rn, rm, rest = None, canon(R[1]), R[2:]
            rot = ror_of(rest)
            v, _ = shift_c(self.rv(rm), "ror", rot, 0) if rot else (self.rv(rm), 0)
            bits = 8 if base.endswith("b") else 16
            ext = sx(v, bits) & M32 if base[0] == "s" else v & ((1 << bits) - 1)
            what = "%s(%s%s)" % ("sign-extend" if base[0] == "s" else "zero-extend",
                                 "byte" if bits == 8 else "halfword", " ROR %d" % rot if rot else "")
            src = "%s %s of %s" % (what.split("(")[0], what.split("(")[1].rstrip(")"), rm)
            if acc:
                r = (self.rv(rn) + ext) & M32
                e.add("%s ← %s + %s = %s + %s = %s" % (rd, rn, src, hx(self.rv(rn)), hx(ext), hx(r)))
            else:
                r = ext
                e.add("%s ← %s = %s" % (rd, src, hx(r)))
        elif base in ("ubfx", "sbfx"):
            rn = canon(R[1])
            lsb, w = int(parse_imm(R[2])), int(parse_imm(R[3]))
            f = (self.rv(rn) >> lsb) & ((1 << w) - 1)
            r = sx(f, w) & M32 if base == "sbfx" else f
            e.add("%s ← bits %d..%d of %s = (%s >> %d) AND 0x%X%s = %s" % (
                rd, lsb + w - 1, lsb, rn, hx(self.rv(rn)), lsb, (1 << w) - 1,
                ", sign-extended" if base == "sbfx" else "", hx(r)))
        elif base in ("bfi", "bfc"):
            if base == "bfi":
                rn, lsb, w = canon(R[1]), int(parse_imm(R[2])), int(parse_imm(R[3]))
                src = self.rv(rn) & ((1 << w) - 1)
            else:
                rn, lsb, w = None, int(parse_imm(R[1])), int(parse_imm(R[2]))
                src = 0
            mask = ((1 << w) - 1) << lsb
            r = (self.rv(rd) & ~mask & M32) | (src << lsb)
            e.add("%s[%d:%d] ← %s = %s  →  %s = %s" % (
                rd, lsb + w - 1, lsb, ("low %d bits of %s" % (w, rn)) if rn else "0", hx(src), rd, hx(r)))
        elif base in ("ssat", "usat"):
            n = int(parse_imm(R[1]))
            v, _, sym, val = self.op2(R[2:])
            sv = sx(v)
            if base == "ssat":
                lo, hi = -(1 << (n - 1)), (1 << (n - 1)) - 1
            else:
                lo, hi = 0, (1 << n) - 1
            r = min(max(sv, lo), hi)
            e.add("%s ← clamp(%s, %d..%d) = clamp(%d) = %d%s" % (rd, sym, lo, hi, sv, r,
                  "  (saturated: Q flag set)" if r != sv else ""))
            r &= M32
        elif base in ("qadd", "qsub", "qdadd", "qdsub"):
            rm, rn = canon(R[1]), canon(R[2])
            a, b = sx(self.rv(rm)), sx(self.rv(rn))
            clamp = lambda x: max(-(1 << 31), min((1 << 31) - 1, x))
            if base in ("qdadd", "qdsub"):
                b = clamp(2 * b)
            raw = a + b if base in ("qadd", "qdadd") else a - b
            r = clamp(raw)
            op = "+" if base in ("qadd", "qdadd") else "−"
            two = "2×" if base.startswith("qd") else ""
            e.add("%s ← sat(%s %s %s%s) = sat(%d %s %d) = %d%s" % (
                rd, rm, op, two, rn, a, op, b, r, "  (saturated: Q flag set)" if r != raw else ""))
            r &= M32
        else:
            from_ref = True
            return
        self.write(e, rd, r)
        e.add("flags unchanged", "effect")

    def addr_mode(self, ops, comment):
        """Returns (address, base_reg, new_base or None, symbolic text)."""
        first = ops[0]
        m = re.match(r"^\[([^\]]*)\](!?)$", first.strip())
        inner = split_ops(m.group(1))
        wb = m.group(2) == "!"
        base = canon(inner[0])
        bval = self.rv(base)
        lit = re.search(r"(?:0x)?([0-9a-fA-F]+)\s*<", comment) or re.search(r"\(?\s*(?:0x)?([0-9a-fA-F]+)", comment)

        def off_of(parts):
            if not parts:
                return 0, ""
            t = parts[0]
            imm = parse_imm(t)
            if imm is not None:
                return int(imm), (" + %d" % imm if imm >= 0 else " − %d" % -imm)
            neg = t.startswith("-")
            r = canon(t.lstrip("-+"))
            v = self.rv(r)
            sym = r
            if len(parts) > 1:
                typ, amt = parts[1].lower().split(None, 1) if parts[1].lower() != "rrx" else ("rrx", "#1")
                n = int(parse_imm(amt))
                v, _ = shift_c(v, typ, n, self.C)
                sym = "(%s %s %d)" % (r, {"lsl": "<<", "lsr": ">>", "asr": "ASR", "ror": "ROR", "rrx": "RRX"}[typ], n)
            return (-v if neg else v), (" − " if neg else " + ") + sym
        if len(ops) > 1:                       # post-indexed: [Rn], off
            off, osym = off_of(ops[1:])
            return bval, base, (bval + off) & M32, "[%s]" % base, osym
        off, osym = off_of(inner[1:])
        if base == "pc":
            pcv = ((self.addr + 4) & ~3) if self.thumb else (self.addr + 8)
            addr = (pcv + off) & M32
            if lit:
                try:
                    addr = int(lit.group(1), 16)
                except ValueError:
                    pass
            return addr, base, None, "[pc%s]" % osym, ""
        addr = (bval + off) & M32
        return addr, base, (addr if wb else None), "[%s%s]" % (base, osym), ""

    def x_ldst(self, e, base, s, ops, comment, types):
        if base in ("ldrd", "strd", "ldrexd"):
            rt = canon(ops[0])
            if is_reg(ops[1]):
                rt2, rest = canon(ops[1]), ops[2:]
            else:
                rt2, rest = CORE[CORE.index(rt) + 1], ops[1:]
            addr, breg, newb, sym, post = self.addr_mode(rest, comment)
            if base.startswith("ldr"):
                lo, hi = self.word(addr), self.word(addr + 4)
                e.add("%s ← mem32[%s], %s ← mem32[+4]  at %s: %s, %s" % (
                    rt, sym.strip("[]") if True else sym, rt2, hx(addr), "?" if lo is None else hx(lo),
                    "?" if hi is None else hx(hi)))
                if lo is not None:
                    self.write(e, rt, lo)
                    self.write(e, rt2, hi)
            else:
                e.add("mem32[%s] ← %s, mem32[+4] ← %s  at %s: %s, %s" % (
                    sym.strip("[]"), rt, rt2, hx(addr), hx(self.rv(rt)), hx(self.rv(rt2))))
                e.mem[addr] = (4, self.rv(rt))
                e.mem[addr + 4] = (4, self.rv(rt2))
            if self.align_fault(e, addr, 8 if base == "ldrexd" else 4, base.upper()):
                return
            self.wb_note(e, breg, newb, post)
            return
        rt = canon(ops[0])
        addr, breg, newb, sym, post = self.addr_mode(ops[1:], comment)
        n_acc = LOADS[base][0] if base in LOADS else STORES[base]
        if (base.startswith("ldrex") or self.strict()) and self.align_fault(e, addr, n_acc, base.upper()):
            return
        if base in LOADS:
            n, signed = LOADS[base]
            v = self.word(addr, n, signed)
            kind = {1: "mem8", 2: "mem16", 4: "mem32"}[n]
            ext = " (sign-extended)" if signed else (" (zero-extended)" if n < 4 else "")
            at = sym.strip("[]")
            e.add("%s ← %s[%s] = %s[%s] = %s%s" % (rt, kind, at, kind, hx(addr), "?" if v is None else hx(v), ext))
            if base.startswith("ldrex"):
                e.add("and mark %s for exclusive access (for the matching STREX)" % hx(addr), "effect")
            if base.endswith("t") and not base.startswith("ldrex"):
                e.add("access is checked with User-mode permissions", "effect")
            if v is None:
                e.add("address %s can't be read: probably unmapped, so expect a data abort" % hx(addr), "skip")
                e.writes, e.fault, e.next_pc = {}, True, None
            if v is not None:
                if rt == "pc":
                    e.taken = True
                    e.next_pc = v & ~1
                    e.add(self.pc_note(e, v), "effect")
                else:
                    self.write(e, rt, v)
        else:
            n = STORES[base]
            v = self.rv(rt) & ((1 << (8 * n)) - 1)
            kind = {1: "mem8", 2: "mem16", 4: "mem32"}[n]
            e.add("%s[%s] ← %s  →  %s[%s] = %s" % (kind, sym.strip("[]"), rt, kind, hx(addr), hx(v)))
            e.mem[addr] = (n, v)
        self.wb_note(e, breg, newb, post)

    def align_fault(self, e, addr, need, what):
        """LDM/STM/LDRD/LDREX... need natural alignment; others only when SCTLR.A = 1."""
        if addr % need == 0:
            return False
        e.lines = [l for l in e.lines if l[1] in ("note", "skip")]
        e.add("%s at %s, which is not %d-byte aligned" % (what, hx(addr), need))
        e.add("ALIGNMENT FAULT: the CPU will take a data abort (pc ← VBAR + 0x10 = %s)" % hx((self.r.get("VBAR") or 0) + 0x10), "skip")
        e.writes, e.mem, e.flags = {}, {}, None
        e.fault = True
        e.next_pc = None
        return True

    def strict(self):
        return bool((self.r.get("SCTLR") or 0) & 2)

    def wb_note(self, e, breg, newb, post):
        if newb is not None and breg != "pc":
            e.add("then %s ← %s (%s)" % (breg, hx(newb), "post-indexed" + post if post else "write-back"),
                  "effect")
            self.write(e, breg, newb)
        elif not e.lines or e.lines[-1][1] != "effect":
            e.add("flags unchanged", "effect")

    def x_strex(self, e, base, s, ops, comment, types):
        rd, rt = canon(ops[0]), canon(ops[1])
        rest = ops[2:]
        if base == "strexd":
            rt2, rest = canon(ops[2]) if is_reg(ops[2]) else CORE[CORE.index(rt) + 1], (ops[3:] if is_reg(ops[2]) else ops[2:])
        addr, breg, newb, sym, post = self.addr_mode(rest, comment)
        e.add("if %s is still exclusive: mem[%s] ← %s (= %s) and %s ← 0, else %s ← 1" % (
            hx(addr), sym.strip("[]"), rt, hx(self.rv(rt)), rd, rd))
        e.add("result depends on whether another core or CLREX touched the address since LDREX", "effect")

    def x_ldm(self, e, base, s, ops, comment, types):
        if base in ("push", "pop"):
            regs, breg, wb = reglist(ops[0]), "sp", True
            mode = "db" if base == "push" else "ia"
            load = base == "pop"
        else:
            breg = canon(ops[0].rstrip("!"))
            wb = ops[0].strip().endswith("!")
            regs = reglist(ops[1])
            mode = base[3:5] or "ia"
            load = base.startswith("ldm")
        user = ops[-1].strip().endswith("^")
        n = len(regs)
        b = self.rv(breg)
        start = {"ia": b, "ib": b + 4, "da": b - 4 * n + 4, "db": b - 4 * n}[mode] & M32
        if self.align_fault(e, start, 4, "%s of %d registers" % (base.upper(), n)):
            return
        newb = (b + 4 * n) if mode in ("ia", "ib") else (b - 4 * n)
        parts = []
        for i, reg in enumerate(regs):
            a = (start + 4 * i) & M32
            if load:
                v = self.word(a)
                parts.append("%s=%s" % (reg, "?" if v is None else hx(v)))
                if v is not None:
                    if reg == "pc":
                        e.taken = True
                    else:
                        self.write(e, reg, v)
            else:
                v = self.rv(reg)
                parts.append("[%s]=%s" % (hx(a), hx(v)))
                e.mem[a] = (4, v)
        if load:
            e.add("load %d word%s from %s..%s: %s" % (n, "s" if n > 1 else "", hx(start),
                  hx(start + 4 * n - 4), ", ".join(parts)))
        else:
            e.add("store %s to %s..%s: %s" % (", ".join(regs), hx(start), hx(start + 4 * n - 4), ", ".join(parts)))
        eff = []
        if wb:
            eff.append("%s ← %s %s %d = %s" % (breg, breg, "+" if mode in ("ia", "ib") else "−", 4 * n, hx(newb)))
            self.write(e, breg, newb)
        if load and "pc" in regs:
            v = self.word((start + 4 * (n - 1)) & M32)
            if v is not None:
                e.next_pc = v & ~1
            eff.append(("return/branch: " + self.pc_note(e, v)) if v is not None else "branch via loaded pc")
            if user:
                eff.append("CPSR ← SPSR (exception return)")
        elif user:
            eff.append("uses the User-mode registers (^)")
        e.add("; ".join(eff) if eff else "flags unchanged", "effect")

    def x_branch(self, e, base, s, ops, comment, types):
        nxt = (self.addr + self.size) & M32
        if base in ("b", "bl", "blx") and ops and not is_reg(ops[0]):
            tok = ops[0].split()[0]
            target = int(tok, 16)
            label = re.search(r"<([^>]+)>", ops[0])
            lab = " <%s>" % label.group(1) if label else ""
            e.next_pc = target & ~1
            if base == "b":
                e.add("pc ← %s%s" % (hx(target), lab))
            else:
                ret = nxt | (1 if self.thumb else 0)
                e.add("lr ← %s (return address), pc ← %s%s%s" % (
                    hx(ret), hx(target), lab, "  (switches ARM/Thumb)" if base == "blx" else ""))
                self.write(e, "lr", ret)
            e.taken = True
            if e.lines and e.lines[0][1] in ("note", "skip"):
                e.add("branch %s" % ("will be TAKEN" if self.cond_ok else "will NOT be taken"), "effect")
            else:
                e.add("unconditional branch", "effect")
        elif base in ("bx", "blx", "bxj"):
            rm = canon(ops[0])
            v = self.rv(rm)
            what = "return" if (rm == "lr" and base == "bx") else "jump"
            if base == "blx":
                ret = nxt | (1 if self.thumb else 0)
                e.add("lr ← %s, %s" % (hx(ret), self.pc_note(e, v)))
                self.write(e, "lr", ret)
            else:
                e.add("%s: %s  (from %s)" % (what, self.pc_note(e, v), rm))
            e.taken = True
            e.next_pc = v & ~1
            e.add("bit 0 of the address picks the state: 1 = Thumb, 0 = ARM", "effect")
        elif base in ("cbz", "cbnz"):
            rn = canon(ops[0])
            v = self.rv(rn)
            target = int(ops[1].split()[0], 16)
            take = (v == 0) if base == "cbz" else (v != 0)
            e.add("if %s %s 0 then pc ← %s   (%s = %s)" % (rn, "==" if base == "cbz" else "≠", hx(target), rn, hx(v)))
            e.taken = take
            e.next_pc = target if take else nxt
            e.add("branch %s; flags unchanged" % ("TAKEN" if take else "not taken, falls through"), "effect")
        elif base in ("tbb", "tbh"):
            m = re.match(r"\[([^\]]*)\]", ops[0])
            inner = split_ops(m.group(1))
            rn, rm = canon(inner[0]), canon(inner[1])
            idx = self.rv(rm)
            tbl = self.rv(rn)
            n = 1 if base == "tbb" else 2
            ent = self.word(tbl + idx * n, n)
            if ent is None:
                e.add("pc ← pc + 2 × table[%s]" % rm)
            else:
                target = (tbl if rn != "pc" else (self.addr + 4)) + 2 * ent
                e.add("pc ← pc + 2 × table[%s=%d] = %s + 2×%d = %s" % (
                    rm, idx, hx(self.addr + 4), ent, hx(target)))
            e.taken = True
            e.add("table branch (switch statement)", "effect")
        if e.taken and e.lines and e.lines[0][1] == "skip":
            e.taken = False

    def x_adr(self, e, base, s, ops, comment, types):
        rd = canon(ops[0])
        tok = ops[1].split()[0]
        try:
            v = int(tok, 16)
        except ValueError:
            v = 0
        e.add("%s ← address %s (computed from pc, position-independent)" % (rd, hx(v)))
        self.write(e, rd, v)
        e.add("flags unchanged", "effect")

    def x_psr(self, e, base, s, ops, comment, types):
        cpsr = self.r.get("cpsr") or 0
        if base == "mrs":
            rd, src = canon(ops[0]), ops[1].lower()
            if src in ("cpsr", "apsr"):
                e.add("%s ← %s = %s  (mode %s, I=%d F=%d, N=%d Z=%d C=%d V=%d)" % (
                    rd, src.upper(), hx(cpsr), _mode_name(cpsr), (cpsr >> 7) & 1, (cpsr >> 6) & 1,
                    self.N, self.Z, self.C, self.V))
                self.write(e, rd, cpsr)
            elif src == "spsr" and self.r.get("spsr") is not None:
                v = self.r["spsr"]
                e.add("%s ← SPSR_%s = %s  (mode %s, I=%d F=%d, T=%d: the state to return to)" % (
                    rd, _mode_name(cpsr).lower(), hx(v), _mode_name(v), (v >> 7) & 1, (v >> 6) & 1,
                    (v >> 5) & 1))
                self.write(e, rd, v)
            else:
                e.add("%s ← %s  (saved/banked register; its value isn't visible through GDB)" % (rd, ops[1]))
            e.add("flags unchanged", "effect")
        elif base == "msr":
            dst, src = ops[0], ops[1]
            imm = parse_imm(src)
            v = int(imm) if imm is not None else self.rv(src)
            fields = dst.split("_", 1)[1].lower() if "_" in dst else ""
            e.add("%s ← %s = %s" % (dst, canon(src) if imm is None else "", hx(v)) if imm is None
                  else "%s ← %s" % (dst, hx(v)))
            if dst.lower().startswith("cpsr") and "c" in fields:
                new_mode, old_mode = v & 0x1F, cpsr & 0x1F
                banked = ""
                if new_mode != old_mode:
                    e.mode_change = True
                    banked = "; sp and lr now show %s's own banked copies%s" % (
                        _mode_name(v), " (r8-r12 too)" if 0x11 in (new_mode, old_mode) else "")
                e.add("new mode %s, IRQ %s, FIQ %s%s" % (_mode_name(v), "masked" if v & 0x80 else "enabled",
                                                       "masked" if v & 0x40 else "enabled", banked), "effect")
            elif dst.lower().startswith(("cpsr", "apsr")) and ("f" in fields or "nzcv" in fields):
                e.add("flags ← N=%d Z=%d C=%d V=%d Q=%d" % ((v >> 31) & 1, (v >> 30) & 1, (v >> 29) & 1,
                                                               (v >> 28) & 1, (v >> 27) & 1), "effect")
            else:
                e.add("writes a status or banked register", "effect")
        else:
            flags = ops[0].lower() if ops and not ops[0].startswith("#") else ""
            mode = next((int(parse_imm(o)) for o in ops if o.startswith("#")), None)
            acts = []
            if base in ("cpsid", "cpsie"):
                names = {"a": "async aborts", "i": "IRQ", "f": "FIQ"}
                acts.append("%s %s" % ("mask (disable)" if base == "cpsid" else "unmask (enable)",
                                       ", ".join(names[c] for c in flags if c in names)))
            if mode is not None:
                acts.append("switch to %s mode (sp and lr become its banked copies)" % _mode_name(mode))
                e.mode_change = True
            e.add("; ".join(acts))
            e.add("privileged only: does nothing in User mode", "effect")

    def x_cp(self, e, base, s, ops, comment, types):
        nums = [o.strip().lower().lstrip("pc").strip("{}") for o in ops]
        cpn = int(re.sub(r"\D", "", ops[0]))
        if base in ("mrc", "mcr"):
            op1 = int(nums[1])
            rt = canon(ops[2])
            crn = int(re.sub(r"\D", "", ops[3]))
            crm = int(re.sub(r"\D", "", ops[4]))
            op2 = int(re.sub(r"\D", "", ops[5])) if len(ops) > 5 else 0
            name, purpose = self.cp15.get((op1, crn, crm, op2), ("", "")) if cpn == 15 else ("", "")
            if not name and cpn == 15:
                name, purpose = HYP_CP15.get((op1, crn, crm, op2), ("", ""))
            label = name or "p%d c%d,c%d,%d,%d" % (cpn, crn, crm, op1, op2)
            cur = self.r.get(name.split(" ")[0]) if name else None
            if base == "mrc":
                e.add("%s ← %s%s" % (rt, label, (" = %s" % hx(cur)) if cur is not None else ""))
                if cur is not None:
                    self.write(e, rt, cur)
            else:
                v = self.rv(rt)
                e.add("%s ← %s = %s" % (label, rt, hx(v)))
                if name.startswith("SCTLR") and cur is not None:
                    diffs = []
                    for bit, nm in ((0, "MMU"), (1, "align check"), (2, "D-cache"), (11, "branch pred"),
                                    (12, "I-cache"), (13, "high vectors")):
                        if (cur ^ v) >> bit & 1:
                            diffs.append("%s %s" % (nm, "ON" if v >> bit & 1 else "off"))
                    if diffs:
                        e.add("changes: " + ", ".join(diffs), "effect")
            if purpose:
                e.add(purpose, "effect")
        else:
            op1 = int(nums[1])
            rt, rt2 = canon(ops[2]), canon(ops[3])
            crm = int(re.sub(r"\D", "", ops[4]))
            names = {(0, 2): "TTBR0 (64-bit)", (1, 2): "TTBR1 (64-bit)", (0, 14): "CNTPCT (physical count)",
                     (1, 14): "CNTVCT (virtual count)", (2, 14): "CNTP_CVAL (physical compare)",
                     (3, 14): "CNTV_CVAL (virtual compare)", (0, 7): "PAR (64-bit)", (4, 2): "HTTBR",
                     (6, 2): "VTTBR"}
            name = names.get((op1, crm), "p%d op1=%d c%d" % (cpn, op1, crm))
            if base == "mrrc":
                e.add("%s:%s ← %s  (%s = low word, %s = high word)" % (rt2, rt, name, rt, rt2))
            else:
                e.add("%s ← %s:%s = 0x%08X%08X" % (name, rt2, rt, self.rv(rt2), self.rv(rt)))
            e.add("64-bit coprocessor transfer", "effect")

    def x_exc(self, e, base, s, ops, comment, types):
        vbar = self.r.get("VBAR") or 0
        nxt = self.addr + self.size
        if base in ("svc", "swi"):
            e.add("exception: SVC mode, lr_svc ← %s, SPSR_svc ← CPSR, pc ← VBAR + 0x08 = %s" % (hx(nxt), hx(vbar + 8)))
            e.add("the handler reads the number %s from the instruction" % (ops[0] if ops else ""), "effect")
        elif base == "udf":
            e.add("exception: Undefined mode, lr_und ← %s, pc ← VBAR + 0x04 = %s" % (hx(nxt), hx(vbar + 4)))
            e.add("always undefined: used to trap impossible paths", "effect")
        elif base == "bkpt":
            e.add("breakpoint: halts into the debugger, or a prefetch abort (pc ← VBAR + 0x0C = %s)" % hx(vbar + 12))
            e.add("always unconditional", "effect")
        elif base == "smc":
            e.add("secure monitor call: enter Monitor mode through MVBAR + 0x08")
            e.add("privileged only", "effect")
        elif base == "hvc":
            cur = (self.r.get("cpsr") or 0) & 0x1F
            if cur == 0x1A:
                e.add("hypervisor call from Hyp mode: pc \u2190 HVBAR + 0x08, ELR_hyp \u2190 %s" % hx(nxt))
            else:
                e.add("trap to Hyp mode: pc \u2190 HVBAR + 0x14 (Hyp trap), ELR_hyp \u2190 %s, "
                      "SPSR_hyp \u2190 CPSR, HSR \u2190 EC 0x12 + #imm" % hx(nxt))
            e.add("needs the Virtualization Extensions (QEMU: -M virt,virtualization=on); "
                  "with the Security Extensions, also SCR.HCE = 1", "effect")
        elif base == "eret":
            if ((self.r.get("cpsr") or 0) & 0x1F) == 0x1A:
                e.add("return from Hyp mode: pc \u2190 ELR_hyp, CPSR \u2190 SPSR_hyp")
                e.add("the mode in SPSR_hyp's low 5 bits is where execution continues "
                      "(GDB can't show ELR_hyp/SPSR_hyp: print them with MRS)", "effect")
            else:
                e.add("return from exception: pc \u2190 lr, CPSR \u2190 SPSR_%s"
                      % _mode_name(self.r.get("cpsr") or 0).lower())
                e.add("same as SUBS pc, lr, #0: restores the interrupted mode and state", "effect")
        elif base.startswith("rfe"):
            e.add("pc ← mem32[%s], CPSR ← mem32[%s + 4]  (return from exception)" % ((canon(ops[0].rstrip("!")),) * 2))
            e.add("partner of SRS", "effect")
        elif base.startswith("srs"):
            mode = int(parse_imm(ops[-1]))
            e.add("push lr and SPSR of the current mode onto the %s-mode stack" % _mode_name(mode))
            e.add("used to handle interrupts on another mode's stack", "effect")

    def x_dsp(self, e, base, s, ops, comment, types):
        R = [canon(o) for o in ops]
        if base in ("usad8", "usada8"):
            a, b = self.rv(R[1]), self.rv(R[2])
            diffs = [abs(((a >> (8 * i)) & 0xFF) - ((b >> (8 * i)) & 0xFF)) for i in range(4)]
            tot = sum(diffs) + (self.rv(R[3]) if base == "usada8" else 0)
            e.add("%s ← %s%s = %s" % (R[0], " + ".join(str(d) for d in diffs),
                                           (" + %s" % R[3]) if base == "usada8" else "", hx(tot)))
            self.write(e, R[0], tot)
            e.add("sum of absolute byte differences", "effect")
            return
        h = lambda v, top: sx((v >> 16) if top else v, 16)
        if re.match(r"^smul[bt][bt]$", base):
            a, b = h(self.rv(R[1]), base[4] == "t"), h(self.rv(R[2]), base[5] == "t")
            r = (a * b) & M32
            e.add("%s ← %s.%s × %s.%s = %d × %d = %d" % (R[0], R[1], base[4].upper(), R[2], base[5].upper(), a, b, sx(r)))
            self.write(e, R[0], r)
            e.add("16×16 signed multiply; flags unchanged", "effect")
            return
        if re.match(r"^smla[bt][bt]$", base):
            a, b = h(self.rv(R[1]), base[4] == "t"), h(self.rv(R[2]), base[5] == "t")
            r = (sx(self.rv(R[3])) + a * b) & M32
            e.add("%s ← %s + %s.%s × %s.%s = %d + %d × %d = %d" % (
                R[0], R[3], R[1], base[4].upper(), R[2], base[5].upper(), sx(self.rv(R[3])), a, b, sx(r)))
            self.write(e, R[0], r)
            e.add("sets Q if the add overflows", "effect")
            return
        if base in ("smmul", "smmulr"):
            p = sx(self.rv(R[1])) * sx(self.rv(R[2])) + (0x80000000 if base.endswith("r") else 0)
            r = (p >> 32) & M32
            e.add("%s ← top 32 bits of %s × %s = %s" % (R[0], R[1], R[2], hx(r)))
            self.write(e, R[0], r)
            e.add("Q31 fixed-point multiply%s" % (", rounded" if base.endswith("r") else ""), "effect")
            return
        if base in PARALLEL:
            return self.x_parallel(e, base, R)
        if re.match(r"^smulw[bt]$", base) or re.match(r"^smlaw[bt]$", base):
            top = base[-1] == "t"
            a, b = sx(self.rv(R[1])), h(self.rv(R[2]), top)
            p = (a * b) >> 16
            if base.startswith("smlaw"):
                acc = sx(self.rv(R[3]))
                r = (acc + p) & M32
                e.add("%s ← %s + (%s × %s.%s) >> 16 = %d + (%d × %d) >> 16 = %d" % (
                    R[0], R[3], R[1], R[2], "T" if top else "B", acc, a, b, sx(r)))
            else:
                r = p & M32
                e.add("%s ← (%s × %s.%s) >> 16 = (%d × %d) >> 16 = %d" % (
                    R[0], R[1], R[2], "T" if top else "B", a, b, sx(r)))
            self.write(e, R[0], r)
            e.add("32×16 fixed-point multiply%s" % ("; sets Q on overflow" if base.startswith("smlaw") else ""), "effect")
            return
        if re.match(r"^smlal[bt][bt]$", base):
            a, b = h(self.rv(R[2]), base[5] == "t"), h(self.rv(R[3]), base[6] == "t")
            acc = sx((self.rv(R[1]) << 32) | self.rv(R[0]), 64)
            r = (acc + a * b) & 0xFFFFFFFFFFFFFFFF
            e.add("%s:%s ← %s:%s + %s.%s × %s.%s = %d + %d × %d = %d" % (
                R[1], R[0], R[1], R[0], R[2], base[5].upper(), R[3], base[6].upper(), acc, a, b, sx(r, 64)))
            self.write(e, R[0], r & M32)
            self.write(e, R[1], r >> 32)
            e.add("64-bit accumulate; flags unchanged", "effect")
            return
        m = re.match(r"^(smuad|smusd|smlad|smlsd|smlald|smlsld)(x?)$", base)
        if m:
            kind, x = m.group(1), m.group(2) == "x"
            short = kind in ("smuad", "smusd", "smlad", "smlsd")
            n = self.rv(R[1] if short else R[2])
            mm = self.rv(R[2] if short else R[3])
            if x:
                mm = ((mm << 16) | (mm >> 16)) & M32
            p1, p2 = h(n, False) * h(mm, False), h(n, True) * h(mm, True)
            sub = kind in ("smusd", "smlsd", "smlsld")
            prod = p1 - p2 if sub else p1 + p2
            op = "−" if sub else "+"
            xs = " (Rm halves swapped)" if x else ""
            if kind in ("smuad", "smusd"):
                r = prod & M32
                e.add("%s ← lo×lo %s hi×hi = %d %s %d = %d%s" % (R[0], op, p1, op, p2, sx(r), xs))
                self.write(e, R[0], r)
            elif kind in ("smlad", "smlsd"):
                acc = sx(self.rv(R[3]))
                r = (acc + prod) & M32
                e.add("%s ← %s + lo×lo %s hi×hi = %d + %d %s %d = %d%s" % (R[0], R[3], op, acc, p1, op, p2, sx(r), xs))
                self.write(e, R[0], r)
            else:
                acc = sx((self.rv(R[1]) << 32) | self.rv(R[0]), 64)
                r = (acc + prod) & 0xFFFFFFFFFFFFFFFF
                e.add("%s:%s += lo×lo %s hi×hi = %d + (%d %s %d) = %d%s" % (R[1], R[0], op, acc, p1, op, p2, sx(r, 64), xs))
                self.write(e, R[0], r & M32)
                self.write(e, R[1], r >> 32)
            e.add("two 16×16 multiplies at once; flags unchanged except Q", "effect")
            return
        if base in ("smmla", "smmlar", "smmls", "smmlsr"):
            a, b, acc = sx(self.rv(R[1])), sx(self.rv(R[2])), sx(self.rv(R[3]))
            rnd = 0x80000000 if base.endswith("r") else 0
            full = (acc << 32) + a * b + rnd if base.startswith("smmla") else (acc << 32) - a * b + rnd
            r = (full >> 32) & M32
            op = "+" if base.startswith("smmla") else "−"
            e.add("%s ← top32(%s·2^32 %s %s × %s) = %s" % (R[0], R[3], op, R[1], R[2], hx(r)))
            self.write(e, R[0], r)
            e.add("Q31 fixed-point multiply-accumulate%s" % (", rounded" if rnd else ""), "effect")
            return
        if base == "sel":
            e.add("%s ← each byte from %s where GE[i]=1, else from %s" % (R[0], R[1], R[2]))
            e.add("GE flags were set by an earlier parallel add/subtract", "effect")
            return
        e.add("%s: see the reference line" % base.upper(), "note")

    def x_parallel(self, e, base, R):
        for p in ("uq", "uh", "sh", "q", "s", "u"):
            if base.startswith(p):
                pre, op = p, base[len(p):]
                break
        w = 8 if op.endswith("8") else 16
        lanes = 32 // w
        a, b = self.rv(R[1]), self.rv(R[2])
        mask = (1 << w) - 1
        signed = pre in ("s", "q", "sh")

        def lane(v, i):
            x = (v >> (w * i)) & mask
            return sx(x, w) if signed else x
        res = []
        for i in range(lanes):
            x = lane(a, i)
            if op in ("asx", "sax"):
                y = lane(b, 1 - i)
                plus = (i == 1) if op == "asx" else (i == 0)
            else:
                y = lane(b, i)
                plus = op.startswith("add")
            v = x + y if plus else x - y
            if pre in ("sh", "uh"):
                v >>= 1
            elif pre == "q":
                v = max(-(1 << (w - 1)), min((1 << (w - 1)) - 1, v))
            elif pre == "uq":
                v = max(0, min(mask, v))
            res.append(v & mask)
        r = 0
        for i, v in enumerate(res):
            r |= v << (w * i)
        shown = ", ".join(str(sx(v, w) if signed else v) for v in reversed(res))
        e.add("%s ← [%s] (one value per %d-bit lane) = %s" % (R[0], shown, w, hx(r)))
        self.write(e, R[0], r)
        desc = {"s": "signed, wraps, sets GE", "u": "unsigned, wraps, sets GE", "q": "signed saturating",
                "uq": "unsigned saturating", "sh": "signed halving", "uh": "unsigned halving"}[pre]
        e.add("%s on %d lanes (%s); lanes shown high to low" % (op.upper(), lanes, desc), "effect")

    def x_pack16(self, e, base, s, ops, comment, types):
        rd = canon(ops[0])
        if base in ("ssat16", "usat16"):
            n = int(parse_imm(ops[1]))
            v = self.rv(ops[2])
            lo, hi = ((-(1 << (n - 1)), (1 << (n - 1)) - 1) if base == "ssat16" else (0, (1 << n) - 1))
            halves = [sx((v >> (16 * i)) & 0xFFFF, 16) for i in range(2)]
            cl = [min(max(x, lo), hi) for x in halves]
            r = (cl[0] & 0xFFFF) | ((cl[1] & 0xFFFF) << 16)
            e.add("%s ← clamp each halfword of %s to %d..%d: [%d, %d] → [%d, %d] = %s" % (
                rd, canon(ops[2]), lo, hi, halves[1], halves[0], cl[1], cl[0], hx(r)))
        elif base in ("pkhbt", "pkhtb"):
            rn, rm = canon(ops[1]), canon(ops[2])
            sh = ops[3].lower().split() if len(ops) > 3 else []
            n = int(parse_imm(sh[1])) if sh else 0
            if base == "pkhbt":
                v, _ = shift_c(self.rv(rm), "lsl", n, 0)
                r = (self.rv(rn) & 0xFFFF) | (v & 0xFFFF0000)
                e.add("%s ← top half of (%s << %d) : bottom half of %s = %s" % (rd, rm, n, rn, hx(r)))
            else:
                v, _ = shift_c(self.rv(rm), "asr", n, 0) if n else (self.rv(rm), 0)
                r = (self.rv(rn) & 0xFFFF0000) | (v & 0xFFFF)
                e.add("%s ← top half of %s : bottom half of (%s ASR %d) = %s" % (rd, rn, rm, n, hx(r)))
        else:
            acc = base[3] == "a"
            rn = canon(ops[1]) if acc else None
            rm = canon(ops[2] if acc else ops[1])
            rest = ops[3:] if acc else ops[2:]
            rot = int(parse_imm(rest[0].split(None, 1)[1])) if rest else 0
            v, _ = shift_c(self.rv(rm), "ror", rot, 0) if rot else (self.rv(rm), 0)
            b0, b2 = v & 0xFF, (v >> 16) & 0xFF
            if base[0] == "s":
                b0, b2 = sx(b0, 8) & 0xFFFF, sx(b2, 8) & 0xFFFF
            if acc:
                n = self.rv(rn)
                lo = ((n & 0xFFFF) + b0) & 0xFFFF
                hi = ((n >> 16) + b2) & 0xFFFF
            else:
                lo, hi = b0, b2
            r = lo | (hi << 16)
            e.add("%s ← bytes 0 and 2 of %s%s, %s-extended to halfwords%s = %s" % (
                rd, rm, " ROR %d" % rot if rot else "", "sign" if base[0] == "s" else "zero",
                (" and added to %s's halfwords" % rn) if acc else "", hx(r)))
        self.write(e, rd, r)
        e.add("flags unchanged", "effect")

    def x_hint(self, e, base, s, ops, comment, types):
        arg = ops[0].lower() if ops else ""
        scope = {"sy": "full system", "st": "full system, stores only", "ish": "all cores (inner shareable)",
                 "ishst": "all cores, stores only", "nsh": "this core", "nshst": "this core, stores only",
                 "osh": "outer shareable (incl. DMA masters)", "oshst": "outer shareable, stores only"}
        if base in ("pld", "pldw", "pli"):
            where = self._mem_addr_text(ops)
        else:
            where = ""
        text = {
            "nop": ("no operation", "does nothing (not a reliable delay)"),
            "yield": ("hint: this is a spin-wait loop", "a NOP on the Cortex-A15"),
            "wfe": ("sleep until an event (SEV, an interrupt, or the exclusive monitor being cleared)", "low-power wait"),
            "wfi": ("sleep until an interrupt arrives", "wakes even if IRQs are masked. Stepping it waits for an interrupt: press F6 to stop"),
            "sev": ("send an event to all cores", "wakes cores sleeping in WFE"),
            "dbg": ("debug hint", "a NOP on the Cortex-A15"),
            "pld": ("preload the data cache line at %s" % where, "hint only: never faults"),
            "pldw": ("preload the cache line at %s, ready for writing" % where, "hint only: never faults"),
            "pli": ("preload instructions at %s" % where, "hint only: never faults"),
            "setend": ("data accesses become %s-endian" % ("big" if arg == "be" else "little"), "sets CPSR.E"),
            "clrex": ("clear this core's exclusive-access claim", "the next STREX will fail"),
            "dmb": ("data memory barrier (%s)" % scope.get(arg, arg or "full system"),
                    "memory accesses before it are observed before any after it"),
            "dsb": ("data synchronization barrier (%s)" % scope.get(arg, arg or "full system"),
                    "waits until all earlier memory accesses and cache/TLB maintenance have completed"),
            "isb": ("instruction synchronization barrier",
                    "flushes the pipeline so later instructions see new system-register settings"),
            "ldc": ("load a coprocessor register from memory", "on the A15 only CP14 debug transfers use this"),
            "stc": ("store a coprocessor register to memory", "on the A15 only CP14 debug transfers use this"),
            "cdp": ("coprocessor data operation", "UNDEFINED on the A15"),
        }[base]
        e.add(text[0])
        e.add(text[1], "effect")

    def _mem_addr_text(self, ops):
        try:
            return hx(self.addr_mode(ops, "")[0])
        except Exception:
            return "the given address"

    def x_vldm(self, e, base, s, ops, comment, types):
        if base in ("vpush", "vpop"):
            breg, wb, lst = "sp", True, ops[0]
            mode = "db" if base == "vpush" else "ia"
            load = base == "vpop"
        else:
            breg = canon(ops[0].rstrip("!"))
            wb = ops[0].strip().endswith("!")
            lst = ops[1]
            mode = "db" if base.endswith("db") else "ia"
            load = base.startswith("vld")
        regs = []
        for part in lst.strip("{} ").split(","):
            part = part.strip()
            if "-" in part:
                a, b = part.split("-")
                regs += ["%s%d" % (a[0], i) for i in range(int(a[1:]), int(b.strip()[1:]) + 1)]
            elif part:
                regs.append(part)
        size = 8 if regs and regs[0][0] == "d" else 4
        total = size * len(regs)
        b = self.rv(breg)
        start = b if mode == "ia" else (b - total) & M32
        e.add("%s %d register%s (%s..%s) %s %s..%s" % ("load" if load else "store", len(regs),
              "s" if len(regs) > 1 else "", regs[0], regs[-1], "from" if load else "to", hx(start),
              hx(start + total - 1)))
        if wb:
            nb = ((b + total) if mode == "ia" else (b - total)) & M32
            self.write(e, breg, nb)
            e.add("%s ← %s %s %d = %s" % (breg, breg, "+" if mode == "ia" else "−", total, hx(nb)), "effect")
        else:
            e.add("base register unchanged", "effect")

    # ---------------------------------------------------------- floating point / NEON
    def vreg(self, t):
        t = t.strip().lower()
        m = re.match(r"^([sdq])(\d+)$", t)
        return (m.group(1), int(m.group(2))) if m else (None, None)

    def vval(self, t):
        k, n = self.vreg(t)
        if k == "s":
            b = self.sval(n)
            return f32(b), b
        if k == "d":
            b = self.r.get("d%d" % n) or 0
            return f64(b), b
        return None, None

    def x_vfp(self, e, base, s, ops, comment, types):
        regs = [self.vreg(o)[0] for o in ops]
        vfp_only = ("vldr", "vstr", "vmrs", "vmsr", "vpush", "vpop", "vldm", "vldmia", "vldmdb", "vstm",
                    "vstmia", "vstmdb", "vcmp", "vcmpe", "vsqrt", "vdiv", "vnmul", "vnmla", "vnmls",
                    "vfnma", "vfnms", "vcvtr", "vcvtb", "vcvtt")
        if base in vfp_only:
            neon = False
        elif "q" in regs:
            neon = True
        elif "s" in regs or "f64" in types:
            neon = False
        elif base == "vmov" and not types:
            neon = False
        else:
            neon = "d" in regs
        e.neon = neon
        if neon or base in ("vld1", "vld2", "vld3", "vld4", "vst1", "vst2", "vst3", "vst4"):
            return self.x_neon(e, base, ops, types)
        dt = types[-1] if types else ""
        ar = {"vadd": ("+", lambda a, b: a + b), "vsub": ("−", lambda a, b: a - b),
              "vmul": ("×", lambda a, b: a * b), "vdiv": ("÷", lambda a, b: a / b if b else float("inf") * (1 if a >= 0 else -1))}
        if base in ar and len(ops) == 3:
            op, fn = ar[base]
            a, _ = self.vval(ops[1])
            b, _ = self.vval(ops[2])
            try:
                r = fn(a, b)
            except Exception:
                r = float("nan")
            e.add("%s ← %s %s %s = %s %s %s = %s" % (ops[0], ops[1], op, ops[2], fnum(a), op, fnum(b), fnum(r)))
            e.add("%s floating point; FPSCR flags unchanged" % ("double" if dt == "f64" else "single"), "effect")
            return self.vwrite(e, ops[0], r)
        fused = {"vmla": ("d + n×m", lambda d, n, m: d + n * m), "vmls": ("d − n×m", lambda d, n, m: d - n * m),
                 "vnmla": ("−d − n×m", lambda d, n, m: -d - n * m), "vnmls": ("−d + n×m", lambda d, n, m: -d + n * m),
                 "vfma": ("d + n×m (fused)", lambda d, n, m: FMA(n, m, d)), "vfms": ("d − n×m (fused)", lambda d, n, m: FMA(-n, m, d)),
                 "vfnma": ("−d − n×m (fused)", lambda d, n, m: FMA(-n, m, -d)),
                 "vfnms": ("−d + n×m (fused)", lambda d, n, m: FMA(n, m, -d)),
                 "vnmul": ("−(n×m)", lambda d, n, m: -(n * m))}
        if base in fused and len(ops) == 3:
            form, fn = fused[base]
            d, _ = self.vval(ops[0])
            n, _ = self.vval(ops[1])
            m, _ = self.vval(ops[2])
            if base in ("vmla", "vmls", "vnmla", "vnmls", "vnmul") and dt == "f32":
                p = f32(to_f32_bits(n * m))          # the product is rounded to single first
                r = {"vmla": d + p, "vmls": d - p, "vnmla": -d - p, "vnmls": -d + p, "vnmul": -p}[base]
            else:
                r = fn(d, n, m)
            e.add("%s ← %s with d=%s, n=%s, m=%s → %s" % (ops[0], form, fnum(d), fnum(n), fnum(m), fnum(r)))
            e.add("multiply-accumulate", "effect")
            return self.vwrite(e, ops[0], r)
        un = {"vabs": ("abs", abs), "vneg": ("−", lambda x: -x), "vsqrt": ("√", lambda x: x ** 0.5 if x >= 0 else float("nan"))}
        if base in un and len(ops) == 2:
            name, fn = un[base]
            a, _ = self.vval(ops[1])
            r = fn(a)
            e.add("%s ← %s(%s) = %s(%s) = %s" % (ops[0], name, ops[1], name, fnum(a), fnum(r)))
            e.add("FPSCR flags unchanged", "effect")
            return self.vwrite(e, ops[0], r)
        if base in ("vcmp", "vcmpe"):
            a, _ = self.vval(ops[0])
            b = 0.0 if ops[1].startswith("#") else self.vval(ops[1])[0]
            if a != a or b != b:
                rel, fl = "unordered (NaN)", "N=0 Z=0 C=1 V=1"
            elif a == b:
                rel, fl = "equal", "N=0 Z=1 C=1 V=0"
            elif a < b:
                rel, fl = "less than", "N=1 Z=0 C=0 V=0"
            else:
                rel, fl = "greater than", "N=0 Z=0 C=1 V=0"
            e.add("compare %s (%s) with %s (%s): %s" % (ops[0], fnum(a), ops[1].lstrip("#"), fnum(b), rel))
            e.add("FPSCR flags ← %s (copy to CPU flags with vmrs APSR_nzcv, fpscr)" % fl, "effect")
            return
        if base in ("vcvt", "vcvtr", "vcvtb", "vcvtt") and len(types) >= 2:
            to, frm = types[0], types[1]
            v, raw = self.vval(ops[1])
            if frm in ("s32", "u32"):
                iv = sx(raw & M32) if frm == "s32" else raw & M32
                if len(ops) > 2:
                    fb = int(parse_imm(ops[2]))
                    r = iv / (1 << fb)
                    e.add("%s ← %s / 2^%d = %d / %d = %s  (fixed point to float)" % (ops[0], ops[1], fb, iv, 1 << fb, fnum(r)))
                else:
                    r = float(iv)
                    e.add("%s ← (float) %s = %s" % (ops[0], ops[1], fnum(r)))
                e.add("int bits read from %s" % ops[1], "effect")
                return self.vwrite(e, ops[0], r, to)
            if to in ("s32", "u32") and frm in ("f32", "f64"):
                if len(ops) > 2:
                    fb = int(parse_imm(ops[2]))
                    x = v * (1 << fb)
                    note = " × 2^%d" % fb
                else:
                    x, note = v, ""
                lo, hi = (-(1 << 31), (1 << 31) - 1) if to == "s32" else (0, M32)
                if x != x:
                    iv = 0
                elif base == "vcvtr":
                    iv = int(round(x))
                else:
                    iv = int(x)
                iv = max(lo, min(hi, iv))
                e.add("%s ← (%s) %s%s = %s%s → %d" % (ops[0], to, ops[1], note, fnum(v), note,
                      iv) + ("  (rounds toward zero)" if base == "vcvt" else "  (FPSCR rounding)"))
                e.add("the integer stays in %s as raw bits; move it out with vmov" % ops[0], "effect")
                k, n = self.vreg(ops[0])
                if k == "s":
                    self.swrite(e, n, iv & M32)
                return
            if to in ("f64", "f32") and frm in ("f32", "f64"):
                e.add("%s ← %s converted %s → %s = %s" % (ops[0], ops[1], frm, to, fnum(v)))
                e.add("precision conversion", "effect")
                return self.vwrite(e, ops[0], v, to)
            e.add("%s ← %s converted %s → %s" % (ops[0], ops[1], frm, to))
            e.add("half-precision or fixed-point conversion", "effect")
            return
        if base == "vmov":
            return self.x_vmov(e, ops, types, comment)
        if base in ("vldr", "vstr"):
            k, n = self.vreg(ops[0])
            addr, breg, newb, sym, post = self.addr_mode(ops[1:], comment)
            size = 4 if k == "s" else 8
            if base == "vldr":
                b = self.read(addr, size)
                if b is not None:
                    raw = int.from_bytes(b, "little")
                    val = f32(raw) if size == 4 else f64(raw)
                    e.add("%s ← mem%d[%s] = mem%d[%s] = %s (%s)" % (ops[0], size * 8, sym.strip("[]"), size * 8, hx(addr), fnum(val), hx(raw, 64)))
                    if k == "s":
                        self.swrite(e, n, raw)
                    else:
                        self.write64(e, n, raw)
                else:
                    e.add("%s ← mem%d[%s]" % (ops[0], size * 8, hx(addr)))
            else:
                val, raw = self.vval(ops[0])
                e.add("mem%d[%s] ← %s  →  [%s] = %s" % (size * 8, sym.strip("[]"), ops[0], hx(addr), fnum(val)))
            e.add("FP load/store", "effect")
            return
        if base in ("vmrs", "vmsr"):
            if base == "vmrs" and ops[0].lower() == "apsr_nzcv":
                e.add("CPU flags ← FPSCR flags (result of the last VCMP)")
                e.add("now a normal conditional branch can test the FP compare", "effect")
            else:
                e.add("%s ← %s" % (ops[0], ops[1]))
                e.add("FP system register transfer", "effect")
            return
        e.add("%s: see the reference line" % base.upper(), "note")

    def x_vmov(self, e, ops, types, comment=""):
        k = [self.vreg(o)[0] for o in ops]
        if len(ops) == 2 and k[0] in ("s", "d") and ops[1].startswith("#"):
            v = parse_imm(ops[1])
            fm = re.findall(r"(-?\d+\.\d*(?:e[-+]?\d+)?)", comment)
            if fm:
                v = float(fm[-1])
            e.add("%s ← %s" % (ops[0], fnum(float(v))))
            e.add("FP immediate", "effect")
            return self.vwrite(e, ops[0], float(v))
        if len(ops) == 2 and k[0] in ("s", "d") and k[1] == k[0]:
            v, raw = self.vval(ops[1])
            e.add("%s ← %s = %s" % (ops[0], ops[1], fnum(v)))
            e.add("register copy", "effect")
            return self.vwrite(e, ops[0], v)
        if len(ops) == 2 and is_reg(ops[0]) and k[1] == "s":
            v, raw = self.vval(ops[1])
            e.add("%s ← raw bits of %s = %s  (as float: %s)" % (canon(ops[0]), ops[1], hx(raw), fnum(v)))
            self.write(e, ops[0], raw)
            e.add("no conversion: the 32 bits are copied", "effect")
            return
        if len(ops) == 2 and k[0] == "s" and is_reg(ops[1]):
            raw = self.rv(ops[1])
            e.add("%s ← raw bits of %s = %s  (as float: %s)" % (ops[0], canon(ops[1]), hx(raw), fnum(f32(raw))))
            self.swrite(e, self.vreg(ops[0])[1], raw)
            e.add("no conversion: the 32 bits are copied", "effect")
            return
        if len(ops) == 3 and is_reg(ops[0]) and is_reg(ops[1]) and k[2] == "d":
            v, raw = self.vval(ops[2])
            e.add("%s ← low word, %s ← high word of %s = 0x%016X (%s)" % (canon(ops[0]), canon(ops[1]), ops[2], raw, fnum(v)))
            self.write(e, ops[0], raw & M32)
            self.write(e, ops[1], raw >> 32)
            e.add("no conversion", "effect")
            return
        if len(ops) == 3 and k[0] == "d" and is_reg(ops[1]) and is_reg(ops[2]):
            raw = (self.rv(ops[2]) << 32) | self.rv(ops[1])
            e.add("%s ← %s:%s = 0x%016X (%s)" % (ops[0], canon(ops[2]), canon(ops[1]), raw, fnum(f64(raw))))
            self.write64(e, self.vreg(ops[0])[1], raw)
            e.add("no conversion", "effect")
            return
        e.add("vmov %s" % ", ".join(ops))
        e.add("data move between core and NEON/FP registers or lanes", "effect")

    def vwrite(self, e, dst, val, dt=None):
        k, n = self.vreg(dst)
        if k == "s":
            self.swrite(e, n, to_f32_bits(val))
        elif k == "d":
            self.write64(e, n, to_f64_bits(val))

    def swrite(self, e, n, bits):
        e.writes["s%d" % n] = bits & M32

    def write64(self, e, n, bits):
        e.writes["d%d" % n] = bits & 0xFFFFFFFFFFFFFFFF

    def x_neon(self, e, base, ops, types):
        dt = types[0] if types else ""
        bits = int(re.sub(r"\D", "", dt) or 32) if dt else 32
        width = 128 if any(self.vreg(o)[0] == "q" for o in ops[:1]) else 64
        lanes = max(1, width // bits)
        op = {"vadd": "+", "vsub": "−", "vmul": "×", "vand": "AND", "vorr": "OR", "veor": "XOR",
              "vbic": "AND NOT", "vorn": "OR NOT", "vmax": "max", "vmin": "min", "vqadd": "+ (saturating)",
              "vqsub": "− (saturating)", "vhadd": "+ then halve", "vrhadd": "+ then halve, rounded",
              "vabd": "absolute difference", "vceq": "==", "vcge": "≥", "vcgt": ">", "vtst": "AND ≠ 0"}
        if ops and base in ("vld1", "vld2", "vld3", "vld4", "vst1", "vst2", "vst3", "vst4"):
            n = int(base[-1])
            mem = ops[1] if len(ops) > 1 else ""
            m = re.match(r"\[([^\]:]*)", mem)
            addr = self.rv(m.group(1)) if m else 0
            e.add("%s %s %s %s  (%d-element structures, %s lanes)" % (
                "load" if base.startswith("vld") else "store", ops[0], "from" if base.startswith("vld") else "to",
                hx(addr), n, dt or "?"))
            e.add("de-interleaves into the registers" if n > 1 and base.startswith("vld") else
                  ("interleaves from the registers" if n > 1 else "contiguous elements"), "effect")
            return
        if base in op and len(ops) == 3:
            e.add("for each of %d lanes (%s): %s[i] ← %s[i] %s %s[i]" % (lanes, dt or "bits", ops[0], ops[1], op[base], ops[2]))
        else:
            e.add("%s on %d lanes (%s): %s" % (base.upper(), lanes, dt or "bits", ", ".join(ops)))
        e.add("NEON: every lane at once; flags unchanged", "effect")


# Hyp-mode CP15 registers (op1 = 4), used when the cheat sheet has no entry
HYP_CP15 = {
    (4, 0, 0, 0): ("VPIDR", "value a guest reads from MIDR"),
    (4, 0, 0, 5): ("VMPIDR", "value a guest reads from MPIDR"),
    (4, 1, 0, 0): ("HSCTLR", "Hyp mode's own system control register"),
    (4, 1, 0, 1): ("HACTLR", "Hyp auxiliary control"),
    (4, 1, 1, 0): ("HCR", "hypervisor configuration: which guest actions trap to Hyp"),
    (4, 1, 1, 1): ("HDCR", "hypervisor debug configuration"),
    (4, 1, 1, 2): ("HCPTR", "hypervisor coprocessor trap register"),
    (4, 1, 1, 3): ("HSTR", "hypervisor system trap register"),
    (4, 2, 0, 2): ("HTCR", "Hyp translation control"),
    (4, 2, 1, 2): ("VTCR", "stage-2 (guest physical) translation control"),
    (4, 5, 2, 0): ("HSR", "Hyp syndrome: why Hyp mode was entered (EC in bits 31:26)"),
    (4, 6, 0, 0): ("HDFAR", "Hyp data fault address"),
    (4, 6, 0, 2): ("HIFAR", "Hyp instruction fault address"),
    (4, 6, 0, 4): ("HPFAR", "faulting guest physical address (stage-2 faults)"),
    (4, 12, 0, 0): ("HVBAR", "vector base for exceptions taken to Hyp mode"),
    (4, 13, 0, 2): ("HTPIDR", "Hyp software thread ID"),
}


def _mode_name(v):
    return {0x10: "USR", 0x11: "FIQ", 0x12: "IRQ", 0x13: "SVC", 0x16: "MON", 0x17: "ABT", 0x1A: "HYP",
            0x1B: "UND", 0x1F: "SYS"}.get(v & 0x1F, "0x%X" % (v & 0x1F))


# =========================================================================
# Cheat-sheet reference: mnemonic -> syntax and description
# =========================================================================
def _clean_md(t):
    t = re.sub(r"\*\*([^*]+)\*\*", r"\1", t)
    t = re.sub(r"\*([^*]+)\*", r"\1", t)
    return t.replace("`", "").replace("\\|", "|").strip()


def ref_key(base, neon=False):
    b = base.lower()
    fam = [(r"^smul[bt][bt]$", "SMULXY"), (r"^smla[bt][bt]$", "SMLAXY"), (r"^smlal[bt][bt]$", "SMLALXY"),
           (r"^smulw[bt]$", "SMULWY"), (r"^smlaw[bt]$", "SMLAWY")]
    for pat, k in fam:
        if re.match(pat, b):
            return k
    if b in ("smuadx", "smusdx", "smladx", "smlsdx", "smlaldx", "smlsldx", "smmulr", "smmlar", "smmlsr"):
        return b[:-1].upper()
    if b in ("vldmia", "vldmdb"):
        return "VLDM"
    if b in ("vstmia", "vstmdb"):
        return "VSTM"
    if b.startswith("rfe"):
        return "RFE"
    if b.startswith("srs"):
        return "SRS"
    if b in ("cpsie", "cpsid"):
        return "CPS"
    if b == "swi":
        return "SVC"
    return b.upper()


class Reference:
    """Parses the cheat-sheet markdown. Every instruction table row becomes an entry."""

    def __init__(self, path):
        self.path = path
        self.entries = {}     # KEY -> list of dicts
        self.cp15 = {}        # (op1, crn, crm, op2) -> (name, purpose)
        self.ok = False
        try:
            text = open(path, encoding="utf-8").read()
        except (OSError, TypeError):
            return
        self._parse(text)
        self.ok = bool(self.entries)

    def _add(self, key, entry):
        key = re.sub(r"\{[A-Z]\}", "", key.upper()).strip()
        if key:
            self.entries.setdefault(key, []).append(entry)

    def _parse(self, text):
        section = sub = ""
        lines = text.split("\n")
        i = 0
        while i < len(lines):
            ln = lines[i]
            if ln.startswith("## "):
                section, sub = ln[3:].strip(), ""
            elif ln.startswith("### "):
                sub = ln[4:].strip()
            elif ln.startswith("|") and i + 1 < len(lines) and re.match(r"^\|\s*:?-{3}", lines[i + 1]):
                hdr = [c.strip() for c in ln.strip().strip("|").split("|")]
                i += 2
                rows = []
                while i < len(lines) and lines[i].startswith("|"):
                    rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                    i += 1
                self._table(section, sub, hdr, rows)
                continue
            i += 1

    def _table(self, section, sub, hdr, rows):
        neon = "NEON" in section
        where = section + (" / " + sub if sub else "")
        h0 = hdr[0].lower()
        for r in rows:
            if len(r) < len(hdr):
                continue
            cell = dict(zip([x.lower() for x in hdr], r))
            names = re.findall(r"`([^`]+)`", r[0])
            if h0 == "instruction" and "what it does" in cell:
                for nm in names:
                    key = re.split(r"[\s(]", nm.strip())[0]
                    self._add(key, {"where": where, "syntax": _clean_md(cell.get("syntax", "")),
                                    "what": _clean_md(cell["what it does"]),
                                    "example": _clean_md(cell.get("example", "")),
                                    "neon": neon, "title": _clean_md(r[0])})
            elif h0 == "operation" and "all six names" in cell:
                for nm in re.findall(r"`([^`]+)`", cell["all six names"]):
                    self._add(nm, {"where": where, "syntax": nm + "{cond} Rd, Rn, Rm",
                                   "what": _clean_md(cell["what it does to each lane"]),
                                   "example": _clean_md(cell.get("example", "")), "neon": False, "title": nm})
            elif h0 == "instruction" and "what it accesses" in cell:
                for nm in names:
                    self._add(nm, {"where": where, "syntax": nm + "{cond} Rt, [Rn, ...]",
                                   "what": "Unprivileged access (checked with User-mode permissions): "
                                           + _clean_md(cell["what it accesses"]),
                                   "example": _clean_md(cell.get("example", "")), "neon": False, "title": nm})
            elif h0 == "pseudo":
                for nm in names[:1]:
                    key = re.split(r"[\s(]", nm.strip())[0]
                    self._add(key, {"where": where, "syntax": nm,
                                    "what": "Pseudo-instruction: becomes " + _clean_md(cell.get("becomes", "")),
                                    "example": _clean_md(cell.get("example", "")), "neon": False, "title": nm})
            elif h0 == "register" and "purpose" in cell:
                encs = re.findall(r"(\d+),\s*c(\d+),\s*c(\d+),\s*(\d+)", r[1])
                for nm, enc in zip(names, encs):
                    self.cp15[tuple(int(x) for x in enc)] = (nm, _clean_md(cell["purpose"]))

    def lookup(self, base, neon=False):
        lst = self.entries.get(ref_key(base, neon))
        if not lst:
            return None
        for ent in lst:
            if ent["neon"] == neon:
                return ent
        return lst[0]


# =========================================================================
# Curses UI
# =========================================================================
C_TITLE, C_CHANGED, C_PC, C_ERR, C_BP, C_STATUS, C_ON, C_SYM, C_OK, C_RUN = range(1, 11)

# Background of the "next instruction" row: (256-colour index, 8-colour fallback).
# Text on it is always pure black.
PC_COLORS = {
    "green":   (114, curses.COLOR_GREEN),
    "cyan":    (117, curses.COLOR_CYAN),
    "yellow":  (229, curses.COLOR_YELLOW),
    "white":   (252, curses.COLOR_WHITE),
    "magenta": (219, curses.COLOR_MAGENTA),
    "orange":  (215, curses.COLOR_YELLOW),
}

HELP = """\
armview keys
  Enter         run command (empty line repeats last command)
  F7  / F8      stepi / nexti           F5  continue
  F6 / Ctrl-C   interrupt running CPU   F9  reset board (back to 0x0)
  F4            auto-step on/off        F2  reload after rebuilding the ELF
  F3            instruction encoding column: hex -> binary -> off
  F12           full explanation + cheat-sheet entry for the next instruction
  Tab           main view / all registers
  PgUp / PgDn   scroll console (or the all-registers page)
  Up / Down     command history         F10 / quit   exit
Any GDB command works: si, ni, c, break exc_svc, x/8wx $sp, set $r0=5,
monitor info mtree, info breakpoints, delete ...
armview commands:
  :mem EXPR     show memory at EXPR instead of the stack (e.g. :mem &magic)
  :mem          back to the stack
  :banked on|off  read banked SP/LR of every mode (switches CPSR.mode briefly)
  :spsr on|off    read each mode's SPSR (runs one "mrs r0, spsr" at pc, then restores it)
  :speed MS     auto-step interval in milliseconds (default 300)
  :raw hex|bin|off  instruction encoding column in the disassembly
  :explain on|off   the explanation lines under the next instruction
  :ref [MNEMONIC]   print the cheat-sheet entry (default: the next instruction)
  :cache ADDR       (with --cache) where ADDR sits in L1I, L1D and L2
  :cache follow|on  caches follow SCTLR (default) / always on
  :cache reset      empty the caches and zero the counts (also done by F9)
  :cache zero       zero the counts only
Yellow = changed since the previous stop. Highlighted row = next instruction (PC); --pc-color changes its colour."""


class UI:
    def __init__(self, scr, session, args):
        self.scr = scr
        self.s = session
        self.args = args
        self.state = None
        self.prev = None
        self.changed = set()
        self.changed_mem = set()
        self.changed_banked = set()
        self.page = 0                 # 0 = main, 1 = all registers
        self.scroll = 0               # console scroll (lines from bottom)
        self.allscroll = 0
        self.cmd = ""
        self.cur = 0
        self.history = []
        self.hpos = 0
        self.last_cmd = "stepi"
        self.mem_expr = None
        self.banked = not args.no_banked
        self.s.spsr = not getattr(args, "no_spsr", False)
        self.raw_mode = "hex"         # instruction encoding column: hex / bin / off
        self.explain_on = not args.no_explain
        self.ref = Reference(args.ref) if args.ref else None
        self.status = "Paused at reset. Type si (or press F7) to execute one instruction."
        self.animate = False
        self.anim_interval = 0.3
        self.anim_next = 0
        self.uart_lines = [""]
        self.src_cache = {}
        self.quit = False
        self.setup_curses()

    # ----------------------------------------------------------- curses
    def setup_curses(self):
        curses.raw()
        curses.noecho()
        self.scr.keypad(True)
        self.scr.timeout(50)
        try:
            curses.curs_set(1)
        except curses.error:
            pass
        self.color = curses.has_colors()
        if self.color:
            curses.start_color()
            try:
                curses.use_default_colors()
                bg = -1
            except curses.error:
                bg = curses.COLOR_BLACK
            # Colour 16 is pure black in the 256-colour palette. Unlike colour 0, terminals
            # never brighten it to grey, and the rows using it are drawn without bold,
            # because many terminals (Windows Terminal included) show bold black as grey.
            rich = curses.COLORS >= 256
            black = 16 if rich else curses.COLOR_BLACK
            pc_bg = PC_COLORS[self.args.pc_color][0 if rich else 1]
            curses.init_pair(C_TITLE, curses.COLOR_CYAN, bg)
            curses.init_pair(C_CHANGED, curses.COLOR_YELLOW, bg)
            curses.init_pair(C_PC, black, pc_bg)
            curses.init_pair(C_ERR, curses.COLOR_RED, bg)
            curses.init_pair(C_BP, curses.COLOR_RED, bg)
            curses.init_pair(C_STATUS, black, curses.COLOR_CYAN)
            curses.init_pair(C_ON, curses.COLOR_GREEN, bg)
            curses.init_pair(C_SYM, curses.COLOR_MAGENTA, bg)
            curses.init_pair(C_OK, curses.COLOR_GREEN, bg)
            curses.init_pair(C_RUN, black, curses.COLOR_YELLOW)

    def A(self, pair, extra=0):
        return (curses.color_pair(pair) if self.color else 0) | extra

    def put(self, y, x, text, attr=0, maxw=None):
        H, W = self.scr.getmaxyx()
        if y < 0 or y >= H or x >= W:
            return x
        limit = W - x if maxw is None else min(maxw, W - x)
        if limit <= 0:
            return x
        text = text[:limit]
        try:
            self.scr.addstr(y, x, text, attr)
        except curses.error:
            pass   # writing the bottom-right cell raises; harmless
        return x + len(text)

    def box(self, y, x, h, w, title):
        if h < 2 or w < 4:
            return
        try:
            self.scr.attron(self.A(C_TITLE))
            self.scr.hline(y, x + 1, curses.ACS_HLINE, w - 2)
            self.scr.hline(y + h - 1, x + 1, curses.ACS_HLINE, w - 2)
            self.scr.vline(y + 1, x, curses.ACS_VLINE, h - 2)
            self.scr.vline(y + 1, x + w - 1, curses.ACS_VLINE, h - 2)
            self.scr.addch(y, x, curses.ACS_ULCORNER)
            self.scr.addch(y, x + w - 1, curses.ACS_URCORNER)
            self.scr.addch(y + h - 1, x, curses.ACS_LLCORNER)
            try:
                self.scr.addch(y + h - 1, x + w - 1, curses.ACS_LRCORNER)
            except curses.error:
                pass
            self.scr.attroff(self.A(C_TITLE))
        except curses.error:
            pass
        self.put(y, x + 2, " %s " % title, self.A(C_TITLE, curses.A_BOLD), w - 4)

    # ----------------------------------------------------------- state
    def refresh_state(self):
        if self.s.running:
            return
        try:
            st = self.s.snapshot(self.mem_expr, self.banked)
        except GdbError as e:
            self.status = "Could not read target: %s" % e
            return
        prev = self.state
        if prev is not None:
            ch = {k for k, v in st["regs"].items() if prev["regs"].get(k) != v}
            pm = dict(prev["mem"])
            chm = {a for a, v in st["mem"] if a in pm and pm[a] != v}
            chb = set()
            if st["banked"] and prev.get("banked"):
                for m, d in st["banked"].items():
                    for k, v in d.items():
                        if prev["banked"].get(m, {}).get(k) != v:
                            chb.add((m, k))
            if ch or chm or chb:        # keep old highlights if nothing changed
                self.changed, self.changed_mem, self.changed_banked = ch, chm, chb
            mode_old = (prev["regs"].get("cpsr") or 0) & 0x1F
            mode_new = (st["regs"].get("cpsr") or 0) & 0x1F
            if mode_old != mode_new:
                self.status += "   mode %s -> %s" % (MODES.get(mode_old, ("?",))[0],
                                                     MODES.get(mode_new, ("?",))[0])
                r = st["regs"]
                if mode_new == 0x17:          # entered abort mode: say why
                    for fsr, far, kind in (("DFSR", "DFAR", "data"), ("IFSR", "IFAR", "prefetch")):
                        v = r.get(fsr) or 0
                        fs = (v & 0xF) | ((v >> 6) & 0x10)
                        if v and (r.get(fsr) != prev["regs"].get(fsr) or
                                  r.get(far) != prev["regs"].get(far)):
                            self.status += "  (%s abort: %s fault at 0x%08X)" % (
                                kind, FAULTS.get(fs, "status 0x%X" % fs), r.get(far) or 0)
                            break
        self.prev, self.state = prev, st
        self.read_cache(st, prev)
        st["explain"] = self.make_explanation(st) if self.explain_on else None

    # ------------------------------------------------------- cache model
    @staticmethod
    def eff_sctlr(r):
        """The control register that decides caching in the current mode: SCTLR,
        or HSCTLR in Hyp mode. QEMU's GDB doesn't show HSCTLR; then assume its
        reset state (MMU and caches off)."""
        if ((r.get("cpsr") or 0) & 0x1F) == 0x1A:
            return r.get("HSCTLR") or 0
        return r.get("SCTLR") or 0

    def cache_prepare(self):
        """Before the CPU runs: tell the plugin SCTLR (it can't read registers) and
        the register value the next instruction uses, if that is a cache
        maintenance MCR or an SCTLR write."""
        c, st = self.s.cache, self.state
        if not c or not st:
            return
        r = st["regs"]
        c.put(c.SCTLR, self.eff_sctlr(r))
        c.put(c.SCTLR_STALE, 0)
        c.put(c.PEND_VALID, 0)
        pc = r.get("pc") or 0
        d = next((d for d in st.get("disasm") or [] if d[0] == pc), None)
        code = d[4] if d and len(d) > 4 else b""
        mcr = CacheModel.decode_mcr(code, bool((r.get("cpsr") or 0) & 0x20))
        if not mcr or mcr[1] == 15:
            return
        op, rt = mcr
        val = r.get(CORE[rt]) or 0
        if op in CacheModel.MVA_D_OPS and self.eff_sctlr(r) & 1:
            val = self.va2pa(val)
            if val is None:
                return
        c.put(c.PEND_PC, pc)
        c.put(c.PEND_VAL, val)
        c.put(c.PEND_VALID, 1)

    def va2pa(self, va):
        """Physical address for va through the MMU, or None if unmapped."""
        try:
            self.s.flush_partial()
            saved, self.s.console = self.s.console, []
            try:
                self.s.mi("-interpreter-exec console " + mi_quote("monitor gva2gpa 0x%x" % va))
                self.s.flush_partial()
                out = " ".join(t for t, _ in self.s.console)
            finally:
                self.s.console = saved
            m = re.search(r"gpa:\s*(0x[0-9a-fA-F]+)", out)
            return int(m.group(1), 16) if m else None
        except GdbError:
            return None

    def read_cache(self, st, prev):
        c = self.s.cache
        st["cache"] = None
        if not c:
            return
        try:
            stats = c.stats()
            st["cache"] = {"stats": stats, "events": c.events(),
                           "geom": [c.geom(i) for i in range(3)]}
        except Exception as ex:
            self.s.log("cache model: %s" % ex, "error")
            return
        old = (prev or {}).get("cache") if prev else None
        ch = set()
        if old:
            for n in CacheModel.NAMES:
                for k, v in stats[n].items():
                    if old["stats"][n][k] != v:
                        ch.add((n, k))
            for k in ("unc_i", "unc_d", "mem_wb"):
                if old["stats"][k] != stats[k]:
                    ch.add(k)
        st["cache"]["changed"] = ch

    def cache_predict(self, e, reads, regs):
        """Lines saying how the next instruction's data accesses will go."""
        c = self.s.cache
        if any(k == "skip" for _, k in e.lines):
            return []
        b = e.base or ""
        accesses = []
        if b.startswith(("ld", "pop", "vld", "vpop", "rfe")):
            accesses += [(a, "load") for (a, n) in reads]
        accesses += [(a, "store") for a in sorted(e.mem)]
        if not accesses:
            return []
        sctlr = self.eff_sctlr(regs)
        if not c.d_cacheable(sctlr):
            why = "MMU off" if not sctlr & 1 else "SCTLR.C = 0"
            return ["cache: %s %s: uncached (%s), straight to memory" % (
                accesses[0][1], hx(accesses[0][0]), why)]
        line = c.geom(1)["line"]
        out, seen = [], set()
        for va, kind in accesses:
            pa = self.va2pa(va) if sctlr & 1 else va
            if pa is None:
                continue
            ln = pa & ~(line - 1)
            if ln in seen:
                continue
            seen.add(ln)
            s1, w1, dirty, victim = c.lookup(1, pa)
            where = hx(va) + ("" if pa == va else " (PA %s)" % hx(pa))
            if w1 is not None:
                out.append("cache: %s %s will hit L1D (set %d, way %d%s)" % (
                    kind, where, s1, w1, ", dirty" if dirty else ""))
                continue
            s2, w2, _, _ = c.lookup(2, pa)
            t = "cache: %s %s will miss L1D (set %d); %s" % (
                kind, where, s1, "L2 hit" if w2 is not None else "L2 miss: from memory")
            if victim:
                t += "; evicts %s%s" % (hx(victim[1]), " (dirty: written to L2)" if victim[2] else "")
            out.append(t)
            if len(out) >= 2:
                break
        return out

    def cache_cmd(self, arg):
        c = self.s.cache
        if not c:
            self.s.log("The cache model is off. Start armview with --cache.", "error")
            return
        if arg in ("follow", "on"):
            c.put(c.MODE, 1 if arg == "on" else 0)
            self.s.log("caches %s" % ("always on (SCTLR ignored)" if arg == "on" else
                                      "follow SCTLR: data needs M=1 and C=1, instructions I=1"), "info")
        elif arg == "reset":
            c.clear(contents=True)
            self.s.log("caches emptied, counts zeroed", "info")
        elif arg == "zero":
            c.clear(contents=False)
            self.s.log("cache counts zeroed", "info")
        elif arg:
            try:
                va = self.s.eval_int(arg) & 0xFFFFFFFF
            except GdbError as ex:
                self.s.log(str(ex), "error")
                return
            sctlr = self.eff_sctlr((self.state or {}).get("regs", {}))
            pa = self.va2pa(va) if sctlr & 1 else va
            if pa is None:
                self.s.log("%s isn't mapped by the MMU" % hx(va), "error")
                return
            self.s.log("cache lookup for %s%s:" % (hx(va), "" if pa == va else " (PA %s)" % hx(pa)), "info")
            for i, n in enumerate(CacheModel.NAMES):
                a = va if i == 0 else pa          # the I-cache model is indexed by address as fetched
                st_, ways = c.ways_of(i, a)
                g = c.geom(i)
                ln = a & ~(g["line"] - 1)
                hit = next((w for w in ways if w[2] and w[1] == ln), None)
                if hit:
                    self.s.log("  %-3s set %d way %d: line %s%s" % (
                        n, st_, hit[0], hx(ln), "  DIRTY (newer than memory)" if hit[3] else ""), "info")
                else:
                    self.s.log("  %-3s not cached (set %d)" % (n, st_), "info")
                if i < 2:
                    occ = ", ".join("w%d %s%s" % (w, hx(a2), "*" if d else "") if v else "w%d empty" % w
                                    for w, a2, v, d, _ in ways)
                    self.s.log("      set %d holds: %s" % (st_, occ), "info")
        else:
            s_ = c.stats()
            self.s.log("cache model: mode %s, %d instructions seen, %d maintenance ops "
                       "applied, %d not modelled (ran past them without stepping)" % (
                           "always on" if s_["mode"] else "follow SCTLR", s_["insns"],
                           s_["maint_done"], s_["maint_skipped"]), "info")
            self.s.log("  :cache ADDR | :cache follow | :cache on | :cache reset | :cache zero", "info")

    def make_explanation(self, st):
        """Explain the instruction at PC using the live registers and memory."""
        try:
            regs = st["regs"]
            bk = (st.get("banked") or {}).get((regs.get("cpsr") or 0) & 0x1F) or {}
            if bk.get("spsr") is not None:
                regs = dict(regs, spsr=bk["spsr"])      # lets "mrs rX, spsr" show the value
            pc = regs.get("pc") or 0
            thumb = bool((regs.get("cpsr") or 0) & 0x20)
            d = next((d for d in st["disasm"] if d[0] == pc), None)
            if d is None:
                return None
            cache = {}

            def mem(a, n):
                if (a, n) not in cache:
                    cache[(a, n)] = self.s.read_bytes(a, n)
                return cache[(a, n)]
            code = d[4] if len(d) > 4 else b""
            size = len(code) or (2 if thumb else 4)
            cp15 = self.ref.cp15 if self.ref and self.ref.ok else {}
            e = Explainer(regs, mem, thumb, pc, size, cp15, code).explain(d[3])
            if self.s.cache:
                e.lines += [(t, "cache") for t in self.cache_predict(e, cache, regs)]
            ent = self.ref.lookup(e.base, e.neon) if self.ref and self.ref.ok else None
            return {"e": e, "ref": ent, "text": d[3]}
        except Exception as ex:          # the explanation must never break the viewer
            return {"e": None, "ref": None, "text": "", "error": str(ex)}

    def explain_rows(self, n):
        """Pick up to n (text, attr) lines to show under the PC row."""
        x = self.state.get("explain") if self.state else None
        if not x or not x.get("e") or n <= 0:
            return []
        e, ent = x["e"], x["ref"]
        kinds = {"skip": [], "math": [], "effect": [], "note": []}
        for t, k in e.lines:
            kinds.setdefault(k, []).append(t)
        out = [(t, self.A(C_ERR, curses.A_BOLD)) for t in kinds["skip"]]
        out += [(t, curses.A_BOLD) for t in kinds["math"]]
        out += [(t, self.A(C_OK)) for t in kinds["effect"]]
        out += [(t, self.A(C_TITLE)) for t in kinds.get("cache", [])]
        if ent:
            out.append(("%s: %s" % (ent["title"], ent["what"]), self.A(C_SYM)))
        out += [(t, self.A(C_ON)) for t in kinds["note"]]
        return out[:n]

    def show_ref(self, mnemonic=None):
        """Print the full explanation and cheat-sheet entry into the console."""
        H, W = self.scr.getmaxyx()
        width = max(40, W // 2 - 4)
        out = []
        ent = None
        if mnemonic:
            if not (self.ref and self.ref.ok):
                self.s.log("No cheat sheet loaded (see --ref).", "error")
                return
            base = decode_mnemonic(mnemonic)[0]
            ent = self.ref.lookup(base, False) or self.ref.lookup(base, True)
            if not ent:
                self.s.log("%s is not in the cheat sheet." % mnemonic.upper(), "error")
                return
        else:
            x = self.state.get("explain") if self.state else None
            if not x or not x.get("e"):
                self.s.log("No instruction to explain (is the CPU stopped?)", "error")
                return
            out.append(("Next instruction: " + x["text"], "cmd"))
            for t, k in x["e"].lines:
                out.append(("  " + t, "error" if k == "skip" else "ok" if k == "effect" else "out"))
            ent = x["ref"]
            if not ent and not (self.ref and self.ref.ok):
                out.append(("  (no cheat sheet loaded: see --ref)", "info"))
        if ent:
            out.append(("%s   [%s]" % (ent["title"], ent["where"]), "cmd"))
            for label, key in (("syntax ", "syntax"), ("what   ", "what"), ("example", "example")):
                if ent.get(key):
                    for i, chunk in enumerate(textwrap.wrap(ent[key], width - 11) or [""]):
                        out.append(("  %s  %s" % (label if i == 0 else " " * 7, chunk), "info"))
        for t, k in out:
            self.s.log(t, k)
        self.scroll = 0

    def on_stopped(self, payload):
        reason = payload.get("reason", "")
        fr = payload.get("frame", {}) or {}
        where = "0x%08X" % (to_int(fr.get("addr")) or 0)
        if fr.get("func") and fr.get("func") != "??":
            where += " <%s>" % fr["func"]
        if fr.get("file"):
            where += "  %s:%s" % (fr["file"], fr.get("line", "?"))
        text = {"end-stepping-range": "Stepped", "breakpoint-hit": "Breakpoint %s hit"
                % payload.get("bkptno", ""), "signal-received": "Interrupted",
                "watchpoint-trigger": "Watchpoint triggered",
                "function-finished": "Function finished"}.get(reason, "Paused")
        if reason == "signal-received" and payload.get("signal-name") not in (None, "SIGINT"):
            text = "Signal %s" % payload.get("signal-name")
        self.status = "%s at %s" % (text, where)
        self.refresh_state()
        if self.animate and reason != "end-stepping-range":
            self.animate = False
            self.status += "   (auto-step stopped)"
        elif self.animate and self.state and (self.state["regs"].get("pc") in self.state["bps"]):
            self.animate = False
            self.status += "   (auto-step stopped at breakpoint)"

    def poll(self):
        self.s.pump(0)
        for kind, payload in self.s.take_events():
            if kind == "stopped":
                self.on_stopped(payload)
            elif kind == "running":
                self.status = "Running...  press F6 or Ctrl-C to stop"
            elif kind == "exit":
                self.status = "GDB exited. Press F10 to quit."
        if self.s.qemu and self.s.qemu.poll() is not None and not getattr(self, "_qdead", False):
            self._qdead = True
            self.status = "QEMU stopped (exit code %s). F2 restarts it." % self.s.qemu.returncode
        got = False
        while True:
            try:
                b = self.s.uart.get_nowait()
            except queue.Empty:
                break
            got = True
            for ch in b.decode("utf-8", errors="replace"):
                if ch == "\n":
                    self.uart_lines.append("")
                elif ch == "\r":
                    continue
                elif ch == "\t":
                    self.uart_lines[-1] += "    "
                elif ch.isprintable():
                    self.uart_lines[-1] += ch
            del self.uart_lines[:-1000]
        if self.animate and not self.s.running and time.time() >= self.anim_next:
            self.anim_next = time.time() + self.anim_interval
            self.run("stepi", echo=False)
        return got

    # --------------------------------------------------------- commands
    def run(self, text, echo=True):
        text = text.strip()
        if not text:
            return
        if echo:
            self.s.log("(gdb) " + text, "cmd")
            self.scroll = 0
        if text in ("quit", "q", "exit"):
            self.quit = True
            return
        if text.startswith(":"):
            return self.local_cmd(text[1:].strip())
        if text in ("reset",):
            return self.reset()
        if text in ("reload",):
            return self.reload()
        if self.s.running:
            self.s.log("CPU is running. Press F6 or Ctrl-C first.", "error")
            return
        if re.match(r"^\s*mon(itor)?\s+system_reset", text) and self.s.cache:
            self.s.cache.clear(contents=True)
        self.cache_prepare()
        try:
            cls = self.s.console_cmd(text)
        except GdbError as e:
            self.s.flush_partial()
            msg = str(e)
            if not self.s.console or self.s.console[-1][0].strip() != msg.strip():
                self.s.log(msg, "error")
            word = text.split()[0]
            if "Undefined command" in msg:
                if word in ARMVIEW_CMDS:
                    self.s.log("armview commands start with a colon: :%s" % text, "info")
                elif word in DEBUG_GDB_CMDS:
                    self.s.log("'%s' is from gdb/debug.gdb (the make gdb setup), which armview "
                               "doesn't load. The panels already show it%s"
                               % (word, DEBUG_GDB_CMDS[word]), "info")
            self.animate = False
            return
        if cls == "running":
            self.status = "Running..."
            return
        # The CPU did not run, but the command may still have changed something
        # (set $r0=5, monitor system_reset, break ...): re-read everything.
        if re.match(r"^\s*mon(itor)?\b", text):
            if "reset" in text:
                self.s.last_banked = {}
            try:
                self.s.console_cmd("maintenance flush register-cache")
                self.s.console[-1:] = []
            except GdbError:
                pass
        self.refresh_state()

    def local_cmd(self, text):
        parts = text.split(None, 1)
        if not parts or parts[0] == "help":
            self.s.log(HELP, "info")
            return
        if parts[0] == "mem":
            self.mem_expr = parts[1] if len(parts) > 1 and parts[1] not in ("sp", "$sp") else None
            self.refresh_state()
        elif parts[0] == "cache":
            self.cache_cmd(parts[1].strip() if len(parts) > 1 else "")
        elif parts[0] == "spsr":
            self.s.spsr = not (len(parts) > 1 and parts[1] == "off")
            self.s.log("SPSR reading %s" % ("on" if self.s.spsr else "off"), "info")
            self.refresh_state()
        elif parts[0] == "banked":
            self.banked = not (len(parts) > 1 and parts[1] == "off")
            self.s.log("banked register reading %s" % ("on" if self.banked else "off"), "info")
            self.refresh_state()
        elif parts[0] == "explain":
            self.explain_on = not (len(parts) > 1 and parts[1] == "off")
            self.s.log("explanations %s" % ("on" if self.explain_on else "off"), "info")
            if self.state is not None:
                self.state["explain"] = self.make_explanation(self.state) if self.explain_on else None
        elif parts[0] == "ref":
            self.show_ref(parts[1].strip() if len(parts) > 1 else None)
        elif parts[0] == "raw":
            if len(parts) > 1 and parts[1] in ("hex", "bin", "off"):
                self.raw_mode = parts[1]
            else:
                self.s.log("usage: :raw hex|bin|off", "error")
        elif parts[0] == "speed" and len(parts) > 1:
            try:
                self.anim_interval = max(0.02, int(parts[1]) / 1000.0)
                self.s.log("auto-step interval %d ms" % (self.anim_interval * 1000), "info")
            except ValueError:
                self.s.log("usage: :speed MILLISECONDS", "error")
        else:
            self.s.log("unknown armview command. Try :help", "error")

    def reset(self):
        self.animate = False
        if self.s.running:
            self.s.interrupt(wait=True)
        self.s.last_banked = {}
        if self.s.cache:
            self.s.cache.clear(contents=True)     # an A15 invalidates its caches at reset
        try:
            self.s.console_cmd("monitor system_reset")
            self.s.console_cmd("maintenance flush register-cache")
            self.s.console[-1:] = []
        except GdbError as e:
            self.s.log(str(e), "error")
            return
        self.uart_lines.append("------------------------ reset ------------------------")
        self.uart_lines.append("")
        self.status = "Board reset. CPU at the reset vector 0x00000000."
        self.refresh_state()

    def reload(self):
        self.animate = False
        self.status = "Reloading..."
        self.draw()
        try:
            self.s.reload()
        except (RuntimeError, GdbError) as e:
            self.s.log("Reload failed: %s" % e, "error")
            self.status = "Reload failed (see console)."
            return
        self._qdead = False
        self.uart_lines += ["------------------------ reload -----------------------", ""]
        self.prev = self.state = None
        self.changed = set()
        self.status = "Reloaded. CPU paused at reset."
        self.refresh_state()

    # ------------------------------------------------------------ keys
    def key(self, ch):
        if ch == curses.KEY_RESIZE:
            return
        if ch == 3 or ch == curses.KEY_F6:                   # Ctrl-C
            if self.s.running:
                self.animate = False
                self.s.interrupt()
            else:
                self.animate = False
                self.cmd, self.cur = "", 0
            return
        if ch == curses.KEY_F10 or ch == 4:                  # F10 or Ctrl-D
            self.quit = True
            return
        if ch == curses.KEY_F1:
            self.s.log(HELP, "info")
            self.scroll = 0
            return
        if ch == curses.KEY_F7:
            return self.run("stepi")
        if ch == curses.KEY_F8:
            return self.run("nexti")
        if ch == curses.KEY_F5:
            return self.run("continue")
        if ch == curses.KEY_F9:
            return self.reset()
        if ch == curses.KEY_F2:
            return self.reload()
        if ch == curses.KEY_F12:
            return self.show_ref()
        if ch == curses.KEY_F3:
            self.raw_mode = {"hex": "bin", "bin": "off", "off": "hex"}[self.raw_mode]
            self.status = "Encoding column: %s" % {"hex": "hex", "bin": "binary",
                                                     "off": "hidden"}[self.raw_mode]
            return
        if ch == curses.KEY_F4:
            self.animate = not self.animate
            self.anim_next = 0
            self.status = ("Auto-step ON (one stepi every %d ms). F4 or Ctrl-C stops it."
                           % (self.anim_interval * 1000)) if self.animate else "Auto-step off."
            return
        if ch == 9:                                          # Tab
            self.page ^= 1
            return
        if ch == curses.KEY_PPAGE:
            if self.page:
                self.allscroll = max(0, self.allscroll - 10)
            else:
                self.scroll += 5
            return
        if ch == curses.KEY_NPAGE:
            if self.page:
                self.allscroll += 10
            else:
                self.scroll = max(0, self.scroll - 5)
            return
        if ch in (10, 13, curses.KEY_ENTER):
            text = self.cmd.strip()
            if text:
                if not self.history or self.history[-1] != text:
                    self.history.append(text)
                self.last_cmd = text
            else:
                text = self.last_cmd
            self.hpos = len(self.history)
            self.cmd, self.cur = "", 0
            return self.run(text)
        if ch == curses.KEY_UP:
            if self.history:
                self.hpos = max(0, self.hpos - 1)
                self.cmd = self.history[self.hpos]
                self.cur = len(self.cmd)
            return
        if ch == curses.KEY_DOWN:
            if self.hpos < len(self.history) - 1:
                self.hpos += 1
                self.cmd = self.history[self.hpos]
            else:
                self.hpos = len(self.history)
                self.cmd = ""
            self.cur = len(self.cmd)
            return
        if ch == curses.KEY_LEFT:
            self.cur = max(0, self.cur - 1)
            return
        if ch == curses.KEY_RIGHT:
            self.cur = min(len(self.cmd), self.cur + 1)
            return
        if ch in (curses.KEY_HOME, 1):
            self.cur = 0
            return
        if ch in (curses.KEY_END, 5):
            self.cur = len(self.cmd)
            return
        if ch == 21:                                         # Ctrl-U
            self.cmd, self.cur = "", 0
            return
        if ch in (curses.KEY_BACKSPACE, 127, 8):
            if self.cur > 0:
                self.cmd = self.cmd[:self.cur - 1] + self.cmd[self.cur:]
                self.cur -= 1
            return
        if ch == curses.KEY_DC:
            self.cmd = self.cmd[:self.cur] + self.cmd[self.cur + 1:]
            return
        if 32 <= ch < 127:
            self.cmd = self.cmd[:self.cur] + chr(ch) + self.cmd[self.cur:]
            self.cur += 1

    # ------------------------------------------------------------ drawing
    def draw(self):
        self.scr.erase()
        H, W = self.scr.getmaxyx()
        if H < 24 or W < 90:
            self.put(0, 0, "armview needs a terminal of at least 90x24 (now %dx%d)." % (W, H))
            self.put(1, 0, "Enlarge or maximise the window.")
            self.scr.refresh()
            return
        if self.page == 0:
            self.draw_main(H, W)
        else:
            self.draw_all(H, W)
        self.draw_bottom(H, W)
        self.scr.refresh()

    def val_attr(self, name):
        return self.A(C_CHANGED, curses.A_BOLD) if name in self.changed else 0

    def draw_main(self, H, W):
        th = 13 if H >= 40 else 11
        cw, pw = 36, (47 if W >= 130 else 34)    # wide terminals get an spsr column
        self.draw_core(0, 0, th, cw)
        self.draw_cpsr(0, cw, th, pw)
        self.draw_cp15(0, cw + pw, th, W - cw - pw)
        rest = H - th - 2
        mid = max(6, int(rest * 0.55))
        bot = rest - mid
        sw = 33
        self.draw_disasm(th, 0, mid, W - sw)
        self.draw_mem(th, W - sw, mid, sw)
        if self.s.cache:
            kw = min(60, W // 2)
            lw = (W - kw) // 2
            self.draw_console(th + mid, 0, bot, lw)
            self.draw_cache(th + mid, lw, bot, kw)
            self.draw_uart(th + mid, lw + kw, bot, W - lw - kw)
            return
        lw = W // 2
        self.draw_console(th + mid, 0, bot, lw)
        self.draw_uart(th + mid, lw, bot, W - lw)

    def draw_cache(self, y, x, h, w):
        cs = self.state.get("cache") if self.state else None
        sctlr = self.eff_sctlr((self.state or {}).get("regs", {}))
        c = self.s.cache
        title = "Cache model"
        if cs:
            if cs["stats"]["mode"]:
                title += " (always on)"
            else:
                hyp = ((self.state["regs"].get("cpsr") or 0) & 0x1F) == 0x1A
                title += " (%s: D %s, I %s)" % ("HSCTLR" if hyp else "SCTLR",
                                                "on" if c.d_cacheable(sctlr) else "off",
                                                  "on" if c.i_cacheable(sctlr) else "off")
        self.box(y, x, h, w, title)
        if not cs:
            return
        stt, ch = cs["stats"], cs["changed"]
        yy, lim = y + 1, y + h - 1
        hl = lambda key: self.A(C_CHANGED, curses.A_BOLD) if key in ch else 0
        self.put(yy, x + 2, "       accesses       hits    misses   hit%    wb", self.A(C_TITLE), w - 3)
        yy += 1
        for i, n in enumerate(CacheModel.NAMES):
            if yy >= lim:
                return
            d = stt[n]
            xx = self.put(yy, x + 2, "%-4s" % n, curses.A_BOLD)
            xx = self.put(yy, xx, "%11d" % d["acc"], hl((n, "acc")))
            xx = self.put(yy, xx, "%11d" % d["hit"], hl((n, "hit")))
            xx = self.put(yy, xx, "%10d" % d["miss"], hl((n, "miss")))
            xx = self.put(yy, xx, "  %5s" % ("%.1f" % (100.0 * d["hit"] / d["acc"]) if d["acc"] else "-"))
            self.put(yy, xx, "%6s" % ("-" if n == "L1I" else d["wb"]), hl((n, "wb")))
            yy += 1
        if yy < lim:
            xx = self.put(yy, x + 2, "uncached: fetch ")
            xx = self.put(yy, xx, "%d" % stt["unc_i"], hl("unc_i"))
            xx = self.put(yy, xx, "  data ")
            xx = self.put(yy, xx, "%d" % stt["unc_d"], hl("unc_d"))
            xx = self.put(yy, xx, "   to memory ")
            self.put(yy, xx, "%d" % stt["mem_wb"], hl("mem_wb"))
            yy += 1
        if stt["maint_skipped"] and yy < lim:
            self.put(yy, x + 2, "%d maintenance op(s) ran during a continue: not modelled"
                     % stt["maint_skipped"], self.A(C_ERR), w - 3)
            yy += 1
        if stt["sctlr_stale"] and yy < lim:
            self.put(yy, x + 2, "SCTLR was written while running: counts since", self.A(C_ERR), w - 3)
            self.put(yy + 1, x + 2, "then used the old value. Step over SCTLR writes.", self.A(C_ERR), w - 3)
            yy += 2
        if yy >= lim or not stt["insns"]:
            return
        yy += 0
        self.put(yy, x + 2, "last instruction 0x%08X:" % stt["last_pc"], self.A(C_TITLE), w - 3)
        yy += 1
        for t, a in self.cache_event_lines(cs["events"]):
            for i, part in enumerate(textwrap.wrap(t, w - 3, subsequent_indent="       ",
                                                   break_long_words=False) or [""]):
                if yy >= lim:
                    return
                self.put(yy, x + 2, part, a, w - 3)
                yy += 1

    def cache_event_lines(self, events):
        R_ = CacheModel.RESULTS
        out = []
        for e in events:
            k = CacheModel.KINDS.get(e["kind"], "?")
            l1, l2 = e["l1"], e["l2"]
            if k == "fetch":
                if l1 == 3:
                    out.append(("fetch  uncached (SCTLR.I = 0)", 0))
                else:
                    out.append(("fetch  L1I %s (set %d)%s" % (
                        R_.get(l1, "?"), e["set1"], "" if l1 == 1 else
                        ", L2 %s" % R_.get(l2, "?")), self.A(C_OK) if l1 == 1 else self.A(C_ON)))
            elif k in ("load", "store"):
                if l1 == 3:
                    out.append(("%-6s %s uncached" % (k, hx(e["addr"])), 0))
                    continue
                t = "%-6s %s L1D %s" % (k, hx(e["addr"]), R_.get(l1, "?"))
                if l1 == 2:
                    t += ", L2 %s" % R_.get(l2, "?")
                t += " (set %d way %d)" % (e["set1"], e["way1"])
                out.append((t, self.A(C_OK) if l1 == 1 else self.A(C_ON)))
                if e["evict1"] != CacheModel.NONE:
                    out.append(("       evicted %s%s" % (hx(e["evict1"]), " (dirty: written to L2)"
                                                         if e["flags"] & 1 else " (clean)"), 0))
                if e["evict2"] != CacheModel.NONE:
                    out.append(("       L2 evicted %s%s" % (hx(e["evict2"]), " (dirty: written to memory)"
                                                            if e["flags"] & 2 else ""), 0))
            elif k == "maint":
                op = CacheModel.OPS.get(e["arg"], "op %d" % e["arg"])
                if l1 == 10:
                    out.append(("%s: not modelled (register value unknown:" % op, self.A(C_ERR)))
                    out.append(("  it ran during a continue). Step over it with F7.", self.A(C_ERR)))
                    continue
                if e["arg"] in (5, 7, 10):          # by set/way: decode the value
                    lvl = (e["addr"] >> 1) & 7
                    t = "%s L%d set %d way %d" % (op, lvl + 1, e["set1"] if lvl == 0 else e["set2"],
                                                  e["way1"] if lvl == 0 else e["way2"])
                else:
                    t = op + ("" if e["addr"] == CacheModel.NONE or e["arg"] in (1, 2) else " %s" % hx(e["addr"]))
                parts = []
                if l1:
                    parts.append("%s %s" % ("L1I" if e["arg"] in (1, 2, 3) else "L1D", R_.get(l1, "?")))
                if l2:
                    parts.append("L2 %s" % R_.get(l2, "?"))
                bad = 9 in (l1, l2)
                out.append((t + ": " + ", ".join(parts), self.A(C_ERR, curses.A_BOLD) if bad else self.A(C_OK)))
            elif k == "sctlr":
                if e["addr"] == CacheModel.NONE:
                    out.append(("SCTLR write (value unknown: step over it)", self.A(C_ERR)))
                else:
                    v = e["addr"]
                    out.append(("SCTLR <- %s: MMU %s, D-cache %s, I-cache %s" % (
                        hx(v), "on" if v & 1 else "off", "on" if v & 4 else "off",
                        "on" if v & 0x1000 else "off"), self.A(C_OK)))
        return out

    def draw_core(self, y, x, h, w):
        self.box(y, x, h, w, "Core registers")
        if not self.state:
            return
        r = self.state["regs"]
        right = [("r8", "r8"), ("r9", "r9"), ("r10", "r10"), ("r11", "r11 fp"),
                 ("r12", "r12 ip"), ("sp", "r13 sp"), ("lr", "r14 lr"), ("pc", "r15 pc")]
        for i in range(8):
            yy = y + 1 + i
            n = "r%d" % i
            xx = self.put(yy, x + 2, "%-4s" % n)
            self.put(yy, xx, "0x%08X" % (r.get(n) or 0), self.val_attr(n))
            rn, label = right[i]
            xx = self.put(yy, x + 18, "%-7s" % label)
            self.put(yy, xx, "0x%08X" % (r.get(rn) or 0), self.val_attr(rn))
        if h >= 11:
            sym = self.state["frame"].get("func") or ""
            if sym and sym != "??":
                self.put(y + 9, x + 2, "pc is in " + sym, self.A(C_SYM), w - 4)

    def draw_cpsr(self, y, x, h, w):
        self.box(y, x, h, w, "CPSR / banked")
        if not self.state:
            return
        c = self.state["regs"].get("cpsr") or 0
        mode = c & 0x1F
        mn = MODES.get(mode, ("?", "unknown"))
        xx = self.put(y + 1, x + 2, "CPSR ")
        xx = self.put(y + 1, xx, "0x%08X" % c, self.val_attr("cpsr"))
        self.put(y + 1, xx + 1, "%s" % mn[0], self.A(C_TITLE, curses.A_BOLD))
        flags = [("N", 31), ("Z", 30), ("C", 29), ("V", 28), ("Q", 27)]
        masks = [("A", 8), ("I", 7), ("F", 6), ("T", 5)]
        xx = x + 2
        for name, bit in flags + masks:
            on = (c >> bit) & 1
            xx = self.put(y + 2, xx, "%s%d " % (name, on),
                          self.A(C_ON, curses.A_BOLD) if on else 0)
        bk = self.state.get("banked")
        if not bk:
            self.put(y + 3, x + 2, "mode: %s (%s)" % mn, 0, w - 4)
            self.put(y + 5, x + 2, "banked regs: off" if not self.banked else
                     "banked regs: n/a in this mode", 0, w - 4)
            return
        show_spsr = w >= 46 and self.s.spsr
        self.put(y + 3, x + 2, "mode  sp          lr          spsr" if show_spsr
                 else "mode  sp          lr", self.A(C_TITLE))
        for i, m in enumerate(BANKED_ORDER):
            yy = y + 4 + i
            if yy >= y + h - 1:
                break
            d = bk.get(m)
            cur = (m == mode) or (mode == 0x10 and m == 0x1F)
            xx = self.put(yy, x + 1, ">" if cur else " ", self.A(C_ON, curses.A_BOLD))
            # User and System mode share one SP and LR, so one row serves both:
            # it is labelled with whichever of the two the CPU is in.
            label = "USR" if (m == 0x1F and mode == 0x10) else MODES[m][0]
            xx = self.put(yy, xx, "%-5s" % label, curses.A_BOLD if cur else 0)
            if d is None:          # never read: entered User mode with no privileged stop
                self.put(yy, xx + 1, "    ?           ?", 0)
                continue
            a = self.A(C_CHANGED, curses.A_BOLD) if (m, "sp") in self.changed_banked else 0
            xx = self.put(yy, xx + 1, "0x%08X" % (d.get("sp") or 0), a)
            a = self.A(C_CHANGED, curses.A_BOLD) if (m, "lr") in self.changed_banked else 0
            xx = self.put(yy, xx + 2, "0x%08X" % (d.get("lr") or 0), a)
            if show_spsr:
                sp_ = d.get("spsr")
                a = self.A(C_CHANGED, curses.A_BOLD) if (m, "spsr") in self.changed_banked else 0
                self.put(yy, xx + 2, "    --    " if m not in SPSR_MODES else
                         "    ?     " if sp_ is None else "0x%08X" % sp_, a)
        if h >= 13 and 0x11 in bk:
            d = bk[0x11]
            v = ["%08X" % (d.get("r%d" % k) or 0) for k in range(8, 13)]
            xx = self.put(y + 10, x + 2, "FIQ r8-r12 ", self.A(C_TITLE))
            self.put(y + 10, xx, " ".join(v[:2]), 0, w - 2 - xx + x)
            self.put(y + 11, x + 2, " ".join(v[2:]), 0, w - 4)

    def draw_cp15(self, y, x, h, w):
        self.box(y, x, h, w, "System registers (CP15)")
        if not self.state:
            return
        r = self.state["regs"]
        inner = w - 4
        sc = r.get("SCTLR") or 0

        def onoff(bit):
            return "ON " if sc & (1 << bit) else "off"
        xx = self.put(y + 1, x + 2, "SCTLR ")
        self.put(y + 1, xx, "0x%08X" % sc, self.val_attr("SCTLR"))
        bits = [("MMU", 0), ("D$", 2), ("I$", 12), ("BP", 11), ("Align", 1)]
        xx = x + 2
        for name, bit in bits:
            on = sc & (1 << bit)
            xx = self.put(y + 2, xx, "%s %s  " % (name, onoff(bit).strip()),
                          self.A(C_ON, curses.A_BOLD) if on else 0, x + w - 1 - xx)
        self.put(y + 3, x + 2, "vectors: %s" % ("0xFFFF0000 (high)" if sc & (1 << 13)
                                                  else "VBAR"), 0, inner)
        pairs = [("VBAR", "MIDR"), ("TTBR0", "TTBCR"), ("DACR", "PAR"),
                 ("DFSR", "DFAR"), ("IFSR", "IFAR"), ("CPACR", "fpexc")]
        rows = []
        for a, b in pairs:
            if inner >= 37:
                rows.append([a, b])
            else:
                rows += [[a], [b]]
        yy = y + 4
        for row in rows:
            if yy >= y + h - 1:
                break
            xx = x + 2
            for name in row:
                if name not in r:
                    continue
                xx = self.put(yy, xx, "%-6s" % name.upper())
                xx = self.put(yy, xx, "0x%08X" % (r.get(name) or 0), self.val_attr(name))
                xx += 3
            yy += 1
        for name in ("DFSR", "IFSR"):
            v = r.get(name) or 0
            fs = (v & 0xF) | ((v >> 6) & 0x10)
            if v and fs in FAULTS and yy < y + h - 1:
                self.put(yy, x + 2, "%s: %s fault" % (name, FAULTS[fs]), self.A(C_ERR), inner)
                yy += 1

    def source_line(self, fr):
        path, line = fr.get("fullname"), to_int(fr.get("line", ""))
        if not path or not line:
            return None
        if path not in self.src_cache:
            try:
                with open(path, errors="replace") as f:
                    self.src_cache[path] = f.read().split("\n")
            except OSError:
                self.src_cache[path] = []
        lines = self.src_cache[path]
        return lines[line - 1].strip() if 0 < line <= len(lines) else None

    def draw_disasm(self, y, x, h, w):
        st = self.state
        fr = st["frame"] if st else {}
        title = "Disassembly"
        if fr.get("file"):
            title += "  %s:%s" % (fr["file"], fr.get("line", "?"))
        self.box(y, x, h, w, title)
        if not st:
            return
        rows = h - 2
        yy = y + 1
        src = self.source_line(fr)
        if src is not None:
            self.put(yy, x + 2, "src: " + src, self.A(C_SYM), w - 4)
            yy += 1
            rows -= 1
        if st["disasm_err"] and not st["disasm"]:
            self.put(yy, x + 2, st["disasm_err"], self.A(C_ERR), w - 4)
            return
        pc = st["regs"].get("pc") or 0
        thumb = bool((st["regs"].get("cpsr") or 0) & 0x20)
        ins = st["disasm"]
        idx = next((i for i, d in enumerate(ins) if d[0] == pc), 0)
        exp = []
        if self.explain_on:
            exp = self.explain_rows(3 if rows >= 9 else (2 if rows >= 5 else 0))
        rows -= len(exp)
        start = max(0, min(idx - max(1, rows // 3), len(ins) - rows))
        shown = ins[start:start + rows]
        raws = [fmt_raw(d[4], thumb, self.raw_mode) for d in shown]
        inner = w - 2
        raw_w = max([len(r) for r in raws] + [0])
        if self.raw_mode == "bin" and inner - (15 + raw_w + 2) < 24:
            # narrow panel: drop the nibble spaces (keep the gap between Thumb halfwords)
            raws = [r.replace("  ", "|").replace(" ", "").replace("|", " ") for r in raws]
            raw_w = max([len(r) for r in raws] + [0])
        # columns: bp(1) mark(2) addr(11) raw(raw_w+2) sym(?) instruction(>= 26)
        fixed = 1 + 3 + 11 + (raw_w + 2 if raw_w else 0)
        sym_w = max(0, min(20, inner - fixed - 26))
        if sym_w < 8:
            sym_w = 0
        for d, raw in zip(shown, raws):
            addr, func, off, text = d[:4]
            is_pc = addr == pc
            sym = ("<%s+%s>" % (func, off) if func else "")[:sym_w]
            segs = [("*" if addr in st["bps"] else " ", self.A(C_BP, curses.A_BOLD)),
                    ("=> " if is_pc else "   ", 0),
                    ("0x%08X " % addr, 0)]
            if raw_w:
                segs.append((raw.ljust(raw_w) + "  ", self.A(C_TITLE)))
            if sym_w:
                segs.append(((sym.ljust(sym_w) + " "), self.A(C_SYM)))
            segs.append((text, 0))
            if is_pc:
                line = "".join(t for t, _ in segs).ljust(inner)
                self.put(yy, x + 1, line, self.A(C_PC), inner)
                for k, (t, a) in enumerate(exp):
                    yy += 1
                    self.put(yy, x + 1, ("   \u21b3 " if k == 0 else "     ") + t, a, inner)
            else:
                xx = x + 1
                for t, a in segs:
                    xx = self.put(yy, xx, t, a, x + w - 1 - xx)
            yy += 1

    def draw_mem(self, y, x, h, w):
        st = self.state
        self.box(y, x, h, w, st["mem_title"] if st else "Stack")
        if not st:
            return
        if st["mem_err"]:
            self.put(y + 1, x + 2, st["mem_err"], self.A(C_ERR), w - 4)
            self.put(y + 2, x + 2, "(sp points to unmapped memory?)"
                     if not self.mem_expr else "", 0, w - 4)
            return
        words = st["mem"]
        rows = h - 2
        for i in range(rows):
            pair = words[i * 2:i * 2 + 2]
            if not pair:
                break
            yy = y + 1 + i
            mark = "sp>" if (i == 0 and not self.mem_expr) else "   "
            xx = self.put(yy, x + 1, mark, self.A(C_ON, curses.A_BOLD))
            xx = self.put(yy, xx, "%08X " % pair[0][0], self.A(C_SYM))
            for a, v in pair:
                attr = self.A(C_CHANGED, curses.A_BOLD) if a in self.changed_mem else 0
                xx = self.put(yy, xx + 1, "%08X" % v, attr)

    def draw_console(self, y, x, h, w):
        self.box(y, x, h, w, "GDB console" + ("  (scrolled)" if self.scroll else ""))
        lines = self.s.console
        rows = h - 2
        end = len(lines) - self.scroll
        if end < rows:
            end = min(len(lines), rows)
            self.scroll = len(lines) - end
        seg = lines[max(0, end - rows):end]
        attrs = {"error": self.A(C_ERR), "cmd": self.A(C_TITLE, curses.A_BOLD),
                 "ok": self.A(C_OK), "info": self.A(C_SYM)}
        for i, (text, kind) in enumerate(seg):
            self.put(y + 1 + i, x + 1, text, attrs.get(kind, 0), w - 2)

    def draw_uart(self, y, x, h, w):
        self.box(y, x, h, w, "UART output")
        rows = h - 2
        lines = self.uart_lines[-rows:]
        if lines and lines[-1] == "" and len(self.uart_lines) > rows:
            lines = self.uart_lines[-rows - 1:-1]
        for i, ln in enumerate(lines):
            self.put(y + 1 + i, x + 1, ln, 0, w - 2)

    def draw_all(self, H, W):
        self.box(0, 0, H - 2, W, "All registers  (Tab: back, PgUp/PgDn: scroll)")
        st = self.state
        if not st:
            return
        items = [(k, v) for k, v in st["raw"].items()]
        colw = 38
        ncol = max(1, (W - 2) // colw)
        rows_vis = H - 4
        nrows = (len(items) + ncol - 1) // ncol
        self.allscroll = max(0, min(self.allscroll, max(0, nrows - rows_vis)))
        for i, (k, v) in enumerate(items):
            col, row = i // nrows, i % nrows
            row -= self.allscroll
            if row < 0 or row >= rows_vis:
                continue
            yy, xx = 1 + row, 2 + col * colw
            xx = self.put(yy, xx, "%-15s" % k[:15], self.A(C_TITLE))
            n = st["regs"].get(k)
            if n is not None and isinstance(v, str) and re.match(r"^-?0x[0-9a-fA-F]+$", v.strip()):
                v = ("0x%016X" % n) if (n > 0xFFFFFFFF or re.match(r"^d\d+$", k)) else ("0x%08X" % n)
            self.put(yy, xx, str(v)[:colw - 17], self.val_attr(k))

    def draw_bottom(self, H, W):
        run = self.s.running
        tag = " RUNNING " if run else (" AUTO-STEP " if self.animate else " STOPPED ")
        xx = self.put(H - 2, 0, tag, self.A(C_RUN if (run or self.animate) else C_STATUS))
        keys = " F7 si  F8 ni  F5 cont  F6 stop  F9 reset  F12 explain  F1 help "
        self.put(H - 2, xx, (" " + self.status).ljust(W - xx), self.A(C_STATUS), W - xx)
        if len(self.status) + xx + len(keys) + 2 < W:
            self.put(H - 2, W - len(keys) - 1, keys, self.A(C_STATUS))
        prompt = "(gdb) "
        self.put(H - 1, 0, prompt, self.A(C_TITLE, curses.A_BOLD))
        room = W - len(prompt) - 1
        off = max(0, self.cur - room)
        self.put(H - 1, len(prompt), self.cmd[off:off + room])
        try:
            self.scr.move(H - 1, len(prompt) + self.cur - off)
        except curses.error:
            pass

    # ------------------------------------------------------------ loop
    def loop(self):
        self.refresh_state()
        dirty = True
        while not self.quit:
            if dirty:
                self.draw()
            ch = self.scr.getch()
            dirty = self.poll() or True
            if ch != -1:
                self.key(ch)
                while True:                 # drain typed-ahead keys quickly
                    ch = self.scr.getch() if not self.quit else -1
                    if ch == -1:
                        break
                    self.key(ch)


# =========================================================================
def find_tool(names):
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def find_reference(explicit):
    """Where the cheat sheet lives: --ref, $ARMVIEW_REF, next to this script, or ~/.local/share/armview."""
    here = os.path.dirname(os.path.realpath(__file__))
    for p in (explicit, os.environ.get("ARMVIEW_REF"), os.path.join(here, "isa-reference.md"),
              os.path.expanduser("~/.local/share/armview/isa-reference.md"), "isa-reference.md"):
        if p and os.path.isfile(p):
            return p
    return None


def main():
    ap = argparse.ArgumentParser(
        description="Live ARMv7 register viewer: runs QEMU + GDB and refreshes every "
                    "register each time the CPU stops.")
    ap.add_argument("elf", nargs="?", help="program to debug (ELF with symbols)")
    ap.add_argument("--bin", help="raw image for QEMU (default: made from the ELF with objcopy)")
    ap.add_argument("--machine", default="virt",
                    help="QEMU board and options (default: virt; use --machine "
                         "virt,virtualization=on to start in Hyp mode with the Virtualization Extensions)")
    ap.add_argument("--cpu", default="cortex-a15", help="QEMU CPU (default: cortex-a15)")
    ap.add_argument("--mem", default="128M", help="RAM size (default: 128M)")
    ap.add_argument("--qemu-arg", action="append", help="extra QEMU arguments (repeatable)")
    ap.add_argument("--gdb", help="GDB to use (default: gdb-multiarch, arm-none-eabi-gdb)")
    ap.add_argument("--qemu", help="QEMU to use (default: qemu-system-arm)")
    ap.add_argument("--objcopy", help="objcopy to use (default: arm-none-eabi-objcopy)")
    ap.add_argument("--pc-color", choices=sorted(PC_COLORS), default="green",
                    help="background of the next-instruction row (default: green)")
    ap.add_argument("--ref", help="cheat-sheet markdown to use for the reference lines "
                                  "(default: isa-reference.md next to armview, or $ARMVIEW_REF)")
    ap.add_argument("--no-explain", action="store_true",
                    help="start with the explanation lines hidden (toggle with :explain on)")
    ap.add_argument("--cache", action="store_true",
                    help="model the A15's L1I, L1D and L2 caches with a QEMU plugin "
                         "(tools/armcache.c, compiled on first use)")
    ap.add_argument("--l2", default="2M", metavar="SIZE",
                    help="L2 size for --cache (the chip maker picks it: 512K to 4M; default 2M)")
    ap.add_argument("--l2-ways", type=int, default=16, metavar="N",
                    help="L2 associativity for --cache (default 16)")
    ap.add_argument("--no-spsr", action="store_true",
                    help="don't read SPSRs (that runs one mrs instruction at pc and restores it)")
    ap.add_argument("--no-banked", action="store_true",
                    help="don't read banked SP/LR (that briefly switches CPSR.mode)")
    ap.add_argument("--version", action="version", version="armview " + VERSION)
    a = ap.parse_args()

    if not a.elf and not a.bin:
        ap.error("give an ELF file (recommended) or --bin IMAGE")
    if a.elf and not os.path.isfile(a.elf):
        ap.error("file not found: %s" % a.elf)
    if a.elf:
        with open(a.elf, "rb") as f:
            if f.read(4) != b"\x7fELF":
                ap.error("%s is not an ELF file. Pass the .elf (armview makes the .bin "
                         "itself), or use --bin for a raw image." % a.elf)
    a.ref = find_reference(a.ref)
    a.gdb = a.gdb or find_tool(["gdb-multiarch", "arm-none-eabi-gdb", "gdb"])
    a.qemu = a.qemu or find_tool(["qemu-system-arm"])
    a.objcopy = a.objcopy or find_tool(["arm-none-eabi-objcopy", "objcopy"])
    missing = [n for n, v in (("gdb-multiarch", a.gdb), ("qemu-system-arm", a.qemu)) if not v]
    if not a.bin and not a.objcopy:
        missing.append("arm-none-eabi-objcopy")
    if missing:
        sys.exit("armview: missing tools: %s\nInstall with:\n  sudo apt install "
                 "gcc-arm-none-eabi qemu-system-arm gdb-multiarch" % ", ".join(missing))

    s = Session(a)
    try:
        try:
            s.start()
        except (RuntimeError, GdbError) as e:
            s.pump(0.3)
            for text, _ in s.console[-15:]:
                print(text)
            sys.exit("armview: %s" % e)
        curses.wrapper(lambda scr: UI(scr, s, a).loop())
    except KeyboardInterrupt:
        pass
    finally:
        s.close()


if __name__ == "__main__":
    main()
