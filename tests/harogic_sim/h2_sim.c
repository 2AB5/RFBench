/* Simulated HAROGIC H2 signal generator: a stand-in for libh2api.so for tests without hardware.
 *
 * Built against HAROGIC's own h2_api.h (not included in this repository), so every structure has
 * the vendor layout, and loaded by HAROGIC's own h2_api.py as if it were the real library.
 *
 * Environment (read when a device is opened or listed):
 *   H2_SIM_DEVICES        devices on the bus (default 1)
 *   H2_SIM_CHANNELS       TX channels per device (default 1)
 *   H2_SIM_MODEL          model name (default "SIM-60")
 *   H2_SIM_MIN_HZ / H2_SIM_MAX_HZ        frequency range (default 9 kHz .. 6.3 GHz)
 *   H2_SIM_MIN_DBM / H2_SIM_MAX_DBM      level range (default -120 .. +10 dBm)
 *   H2_SIM_MAX_SRATE      highest playback sample rate (default 125e6)
 *   H2_SIM_OPEN_ERROR     make device_open_* return this code
 *
 * Out-of-range settings are clamped and return H2_WARNING_PARAMOUTRANGE (98), as the header says.
 * As on the hardware (see HAROGIC's ffm_reconfig example), frequency, level and stream settings
 * take effect at channel_start(); the RF output switch (tx_config_output) acts at once.
 *
 * Whatever a channel emits is published on the virtual RF bus (sim_bus.h), where the simulated
 * analyzer picks it up.
 *
 * Besides the H2 API, the library exports h2sim_* functions that report what the simulated
 * RF connector carries, so tests can check the result of a call sequence.
 */

#define _GNU_SOURCE /* POSIX: mmap, kill, ftruncate (virtual RF bus) */
#include <math.h>
#include <stdlib.h>
#include <string.h>

#include "h2_api.h"
#include "sim_bus.h"

#define SIM_EXPORT __attribute__((visibility("default")))
#define MAX_WAVEFORMS 64

typedef struct {
    double fc;
    float level;
    uint8_t rfout, mod, started, triggered, action;
    uint16_t port;
    tx_stream stream;
    int16_t waveform_ids[MAX_WAVEFORMS];
    int32_t repeats[MAX_WAVEFORMS];
    double srates[MAX_WAVEFORMS];
    stream_trigger trigger;
    int has_stream;
    /* what channel_start applied: the hardware runs this until the next start */
    double run_fc;
    float run_level;
    tx_stream run_stream;
    int16_t run_waveform;
    double run_srate;
    int run_has_stream;
    /* scans */
    int scan_kind; /* 0 none, 1 fscan, 2 lscan, 3 mscan */
    double scan_fc[1024];
    float scan_level[1024];
    float scan_dwell[1024];
    int16_t scan_n;
} SimChannel;

typedef struct {
    int dnum, nch;
    device_info info;
    SimChannel ch[MAXCHANNELS];
    int16_t* wave[MAX_WAVEFORMS];
    uint32_t wave_points[MAX_WAVEFORMS];
    uint16_t nwaves;
    uint64_t wave_bytes;
    double fmin, fmax, lmin, lmax, srate_max;
    uint8_t ext_ref, ref_out;
    uint32_t wave_gen[MAX_WAVEFORMS];
    SimBus* bus;
    SimBusSlot* slot[MAXCHANNELS];
} Sim;

static uint32_t g_wave_gen = 0;

/* Put what channel `i` emits on the virtual RF bus. */
static void bus_publish(Sim* s, int i) {
    if (!s->bus) return;
    SimChannel* c = &s->ch[i];
    if (!s->slot[i]) s->slot[i] = simbus_claim(s->bus, s->info.uid_l64 * MAXCHANNELS + (uint64_t)i);
    int playback = c->run_has_stream && c->run_stream.mode == TX_PLAYBACK;
    int wave_ok = playback && c->run_waveform >= 0 && c->run_waveform < s->nwaves;
    int on = c->rfout && c->started && c->triggered && c->run_has_stream && c->run_stream.state &&
             (!playback || wave_ok);
    simbus_publish(s->slot[i], on, playback ? SIMBUS_MODE_PLAYBACK : SIMBUS_MODE_CW, c->run_fc, c->run_level,
                   c->run_srate, wave_ok ? s->wave[c->run_waveform] : NULL,
                   wave_ok ? s->wave_points[c->run_waveform] : 0, wave_ok ? s->wave_gen[c->run_waveform] : 0);
}

static void bus_publish_all(Sim* s) {
    for (int i = 0; i < s->nch; i++) bus_publish(s, i);
}

static double env_d(const char* name, double dflt) {
    const char* v = getenv(name);
    return (v && *v) ? atof(v) : dflt;
}

static int clampd(double* v, double lo, double hi) {
    if (*v < lo) { *v = lo; return 1; }
    if (*v > hi) { *v = hi; return 1; }
    return 0;
}

static void fill_info(device_info* d, int dnum) {
    memset(d, 0, sizeof(*d));
    const char* model = getenv("H2_SIM_MODEL");
    d->model = 100;
    strncpy(d->model_name, (model && *model) ? model : "SIM-60", sizeof(d->model_name) - 1);
    d->chn = (uint8_t)env_d("H2_SIM_CHANNELS", 1);
    d->uid_l64 = 0x5A1D200000ULL + (uint64_t)dnum;
    d->uid_h32 = 0x48325349; /* "H2SI" */
    d->versions = 2;
    strcpy(d->version_name[0], "MCU 1.2.3");
    strcpy(d->version_name[1], "FPGA 2.3.4");
    d->interfaces = 1;
    strcpy(d->interface_name[0], "USB 3.0");
}

static Sim* sim_of_device(void** device) { return (device && *device) ? (Sim*)*device : NULL; }

static SimChannel* sim_ch(const channel* ch, Sim** s_o) {
    if (!ch || !ch->device || !*ch->device) return NULL;
    Sim* s = (Sim*)*ch->device;
    if (ch->num >= s->nch) return NULL;
    if (s_o) *s_o = s;
    return &s->ch[ch->num];
}

static int open_common(int dnum, uint16_t chs, void** device_o, channel ch_o[], device_info* dinfo_o, int eth) {
    if (!device_o) return H2_ERROR_BUS_OPEN_FAILED;
    const char* fail = getenv("H2_SIM_OPEN_ERROR");
    if (fail && *fail) return atoi(fail);
    if (!eth && dnum >= (int)env_d("H2_SIM_DEVICES", 1)) return H2_ERROR_BUS_OPEN_FAILED;
    Sim* s = (Sim*)calloc(1, sizeof(Sim));
    s->dnum = dnum;
    fill_info(&s->info, dnum);
    if (eth) strcpy(s->info.interface_name[0], "ETH 1000M");
    s->nch = chs < 1 ? 1 : (chs > s->info.chn ? s->info.chn : chs);
    s->fmin = env_d("H2_SIM_MIN_HZ", 9e3);
    s->fmax = env_d("H2_SIM_MAX_HZ", 6.3e9);
    s->lmin = env_d("H2_SIM_MIN_DBM", -120.0);
    s->lmax = env_d("H2_SIM_MAX_DBM", 10.0);
    s->srate_max = env_d("H2_SIM_MAX_SRATE", 125e6);
    for (int i = 0; i < s->nch; i++) {
        s->ch[i].fc = 1e9;
        s->ch[i].level = -30.0f;
    }
    s->bus = simbus_open();
    *device_o = s;
    if (ch_o) {
        for (int i = 0; i < s->nch; i++) {
            memset(&ch_o[i], 0, sizeof(channel));
            ch_o[i].device = device_o;
            ch_o[i].num = (uint16_t)i;
            ch_o[i].type = CHANNELTYPE_TX;
            ch_o[i].max_streams = 1;
        }
    }
    if (dinfo_o) *dinfo_o = s->info;
    return H2_NOERROR;
}

/* ---- device ------------------------------------------------------------------------------- */

H2_API int device_query_apiversion(char version_name_o[16]) {
    if (!version_name_o) return H2_WARNING_PARAMOUTRANGE;
    strcpy(version_name_o, H2_API_HEADER_VERSION);
    return H2_NOERROR;
}

H2_API int device_list_usb(device_info* device_info_o, uint32_t* count) {
    int n = (int)env_d("H2_SIM_DEVICES", 1);
    if (n > MAXCHANNELS) n = MAXCHANNELS; /* the wrapper's example arrays hold MAXCHANNELS entries */
    if (count) *count = (uint32_t)n;
    if (device_info_o)
        for (int i = 0; i < n; i++) fill_info(&device_info_o[i], i);
    return H2_NOERROR;
}

H2_API int device_open_usb(uint8_t dnum, uint16_t chs, void** device_o, channel ch_o[], device_info* dinfo_o) {
    return open_common(dnum, chs, device_o, ch_o, dinfo_o, 0);
}

H2_API int device_open_eth(const eth_setting* settings, uint16_t chs, void** device_o, channel ch_o[],
                           device_info* dinfo_o) {
    if (!settings) return H2_ERROR_BUS_OPEN_FAILED;
    return open_common(0, chs, device_o, ch_o, dinfo_o, 1);
}

H2_API int device_close(void** device) {
    Sim* s = sim_of_device(device);
    if (!s) return H2_ERROR_BUS_OPEN_FAILED;
    for (int i = 0; i < s->nch; i++) simbus_release(s->slot[i]);
    simbus_close(s->bus);
    for (int i = 0; i < s->nwaves; i++) free(s->wave[i]);
    free(s);
    *device = NULL;
    return H2_NOERROR;
}

H2_API int device_preset(void** device) {
    Sim* s = sim_of_device(device);
    if (!s) return H2_ERROR_BUS_DISCONNECT;
    for (int i = 0; i < s->nch; i++) {
        memset(&s->ch[i], 0, sizeof(SimChannel));
        s->ch[i].fc = 1e9;
        s->ch[i].level = -30.0f;
    }
    bus_publish_all(s);
    return H2_NOERROR;
}

H2_API int device_query_options(void** device, option option_o[], uint16_t* options_o) {
    (void)option_o;
    if (!sim_of_device(device)) return H2_ERROR_BUS_DISCONNECT;
    if (options_o) *options_o = 0;
    return H2_NOERROR;
}

H2_API int device_config_clock(void** device, uint8_t state_ext_ref, double fref, uint8_t state_ref_out) {
    Sim* s = sim_of_device(device);
    (void)fref;
    if (!s) return H2_ERROR_BUS_DISCONNECT;
    s->ext_ref = state_ext_ref;
    s->ref_out = state_ref_out;
    return H2_NOERROR;
}

H2_API int device_query_clock(void** device, uint8_t* state_ext_ref_o, double* fref_o, uint8_t* state_ref_out_o,
                              uint8_t* is_locked_o) {
    Sim* s = sim_of_device(device);
    if (!s) return H2_ERROR_BUS_DISCONNECT;
    if (state_ext_ref_o) *state_ext_ref_o = s->ext_ref;
    if (fref_o) *fref_o = 10e6;
    if (state_ref_out_o) *state_ref_out_o = s->ref_out;
    if (is_locked_o) *is_locked_o = STATE_ON;
    return H2_NOERROR;
}

H2_API int device_query_temperature(void** device, uint8_t domain, float* temperature_o) {
    (void)domain;
    if (!sim_of_device(device)) return H2_ERROR_BUS_DISCONNECT;
    if (temperature_o) *temperature_o = 41.5f;
    return H2_NOERROR;
}

H2_API int device_query_discription_retval(int retval, int8_t language, char* discription, char* suggestion) {
    (void)language;
    const char* d = "Unknown status";
    switch (retval) {
        case H2_NOERROR: d = "No error"; break;
        case H2_ERROR_BUS_OPEN_FAILED: d = "Bus open error"; break;
        case H2_ERROR_BUS_DISCONNECT: d = "Bus communication interrupted"; break;
        case H2_WARNING_PARAMOUTRANGE: d = "Parameter out of range; clamped"; break;
        case H2_WARNING_UNLEVEL: d = "Transmit power out of range"; break;
    }
    if (discription) strcpy(discription, d);
    if (suggestion) strcpy(suggestion, "");
    return H2_NOERROR;
}

/* ---- channel ------------------------------------------------------------------------------ */

H2_API int channel_preset(const channel* ch) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    memset(c, 0, sizeof(*c));
    c->fc = 1e9;
    c->level = -30.0f;
    bus_publish(s, ch->num);
    return H2_NOERROR;
}

H2_API int channel_start(const channel* ch) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    c->started = 1;
    c->triggered = 0;
    c->run_fc = c->fc;
    c->run_level = c->level;
    c->run_stream = c->stream;
    c->run_has_stream = c->has_stream;
    c->run_waveform = c->stream.waveforms > 0 ? c->waveform_ids[0] : -1;
    c->run_srate = c->stream.waveforms > 0 ? c->srates[0] : 0.0;
    bus_publish(s, ch->num);
    return H2_NOERROR;
}

H2_API int channel_config_trigger(channel* ch, int16_t strm, uint8_t ch_action) {
    SimChannel* c = sim_ch(ch, NULL);
    (void)strm;
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    c->action = ch_action;
    return H2_NOERROR;
}

H2_API int channel_query_trigger(channel* ch, int16_t* strm_o, uint8_t* ch_action_o) {
    SimChannel* c = sim_ch(ch, NULL);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (strm_o) *strm_o = 0;
    if (ch_action_o) *ch_action_o = c->action;
    return H2_NOERROR;
}

H2_API int channel_bus_trigger(const channel* ch, uint32_t stream_mask) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    (void)stream_mask;
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (c->started) c->triggered = 1;
    bus_publish(s, ch->num);
    return H2_NOERROR;
}

H2_API int channel_config_port(channel* ch, uint16_t port) {
    SimChannel* c = sim_ch(ch, NULL);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (port > 1) return H2_WARNING_PARAMOUTRANGE;
    if (port == 1) return H2_ERROR_OPTION_UNAVAILABLE; /* high-power port needs the power option */
    c->port = port;
    return H2_NOERROR;
}

H2_API int channel_query_port(channel* ch, uint16_t* port_o) {
    SimChannel* c = sim_ch(ch, NULL);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (port_o) *port_o = c->port;
    return H2_NOERROR;
}

H2_API int channel_tx_query_capabilities(channel* ch, tx_channel_capabilities* cap) {
    Sim* s = NULL;
    if (!sim_ch(ch, &s) || !cap) return H2_ERROR_BUS_DISCONNECT;
    memset(cap, 0, sizeof(*cap));
    cap->freq_min = s->fmin;
    cap->freq_max = s->fmax;
    cap->freq_step_min = 1e-3;
    cap->freq_step_max = s->fmax - s->fmin;
    cap->bandwidth_min = 1e3;
    cap->bandwidth_max = 0.8 * s->srate_max;
    cap->level_min = s->lmin;
    cap->level_max = s->lmax;
    cap->level_step_min = 0.01;
    cap->level_step_max = s->lmax - s->lmin;
    cap->dwelltime_min = 100e-6;
    cap->dwelltime_max = 1000.0;
    cap->realtime_srate_min = 1e3;
    cap->realtime_srate_max = s->srate_max;
    cap->playback_srate_min = 1e3;
    cap->playback_srate_max = s->srate_max;
    cap->memory_size = 512ULL << 20;
    return H2_NOERROR;
}

/* ---- TX ----------------------------------------------------------------------------------- */

H2_API int tx_config_output(channel* ch, uint8_t state_rfout, uint8_t state_mod) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    c->rfout = state_rfout ? 1 : 0;
    c->mod = state_mod ? 1 : 0;
    bus_publish(s, ch->num);
    return H2_NOERROR;
}

H2_API int tx_query_output(channel* ch, uint8_t* rfout_o, uint8_t* mod_o) {
    SimChannel* c = sim_ch(ch, NULL);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (rfout_o) *rfout_o = c->rfout;
    if (mod_o) *mod_o = c->mod;
    return H2_NOERROR;
}

H2_API int tx_config_ffm(channel* ch, double fc, float level) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    double l = level;
    int clamped = clampd(&fc, s->fmin, s->fmax) | clampd(&l, s->lmin, s->lmax);
    c->fc = fc;
    c->level = (float)l;
    c->scan_kind = 0;
    return clamped ? H2_WARNING_PARAMOUTRANGE : H2_NOERROR;
}

H2_API int tx_query_ffm(channel* ch, double* fc_o, float* level_o) {
    SimChannel* c = sim_ch(ch, NULL);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (fc_o) *fc_o = c->fc;
    if (level_o) *level_o = c->level;
    return H2_NOERROR;
}

H2_API int tx_config_fscan(channel* ch, double start, double stop, double step, float level, float dwell) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    if (!c || step <= 0) return c ? H2_WARNING_PARAMOUTRANGE : H2_ERROR_BUS_DISCONNECT;
    int n = 0;
    for (double f = start; f <= stop + step * 1e-9 && n < 1024; f += step, n++) {
        c->scan_fc[n] = f;
        c->scan_level[n] = level;
        c->scan_dwell[n] = dwell;
    }
    c->scan_n = (int16_t)n;
    c->scan_kind = 1;
    return H2_NOERROR;
}

H2_API int tx_config_mscan(channel* ch, const double fc[], const float level[], const float dwell[], int16_t n) {
    SimChannel* c = sim_ch(ch, NULL);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (n < 1 || n > 1024 || !fc || !level || !dwell) return H2_WARNING_PARAMOUTRANGE;
    memcpy(c->scan_fc, fc, n * sizeof(double));
    memcpy(c->scan_level, level, n * sizeof(float));
    memcpy(c->scan_dwell, dwell, n * sizeof(float));
    c->scan_n = n;
    c->scan_kind = 3;
    return H2_NOERROR;
}

H2_API int tx_query_mscan(channel* ch, double fc_o[], float level_o[], float dwell_o[], int16_t* n) {
    SimChannel* c = sim_ch(ch, NULL);
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (fc_o) memcpy(fc_o, c->scan_fc, c->scan_n * sizeof(double));
    if (level_o) memcpy(level_o, c->scan_level, c->scan_n * sizeof(float));
    if (dwell_o) memcpy(dwell_o, c->scan_dwell, c->scan_n * sizeof(float));
    if (n) *n = c->scan_n;
    return H2_NOERROR;
}

H2_API int tx_clear_waveform(void** device) {
    Sim* s = sim_of_device(device);
    if (!s) return H2_ERROR_BUS_DISCONNECT;
    for (int i = 0; i < s->nwaves; i++) free(s->wave[i]);
    s->nwaves = 0;
    s->wave_bytes = 0;
    bus_publish_all(s); /* a running playback has nothing left to play */
    return H2_NOERROR;
}

H2_API int tx_download_waveform(void** device, int16_t iq[], uint32_t points, uint16_t* waveform_o) {
    Sim* s = sim_of_device(device);
    if (!s) return H2_ERROR_BUS_DISCONNECT;
    if (!iq || points == 0 || s->nwaves >= MAX_WAVEFORMS) return H2_WARNING_PARAMOUTRANGE;
    uint64_t bytes = (uint64_t)points * 4;
    if (s->wave_bytes + bytes > (512ULL << 20)) return H2_WARNING_PARAMOUTRANGE;
    int16_t* copy = (int16_t*)malloc(bytes);
    memcpy(copy, iq, bytes);
    s->wave[s->nwaves] = copy;
    s->wave_points[s->nwaves] = points;
    s->wave_bytes += bytes;
    s->wave_gen[s->nwaves] = ++g_wave_gen;
    if (waveform_o) *waveform_o = s->nwaves;
    s->nwaves++;
    return H2_NOERROR;
}

H2_API int tx_config_stream(const channel* ch, int16_t strm, const tx_stream* setting, const stream_trigger* trg) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    (void)strm;
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (!setting || setting->mode > TX_PLAYBACK) return H2_WARNING_PARAMOUTRANGE;
    int status = H2_NOERROR;
    c->stream = *setting;
    if (setting->mode == TX_PLAYBACK) {
        if (setting->waveforms < 1 || setting->waveforms > MAX_WAVEFORMS || !setting->waveform ||
            !setting->repeat || !setting->playback_srate)
            return H2_WARNING_PARAMOUTRANGE;
        for (int i = 0; i < setting->waveforms; i++) {
            if (setting->waveform[i] < 0 || setting->waveform[i] >= s->nwaves) return H2_WARNING_PARAMOUTRANGE;
            double sr = setting->playback_srate[i];
            if (clampd(&sr, 1e3, s->srate_max)) status = H2_WARNING_PARAMOUTRANGE;
            c->waveform_ids[i] = setting->waveform[i];
            c->repeats[i] = setting->repeat[i];
            c->srates[i] = sr;
        }
    }
    /* the caller's arrays are not ours to keep */
    c->stream.waveform = NULL;
    c->stream.repeat = NULL;
    c->stream.playback_srate = NULL;
    if (trg) c->trigger = *trg;
    c->has_stream = 1;
    return status;
}

H2_API int tx_query_stream(const channel* ch, int16_t strm, tx_stream* setting_o, stream_trigger* trg_o) {
    SimChannel* c = sim_ch(ch, NULL);
    (void)strm;
    if (!c) return H2_ERROR_BUS_DISCONNECT;
    if (setting_o) {
        *setting_o = c->stream;
        setting_o->waveform = c->waveform_ids;
        setting_o->repeat = c->repeats;
        setting_o->playback_srate = c->srates;
    }
    if (trg_o) *trg_o = c->trigger;
    return H2_NOERROR;
}

/* ---- simulator-only: what is on the RF connector ------------------------------------------ */

/* Returns 1 when the channel emits RF (output on, channel started and triggered, stream on).
 * Reports what the hardware is running, i.e. the settings latched by the last channel_start().
 * mode_o: TX_CW / TX_PLAYBACK. For playback, iq_o, points_o and srate_o describe the first waveform
 * (the one RF Bench uses), else they are NULL / 0. */
SIM_EXPORT int h2sim_output(const channel* ch, double* fc_o, float* level_o, uint8_t* mode_o, int16_t** iq_o,
                            uint32_t* points_o, double* srate_o, uint8_t* mod_o) {
    Sim* s = NULL;
    SimChannel* c = sim_ch(ch, &s);
    if (!c) return -1;
    if (fc_o) *fc_o = c->run_fc;
    if (level_o) *level_o = c->run_level;
    if (mode_o) *mode_o = c->run_stream.mode;
    if (mod_o) *mod_o = c->mod;
    if (iq_o) *iq_o = NULL;
    if (points_o) *points_o = 0;
    if (srate_o) *srate_o = 0;
    if (c->run_has_stream && c->run_stream.mode == TX_PLAYBACK && c->run_waveform >= 0 &&
        c->run_waveform < s->nwaves) {
        if (iq_o) *iq_o = s->wave[c->run_waveform];
        if (points_o) *points_o = s->wave_points[c->run_waveform];
        if (srate_o) *srate_o = c->run_srate;
    }
    return (c->rfout && c->started && c->triggered && c->run_has_stream && c->run_stream.state) ? 1 : 0;
}

SIM_EXPORT int h2sim_waveform_count(void** device) {
    Sim* s = sim_of_device(device);
    return s ? s->nwaves : -1;
}

/* sizeof() of the header's structures, to check HAROGIC's Python wrapper against the header. */
SIM_EXPORT int h2sim_struct_size(const char* name) {
#define SZ(T) if (strcmp(name, #T) == 0) return (int)sizeof(T);
    SZ(eth_setting) SZ(gnss_setting) SZ(gnss_data) SZ(device_info) SZ(option) SZ(channel) SZ(stream_trigger)
    SZ(device_trigger_out) SZ(tx_stream) SZ(tx_channel_capabilities) SZ(aux_data)
#undef SZ
    return -1;
}
