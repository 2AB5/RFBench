// Simulated HAROGIC analyzer: a stand-in for libhtraapi.so for tests without hardware.
//
// Built against HAROGIC's own htra_api.h (not included in this repository), so every
// structure has exactly the vendor layout, and loaded by HAROGIC's own Python wrapper
// (htra_api.py) as if it were the real library. The SDK's "VIRTUAL" bus does not
// simulate a device (it opens a real USB unit), hence this.
//
// Behaviour (set with environment variables before Device_Open):
//   HTRA_SIM_DEVICES      number of devices on the "bus" (default 1)
//   HTRA_SIM_MODEL        DeviceInfo.Model code (default 58, an N60 core)
//   HTRA_SIM_MIN_HZ / HTRA_SIM_MAX_HZ   frequency range (default 9 kHz .. 6.3 GHz)
//   HTRA_SIM_TONES        "freq:dBm,freq:dBm" (default "1e9:-30,2.4e9:-55")
//   HTRA_SIM_PULSE        "width_s:period_s" pulses every tone (default off)
//   HTRA_SIM_NOISE        noise density in dBm/Hz (default -160)
//   HTRA_SIM_RATE         native IQ sample rate (default 122.88e6)
//   HTRA_SIM_OPEN_ERROR   make Device_Open return this code (e.g. -1)
//   HTRA_SIM_SEED         random seed (default 1)
//   HAROGIC_SIM_BUS       virtual RF bus file (see sim_bus.h), or "off"
//
// Signals the simulated HAROGIC generator emits arrive over the virtual RF bus and are added
// to the input, in sweeps and in IQ (an ideal cable between the two).
//
// Implemented: Get_APIVersion, Device_Open(_WithClass), Device_Close, Device_List,
// Device_QueryDeviceInfo(_Realtime), Device_QueryDeviceState(_Realtime),
// Device_GetDecimateFactorList, SWP_ProfileDeInit, SWP_Configuration,
// SWP_GetPartialSweep, SWP_GetFullSweep, IQS_ProfileDeInit, IQS_Configuration,
// IQS_BusTriggerStart, IQS_BusTriggerStop, IQS_GetIQStream. Every other API function
// exists (see gen_stubs.py) and returns APIRETVAL_ERROR_NotSupported.

#include <cmath>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <string>
#include <vector>

#include "htra_api.h"
#include "sim_bus.h"

namespace {

struct Tone {
    double freq_hz;
    double dbm;
};

struct Sim {
    int devnum = 0;
    DeviceInfo_TypeDef info{};
    double min_hz = 9e3, max_hz = 6.3e9, native_rate = 122.88e6, noise_dbm_hz = -160.0;
    double pulse_width = 0.0, pulse_period = 0.0;
    std::vector<Tone> tones;
    uint64_t rng = 1;
    // SWP
    SWP_Profile_TypeDef swp{};
    SWP_TraceInfo_TypeDef trace{};
    int hop = 0, frame = 0;
    bool swp_ready = false;
    // IQS
    IQS_Profile_TypeDef iqs{};
    IQS_StreamInfo_TypeDef stream{};
    bool iqs_ready = false, armed = false;
    uint64_t sample_pos = 0;
    std::vector<int8_t> buffer;
    // virtual RF bus
    SimBus* bus = nullptr;
    SimBusSignal sig[SIMBUS_SLOTS] = {};
};

double env_d(const char* name, double dflt) {
    const char* v = std::getenv(name);
    return (v && *v) ? std::atof(v) : dflt;
}

double uniform(Sim* s) {  // xorshift64*
    s->rng ^= s->rng >> 12;
    s->rng ^= s->rng << 25;
    s->rng ^= s->rng >> 27;
    return ((s->rng * 2685821657736338717ULL) >> 11) * (1.0 / 9007199254740992.0);
}

double gauss(Sim* s) {
    double u1 = uniform(s), u2 = uniform(s);
    if (u1 < 1e-300) u1 = 1e-300;
    return std::sqrt(-2.0 * std::log(u1)) * std::cos(2 * M_PI * u2);
}

void load_config(Sim* s) {
    s->min_hz = env_d("HTRA_SIM_MIN_HZ", 9e3);
    s->max_hz = env_d("HTRA_SIM_MAX_HZ", 6.3e9);
    s->native_rate = env_d("HTRA_SIM_RATE", 122.88e6);
    s->noise_dbm_hz = env_d("HTRA_SIM_NOISE", -160.0);
    s->rng = static_cast<uint64_t>(env_d("HTRA_SIM_SEED", 1)) * 0x9E3779B97F4A7C15ULL + 1;
    const char* tones = std::getenv("HTRA_SIM_TONES");
    std::string t = tones ? tones : "1e9:-30,2.4e9:-55";
    s->tones.clear();
    size_t pos = 0;
    while (pos < t.size()) {
        size_t end = t.find(',', pos);
        std::string item = t.substr(pos, end == std::string::npos ? std::string::npos : end - pos);
        size_t colon = item.find(':');
        if (colon != std::string::npos)
            s->tones.push_back({std::atof(item.substr(0, colon).c_str()), std::atof(item.substr(colon + 1).c_str())});
        if (end == std::string::npos) break;
        pos = end + 1;
    }
    const char* pulse = std::getenv("HTRA_SIM_PULSE");
    if (pulse && std::strchr(pulse, ':')) {
        s->pulse_width = std::atof(pulse);
        s->pulse_period = std::atof(std::strchr(pulse, ':') + 1);
    }
}

void fill_info(DeviceInfo_TypeDef* info, int devnum) {
    std::memset(info, 0, sizeof(*info));
    info->DeviceUID = 0x5A1D000000ULL + static_cast<uint64_t>(devnum);
    info->Model = static_cast<uint16_t>(env_d("HTRA_SIM_MODEL", 58));
    info->HardwareVersion = 0x0105;
    info->MFWVersion = 0x00010203;
    info->FFWVersion = 0x00020304;
}

Sim* sim_of(void** device) { return (device && *device) ? static_cast<Sim*>(*device) : nullptr; }

bool pulse_on(const Sim* s, double t) {
    if (s->pulse_period <= 0 || s->pulse_width <= 0) return true;
    return std::fmod(t, s->pulse_period) < s->pulse_width;
}

// Power (mW) the simulated analyzer shows at frequency f with resolution bandwidth rbw.
double spectrum_mw(Sim* s, double f, double rbw, bool average) {
    // Noise scatters (about 5 dB for a sampled floor, a few tenths averaged); a CW tone does not.
    double jitter = average ? 0.05 : 0.6;
    double mw = std::pow(10.0, (s->noise_dbm_hz + 10 * std::log10(rbw)) / 10.0) * std::exp(jitter * gauss(s));
    double sigma = rbw / 2.3548;  // Gaussian RBW filter, FWHM = RBW
    double duty = (s->pulse_period > 0 && s->pulse_width > 0) ? s->pulse_width / s->pulse_period : 1.0;
    for (const Tone& t : s->tones) {
        double d = (f - t.freq_hz) / sigma;
        if (std::fabs(d) < 12) mw += std::pow(10.0, t.dbm / 10.0) * std::exp(-0.5 * d * d) * (average ? duty : 1.0);
    }
    // signals from the virtual RF bus
    for (const SimBusSignal& g : s->sig) {
        if (!g.on) continue;
        double p = std::pow(10.0, g.level_dbm / 10.0);
        if (g.mode == SIMBUS_MODE_CW || !g.nlines) {
            double d = (f - g.fc) / sigma;
            if (g.mode == SIMBUS_MODE_CW && std::fabs(d) < 12) mw += p * std::exp(-0.5 * d * d);
            continue;
        }
        // spectral lines of the waveform, within 12 sigma of f (line_f is ascending)
        double lo = f - g.fc - 12 * sigma;
        int a = 0, b = g.nlines;
        while (a < b) {
            int m = (a + b) / 2;
            if (g.line_f[m] < lo) a = m + 1; else b = m;
        }
        double sum = 0;
        for (int k = a; k < g.nlines && g.line_f[k] <= f - g.fc + 12 * sigma; k++) {
            double d = (f - g.fc - g.line_f[k]) / sigma;
            sum += g.line_p[k] * std::exp(-0.5 * d * d);
        }
        // average detector: the average spectrum; peak detector: up to the envelope peak
        mw += p * sum * (average ? 1.0 : simbus_peak_factor(&g, rbw));
    }
    return mw;
}

// One IQ sample (volts, as I + jQ) of the bus signals at time t, for an analyzer tuned to fc
// with sample rate fs.
void bus_sample(Sim* s, double t, double fc, double fs, double* i, double* q) {
    for (const SimBusSignal& g : s->sig) {
        if (!g.on) continue;
        double off = g.fc - fc;
        double half = g.mode == SIMBUS_MODE_PLAYBACK ? g.srate / 2 : 0.0;
        if (std::fabs(off) - half > fs / 2) continue;
        double a = std::sqrt(std::pow(10.0, g.level_dbm / 10.0) / 20.0);
        double wi = 1.0, wq = 0.0;
        if (g.mode == SIMBUS_MODE_PLAYBACK) {
            if (!g.wave || !g.points) continue;
            uint64_t idx = static_cast<uint64_t>(t * g.srate) % g.points;
            wi = g.wave[2 * idx];
            wq = g.wave[2 * idx + 1];
        }
        double ph = 2 * M_PI * off * t, c = std::cos(ph), sn = std::sin(ph);
        *i += a * (wi * c - wq * sn);
        *q += a * (wi * sn + wq * c);
    }
}

}  // namespace

extern "C" {

HTRA_API int Get_APIVersion(void) { return API_Version; }

HTRA_API int Device_Open_WithClass(void** Device, DeviceClass_TypeDef, int DeviceNum,
                                   const BootProfile_TypeDef* BootProfile, BootInfo_TypeDef* BootInfo) {
    if (!Device || !BootProfile || !BootInfo) return APIRETVAL_ERROR_ParamOutRange;
    const char* fail = std::getenv("HTRA_SIM_OPEN_ERROR");
    if (fail && *fail) return std::atoi(fail);
    int count = static_cast<int>(env_d("HTRA_SIM_DEVICES", 1));
    if (DeviceNum < 0 || DeviceNum >= count) return APIRETVAL_ERROR_BusOpenFailed;
    Sim* s = new Sim();
    s->devnum = DeviceNum;
    load_config(s);
    fill_info(&s->info, DeviceNum);
    s->bus = simbus_open();
    std::memset(BootInfo, 0, sizeof(*BootInfo));
    BootInfo->DeviceInfo = s->info;
    BootInfo->BusSpeed = BootProfile->PhysicalInterface == ETH ? 1000 : 5000;
    BootInfo->APIVersion = API_Version;
    *Device = s;
    return APIRETVAL_NoError;
}

HTRA_API int Device_Open(void** Device, int DeviceNum, const BootProfile_TypeDef* BootProfile, BootInfo_TypeDef* BootInfo) {
    return Device_Open_WithClass(Device, Device_ANY, DeviceNum, BootProfile, BootInfo);
}

HTRA_API int Device_Close(void** Device) {
    Sim* s = sim_of(Device);
    if (!s) return APIRETVAL_ERROR_ParamOutRange;
    simbus_free_signals(s->sig);
    simbus_close(s->bus);
    delete s;
    *Device = nullptr;
    return APIRETVAL_NoError;
}

HTRA_API int Device_List(const BootProfile_TypeDef*, uint8_t* Devicecount, uint8_t DevNum[MAX_DEVICE],
                         DeviceInfo_TypeDef DeviceInfo_O[MAX_DEVICE]) {
    int count = static_cast<int>(env_d("HTRA_SIM_DEVICES", 1));
    if (count > MAX_DEVICE) count = MAX_DEVICE;
    *Devicecount = static_cast<uint8_t>(count);
    for (int i = 0; i < count; i++) {
        if (DevNum) DevNum[i] = static_cast<uint8_t>(i);
        if (DeviceInfo_O) fill_info(&DeviceInfo_O[i], i);
    }
    return APIRETVAL_NoError;
}

HTRA_API int Device_QueryDeviceInfo(void** Device, DeviceInfo_TypeDef* DeviceInfo) {
    Sim* s = sim_of(Device);
    if (!s || !DeviceInfo) return APIRETVAL_ERROR_ParamOutRange;
    *DeviceInfo = s->info;
    return APIRETVAL_NoError;
}

HTRA_API int Device_QueryDeviceInfo_Realtime(void** Device, DeviceInfo_TypeDef* DeviceInfo) {
    return Device_QueryDeviceInfo(Device, DeviceInfo);
}

HTRA_API int Device_QueryDeviceState(void** Device, DeviceState_TypeDef* DeviceState) {
    Sim* s = sim_of(Device);
    if (!s || !DeviceState) return APIRETVAL_ERROR_ParamOutRange;
    std::memset(DeviceState, 0, sizeof(*DeviceState));
    DeviceState->Temperature = 3512;  // 35.12 °C
    DeviceState->SampleRate = static_cast<uint32_t>(s->native_rate);
    return APIRETVAL_NoError;
}

HTRA_API int Device_QueryDeviceState_Realtime(void** Device, DeviceState_TypeDef* DeviceState) {
    return Device_QueryDeviceState(Device, DeviceState);
}

HTRA_API int Device_GetDecimateFactorList(void** Device, uint32_t* DecimateFactorList, uint32_t MaxCount,
                                          uint32_t* ActualCount) {
    if (!sim_of(Device) || !DecimateFactorList || !ActualCount) return APIRETVAL_ERROR_ParamOutRange;
    uint32_t n = 0;
    for (uint32_t d = 1; d <= 4096 && n < MaxCount; d <<= 1) DecimateFactorList[n++] = d;
    *ActualCount = n;
    return APIRETVAL_NoError;
}

// ---- swept spectrum ----------------------------------------------------------------------

HTRA_API int SWP_ProfileDeInit(void** Device, SWP_Profile_TypeDef* P) {
    Sim* s = sim_of(Device);
    if (!s || !P) return APIRETVAL_ERROR_ParamOutRange;
    std::memset(P, 0, sizeof(*P));
    P->StartFreq_Hz = 950e6;
    P->StopFreq_Hz = 1050e6;
    P->CenterFreq_Hz = 1e9;
    P->Span_Hz = 100e6;
    P->RefLevel_dBm = 0;
    P->RBW_Hz = 50e3;
    P->VBW_Hz = 50e3;
    P->FreqAssignment = StartStop;
    P->Window = FlatTop;
    P->RBWMode = RBW_Auto;
    P->VBWMode = VBW_EqualToRBW;
    P->Detector = Detector_Sample;
    P->TraceDetectMode = TraceDetectMode_Auto;
    P->TraceDetector = TraceDetector_AutoPeak;
    return APIRETVAL_NoError;
}

HTRA_API int SWP_Configuration(void** Device, const SWP_Profile_TypeDef* In, SWP_Profile_TypeDef* Out,
                               SWP_TraceInfo_TypeDef* Info) {
    Sim* s = sim_of(Device);
    if (!s || !In) return APIRETVAL_ERROR_ParamOutRange;
    SWP_Profile_TypeDef p = *In;
    double start = p.StartFreq_Hz, stop = p.StopFreq_Hz;
    if (p.FreqAssignment == CenterSpan) {
        start = p.CenterFreq_Hz - p.Span_Hz / 2;
        stop = p.CenterFreq_Hz + p.Span_Hz / 2;
    }
    start = std::fmax(start, s->min_hz);
    stop = std::fmin(stop, s->max_hz);
    if (stop <= start) stop = std::fmin(start + 1e3, s->max_hz);
    double span = stop - start;
    double rbw = p.RBW_Hz;
    if (p.RBWMode == RBW_Auto) rbw = span / 2000;
    else if (p.RBWMode == RBW_OneThousandthSpan) rbw = span * 0.001;
    else if (p.RBWMode == RBW_OnePercentSpan) rbw = span * 0.01;
    rbw = std::fmin(std::fmax(rbw, 1.0), 5e6);
    double vbw = p.VBW_Hz;
    if (p.VBWMode == VBW_EqualToRBW) vbw = rbw;
    else if (p.VBWMode == VBW_TenPercentRBW) vbw = 0.1 * rbw;
    else if (p.VBWMode == VBW_OnePercentRBW) vbw = 0.01 * rbw;
    else if (p.VBWMode == VBW_TenTimesRBW) vbw = 10 * rbw;
    if (vbw <= 0) vbw = rbw;
    // The trace is made of hops of a fixed analysis bandwidth; the first point lies a few
    // bins below the requested start (UserStartIndex says where the user's range begins).
    double bin = rbw / 2;
    double hop_bw = std::fmin(40e6, std::fmax(span + 8 * bin, 64 * bin));
    int partial = static_cast<int>(std::ceil(hop_bw / bin));
    hop_bw = partial * bin;
    double trace_start = start - 3 * bin;
    int hops = static_cast<int>(std::ceil((stop - trace_start + bin) / hop_bw));
    if (hops < 1) hops = 1;
    p.StartFreq_Hz = start;
    p.StopFreq_Hz = stop;
    p.CenterFreq_Hz = (start + stop) / 2;
    p.Span_Hz = span;
    p.RBW_Hz = rbw;
    p.VBW_Hz = vbw;
    p.TraceBinSize_Hz = bin;
    s->swp = p;
    std::memset(&s->trace, 0, sizeof(s->trace));
    s->trace.FullsweepTracePoints = hops * partial;
    s->trace.PartialsweepTracePoints = partial;
    s->trace.TotalHops = hops;
    s->trace.UserStartIndex = 3;
    s->trace.UserStopIndex = static_cast<uint32_t>(std::lround((stop - trace_start) / bin));
    s->trace.TraceBinBW_Hz = bin;
    s->trace.StartFreq_Hz = trace_start;
    s->trace.AnalysisBW_Hz = hop_bw;
    s->trace.EstimateMinSweepTime = hops * 1e-3;
    s->hop = 0;
    s->frame = 0;
    s->swp_ready = true;
    s->iqs_ready = false;
    s->armed = false;
    if (Out) *Out = p;
    if (Info) *Info = s->trace;
    return APIRETVAL_NoError;
}

static void fill_aux(Sim* s, MeasAuxInfo_TypeDef* aux, const float* p, int n) {
    if (!aux) return;
    std::memset(aux, 0, sizeof(*aux));
    int mi = 0;
    for (int i = 1; i < n; i++)
        if (p[i] > p[mi]) mi = i;
    aux->MaxIndex = static_cast<uint32_t>(mi);
    aux->MaxPower_dBm = n ? p[mi] : -200.0f;
    aux->Temperature = 3512;
    aux->SysTimeStamp = static_cast<double>(std::time(nullptr));
    (void)s;
}

static void fill_hop(Sim* s, int hop, double* freq, float* pwr) {
    const SWP_TraceInfo_TypeDef& t = s->trace;
    bool average = s->swp.Detector == Detector_Average || s->swp.Detector == Detector_RMS ||
                   s->swp.TraceDetector == TraceDetector_RMS;
    for (int k = 0; k < t.PartialsweepTracePoints; k++) {
        double f = t.StartFreq_Hz + (static_cast<double>(hop) * t.PartialsweepTracePoints + k) * t.TraceBinBW_Hz;
        double mw = spectrum_mw(s, f, s->swp.RBW_Hz, average);
        if (freq) freq[k] = f;
        if (pwr) pwr[k] = static_cast<float>(10 * std::log10(mw));
    }
}

HTRA_API int SWP_GetPartialSweep(void** Device, double Freq_Hz[], float PowerSpec_dBm[], int* HopIndex, int* FrameIndex,
                                 MeasAuxInfo_TypeDef* MeasAuxInfo) {
    Sim* s = sim_of(Device);
    if (!s || !s->swp_ready) return APIRETVAL_ERROR_ParamOutRange;
    int hop = s->hop;
    if (hop == 0) simbus_read(s->bus, s->sig);  // what the generator emits now
    fill_hop(s, hop, Freq_Hz, PowerSpec_dBm);
    if (HopIndex) *HopIndex = hop;
    if (FrameIndex) *FrameIndex = s->frame;
    fill_aux(s, MeasAuxInfo, PowerSpec_dBm, s->trace.PartialsweepTracePoints);
    if (++s->hop >= s->trace.TotalHops) {
        s->hop = 0;
        s->frame++;
    }
    return APIRETVAL_NoError;
}

HTRA_API int SWP_GetFullSweep(void** Device, double Freq_Hz[], float PowerSpec_dBm[], MeasAuxInfo_TypeDef* MeasAuxInfo) {
    Sim* s = sim_of(Device);
    if (!s || !s->swp_ready) return APIRETVAL_ERROR_ParamOutRange;
    int n = s->trace.PartialsweepTracePoints;
    simbus_read(s->bus, s->sig);
    for (int h = 0; h < s->trace.TotalHops; h++)
        fill_hop(s, h, Freq_Hz ? Freq_Hz + h * n : nullptr, PowerSpec_dBm ? PowerSpec_dBm + h * n : nullptr);
    fill_aux(s, MeasAuxInfo, PowerSpec_dBm, s->trace.FullsweepTracePoints);
    s->hop = 0;
    s->frame++;
    return APIRETVAL_NoError;
}

// ---- IQ streaming ------------------------------------------------------------------------

HTRA_API int IQS_ProfileDeInit(void** Device, IQS_Profile_TypeDef* P) {
    if (!sim_of(Device) || !P) return APIRETVAL_ERROR_ParamOutRange;
    std::memset(P, 0, sizeof(*P));
    P->CenterFreq_Hz = 1e9;
    P->RefLevel_dBm = 0;
    P->DecimateFactor = 1;
    P->BusTimeout_ms = 1000;
    P->TriggerSource = Bus;
    P->TriggerMode = FixedPoints;
    P->TriggerLength = 16242;
    P->DataFormat = Complex16bit;
    return APIRETVAL_NoError;
}

static int bytes_per_component(DataFormat_TypeDef f) {
    return f == Complex32bit ? 4 : f == Complex8bit ? 1 : f == Complex16bit ? 2 : 0;
}

HTRA_API int IQS_Configuration(void** Device, const IQS_Profile_TypeDef* In, IQS_Profile_TypeDef* Out,
                               IQS_StreamInfo_TypeDef* Info) {
    Sim* s = sim_of(Device);
    if (!s || !In) return APIRETVAL_ERROR_ParamOutRange;
    uint32_t d = In->DecimateFactor;
    if (d < 1 || d > 65536 || (d & (d - 1)) != 0) return APIRETVAL_ERROR_DecimateFactorOutRange;
    int bpc = bytes_per_component(In->DataFormat);
    if (!bpc) return APIRETVAL_ERROR_ParamOutRange;
    if (In->CenterFreq_Hz < s->min_hz || In->CenterFreq_Hz > s->max_hz) return APIRETVAL_ERROR_ParamOutRange;
    s->iqs = *In;
    std::memset(&s->stream, 0, sizeof(s->stream));
    s->stream.IQSampleRate = s->native_rate / d;
    s->stream.Bandwidth = 0.8 * s->stream.IQSampleRate;
    s->stream.PacketSamples = static_cast<uint32_t>(32484 / bpc);  // 16242 int16 pairs per packet
    s->stream.PacketDataSize = s->stream.PacketSamples * 2 * bpc;
    if (In->TriggerMode == FixedPoints) {
        s->stream.StreamSamples = In->TriggerLength;
        s->stream.StreamDataSize = In->TriggerLength * 2 * bpc;
        s->stream.PacketCount = (In->TriggerLength + s->stream.PacketSamples - 1) / s->stream.PacketSamples;
    }
    s->buffer.assign(s->stream.PacketDataSize, 0);
    s->iqs_ready = true;
    s->swp_ready = false;
    s->armed = In->TriggerSource == FreeRun;
    s->sample_pos = 0;
    if (Out) *Out = *In;
    if (Info) *Info = s->stream;
    return APIRETVAL_NoError;
}

HTRA_API int IQS_BusTriggerStart(void** Device) {
    Sim* s = sim_of(Device);
    if (!s || !s->iqs_ready) return APIRETVAL_ERROR_ParamOutRange;
    s->armed = true;
    s->sample_pos = 0;
    return APIRETVAL_NoError;
}

HTRA_API int IQS_BusTriggerStop(void** Device) {
    Sim* s = sim_of(Device);
    if (!s) return APIRETVAL_ERROR_ParamOutRange;
    s->armed = false;
    return APIRETVAL_NoError;
}

HTRA_API int IQS_GetIQStream(void** Device, void** AlternIQStream, float* ScaleToV, IQS_TriggerInfo_TypeDef* TriggerInfo,
                             MeasAuxInfo_TypeDef* MeasAuxInfo) {
    Sim* s = sim_of(Device);
    if (!s || !s->iqs_ready || !AlternIQStream) return APIRETVAL_ERROR_ParamOutRange;
    if (!s->armed) return APIRETVAL_ERROR_ParamOutRange;  // a bus trigger was never given
    int bpc = bytes_per_component(s->iqs.DataFormat);
    double full_scale = bpc == 4 ? 2147483647.0 : bpc == 1 ? 127.0 : 32767.0;
    // Full scale = 3 dB above the reference level, as power into 50 ohm: P_mW = 20 * V^2.
    double v_fs = std::sqrt(std::pow(10.0, (s->iqs.RefLevel_dBm + 3) / 10.0) / 20.0);
    double scale = v_fs / full_scale;
    double fs = s->stream.IQSampleRate;
    double noise_v = std::sqrt(std::pow(10.0, (s->noise_dbm_hz + 10 * std::log10(fs)) / 10.0) / 20.0 / 2.0);
    uint32_t n = s->stream.PacketSamples;
    simbus_read(s->bus, s->sig);
    float max_p = -300.0f;
    uint32_t max_i = 0;
    for (uint32_t k = 0; k < n; k++) {
        double t = static_cast<double>(s->sample_pos + k) / fs;
        double i = noise_v * gauss(s), q = noise_v * gauss(s);
        if (pulse_on(s, t)) {
            for (const Tone& tone : s->tones) {
                double off = tone.freq_hz - s->iqs.CenterFreq_Hz;
                if (std::fabs(off) > fs / 2) continue;
                double a = std::sqrt(std::pow(10.0, tone.dbm / 10.0) / 20.0);
                double ph = 2 * M_PI * off * t;
                i += a * std::cos(ph);
                q += a * std::sin(ph);
            }
        }
        bus_sample(s, t, s->iqs.CenterFreq_Hz, fs, &i, &q);
        double ci = std::fmax(-full_scale, std::fmin(full_scale, std::round(i / scale)));
        double cq = std::fmax(-full_scale, std::fmin(full_scale, std::round(q / scale)));
        if (bpc == 2) {
            reinterpret_cast<int16_t*>(s->buffer.data())[2 * k] = static_cast<int16_t>(ci);
            reinterpret_cast<int16_t*>(s->buffer.data())[2 * k + 1] = static_cast<int16_t>(cq);
        } else if (bpc == 4) {
            reinterpret_cast<int32_t*>(s->buffer.data())[2 * k] = static_cast<int32_t>(ci);
            reinterpret_cast<int32_t*>(s->buffer.data())[2 * k + 1] = static_cast<int32_t>(cq);
        } else {
            s->buffer[2 * k] = static_cast<int8_t>(ci);
            s->buffer[2 * k + 1] = static_cast<int8_t>(cq);
        }
        float p = static_cast<float>(10 * std::log10(20 * (ci * ci + cq * cq) * scale * scale + 1e-30));
        if (p > max_p) {
            max_p = p;
            max_i = k;
        }
    }
    *AlternIQStream = s->buffer.data();
    if (ScaleToV) *ScaleToV = static_cast<float>(scale);
    if (TriggerInfo) {
        std::memset(TriggerInfo, 0, sizeof(*TriggerInfo));
        TriggerInfo->SysTimerCountOfFirstDataPoint = s->sample_pos;
    }
    if (MeasAuxInfo) {
        std::memset(MeasAuxInfo, 0, sizeof(*MeasAuxInfo));
        MeasAuxInfo->MaxIndex = max_i;
        MeasAuxInfo->MaxPower_dBm = max_p;
        MeasAuxInfo->Temperature = 3512;
    }
    s->sample_pos += n;
    return APIRETVAL_NoError;
}

}  // extern "C"

// sizeof() of the header's structures, to check HAROGIC's Python wrapper against the header.
extern "C" __attribute__((visibility("default"))) int htrasim_struct_size(const char* name) {
#define SZ(T) if (std::strcmp(name, #T) == 0) return (int)sizeof(T);
    SZ(BootProfile_TypeDef) SZ(BootInfo_TypeDef) SZ(DeviceInfo_TypeDef) SZ(DeviceState_TypeDef)
    SZ(SWP_Profile_TypeDef) SZ(SWP_TraceInfo_TypeDef) SZ(MeasAuxInfo_TypeDef) SZ(IQS_Profile_TypeDef)
    SZ(IQS_StreamInfo_TypeDef)
    if (std::strcmp(name, "TriggerInfo_TypeDef") == 0) return (int)sizeof(IQS_TriggerInfo_TypeDef);
#undef SZ
    return -1;
}
