# Costco Queue Monitor

A Windows desktop app that opens several Chrome profiles, arranges them on
your screen, and periodically reads each window's queue ID, progress
percentage, and time left, logging every check to a CSV file.

> **Not affiliated with Costco.** This is an independent, unofficial tool.
> "Costco" is used only to describe what it is for.

## Features

- **Batch loading.** Opens profiles 5 at a time. After each batch, the app
  waits until you press **Continue**, so you can solve any captchas by hand.
- **Fixed spots on screen.** Each profile in a batch gets its own spot in a
  3×2 grid (numbered 1–6 in the table).
- **Parking.** When you press Continue, the finished batch moves just off the
  right edge of the screen to make room for the next one. The windows stay
  open and are still checked.
- **Skips profiles that are already open.** A profile that appears to be in
  use by a running Chrome is left alone.
- **Periodic checks.** Every 60 seconds by default (configurable). Each check
  reads queue ID, progress %, and time left, and shows the change since the
  last check.
- **CSV log.** Every check is appended to `queue_log.csv` next to the script.
- **Show Selected Chrome.** Select a profile and press the button (or
  double-click) to bring its window forward.
- **Export CSV** of the current table.
- **No console window.** The `.vbs` launcher starts the app silently.

## Requirements

- Windows 10 or 11
- [Python 3](https://www.python.org/downloads/) installed with the
  **py launcher** and `pyw` option (the default installer includes both)
- Google Chrome, with the profiles you want to use already set up
- [pywinauto](https://pypi.org/project/pywinauto/) (installed by the setup
  script)

## Setup

1. Download or clone this repository.
2. Double-click **`Setup_Queue_Monitor.bat`**. It runs
   `py -m pip install pywinauto` once and then waits for you to close it.
   You only need to do this once.

## Usage

1. Double-click **`Queue Monitor.vbs`**. (`Run_Queue_Monitor.bat` also works.
   It just starts the VBS launcher.)
2. Enter the queue link in **Link**. Optionally set:
   - **Name starts with**: only open profiles whose Chrome name starts with
     this text.
   - **Delay (s)**: seconds between opening windows.
   - **Check every (s)**: how often to read the queue pages (minimum 10).
3. Click **Launch Profiles**. The first batch of up to 5 windows opens.
4. Solve any captcha in each window. Then click **Continue to next batch**.
   Repeat until every profile is open.
5. Watch the table. Use **Check Now** for an immediate read.
6. To look at a profile, click its row and press **Show Selected Chrome**.

Press **Stop** to stop launching. Closing the app stops the periodic checks.

### Table columns

| Column    | Meaning                                              |
|-----------|------------------------------------------------------|
| Profile   | Chrome profile name                                  |
| Spot      | Screen position in the 3×2 grid (1–6)                |
| Queue ID  | Queue identifier(s) found on the page                |
| Progress  | Progress percentage read from the page               |
| Change    | Difference in progress since the previous check      |
| Time left | Time text found on the page                          |
| Checked   | Time of the last check                               |
| Window    | `open`, `parked`, or `closed`                        |

Values show `-` when they can't be read. Ambiguous matches show
`Ambiguous: …` with the candidates instead of guessing.

## How it works

- **Profiles** are read from Chrome's `Local State` file in
  `%LOCALAPPDATA%\Google\Chrome\User Data`.
- **Launching** runs `chrome.exe --profile-directory=<folder> --new-window <link>`
  for each profile.
- **Window detection:** after each launch, the app waits for a new Chrome
  window and assigns it to that profile. Windows are placed with the Win32
  API (`MoveWindow`, `ShowWindow`).
- **Active-profile check:** a profile is treated as open if its `LOCK` file
  is locked. This is a heuristic, so check that it matches what you see.
- **Reading pages** uses Windows UI Automation through pywinauto. The app
  reads visible text from each page and looks for:
  - queue IDs (UUIDs or `Q-…` codes),
  - time phrases such as "more than an hour", "under an hour", "2 hours", or
    "12:30",
  - progress from a progress bar's value, or a visible `xx%` as a fallback.

## Logs

`queue_log.csv` is written next to `queue_monitor.py`:

```
checked_at,profile,folder,queue_id,progress,time_left
2026-12-16T12:20:00,Gig 1,Profile 1,Q-abc123,42,more than an hour
```

This file can contain queue IDs and profile names. It is ignored by git.

## Troubleshooting

- **Nothing happens when I double-click the `.vbs`.** Check that `pyw` works
  in a terminal. If not, reinstall Python with the py launcher enabled.
  Otherwise run `queue_monitor.py` with `py` to see error messages.
- **`ModuleNotFoundError: pywinauto`.** Run `Setup_Queue_Monitor.bat`.
- **"Couldn't find chrome.exe."** Chrome must be installed in a standard
  location (`Program Files` or `%LOCALAPPDATA%`).
- **A profile is skipped even though it is closed.** Its `LOCK` file may still
  be locked. Close that profile in Chrome and launch again.
- **Progress says `-`.** The page may not expose its progress bar to
  accessibility tools. Use **View detected text** to see what was read.
  The progress reader may need adjusting for that page.
- **Windows are off-screen.** Parked windows sit just right of the main
  screen. If you use a second monitor on the right, they may appear there.

## Limitations

- Windows only.
- Chrome windows are matched by the order they open. Windows that open late
  can be matched to the wrong profile.
- Parsing depends on each page's text and accessibility tree. The app can
  break if the page changes.
- With many profiles open, each check can take a while.

## Use responsibly

Read the terms of any site you use this with. Automated checks and multiple
accounts may be prohibited. You are responsible for how you use this tool.
The app does not solve captchas; you solve them yourself.

## License

MIT. See [LICENSE](LICENSE).
