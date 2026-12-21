RF Bench - Windows release
==========================

1. Unzip this folder anywhere (for example C:\Tools\RFBench). Keep all files together.
   (Or use RFBench-<version>-win64-setup.exe instead: it installs without admin rights,
   adds a Start menu entry, and keeps the "sdk" DLLs when you update or uninstall.)

2. Copy the Signal Hound x64 DLLs into the "sdk" folder next to RFBench.exe:
     bb_api.dll + ftd2xx.dll   (BB60D)
     sm_api.dll                (SM435B / SM200)
     vsg_api.dll               (VSG60A)
   They come with the free Signal Hound SDK:
   https://signalhound.com/software/signal-hound-software-development-kit-sdk/
   If Spike or the VSG software is installed, the app also looks in
   C:\Program Files\Signal Hound\... automatically.
   The DLLs are not included here because they belong to Signal Hound.

3. The DLLs need the Microsoft Visual C++ 2015-2022 x64 runtime (vc_redist.x64.exe).
   Most PCs that have Signal Hound software installed already have it.

4. Start RFBench.exe. Instruments -> Connect... (Ctrl+N) scans USB.
   No hardware yet? Instruments -> Add simulated analyzer / generator.

Safety: generators connect with RF OFF. F12 switches every generator off.

Check an install:  RFBench.exe --self-test report.json   (exit code 0 = pass)
Logs:              %APPDATA%\RFBench\RFBench\logs\rfbench.log
Help -> About shows which DLLs and API versions were loaded.
