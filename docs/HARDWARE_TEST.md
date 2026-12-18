# Hardware test checklist

Run with each release candidate on real instruments. Record API versions from
Help → About and attach `%APPDATA%\RFBench\RFBench\logs\rfbench.log` to any issue.

Setup: connect VSG60A RF out → 30 dB attenuator → analyzer RF in.

| # | Test | Expected |
|---|------|----------|
| 1 | `RFBench.exe --self-test r.json` | exit code 0 |
| 2 | Instruments → Connect…, Scan USB | BB60D, SM435B, VSG60A listed with serials |
| 3 | Connect all three | Tabs open; VSG60A shows **RF OFF**; About lists the three DLL paths/versions |
| 4 | VSG60A 1 GHz, −20 dBm CW, RF ON; BB60D center 1 GHz, span 1 MHz | Peak at 1 GHz ≈ −50 dBm (−20 − 30 dB pad), within ±1.5 dB |
| 5 | Same on SM435B | Same reading, within ±1.5 dB |
| 6 | Both analyzers running at the same time | Both update; no freezes; sweeps/s shown |
| 7 | VSG60A 64QAM, level means *Average*, −20 dBm; channel power 2.4 MHz | ≈ −50 dBm, within ±1 dB |
| 8 | F12 | RF OFF on the VSG60A (confirm on the analyzer) |
| 9 | Unplug the BB60D USB while running | Error message, sweeping stops, app stays responsive; reconnect works |
| 10 | SM435B 28 GHz, span 100 MHz, sweep speed Fast, RBW 100 kHz | Sweeps; no errors |
| 11 | SM435B 300 MHz with preselector on/off | Both work; noise/spur difference visible |
| 12 | Raise VSG level until analyzer reports overload | "ADC OVERLOAD" banner appears |
| 13 | Export CSV, PNG, JPG; save session; close; File → Restore last session | Files valid; session restores with RF OFF |
| 14 | Close the app with RF ON | VSG60A RF switches off |
