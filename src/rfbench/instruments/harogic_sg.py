"""HAROGIC vector signal generators through HAROGIC's H2 API (experimental).

Uses HAROGIC's own Python wrapper, ``h2_api.py`` (see :mod:`rfbench.sdk.harogic` for where it
goes). Not yet verified on real hardware: it is tested against a simulated device built from
HAROGIC's SDK header (tests/harogic_sim).

CW and IQ waveform playback (which also covers pulses and RF Bench's modulations). The level
is that of a full-scale waveform (|IQ| = 1 -> int16 32767), as for the other IQ generators.

Addresses::

    harogic-sg               first USB device
    harogic-sg:1             USB device number 1 (from 0)
    harogic-sg@192.168.1.100[:5000]   over Ethernet
"""

from __future__ import annotations

import ctypes
import logging
from typing import Any

import numpy as np

from ..sdk import SdkError
from ..sdk import harogic as hsdk
from .base import (
    DeviceAddress, DeviceInfo, GeneratorCapabilities, InstrumentError, Kind, NotConnectedError, SignalGenerator,
)

log = logging.getLogger(__name__)

ETH_DEFAULT_PORT = 5000
#: HAROGIC's examples repeat short waveforms up to this many IQ points before downloading.
MIN_WAVEFORM_POINTS = 131072
FULL_SCALE = 32767

# h2_api.h values (fixed by the C ABI).
STATE_OFF, STATE_ON = 0, 1
TX_CW, TX_PLAYBACK = 0, 2
TRIGGER_SOURCE_BUS = 0
TRIGGER_ACTION_SWEEP = 1
MAXCHANNELS = 8

_DEFAULT_CAPS = GeneratorCapabilities(min_freq_hz=9e3, max_freq_hz=6.3e9, min_level_dbm=-120.0, max_level_dbm=10.0,
                                      has_iq=True, min_sample_rate_hz=1e3, max_sample_rate_hz=125e6,
                                      model="HAROGIC")


def _wrap(exc: SdkError) -> InstrumentError:
    return InstrumentError(str(exc), transient=exc.transient)


def _text(raw: Any) -> str:
    return bytes(raw).split(b"\0")[0].decode("utf-8", "replace").strip()


def waveform_to_int16(iq: np.ndarray) -> np.ndarray:
    """Interleaved int16 IQ for HAROGIC (|IQ| = 1 -> 32767), repeated up to MIN_WAVEFORM_POINTS."""
    iq = np.asarray(iq, dtype=np.complex64)
    copies = -(-MIN_WAVEFORM_POINTS // len(iq))
    if copies > 1:
        iq = np.tile(iq, copies)  # whole copies, so the loop stays seamless
    out = np.empty(2 * len(iq), dtype=np.int16)
    out[0::2] = np.clip(np.round(iq.real * FULL_SCALE), -FULL_SCALE, FULL_SCALE)
    out[1::2] = np.clip(np.round(iq.imag * FULL_SCALE), -FULL_SCALE, FULL_SCALE)
    return out


class HarogicGenerator(SignalGenerator):
    driver_name = "harogic-sg"

    def __init__(self, address: DeviceAddress | None = None):
        super().__init__(address or DeviceAddress("harogic-sg"))
        self._h: Any = None
        self._dev: ctypes.c_void_p | None = None
        self._ch: Any = None  # channel array (the wrapper's ``channel * MAXCHANNELS``)
        self._caps = _DEFAULT_CAPS
        self._wave_id: int | None = None
        self._warnings: list[str] = []

    # -- discovery / lifecycle -------------------------------------------------------------
    @classmethod
    def discover(cls) -> list[DeviceInfo]:
        h = hsdk.load_h2()
        infos = (h.device_info * MAXCHANNELS)()
        count = ctypes.c_uint32(0)
        hsdk.h2_check("device_list_usb", h.dll.device_list_usb(infos, ctypes.byref(count)))
        return [
            DeviceInfo(DeviceAddress("harogic-sg", serial=i), Kind.GENERATOR, "HAROGIC",
                       _text(infos[i].model_name) or "H2", serial=f"{infos[i].uid_h32:08X}{infos[i].uid_l64:016X}")
            for i in range(min(count.value, MAXCHANNELS))
        ]

    @property
    def is_open(self) -> bool:
        return self._dev is not None

    @property
    def capabilities(self) -> GeneratorCapabilities:
        return self._caps

    def _tx(self) -> Any:
        if self._dev is None:
            raise NotConnectedError("HAROGIC generator is not connected")
        return ctypes.pointer(self._ch[0])

    def _call(self, func: str, *args: Any) -> int:
        return hsdk.h2_check(func, getattr(self._h.dll, func)(*args), self._warnings)

    def open(self) -> DeviceInfo:
        if self._dev is not None:
            return self.info  # type: ignore[return-value]
        h = self._h = hsdk.load_h2()
        version = hsdk.h2_version(h)
        if version and version.split(".")[:2] != hsdk.H2_TESTED_VERSION.split(".")[:2]:
            log.warning("HAROGIC H2 API %s: RF Bench was tested with %s", version, hsdk.H2_TESTED_VERSION)
        dev = ctypes.c_void_p()
        dinfo = h.device_info()
        ch = (h.channel * MAXCHANNELS)()
        self._warnings = []
        try:
            if self.address.host:
                parts = self.address.host.split(".")
                if len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) < 256 for p in parts):
                    raise InstrumentError(f"HAROGIC Ethernet devices are addressed by IPv4 address, "
                                          f"not '{self.address.host}'")
                eth = h.eth_setting()
                eth.is_ipv6 = 0
                for i, p in enumerate(parts):
                    eth.ip_address[i] = int(p)
                eth.remote_port = self.address.port or ETH_DEFAULT_PORT
                eth.read_timeout = 5000
                self._call("device_open_eth", ctypes.byref(eth), 1, ctypes.byref(dev), ch, ctypes.byref(dinfo))
            else:
                num = self.address.serial or 0
                infos = (h.device_info * MAXCHANNELS)()
                count = ctypes.c_uint32(0)
                self._call("device_list_usb", infos, ctypes.byref(count))
                if num >= count.value:
                    raise InstrumentError(f"HAROGIC generator {num} not found ({count.value} connected)")
                self._call("device_open_usb", num, max(1, int(infos[num].chn)), ctypes.byref(dev), ch,
                           ctypes.byref(dinfo))
            self._dev, self._ch = dev, ch
            tx = self._tx()
            # Safe state: RF off before anything else.
            self._call("tx_config_output", tx, STATE_OFF, STATE_OFF)
            self._caps = self._query_caps(_text(dinfo.model_name))
            fc, level = ctypes.c_double(), ctypes.c_float()
            self._call("tx_query_ffm", tx, ctypes.byref(fc), ctypes.byref(level))
            self.state.frequency_hz, self.state.level_dbm = float(fc.value), float(level.value)
            self.state.rf_on, self.state.mode = False, "cw"
            versions = [_text(dinfo.version_name[i]) for i in range(min(int(dinfo.versions), 16))]
            self.info = DeviceInfo(
                self.address if self.address.host else DeviceAddress("harogic-sg", serial=self.address.serial or 0),
                Kind.GENERATOR, "HAROGIC", _text(dinfo.model_name) or "H2",
                serial=f"{dinfo.uid_h32:08X}{dinfo.uid_l64:016X}", firmware=" / ".join(v for v in versions if v),
                api_version=version, extra={"channels": int(dinfo.chn), "experimental": True,
                                            "open_warnings": list(self._warnings)},
            )
        except SdkError as exc:
            self._close_quietly()
            raise _wrap(exc) from exc
        except Exception:
            self._close_quietly()
            raise
        if self._warnings:
            log.warning("HAROGIC generator open: %s", "; ".join(self._warnings))
        log.info("Opened HAROGIC %s (H2 API %s)", self.info.title, version)
        return self.info

    def _query_caps(self, model: str) -> GeneratorCapabilities:
        cap = self._h.tx_channel_capabilities()
        try:
            self._call("channel_tx_query_capabilities", self._tx(), ctypes.byref(cap))
        except SdkError as exc:
            log.info("HAROGIC capability query failed (%s); using defaults", exc)
            return _DEFAULT_CAPS
        if cap.freq_max <= cap.freq_min or cap.level_max <= cap.level_min:
            return _DEFAULT_CAPS
        return GeneratorCapabilities(
            min_freq_hz=float(cap.freq_min), max_freq_hz=float(cap.freq_max),
            min_level_dbm=float(cap.level_min), max_level_dbm=float(cap.level_max), has_iq=True,
            min_sample_rate_hz=float(cap.playback_srate_min) or _DEFAULT_CAPS.min_sample_rate_hz,
            max_sample_rate_hz=float(cap.playback_srate_max) or _DEFAULT_CAPS.max_sample_rate_hz,
            level_step_db=float(cap.level_step_min) if cap.level_step_min > 0 else 0.0,
            model=f"HAROGIC {model}".strip(),
        )

    def _close_quietly(self) -> None:
        if self._dev is not None and self._h is not None:
            try:
                self._h.dll.tx_config_output(ctypes.pointer(self._ch[0]), STATE_OFF, STATE_OFF)
            except Exception:  # noqa: BLE001
                pass
            try:
                self._h.dll.device_close(ctypes.byref(self._dev))
            except Exception:  # noqa: BLE001
                pass
        self._dev = None

    def close(self) -> None:
        if self._dev is None:
            return
        try:
            self._call("tx_config_output", self._tx(), STATE_OFF, STATE_OFF)
        except SdkError as exc:
            log.warning("%s", exc)
        try:
            self._call("device_close", ctypes.byref(self._dev))
        except SdkError as exc:
            log.warning("%s", exc)
        finally:
            self._dev = None
            self._wave_id = None
            self.state.rf_on = False

    # -- output ------------------------------------------------------------------------------
    def _start(self) -> None:
        """Configure the stream and (re)start the channel: settings take effect at channel_start."""
        h, tx = self._h, self._tx()
        setting = h.tx_stream()
        setting.state = STATE_ON
        keep: list[Any] = []
        playback = self.state.mode == "iq" and self._wave_id is not None
        if playback:
            setting.mode = TX_PLAYBACK
            setting.waveforms = 1
            ids = (ctypes.c_int16 * 1)(self._wave_id)
            repeat = (ctypes.c_int32 * 1)(-1)  # loop until stopped
            rate = (ctypes.c_double * 1)(self.state.sample_rate_hz)
            keep += [ids, repeat, rate]
            setting.waveform, setting.repeat, setting.playback_srate = ids, repeat, rate
        else:
            setting.mode = TX_CW
        trigger = h.stream_trigger()
        trigger.source = TRIGGER_SOURCE_BUS
        trigger.response_count = -1
        self._call("tx_config_stream", tx, 0, ctypes.byref(setting), ctypes.byref(trigger))
        self._call("channel_config_trigger", tx, 0, TRIGGER_ACTION_SWEEP)
        self._call("channel_config_port", tx, 0)
        self._call("tx_config_output", tx, STATE_ON, STATE_ON if playback else STATE_OFF)
        self._call("channel_start", tx)
        self._call("channel_bus_trigger", tx, 1)
        del keep

    def _apply_ffm(self, hz: float, dbm: float) -> None:
        tx = self._tx()
        self._call("tx_config_ffm", tx, hz, dbm)
        fc, level = ctypes.c_double(), ctypes.c_float()
        self._call("tx_query_ffm", tx, ctypes.byref(fc), ctypes.byref(level))
        self.state.frequency_hz, self.state.level_dbm = float(fc.value), float(level.value)
        if self.state.rf_on:
            self._start()

    def set_frequency(self, hz: float) -> float:
        hz = float(np.clip(hz, self._caps.min_freq_hz, self._caps.max_freq_hz))
        try:
            self._apply_ffm(hz, self.state.level_dbm)
        except SdkError as exc:
            raise _wrap(exc) from exc
        return self.state.frequency_hz

    def set_level(self, dbm: float) -> float:
        dbm = float(np.clip(dbm, self._caps.min_level_dbm, self._caps.max_level_dbm))
        try:
            self._apply_ffm(self.state.frequency_hz, dbm)
        except SdkError as exc:
            raise _wrap(exc) from exc
        return self.state.level_dbm

    def set_rf_output(self, on: bool) -> None:
        try:
            if on:
                self._start()
            else:
                self._call("tx_config_output", self._tx(), STATE_OFF, STATE_OFF)
        except SdkError as exc:
            raise _wrap(exc) from exc
        self.state.rf_on = on

    def output_cw(self) -> None:
        self.state.mode = "cw"
        self.state.waveform_name = ""
        self.state.waveform_samples = 0
        try:
            if self.state.rf_on:
                self._start()
        except SdkError as exc:
            raise _wrap(exc) from exc

    def play_iq(self, iq: np.ndarray, sample_rate_hz: float, name: str = "") -> None:
        iq = np.ascontiguousarray(iq, dtype=np.complex64)
        if iq.ndim != 1 or len(iq) == 0:
            raise InstrumentError("IQ waveform must be a non-empty 1-D array")
        peak = float(np.max(np.abs(iq)))
        if peak > 1.0 + 1e-6:
            raise InstrumentError(f"IQ magnitude must be <= 1.0 (peak is {peak:.3f})")
        sr = float(np.clip(sample_rate_hz, self._caps.min_sample_rate_hz, self._caps.max_sample_rate_hz))
        data = waveform_to_int16(iq)
        wave_id = ctypes.c_uint16(0)
        self._tx()  # connected?
        try:
            self._call("tx_clear_waveform", ctypes.byref(self._dev))
            self._call("tx_download_waveform", ctypes.byref(self._dev),
                       data.ctypes.data_as(ctypes.POINTER(ctypes.c_int16)), len(data) // 2, ctypes.byref(wave_id))
            self._wave_id = int(wave_id.value)
            self.state.sample_rate_hz = sr
            self.state.mode = "iq"
            self.state.waveform_name = name
            self.state.waveform_samples = len(iq)
            if self.state.rf_on:
                self._start()
        except SdkError as exc:
            self._wave_id = None
            self.state.mode = "cw"
            raise _wrap(exc) from exc

    def stop(self) -> None:
        try:
            self._call("tx_config_output", self._tx(), STATE_OFF, STATE_OFF)
        except SdkError as exc:
            raise _wrap(exc) from exc

    def diagnostics(self) -> dict[str, float]:
        temp = ctypes.c_float(0.0)
        try:
            self._tx()
            self._call("device_query_temperature", ctypes.byref(self._dev), 0, ctypes.byref(temp))
        except SdkError as exc:
            raise _wrap(exc) from exc
        return {"temperature_c": float(temp.value)}
