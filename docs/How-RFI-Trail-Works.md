# How RFI Trail is built, and why

This page explains how the program is put together: who does what, what happens when you press a button, how a failure in one place is kept from taking down the rest, why the 3.0 changes were made, and what they cost. You do not need it to use the program, but it makes the behaviour easier to predict, and it tells you what to look at when something goes wrong.

## 1. The pieces

RFI Trail is not one program but a small team of programs that talk to each other on your own computer. Nothing here goes over the internet (only the map tiles do).

| Piece | What it is | When it exists | What it does |
|---|---|---|---|
| **The page** | The screen you see in your browser (`localhost:8790`), or the phone page | While you use it | Shows pictures and buttons. It holds no radio and no data of its own; close it and the program can carry on. |
| **The control panel** | The main program (`nt_app.py`) | From the start icon until you close the program | The hub. Serves the page, keeps your settings, starts and stops everything else, draws the live pictures and plays the sound. |
| **A radio helper** | One small program per USB radio (each RTL-SDR dongle, the SDRplay) | While that radio has a live view | Owns the dongle. It does nothing but talk to the driver and hand finished blocks of samples to the control panel. |
| **The network and CAT radios** | Part of the control panel (the "slices" engine) | While their slots are live | The ANAN, Hermes Lite 2, FlexRadio and CAT radios are read inside the control panel, one thread each. They need no vendor driver, so they cannot crash the way a driver can. |
| **The logger** | A separate program (`nt_logger.py`) | Only between **Start logging** and **Stop logging** | Reads the GPS, decides when the next dot is due, asks for the signal level of each of your frequencies, and writes the file. |

Your data lives in plain files (the drive's `.csv`, the maps, the settings), so none of the pieces above holds anything you could lose by closing it.

## 2. The flow of actions

### Starting the program

1. You click the desktop icon. The new copy first asks whether RFI Trail is **already running** (it asks the running copy over the local port). If so, a small window offers **Close**, **Close & Restart** or **Just show running program**. A copy that is logging is never closed.
2. It ends any radio helper that an earlier run left behind (a helper that still holds a dongle is the usual reason for "No RTL-SDR dongle found" after a crash).
3. It starts the control panel and opens the page.
4. For every slot that has a USB radio, the control panel starts a helper, and the live view (spectrum, waterfall, sound) begins. Network and CAT slots start their reading threads. A radio that is missing is retried every 15 seconds and the slot says why.

### The live view (always running)

A helper reads the dongle in blocks of about 40 ms of radio and sends each block to the control panel. The control panel makes the picture (a spectrum and a waterfall line) and the sound from it, and the page asks for them about 25 times a second. This runs whether or not you are logging.

### Start logging

1. The control panel decides, radio by radio, who keeps what: every radio that has a live view **stays open in the control panel**, and the logger is told so (it is given the panel's address and the list of radios).
2. It starts the logger. The logger opens the GPS and, for each of your frequencies, gets its reading from the live view instead of opening the radio:
   - a USB radio's helper keeps its **last block** of samples; the logger's reading is a measurement of that block (about 33 ms of radio at 1 million samples a second). If the frequency is inside the picture, nothing is retuned. If it is outside, the helper retunes for a moment, measures, and goes back; the reading is marked as retuned;
   - a network or CAT radio's reading comes from the receiver the slot already has. A reading older than about 3 seconds is thrown away rather than logged as if it were fresh.
3. When the distance (or the time) for the next dot has passed, the logger takes one reading of each frequency, writes one row per frequency (position, speed, level, calibrated level, slot, radio), and flushes the file to disk.
4. The control panel shows the latest readings and builds the map from the file.

### Stop logging and closing

**Stop logging** ends the logger, which finishes and keeps its file. The live views carry on. **Quit** (or closing the browser window, if that setting is on) stops the live views, the logger and the helpers. If the control panel is killed while logging, the helpers end by themselves within seconds, and the logger, which can no longer get readings, ends and keeps its file after about 20 seconds.

## 3. How things are kept apart, and what happens when one fails

The idea is simple: **put every part that can fail badly in a box of its own**, and make the box easy to rebuild.

| What fails | What you see | Why the rest keeps working |
|---|---|---|
| The dongle's driver crashes ("access violation") | That one slot blinks and restarts within a second or two | The driver lives in the radio's own helper process. When it dies, only that process dies; the control panel notices, and starts a new helper. |
| A dongle is unplugged | The slot says the radio is not available and retries every 15 seconds; other slots carry on | The helper fails to start, and that is reported as a message, not a crash. |
| The program is killed or the computer crashes | After a restart, the dongle is free | A helper ends itself when its program is gone. Each helper also writes a small file naming itself and its program; the next start-up ends any helper whose program no longer exists. |
| The logger is stopped or fails | The live view and sound are unaffected | The logger never owns a radio; it only asks for readings. |
| The control panel is killed during logging | Logging ends and the file is kept | The logger checks that the panel still answers, and finishes cleanly if it does not. |
| A network radio drops packets | A message in the log, with the percentage | The radio's thread keeps going; the sound may have gaps, the logged level is not affected. |
| A reading cannot be taken (radio busy, stale reading) | That reading is skipped, never made up | A dot is written only from a real reading. |
| The page is closed or crashes | Nothing; logging continues | The page holds no state that matters. |

Two more rules make errors easy to find: every message that matters is written, with the time, to `Logs\program_errors.log` (the **support file** in Settings bundles it), and a crashed helper leaves a `crash_trace_helper_*.txt` there.

## 4. Why the 3.0 changes were made

Version 2 already had a live view and a logger, but they were two programs that wanted **the same radio**, and the radio can be opened by only one of them. That led to a string of problems, and each 3.0 change answers one of them.

- **"One bad driver stops everything."** The Windows RTL-SDR driver can crash the whole program with no warning. *Change: each USB radio gets its own helper process.* A crash then costs one slot a second or two. Chosen over "catch the error" because a driver crash cannot be caught from inside the program that is running it.
- **"Pressing Start logging takes the radio away."** In version 2 the live view closed so the logger could open the radio: the picture and the sound stopped, a network radio restarted, messages said to restart the radio. *Change: the live view always owns the radio and the logger asks it for readings.* This is also what you asked for in plain words: live view always running, recording just starts and stops with what the live view already supplies. It removes a whole class of "who has the radio now?" bugs.
- **"Calibration followed the slot, not the radio."** A calibration belongs to a radio and its antenna, not to the box on the screen that happens to use it. *Change: calibration is stored per radio and every slot using that radio shows it.*
- **"A dongle stayed busy after a crash."** *Change: helpers end themselves, leave a trace file and are cleaned up at the next start.*
- **"Starting a second copy caused confusing errors."** *Change: the start-up check and its three choices.*
- **Smaller fixes that came from testing on real equipment:** the logger no longer asks the panel for 20 or more readings a second while it waits for the next dot (this cut the RTL's sound), helper commands on Windows no longer flash a black window, and the live map can no longer show through a window opened over it.

## 5. What it costs: the downsides

Every design is a trade. These are the ones to know about.

- **More processes.** Each USB radio costs one extra program (about a second to start, and some memory). Several dongles mean several helpers. This is the price of isolation.
- **Starting a helper is not free.** A missing dongle is retried every 15 seconds, and each try starts a new helper that fails; it is quick and now invisible, but it is work that a cheaper check could avoid. The check cannot simply be done in the main program, because asking the driver is the very thing that can crash it.
- **Samples are copied between programs.** A radio's blocks (a few megabytes a second) travel through a pipe to the control panel. This is comfortable for one or two dongles, and one more thing to watch if many run on a slow computer.
- **A frequency outside the picture costs a retune.** A frequency inside the live picture is measured without touching the radio. One that is outside it needs the helper to retune for a few tenths of a second, so the **sound pauses briefly at every dot** for that slot. Keep the picture wide enough to hold the frequencies you log, or put each such frequency on its own radio.
- **The logger now depends on the control panel.** It holds no radio of its own, so if the panel stops answering, logging ends (and saves). Before, the logger was more independent.
- **A reading is a snapshot, not an average.** It measures the latest block (about a thirtieth of a second), which is fast, and is what lets a dot be placed accurately, but it fluctuates more than a long average. Compare places with the same slot and use the **Peak or average** setting for the map.
- **Closing a helper does not close the driver politely.** To avoid the driver's own shutdown crash, the helper ends abruptly. In rare cases a dongle then needs to be unplugged and plugged back in.
- **Stopping a live view while logging means no readings for that radio.** The logger will say the live view is not running and skip those readings until it is started again.
- **Network radios depend on the network.** Packet loss shows up as gaps in sound; use a cable.
- **Only a little of it is proven on a long real drive.** The behaviour above is tested on the bench and in short drives with an ANAN, a FlexRadio, an SDRplay and an RTL-SDR; a long noise-hunting drive checked against a known source is still ahead.

## 6. Where to look when something is wrong

1. The top bar shows the **version**; make sure it is the one you think you are running.
2. The slot's own message says what the radio reported.
3. `Logs\program_errors.log` (Windows) or `~/Library/Logs/RFI_Trail.log` (Mac) has the details, with times.
4. **Settings, Make a support file** collects them to send along with a description of what you did.
