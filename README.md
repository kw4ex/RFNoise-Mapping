# RFI Trail

Find power-line and other radio noise (RFI, radio-frequency interference) by driving a route.

RFI Trail logs the signal level on up to four frequencies you choose, together with your GPS position, and draws it as colored dots on a street map, so you can see where the noise is loudest and follow it to the source. It works with the radio you already own. RFI Trail is the successor to **RF Noise Map**.

![The RFI Trail control panel (in Practice mode, with a simulated FlexRadio)](docs/images/panel.png)

> **Status (3.0.0zg, a testing release):** shared as is, no warranty, use at your own risk. Tested on a Windows 11 PC and an Apple-silicon MacBook with a real **ANAN-7000DLE MkIII** and a real **FLEX-6700** (and, in the RF Noise Map versions, a real SDRplay RSP1 and Hermes Lite 2). an **RTL-SDR Blog V3** dongle (and an SDRplay) on the Mac, on FM, weather and VHF/UHF; **HF with the dongle, and CAT radios (Icom, Yaesu, Kenwood, Elecraft), have been tried only against simulated radios.** A full real-world noise-hunting drive is the next milestone. Reports are welcome on the [Issues](../../issues) page.

**Read the story:** [The Story of RFI Trail](docs/The-Story-of-RFI-Trail.md) ([PDF](docs/guides/The-Story-of-RFI-Trail.pdf)): the idea, the road bumps, and what it does today. **How it is built:** [How RFI Trail is built, and why](docs/How-RFI-Trail-Works.md) ([PDF](docs/guides/How-RFI-Trail-Works.pdf)): the pieces, the flow, how failures are kept apart, and what the design costs. **User guide:** [PDF](docs/guides/RFI_Trail_User_Guide.pdf) (it is also built into the program: press **Help & guide**).

## Download and install

The newest version (3.0.0zg) can be downloaded straight from this page with the links below. (Older versions are on the [Releases](../../releases) page.)

**Windows 10 / 11**
1. Download [`RFI_Trail_Windows_v3.0.0zg.zip`](https://github.com/kw4ex/RFNoise-Mapping/raw/main/downloads/RFI_Trail_Windows_v3.0.0zg.zip) and unzip it.
2. Double-click `Install_RFI_Trail_Windows.bat`. It tells you what it is about to do before each step, and the usual answer is just Enter.
3. At the end, say yes to the firewall question if you use a network radio (ANAN, Hermes Lite 2, FlexRadio).

**Mac**
1. Download [`RFI_Trail_Mac_v3.0.0zg.zip`](https://github.com/kw4ex/RFNoise-Mapping/raw/main/downloads/RFI_Trail_Mac_v3.0.0zg.zip) and unzip it.
2. Open the `mac` folder and double-click `Install_RFI_Trail.command`. If macOS says it "cannot be opened because Apple cannot check it", that is normal: click **Done**, then open **Apple menu > System Settings > Privacy & Security**, scroll down and click **Open Anyway**, enter your password and click **Open**. It is only needed the first time. Step-by-step with all the clicks: `START_HERE.txt` in the zip.

First try: press **Settings**, then **Try a practice drive + map**. No radio is needed.

## What is new in 3.0

- **The live view is always running, and logging just starts and stops using it.** Pressing Start logging no longer takes a radio away: the picture and the sound keep going while the logger reads from the same live view.
- **Every USB radio (RTL-SDR dongle, SDRplay) runs in its own helper program,** so a driver crash restarts only that one slot instead of the whole program.
- **Calibration belongs to the radio,** not the slot.
- **Starting a second copy offers a choice:** Close, Close & Restart, or Just show running program (a copy that is logging is never closed).
- Fixes found in field testing: no more black console windows flashing on Windows, the map can no longer cover the Hardware window, leftover helpers are cleaned up, the logger ends and saves if the control panel disappears.
- **Added since 3.0.0 (3.0.0l to 3.0.0zg):** on a Mac, a slot switched off on a Flex hands its slice back at once (a 6300 has only 2), and, when macOS blocks the program from a Flex on the local network ("No route to host"), the program restarts itself through Terminal by itself (once; there is also a **Fix through Terminal** button), and the Mac installer now says what to expect (Terminal then starts out of sight and the start-up is one clean start); a slot that follows an empty slot now shows its picture; dragging a Flex picture moves the tuning bar with the pointer; two-finger swipes tune in steady steps, with a **Swipe sensitivity** slider in Settings; a second RTL-SDR dongle is found when the first is already open; the ANAN's **Detail per frequency** setting is available (lower it on Wi-Fi); GPS apps that send by **UDP** (such as NMEA Send Location) and apps that mix their sentences (GPS Metrics) work; the GPS message names an app that sends too slowly; the Hardware screen is tidier; and the Mac install steps explain the "cannot be opened" message; a USB GPS with no fix is described correctly; the Hermes Lite 2 reconnects by itself after a power cycle (no need to press Find radios); maps can be saved as a **.zip**; the **Email** button lets you pick Apple Mail or Outlook, your usual email program, or Gmail; and "Show in folder" on the Mac tries other ways and says why when it cannot.

The details are in the [3.0.0zg release notes](docs/release-notes/v3.0.0zg.md) (and the [3.0.0w notes](docs/release-notes/v3.0.0w.md)) (and the [3.0.0 notes](docs/release-notes/v3.0.0.md)).

## What it does

- Logs up to **four frequencies** at once, saved **by distance** (for example every 10 feet) **or by time**, each reading timed to the millisecond, so a map can show one dot every X feet of route whatever speed you drove.
- Draws a **street map** of colored dots (blue = weak, red = strong), exports to **Google Earth (.kml)**, and keeps backups.
- Every frequency slot is a full **panadapter** (live spectrum and waterfall) with a built-in receiver (AM, SAM, USB, LSB, CW, narrow FM): click a signal to tune it, listen, record audio, and see its S-meter.
- **Your radios, your mix.** SDRplay RSP1, Hermes Lite 2, ANAN, FlexRadio 6000/8000, RTL-SDR dongles, and CAT radios (Icom, Yaesu, Kenwood, Elecraft) in Follow (read only) or Control mode. Each slot picks its own radio; only radios that a slot uses are ever opened.
- **Hardware setup** window with a radio scan, a "Ready to drive?" check, saved setups and per-slot calibration.
- **Practice mode** with a pretend radio and GPS, and a loud banner whenever it is on.
- **Context help**: point at anything and press **?** (or F1).
- GPS from a USB puck or an iPhone (the GPS2IP app).
- **Phone and tablet page** (iPhone, iPad, Android): a QR box on the main screen opens a page built for a small screen with a big live S-reading, **Start / Stop / Mark spot** buttons, a strong-signal alert on the phone, a map that follows you and the four slot panadapters. It is on by default and can be switched off with one button. (Same Wi-Fi or hotspot as the computer.)
- **Picture smoothness**: a setting that makes the panadapter line smoother and easier on the eyes. It changes only the drawing, never the logged readings.
- **Close the browser window and the program closes by itself** (a setting, on by default; it never closes during a drive). On a Mac the start icon also asks "Allow clamshell mode?" to keep the Mac awake while the program runs.

## Radio drivers

Hermes Lite 2, ANAN and FlexRadio need no driver (on Windows the installer offers to allow their network data through the firewall). An SDRplay needs the SDRplay API (and PothosSDR on Windows) from their own sites; see the guide. Only one program can use a radio at a time, so close Thetis, SDR Console and similar first.

## Credits and history

Designed and tested on the air by **KW4EX**.

**With thanks to Jeff Stuparits, W4DD**, whose own noise-mapping program and generous help, to the author and to many other hams, inspired this one and many of its ideas.

RFI Trail grew from **RF Noise Map** (versions 1.x), which was published in this repository. The last RF Noise Map files remain available on the branch `rfnoise-mapping-legacy`, and its release notes are in [docs/legacy](docs/legacy/). An earlier test version of RFI Trail was called "Noise Trail"; the installers move its data across for you.

## Not made or approved by

SDRplay, Apple, Microsoft, FlexRadio, Apache Labs, Icom, Yaesu, Kenwood, Elecraft, or any other radio maker.

## License

[MIT](LICENSE). Free to use and share.
