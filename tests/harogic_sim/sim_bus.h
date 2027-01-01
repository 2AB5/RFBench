/* Virtual RF bus shared by the simulated HAROGIC instruments.
 *
 * The simulated generator (h2_sim.c) publishes what its RF connector carries; the simulated
 * analyzer (htra_sim.cpp) adds every published signal to its input, in sweeps and in IQ. The
 * bus is a small memory-mapped file, so it connects instruments in one process or in several
 * (e.g. the app with the analyzer and an rfbench-server with the generator).
 *
 *   HAROGIC_SIM_BUS   path of the bus file (default /tmp/harogic-sim-bus-<uid>), or "off"
 *
 * Header-only, C and C++. Each slot is written under a sequence lock (odd while writing); a
 * slot whose writer process has gone is ignored, so a crashed generator leaves no ghost signal.
 */

#ifndef HAROGIC_SIM_BUS_H
#define HAROGIC_SIM_BUS_H

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

#define SIMBUS_MAGIC 0x48534231u /* "HSB1" */
#define SIMBUS_VERSION 1u
#define SIMBUS_SLOTS 8
#define SIMBUS_MAX_POINTS (1u << 20) /* IQ points kept per waveform */
#define SIMBUS_MODE_CW 0u
#define SIMBUS_MODE_PLAYBACK 2u

typedef struct {
    uint32_t seq;   /* sequence lock: odd while the writer updates the slot */
    int32_t pid;    /* writer process, 0 = free */
    uint64_t owner; /* writer's device uid and channel */
    uint32_t on, mode;
    double fc, level_dbm, srate;
    uint32_t points; /* waveform points (playback) */
    uint32_t wave_gen; /* changes whenever the waveform changes */
    int16_t iq[2 * SIMBUS_MAX_POINTS];
} SimBusSlot;

typedef struct {
    uint32_t magic, version;
    SimBusSlot slot[SIMBUS_SLOTS];
} SimBus;

static inline const char* simbus_path(char* buf, size_t n) {
    const char* p = getenv("HAROGIC_SIM_BUS");
    if (p && strcmp(p, "off") == 0) return NULL;
    if (p && *p) return p;
    snprintf(buf, n, "/tmp/harogic-sim-bus-%u", (unsigned)getuid());
    return buf;
}

/* Map the bus (creating it if needed); NULL when disabled or unavailable. */
static inline SimBus* simbus_open(void) {
    char buf[256];
    const char* path = simbus_path(buf, sizeof buf);
    if (!path) return NULL;
    int fd = open(path, O_RDWR | O_CREAT, 0600);
    if (fd < 0) return NULL;
    struct stat st;
    if (fstat(fd, &st) != 0 || (st.st_size != (off_t)sizeof(SimBus) && ftruncate(fd, sizeof(SimBus)) != 0)) {
        close(fd);
        return NULL;
    }
    void* m = mmap(NULL, sizeof(SimBus), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    close(fd);
    if (m == MAP_FAILED) return NULL;
    SimBus* bus = (SimBus*)m;
    uint32_t zero = 0;
    /* first user initialises (a fresh file is all zeros) */
    if (__atomic_compare_exchange_n(&bus->magic, &zero, SIMBUS_MAGIC, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
        bus->version = SIMBUS_VERSION;
    if (bus->magic != SIMBUS_MAGIC || bus->version != SIMBUS_VERSION) {
        munmap(m, sizeof(SimBus));
        return NULL;
    }
    return bus;
}

static inline void simbus_close(SimBus* bus) {
    if (bus) munmap((void*)bus, sizeof(SimBus));
}

static inline int simbus_alive(int32_t pid) {
    return pid > 0 && (kill(pid, 0) == 0 || errno == EPERM);
}

/* ---- writer (generator) ------------------------------------------------------------------- */

static inline SimBusSlot* simbus_claim(SimBus* bus, uint64_t owner) {
    if (!bus) return NULL;
    int32_t me = (int32_t)getpid();
    for (int i = 0; i < SIMBUS_SLOTS; i++)
        if (bus->slot[i].pid == me && bus->slot[i].owner == owner) return &bus->slot[i];
    for (int i = 0; i < SIMBUS_SLOTS; i++) {
        SimBusSlot* s = &bus->slot[i];
        int32_t pid = __atomic_load_n(&s->pid, __ATOMIC_ACQUIRE);
        if (pid != 0 && simbus_alive(pid)) continue;
        if (__atomic_compare_exchange_n(&s->pid, &pid, me, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            s->owner = owner;
            s->on = 0;
            return s;
        }
    }
    return NULL; /* bus full */
}

/* Publish a slot's state; iq may be NULL when the waveform is unchanged (same wave_gen). */
static inline void simbus_publish(SimBusSlot* s, int on, uint32_t mode, double fc, double level_dbm, double srate,
                                  const int16_t* iq, uint32_t points, uint32_t wave_gen) {
    if (!s) return;
    __atomic_add_fetch(&s->seq, 1, __ATOMIC_ACQ_REL); /* odd: writing */
    s->on = on ? 1u : 0u;
    s->mode = mode;
    s->fc = fc;
    s->level_dbm = level_dbm;
    s->srate = srate;
    if (mode == SIMBUS_MODE_PLAYBACK && iq && points) {
        if (points > SIMBUS_MAX_POINTS) points = SIMBUS_MAX_POINTS;
        if (s->wave_gen != wave_gen || s->points != points) memcpy(s->iq, iq, (size_t)points * 4);
        s->points = points;
        s->wave_gen = wave_gen;
    } else if (mode != SIMBUS_MODE_PLAYBACK) {
        s->points = 0;
    }
    __atomic_add_fetch(&s->seq, 1, __ATOMIC_ACQ_REL); /* even: done */
}

static inline void simbus_release(SimBusSlot* s) {
    if (!s) return;
    simbus_publish(s, 0, SIMBUS_MODE_CW, 0, -200, 0, NULL, 0, 0);
    __atomic_store_n(&s->pid, 0, __ATOMIC_RELEASE);
}

/* ---- reader (analyzer) -------------------------------------------------------------------- */

/* A signal at the analyzer input. For playback the waveform (normalised, |w| <= 1) and its
 * spectral lines (frequency offset, fraction of the total power) are cached per slot. */
typedef struct {
    int on;
    uint32_t mode;
    double fc, level_dbm, srate;
    /* cache */
    int32_t pid;
    uint32_t wave_gen, points;
    float* wave; /* interleaved I/Q, normalised */
    int nlines;
    double* line_f;   /* offset from fc, ascending */
    double* line_p;   /* fraction of total power */
    double papr;      /* peak / average power of the waveform (1 for CW) */
    double occ_bw;    /* bandwidth holding 99 % of the power, Hz */
} SimBusSignal;

static inline void simbus_fft(double* re, double* im, int n) {
    for (int i = 1, j = 0; i < n; i++) {
        int bit = n >> 1;
        for (; j & bit; bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) {
            double t = re[i]; re[i] = re[j]; re[j] = t;
            t = im[i]; im[i] = im[j]; im[j] = t;
        }
    }
    for (int len = 2; len <= n; len <<= 1) {
        double a = -2 * M_PI / len;
        for (int i = 0; i < n; i += len)
            for (int k = 0; k < len / 2; k++) {
                double wr = cos(a * k), wi = sin(a * k);
                double ur = re[i + k], ui = im[i + k];
                double vr = re[i + k + len / 2] * wr - im[i + k + len / 2] * wi;
                double vi = re[i + k + len / 2] * wi + im[i + k + len / 2] * wr;
                re[i + k] = ur + vr; im[i + k] = ui + vi;
                re[i + k + len / 2] = ur - vr; im[i + k + len / 2] = ui - vi;
            }
    }
}

/* Spectral lines of a looping waveform: the DFT of whole loops, reduced to at most 4096
 * lines by summing neighbours; lines under -120 dB of the total are dropped. */
static inline void simbus_lines(SimBusSignal* g) {
    free(g->line_f); free(g->line_p);
    g->line_f = g->line_p = NULL;
    g->nlines = 0;
    uint32_t n = g->points;
    if (n == 0) return;
    int L = 1;
    while ((uint32_t)(L * 2) <= n && L < 65536) L *= 2;
    double* re = (double*)calloc(L, sizeof(double));
    double* im = (double*)calloc(L, sizeof(double));
    double* acc = (double*)calloc(L, sizeof(double));
    int segs = 0;
    /* Hann-windowed segments (Welch); Parseval: sum(P) = mean |w|^2 */
    double wsum = 0;
    for (int k = 0; k < L; k++) { double w = 0.5 - 0.5 * cos(2 * M_PI * k / L); wsum += w * w; }
    for (uint32_t start = 0; start + L <= n && segs < 64; start += L / 2, segs++) {
        for (int k = 0; k < L; k++) {
            double w = 0.5 - 0.5 * cos(2 * M_PI * k / L);
            re[k] = g->wave[2 * (start + k)] * w;
            im[k] = g->wave[2 * (start + k) + 1] * w;
        }
        simbus_fft(re, im, L);
        for (int k = 0; k < L; k++) acc[k] += re[k] * re[k] + im[k] * im[k];
    }
    int group = L > 4096 ? L / 4096 : 1;
    unsigned m = (unsigned)(L / group) & 0x1FFFu; /* 1 .. 4096 lines */
    g->line_f = (double*)malloc(m * sizeof(double));
    g->line_p = (double*)malloc(m * sizeof(double));
    double total = 0;
    for (int k = 0; k < L; k++) total += acc[k];
    for (int j = 0; j < (int)m; j++) {
        double p = 0, fw = 0;
        for (int q = 0; q < group; q++) {
            int k = (j * group + q + L / 2) % L; /* start from the most negative frequency */
            double f = (double)(k < L / 2 ? k : k - L) * g->srate / L;
            p += acc[k];
            fw += acc[k] * f;
        }
        if (total > 0 && p > total * 1e-12) {
            double f0 = (double)((j * group + L / 2) % L < L / 2 ? (j * group + L / 2) % L
                                                               : (j * group + L / 2) % L - L) * g->srate / L;
            g->line_f[g->nlines] = p > 0 ? fw / p : f0;
            g->line_p[g->nlines] = p / (segs * (double)L * wsum);
            g->nlines++;
        }
    }
    free(re); free(im); free(acc);
    /* peak-to-average ratio and 99 % occupied bandwidth, for the peak detector */
    double mean = 0, peak = 0;
    for (uint32_t k = 0; k < n; k++) {
        double p2 = (double)g->wave[2 * k] * g->wave[2 * k] + (double)g->wave[2 * k + 1] * g->wave[2 * k + 1];
        mean += p2;
        if (p2 > peak) peak = p2;
    }
    mean /= n;
    g->papr = mean > 0 ? peak / mean : 1.0;
    double sum = 0, lo = 0, hi = 0, cum = 0;
    for (int j = 0; j < g->nlines; j++) sum += g->line_p[j];
    for (int j = 0; j < g->nlines; j++) {
        cum += g->line_p[j];
        if (cum < 0.005 * sum) lo = g->line_f[j];
        if (cum <= 0.995 * sum) hi = g->line_f[j];
    }
    g->occ_bw = hi > lo ? hi - lo : g->srate / L;
}

/* How much more than the average spectrum a peak detector shows for this signal at a given
 * resolution bandwidth: the full peak-to-average ratio once the RBW spans the signal, the
 * average spectrum when it is much narrower, in proportion in between. */
static inline double simbus_peak_factor(const SimBusSignal* g, double rbw) {
    if (g->papr <= 1.0 || g->occ_bw <= 0) return 1.0;
    double f = g->papr * rbw / g->occ_bw;
    return f < 1.0 ? 1.0 : (f > g->papr ? g->papr : f);
}

/* Refresh `sig[SIMBUS_SLOTS]` from the bus (cheap when nothing changed). */
static inline void simbus_read(SimBus* bus, SimBusSignal* sig) {
    for (int i = 0; i < SIMBUS_SLOTS; i++) sig[i].on = 0;
    if (!bus) return;
    for (int i = 0; i < SIMBUS_SLOTS; i++) {
        SimBusSlot* s = &bus->slot[i];
        SimBusSignal* g = &sig[i];
        for (int attempt = 0; attempt < 100; attempt++) {
            uint32_t q1 = __atomic_load_n(&s->seq, __ATOMIC_ACQUIRE);
            if (q1 & 1) { usleep(50); continue; }
            int32_t pid = s->pid;
            int on = s->on && pid && simbus_alive(pid);
            uint32_t mode = s->mode, gen = s->wave_gen, points = s->points;
            double fc = s->fc, level = s->level_dbm, srate = s->srate;
            int refresh = on && mode == SIMBUS_MODE_PLAYBACK && points &&
                          (g->pid != pid || g->wave_gen != gen || g->points != points || !g->wave);
            float* wave = NULL;
            if (refresh) {
                wave = (float*)malloc((size_t)points * 2 * sizeof(float));
                for (uint32_t k = 0; k < 2 * points; k++) wave[k] = s->iq[k] / 32767.0f;
            }
            __atomic_thread_fence(__ATOMIC_ACQUIRE);
            if (__atomic_load_n(&s->seq, __ATOMIC_ACQUIRE) != q1) { free(wave); continue; }
            g->on = on;
            g->mode = mode;
            g->fc = fc;
            g->level_dbm = level;
            if (refresh) {
                free(g->wave);
                g->wave = wave;
                g->points = points;
                g->wave_gen = gen;
                g->pid = pid;
                g->srate = srate;
                simbus_lines(g);
            } else if (g->srate != srate && mode == SIMBUS_MODE_PLAYBACK && g->wave) {
                g->srate = srate;
                simbus_lines(g);
            }
            break;
        }
    }
}

static inline void simbus_free_signals(SimBusSignal* sig) {
    for (int i = 0; i < SIMBUS_SLOTS; i++) {
        free(sig[i].wave); free(sig[i].line_f); free(sig[i].line_p);
        memset(&sig[i], 0, sizeof(SimBusSignal));
    }
}

#endif
