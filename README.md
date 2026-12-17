# Costco Queue Monitor

A single-file Windows app that opens several Chrome profiles in batches,
arranges them on your screen, and tracks each window's queue ID, progress
percentage, and time left in a live table. Every check is logged to a CSV file.

> **Not affiliated with Costco.** This is an independent, unofficial tool.
> "Costco" is used only to describe what it is for.

## Features

- **Batch loading.** Opens profiles 5 at a time. After each batch, the app
  waits until you press **Continue**, so you can solve any captchas by hand.
- **Fixed spots on screen.** Each profile in a batch gets its own spot in a
  3×2 grid (spots 1–6).
- **Parking.** When you press Continue, the finished batch moves just off the
  right edge of the screen to make room for the next one. The windows stay
  open and are still checked.
- **Skips profiles that are already open.** A profile that appears to be in
  use by a running Chrome is left alone.
- **Live table.** Each row shows a progress bar filled to the page's value, the
  percentage, a change pill (green up, grey flat, red down), time left, and the
  time of the last check.
- **Periodic checks.** Every 60 seconds by default (configurable), plus a
  **Check Now** button.
- **CSV log.** Every check is appended to `queue_log.csv` next to the script.
- **Show Selected Chrome.** Click a row and press the button (or double-click)
  to bring its window forward.
- **Export CSV** of the current table.
- **Single file, no terminal.** One `.pyw` file. It installs its one
  dependency the first time it runs.

## Requirements

- Windows 10 or 11
- [Python 3](https://www.python.org/downloads/) installed with the default
  options (this includes the `py` launcher and `pythonw`)
- Google Chrome, with the profiles you want to use already set up

## Get it

Download `queue_monitor.pyw` from this repository, or run this in PowerShell:

```powershell
Invoke-WebRequest https://raw.githubusercontent.com/nicdeleon00/Costco-Queue-Monitoring/main/queue_monitor.pyw -OutFile queue_monitor.pyw
```

## Usage

1. Double-click **`queue_monitor.pyw`**. The first run installs
   [pywinauto](https://pypi.org/project/pywinauto/) and shows a message while it does.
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

| Column    | Meaning                                                 |
|-----------|---------------------------------------------------------|
| #         | Row number in the table                                 |
| Page      | Page title from the Chrome window, with profile name and state below |
| Progress  | Progress bar and percentage from the page               |
| Change    | Difference in progress since the previous check         |
| Time left | Time text from the page                                 |
| Checked   | Time of the last check                                  |

Values show `-` or `—` when they can't be read. Ambiguous matches show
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
- **Reading pages** uses Windows UI Automation through pywinauto:
  - time left comes from the element with id `MainPart_lbWhichIsIn`,
  - progress comes from the element with id `MainPart_divProgressbar`
    (its `aria-valuenow`),
  - if those aren't found, the app falls back to searching the visible text
    for queue IDs, time phrases such as "more than an hour", and `xx%` values.

## Logs

`queue_log.csv` is written next to `queue_monitor.pyw`:

```
checked_at,profile,folder,queue_id,progress,time_left
2026-12-16T12:20:00,Gig 1,Profile 1,Q-abc123,46.0,more than an hour
```

This file can contain queue IDs and profile names. It is ignored by git.

## Troubleshooting

- **Nothing happens when I double-click the file.** Make sure Python is
  installed with the default options. Running `py queue_monitor.pyw` from a
  terminal shows any errors.
- **"Could not install pywinauto."** The error box shows pip's output. Check
  your internet connection, then run the app again.
- **"Couldn't find chrome.exe."** Chrome must be installed in a standard
  location (`Program Files` or `%LOCALAPPDATA%`).
- **A profile is skipped even though it is closed.** Its `LOCK` file may still
  be locked. Close that profile in Chrome and launch again.
- **Time or progress shows `-`.** The page may not expose those element IDs to
  accessibility tools. Use **View detected text** to see what was read.
- **Windows are off-screen.** Parked windows sit just right of the main
  screen. If you use a second monitor on the right, they may appear there.

## Limitations

- Windows only.
- Chrome windows are matched by the order they open. Windows that open late
  can be matched to the wrong profile.
- Parsing depends on each page's element IDs and text. The app can break if
  the page changes.
- With many profiles open, each check can take a while.

## Use responsibly

Read the terms of any site you use this with. Automated checks and multiple
accounts may be prohibited. You are responsible for how you use this tool.
The app does not solve captchas; you solve them yourself.

## License

MIT. See [LICENSE](LICENSE).
