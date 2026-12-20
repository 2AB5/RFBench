# Examples

Every script runs without hardware with `--sim` (simulated instruments, or a small demo SCPI
instrument for the SCPI examples). Without `--sim` they use real instruments; see each
script's header or `--help` for addresses. Output files go to `examples/output/`.

```
pip install -e ".[dev]"      # from the repository root
cd examples
python 01_sweep_and_save.py --sim
```

| Script | What it shows |
|---|---|
| `01_sweep_and_save.py` | Find instruments, sweep, peaks, save CSV / PNG / JSON |
| `02_generator_cw.py` | CW carrier with level steps, RF off at the end |
| `03_modulated_signals.py` | FSK, GFSK, QPSK, QAM, multitone, chirp, AM, FM at the same average power |
| `04_frequency_response.py` | Generator + analyzer frequency response |
| `05_two_analyzers.py` | Two analyzers at once |
| `06_generator_sweep.py` | Timed frequency / level sweep, measured at each step |
| `07_loss_corrections.py` | Cable / pad loss tables: generator level and analyzer readings at the DUT |
| `08_test_sequence.py` | Test sequence on a DUT serial, saved to the run history with yield and a trend CSV |
| `09_pulse_to_sigmf.py` | Pulse the generator, IEEE 181 pulse measurements, SigMF with one annotation per pulse |
| `10_mixer.py` | IF + LO generators as one generator at RF (sidebands, mirroring, conversion loss) |
| `11_scpi_basics.py` | Plain SCPI: `*IDN?`, set / query, error queue, binary blocks, optional queries |
| `12_scpi_generator.py` | A SCPI signal generator (Keysight, R&S, …) through RF Bench's driver |
| `13_vna_sweep.py` | VNA over SCPI: insertion loss, return loss, −3 dB bandwidth, Touchstone |
| `14_vna_cable_to_corrections.py` | Measure a cable on the VNA, use it as the analyzer's loss table |
| `15_scpi_script.py` | Run a text file of SCPI commands (any instrument) and log the replies |

SCPI addresses: `host[:port]` (raw socket, port 5025 by default), or a VISA resource such as
`USB0::0x0957::0x1F01::MY123::INSTR` (needs `pip install pyvisa pyvisa-py`). With a driver:
`scpi-sg@192.168.1.20`, `vna@192.168.1.30`, `vna@127.0.0.1:5025/harogic`.
