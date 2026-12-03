/*
 * armcache.c - a cache model for armview, as a QEMU TCG plugin
 *
 * QEMU doesn't model caches: every access goes straight to memory. This
 * plugin watches every instruction fetch and data access the emulated CPU
 * makes and runs them through a model of the Cortex-A15's caches:
 *
 *   L1I   32 KB, 2-way, 64-byte lines   (instruction fetches)
 *   L1D   32 KB, 2-way, 64-byte lines   (loads and stores)
 *   L2    unified, size set by the chip maker (default here 2 MB, 16-way)
 *
 * LRU replacement, write-back + write-allocate, L1 and L2 non-inclusive.
 *
 * It is a model running BESIDE the emulation: it counts hits, misses and
 * write-backs, but never changes what the program reads. Stale-data bugs
 * (missing clean/invalidate) still won't show up as wrong values.
 *
 * Results go into a small shared-memory file that armview reads whenever the
 * CPU stops. armview also writes into it: the SCTLR value (QEMU 8.2's plugin
 * API can't read registers, so the plugin can't see whether caches are on)
 * and the register value used by the next cache-maintenance instruction.
 *
 * Build (armview does this itself on first use):
 *   gcc -O2 -shared -fPIC -I<qemu>/include -o armcache.so armcache.c
 * Run:
 *   qemu-system-arm ... -plugin ./armcache.so,out=FILE[,l1i=32768:2:64][,l1d=...][,l2=2097152:16:64]
 *
 * The file layout is shared with armview.py (class CacheModel): every field
 * is a little-endian uint64_t. Change both together.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <qemu-plugin.h>

QEMU_PLUGIN_EXPORT int qemu_plugin_version = QEMU_PLUGIN_VERSION;

#define MAGIC     0x45484341434d5241ULL     /* "ARMCACHE" */
#define VERSION   1
#define MAXEV     8
#define NONE      0xFFFFFFFFFFFFFFFFULL

enum { C_L1I, C_L1D, C_L2 };
enum { K_FETCH = 1, K_LOAD, K_STORE, K_MAINT, K_SCTLR };
enum {                                       /* per-level results in an event */
    R_NONE = 0, R_HIT, R_MISS, R_UNCACHED,
    R_CLEANED = 5,      /* dirty line written to the next level */
    R_INVAL,            /* line dropped */
    R_CLEAN_INVAL,      /* written back, then dropped */
    R_NOTHING,          /* line not present, or already clean */
    R_DISCARDED,        /* dirty line dropped WITHOUT writing back: data lost */
    R_UNKNOWN,          /* register value unknown (ran without stepping): not modelled */
};
enum {                                       /* maintenance operations */
    OP_ICIALLU = 1, OP_ICIALLUIS, OP_ICIMVAU, OP_DCIMVAC, OP_DCISW, OP_DCCMVAC,
    OP_DCCSW, OP_DCCMVAU, OP_DCCIMVAC, OP_DCCISW, OP_BPIALL, OP_BPIALLIS,
    OP_BPIMVA, OP_SCTLR = 100,
};

typedef struct { uint64_t size, ways, line, sets, line_shift, off; } geom_t;
typedef struct { uint64_t acc, hit, miss, wb; } stats_t;
typedef struct {
    uint64_t kind, addr, arg;                /* arg: size in bytes, or the op */
    uint64_t l1, l2;                         /* R_* results */
    uint64_t set1, way1, evict1;             /* L1 line used; line it evicted or NONE */
    uint64_t set2, way2, evict2;             /* same for L2 */
    uint64_t flags;                          /* bit0: evict1 was dirty, bit1: evict2 dirty */
} event_t;
typedef struct {
    uint64_t magic, version, total;
    geom_t g[3];
    /* written by armview */
    uint64_t mode;                           /* 0: follow SCTLR, 1: caches always on */
    uint64_t sctlr;
    uint64_t paused;
    uint64_t pend_pc, pend_val, pend_valid;  /* value for the maintenance op at pend_pc */
    /* written by the plugin */
    stats_t s[3];
    uint64_t insns, unc_i, unc_d, mem_wb, maint_done, maint_skipped, sctlr_stale, seq;
    uint64_t last_pc, nev;
    event_t ev[MAXEV];
} shm_t;
typedef struct { uint64_t addr, valid, dirty, lru; } line_t;

static shm_t *sh;
static line_t *lines[3];
static uint64_t clk;

/* ------------------------------------------------------------ the model */
static line_t *set_of(int c, uint64_t addr, uint64_t *set)
{
    geom_t *g = &sh->g[c];
    *set = (addr >> g->line_shift) & (g->sets - 1);
    return &lines[c][*set * g->ways];
}

static event_t *new_event(uint64_t kind, uint64_t addr, uint64_t arg)
{
    if (sh->nev >= MAXEV)
        return NULL;
    event_t *e = &sh->ev[sh->nev++];
    memset(e, 0, sizeof *e);
    e->kind = kind; e->addr = addr; e->arg = arg;
    e->evict1 = e->evict2 = NONE;
    return e;
}

/* L2 access: a fill after an L1 miss (write = 0), or a dirty line written
 * back from L1 (write = 1). Returns R_HIT or R_MISS. */
static uint64_t l2_access(uint64_t addr, int write, event_t *e)
{
    uint64_t set;
    line_t *s = set_of(C_L2, addr, &set);
    uint64_t base = addr & ~(sh->g[C_L2].line - 1), ways = sh->g[C_L2].ways;
    sh->s[C_L2].acc++;
    for (uint64_t w = 0; w < ways; w++) {
        if (s[w].valid && s[w].addr == base) {
            sh->s[C_L2].hit++;
            s[w].lru = ++clk;
            if (write)
                s[w].dirty = 1;
            if (e) { e->set2 = set; e->way2 = w; }
            return R_HIT;
        }
    }
    sh->s[C_L2].miss++;
    uint64_t v = 0;
    for (uint64_t w = 0; w < ways; w++) {
        if (!s[w].valid) { v = w; break; }
        if (s[w].lru < s[v].lru) v = w;
    }
    if (s[v].valid) {
        if (s[v].dirty) { sh->s[C_L2].wb++; sh->mem_wb++; }
        if (e) { e->evict2 = s[v].addr; if (s[v].dirty) e->flags |= 2; }
    }
    s[v].addr = base; s[v].valid = 1; s[v].dirty = write; s[v].lru = ++clk;
    if (e) { e->set2 = set; e->way2 = v; }
    return R_MISS;
}

/* L1 access (c = C_L1I or C_L1D). Fills its event's l1/l2 fields. */
static void l1_access(int c, uint64_t addr, int write, event_t *e)
{
    uint64_t set;
    line_t *s = set_of(c, addr, &set);
    uint64_t base = addr & ~(sh->g[c].line - 1), ways = sh->g[c].ways;
    sh->s[c].acc++;
    for (uint64_t w = 0; w < ways; w++) {
        if (s[w].valid && s[w].addr == base) {
            sh->s[c].hit++;
            s[w].lru = ++clk;
            if (write)
                s[w].dirty = 1;
            if (e) { e->l1 = R_HIT; e->set1 = set; e->way1 = w; }
            return;
        }
    }
    sh->s[c].miss++;
    uint64_t v = 0;
    for (uint64_t w = 0; w < ways; w++) {
        if (!s[w].valid) { v = w; break; }
        if (s[w].lru < s[v].lru) v = w;
    }
    if (s[v].valid) {
        if (e) e->evict1 = s[v].addr;
        if (s[v].dirty) {                    /* write-back to L2 */
            sh->s[c].wb++;
            l2_access(s[v].addr, 1, NULL);
            if (e) e->flags |= 1;
        }
    }
    uint64_t r2 = l2_access(base, 0, e);     /* line fill from L2 */
    s[v].addr = base; s[v].valid = 1; s[v].dirty = write; s[v].lru = ++clk;
    if (e) { e->l1 = R_MISS; e->l2 = r2; e->set1 = set; e->way1 = v; }
}

static int d_cacheable(void)
{
    /* ARMv7: with the MMU off, data accesses are Strongly-ordered (uncached)
     * whatever SCTLR.C says. Page attributes aren't visible to the plugin, so
     * every Normal-memory access counts as cacheable once M and C are set. */
    return sh->mode == 1 || ((sh->sctlr & 1) && (sh->sctlr & 4));
}

static int i_cacheable(void)
{
    return sh->mode == 1 || (sh->sctlr & (1 << 12));
}

/* ---------------------------------------------------- cache maintenance */
static line_t *find_line(int c, uint64_t addr, uint64_t *set, uint64_t *way)
{
    line_t *s = set_of(c, addr, set);
    uint64_t base = addr & ~(sh->g[c].line - 1);
    for (uint64_t w = 0; w < sh->g[c].ways; w++)
        if (s[w].valid && s[w].addr == base) { *way = w; return &s[w]; }
    return NULL;
}

/* apply clean and/or invalidate to one line; returns an R_* code */
static uint64_t maint_line(int c, line_t *l, int clean, int inval)
{
    if (!l || !l->valid)
        return R_NOTHING;
    uint64_t r = R_NOTHING;
    if (l->dirty && clean) {
        sh->s[c].wb++;
        if (c == C_L2)
            sh->mem_wb++;
        else
            l2_access(l->addr, 1, NULL);
        l->dirty = 0;
        r = R_CLEANED;
    }
    if (inval) {
        r = (r == R_CLEANED) ? R_CLEAN_INVAL : (l->dirty ? R_DISCARDED : R_INVAL);
        l->valid = l->dirty = 0;
    }
    return r;
}

static void maint_mva(int c, uint64_t pa, int clean, int inval, event_t *e, int lvl)
{
    uint64_t set = 0, way = 0;
    line_t *l = find_line(c, pa, &set, &way);
    uint64_t r = maint_line(c, l, clean, inval);
    if (!e)
        return;
    if (lvl == 1) { e->l1 = r; e->set1 = set; e->way1 = l ? way : NONE; }
    else          { e->l2 = r; e->set2 = set; e->way2 = l ? way : NONE; }
}

static void maint_setway(uint64_t val, int clean, int inval, event_t *e)
{
    uint64_t level = (val >> 1) & 7;
    int c = level == 0 ? C_L1D : level == 1 ? C_L2 : -1;
    if (c < 0)
        return;
    geom_t *g = &sh->g[c];
    unsigned a = 0;
    while ((1ULL << a) < g->ways) a++;
    uint64_t way = a ? (val & 0xFFFFFFFF) >> (32 - a) : 0;
    uint64_t set = (val >> g->line_shift) & (g->sets - 1);
    line_t *l = (way < g->ways) ? &lines[c][set * g->ways + way] : NULL;
    uint64_t r = maint_line(c, l, clean, inval);
    if (e) {
        if (c == C_L1D) { e->l1 = r; e->set1 = set; e->way1 = way; }
        else            { e->l2 = r; e->set2 = set; e->way2 = way; }
    }
}

static void do_maint(uint64_t op, uint64_t val, int known, event_t *e)
{
    if (op == OP_BPIALL || op == OP_BPIALLIS || op == OP_BPIMVA)
        return;                              /* branch predictor: not modelled */
    if (op == OP_ICIALLU || op == OP_ICIALLUIS) {
        geom_t *g = &sh->g[C_L1I];
        for (uint64_t i = 0; i < g->sets * g->ways; i++)
            lines[C_L1I][i].valid = 0;
        if (e) e->l1 = R_INVAL;
        sh->maint_done++;
        return;
    }
    if (!known) {
        sh->maint_skipped++;
        if (e) e->l1 = e->l2 = R_UNKNOWN;
        return;
    }
    sh->maint_done++;
    switch (op) {
    case OP_ICIMVAU:  maint_mva(C_L1I, val, 0, 1, e, 1); break;
    case OP_DCIMVAC:  maint_mva(C_L1D, val, 0, 1, e, 1); maint_mva(C_L2, val, 0, 1, e, 2); break;
    case OP_DCCMVAC:  maint_mva(C_L1D, val, 1, 0, e, 1); maint_mva(C_L2, val, 1, 0, e, 2); break;
    case OP_DCCMVAU:  maint_mva(C_L1D, val, 1, 0, e, 1); break;   /* A15: PoU is L2 */
    case OP_DCCIMVAC: maint_mva(C_L1D, val, 1, 1, e, 1); maint_mva(C_L2, val, 1, 1, e, 2); break;
    case OP_DCISW:    maint_setway(val, 0, 1, e); break;
    case OP_DCCSW:    maint_setway(val, 1, 0, e); break;
    case OP_DCCISW:   maint_setway(val, 1, 1, e); break;
    }
}

/* MCR p15, 0, Rt, CRn, CRm, opc2 -> OP_* (0 if not a cache op or SCTLR write) */
static uint64_t decode_cp15(unsigned opc1, unsigned crn, unsigned crm, unsigned opc2)
{
    if (opc1 != 0)
        return 0;
    if (crn == 1 && crm == 0 && opc2 == 0)
        return OP_SCTLR;
    if (crn != 7)
        return 0;
    switch (crm << 4 | opc2) {
    case 0x50: return OP_ICIALLU;
    case 0x10: return OP_ICIALLUIS;
    case 0x51: return OP_ICIMVAU;
    case 0x56: return OP_BPIALL;
    case 0x16: return OP_BPIALLIS;
    case 0x57: return OP_BPIMVA;
    case 0x61: return OP_DCIMVAC;
    case 0x62: return OP_DCISW;
    case 0xa1: return OP_DCCMVAC;
    case 0xa2: return OP_DCCSW;
    case 0xb1: return OP_DCCMVAU;
    case 0xe1: return OP_DCCIMVAC;
    case 0xe2: return OP_DCCISW;
    }
    return 0;
}

static uint64_t decode_insn(const uint8_t *p, size_t n)
{
    if (!p || n != 4)
        return 0;
    uint32_t w = p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;
    /* ARM: cond 1110 opc1 0 CRn Rt 1111 opc2 1 CRm */
    if ((w & 0x0F100F10) == 0x0E000F10 && (w >> 28) != 0xF)
        return decode_cp15((w >> 21) & 7, (w >> 16) & 15, w & 15, (w >> 5) & 7);
    /* Thumb-2: 1110 1110 opc1 0 CRn | Rt 1111 opc2 1 CRm (first halfword first) */
    uint32_t h1 = w & 0xFFFF, h2 = w >> 16;
    if ((h1 & 0xFF10) == 0xEE00 && (h2 & 0x0F10) == 0x0F10)
        return decode_cp15((h1 >> 5) & 7, h1 & 15, h2 & 15, (h2 >> 5) & 7);
    return 0;
}

/* ----------------------------------------------------------- callbacks */
static void on_insn(unsigned int vcpu, void *u)
{
    if (sh->paused)
        return;
    uint64_t pc = (uintptr_t)u;
    sh->insns++;
    sh->nev = 0;
    sh->last_pc = pc;
    event_t *e = new_event(K_FETCH, pc, 0);
    if (i_cacheable()) {
        l1_access(C_L1I, pc, 0, e);
    } else {
        sh->unc_i++;
        if (e) e->l1 = R_UNCACHED;
    }
}

static void on_maint(unsigned int vcpu, void *u)
{
    if (sh->paused)
        return;
    uint64_t pc = (uintptr_t)u >> 8, op = (uintptr_t)u & 0xFF;
    int known = sh->pend_valid && sh->pend_pc == pc;
    uint64_t val = known ? sh->pend_val : NONE;
    if (known)
        sh->pend_valid = 0;
    if (op == OP_SCTLR) {
        new_event(K_SCTLR, val, op);
        if (known) sh->sctlr = val;
        else       sh->sctlr_stale = 1;      /* armview corrects it at the next stop */
        return;
    }
    do_maint(op, val, known, new_event(K_MAINT, val, op));
}

static void data_access(uint64_t addr, uint64_t size, int write)
{
    event_t *e = new_event(write ? K_STORE : K_LOAD, addr, size);
    if (!d_cacheable()) {
        sh->unc_d++;
        if (e) e->l1 = R_UNCACHED;
        return;
    }
    l1_access(C_L1D, addr, write, e);
}

static void on_mem(unsigned int vcpu, qemu_plugin_meminfo_t info, uint64_t va, void *u)
{
    if (sh->paused)
        return;
    struct qemu_plugin_hwaddr *hw = qemu_plugin_get_hwaddr(info, va);
    if (hw && qemu_plugin_hwaddr_is_io(hw))
        return;                              /* device registers (UART...) are never cached */
    uint64_t pa = hw ? qemu_plugin_hwaddr_phys_addr(hw) : va;
    uint64_t size = 1ULL << qemu_plugin_mem_size_shift(info);
    int write = qemu_plugin_mem_is_store(info);
    uint64_t line = sh->g[C_L1D].line;
    uint64_t first = pa & ~(line - 1), last = (pa + size - 1) & ~(line - 1);
    data_access(pa, size, write);
    if (last != first)                       /* unaligned access across two lines */
        data_access(last, size, write);
}

static void on_tb(qemu_plugin_id_t id, struct qemu_plugin_tb *tb)
{
    for (size_t i = 0; i < qemu_plugin_tb_n_insns(tb); i++) {
        struct qemu_plugin_insn *in = qemu_plugin_tb_get_insn(tb, i);
        uint64_t pc = qemu_plugin_insn_vaddr(in);
        qemu_plugin_register_vcpu_insn_exec_cb(in, on_insn, QEMU_PLUGIN_CB_NO_REGS,
                                               (void *)(uintptr_t)pc);
        const uint8_t *bytes = qemu_plugin_insn_haddr(in);
#if QEMU_PLUGIN_VERSION == 1
        if (!bytes)
            bytes = qemu_plugin_insn_data(in);
#endif
        uint64_t op = decode_insn(bytes, qemu_plugin_insn_size(in));
        if (op)
            qemu_plugin_register_vcpu_insn_exec_cb(in, on_maint, QEMU_PLUGIN_CB_NO_REGS,
                                                   (void *)(uintptr_t)(pc << 8 | op));
        qemu_plugin_register_vcpu_mem_cb(in, on_mem, QEMU_PLUGIN_CB_NO_REGS,
                                         QEMU_PLUGIN_MEM_RW, NULL);
    }
}

/* -------------------------------------------------------------- setup */
static int parse_geom(const char *s, geom_t *g)
{
    unsigned long long size, ways, line;
    if (sscanf(s, "%llu:%llu:%llu", &size, &ways, &line) != 3)
        return -1;
    if (!size || !ways || !line || (line & (line - 1)) || size % (ways * line))
        return -1;
    g->size = size; g->ways = ways; g->line = line;
    g->sets = size / (ways * line);
    if (g->sets & (g->sets - 1))
        return -1;
    g->line_shift = 0;
    while ((1ULL << g->line_shift) < line) g->line_shift++;
    return 0;
}

QEMU_PLUGIN_EXPORT int qemu_plugin_install(qemu_plugin_id_t id, const qemu_info_t *info,
                                           int argc, char **argv)
{
    const char *out = NULL;
    geom_t g[3];
    parse_geom("32768:2:64", &g[C_L1I]);
    parse_geom("32768:2:64", &g[C_L1D]);
    parse_geom("2097152:16:64", &g[C_L2]);
    for (int i = 0; i < argc; i++) {
        const char *a = argv[i];
        int bad = 0;
        if (!strncmp(a, "out=", 4))       out = a + 4;
        else if (!strncmp(a, "l1i=", 4))  bad = parse_geom(a + 4, &g[C_L1I]);
        else if (!strncmp(a, "l1d=", 4))  bad = parse_geom(a + 4, &g[C_L1D]);
        else if (!strncmp(a, "l2=", 3))   bad = parse_geom(a + 3, &g[C_L2]);
        else bad = 1;
        if (bad) {
            fprintf(stderr, "armcache: bad option '%s' (sizes: bytes:ways:line, powers of two)\n", a);
            return -1;
        }
    }
    if (!out) {
        fprintf(stderr, "armcache: needs out=FILE\n");
        return -1;
    }
    uint64_t off = (sizeof(shm_t) + 4095) & ~4095ULL;
    for (int c = 0; c < 3; c++) {
        g[c].off = off;
        off += g[c].sets * g[c].ways * sizeof(line_t);
    }
    int fd = open(out, O_RDWR | O_CREAT, 0600);
    if (fd < 0 || ftruncate(fd, off) != 0) {
        fprintf(stderr, "armcache: can't create %s: %s\n", out, strerror(errno));
        return -1;
    }
    void *m = mmap(NULL, off, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (m == MAP_FAILED) {
        fprintf(stderr, "armcache: mmap failed: %s\n", strerror(errno));
        return -1;
    }
    memset(m, 0, off);
    sh = m;
    memcpy(sh->g, g, sizeof g);
    for (int c = 0; c < 3; c++)
        lines[c] = (line_t *)((char *)m + g[c].off);
    sh->total = off;
    sh->version = VERSION;
    sh->magic = MAGIC;                       /* last: armview waits for it */
    qemu_plugin_register_vcpu_tb_trans_cb(id, on_tb);
    return 0;
}
