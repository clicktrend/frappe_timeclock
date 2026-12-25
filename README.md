# Timeclock

**Kiosk time & attendance terminal for Frappe HR** — turn any tablet (or any device with a browser) into a wall-mounted punch clock. Employees clock in and out via a touch grid + PIN or by holding their QR badge to the camera. Every punch lands as a standard **Employee Checkin**, so HRMS Auto Attendance, timesheets and payroll work out of the box.

No proprietary hardware, no forked doctypes — a small app on top of plain Frappe HR.

## Screenshots

*All names shown are fictional demo data.*

| Idle — clock & badge scan | Employee grid (PIN path) |
| --- | --- |
| ![Idle screen](docs/screenshots/shot-home.png) | ![Employee grid](docs/screenshots/shot-grid.png) |

| PIN entry | Confirmation with undo |
| --- | --- |
| ![PIN entry](docs/screenshots/shot-pin.png) | ![Confirmation](docs/screenshots/shot-confirm.png) |

## Features

**Kiosk (`/kiosk`)**
- **Clock-first idle screen** in a dark terminal look: big clock + date (synced to the **server clock**, so the display always matches the recorded punch time — even on a misconfigured tablet), badge prompt, one tap to the employee grid
- Employee grid with **initials avatars** and, if switched on, **live presence** (green dot + "seit HH:MM" while clocked in) → **Kommen/Gehen** (pre-selected from the last punch) → touch PIN pad; falls back to the clock after 45 s of inactivity
- **QR badge scanning** with the device camera — active on the idle screen and the grid; hybrid: the PIN path always stays available
- Direction is toggled automatically on badge scans, with a **5-second undo**
- **Privacy by default:** the camera scans without showing its image (a badge icon + "scanner ready" pulse instead); a live preview can be enabled in settings. If the camera cannot start, the kiosk says so loudly and falls back to PIN
- Confirmation **sounds** (rising two-tone for IN, falling for OUT), toggleable
- Works on any webcam/browser for testing — camera access requires a secure context (HTTPS or `localhost`)
- **Offline mode:** when the site cannot be reached, the kiosk keeps accepting PIN and badge punches, stores them on the device and books them once the connection is back. A service worker lets `/kiosk` start even if the tablet reboots during the outage (see *Offline punches* below)

**Admin (Desk)**
- Own **app tile** in the launcher + **Timeclock workspace**, visible only to System Managers / HR Managers
- Dashboard: **who's-in board** (name, in since, device), number cards (*present now, punches today, missing check-outs, absent today*) and a working-hours chart
- **Time Clock tab on the Employee form:** enable flag, PIN (encrypted at rest, validated server-side), badge ID, inline **QR preview** and **badge printing** (86×54 mm card print format with server-rendered QR)
- **Generate Badge** re-issues a random UUID — a lost card stops working immediately
- `Timeclock Settings` single: camera preview, sounds, kiosk language (German/English), presence on the kiosk, shared access, offline mode, device alerts
- **A key per device:** create, renew or lock it on the `Timeclock Device`. A locked tablet is out from its next request on, all others keep working
- **Kiosk Devices** (`Timeclock Device`): every terminal reports every 30 s and shows whether it uses its own key, online/offline, kiosk version, *outdated* flag, punches still waiting on the device and the last offline sync. An outdated kiosk reloads itself when idle
- **Offline alerts** by email after a configurable silence (default 15 min) within a time window (default 06:00–20:00, weekdays), plus a notice when the device is back
- **Offline Punches** (`Timeclock Queued Punch`): every punch taken offline, booked or held in quarantine, with *Book Anyway* / *Discard* for HR

**Integration & security**
- Punches are standard **Employee Checkin** records (`log_type`, `time`, `device_id`) — HRMS **Auto Attendance** turns them into Attendance + working hours
- No custom attendance processing: HRMS' *Auto Update Last Sync* option on the Shift Type advances `last_sync_of_checkin` for realtime punches (see Setup). The app's only scheduler job watches the kiosk devices
- PIN comparison is constant-time and server-side. Wrong PINs are limited per employee across all terminals (5 a minute, 20 in six hours) and per terminal across all employees (40 an hour, then an email to the alert recipients); offline punches count the same way. Unknown badges and wrong device keys are rate-limited too
- **Undo leaves a trace:** the checkin stays, marked with HRMS' own *Skip Auto Attendance* and with who undid it, when and at which device. If the shift was already evaluated, its attendance is cancelled and marked again by the next Auto Attendance run
- Badges are random 128-bit UUIDs, never the employee number
- The kiosk runs under a dedicated user with the **Timeclock Kiosk** role — no desk access, no employee data beyond the grid. A session signed in with a device key reaches the kiosk page and its API and nothing else on the site

## Where your data goes

Timeclock deliberately owns **no** time data. Frappe HR already models the levels this needs, and the app writes into them instead of beside them:

| Level | DocType | Binding? |
| --- | --- | --- |
| Raw event | `Employee Checkin` — not submittable, `track_changes` on | **No.** A log. HR can correct it, and every edit is kept in the version trail |
| Evaluated day | `Attendance` — submittable, created by HRMS Auto Attendance | Draft until someone submits it |
| Money | Salary Slip and whatever else reads Attendance | **Yes** |

The app's own schema is one Single (`Timeclock Settings`), the device registry (`Timeclock Device`), the offline review queue (`Timeclock Queued Punch`, see below), four custom fields on `Employee` (enable flag, PIN, badge ID, QR preview) and four on `Employee Checkin` (link to the offline punch it came from; undone on, by and at which device). There is no parallel time-record table, and **nothing writes `Attendance` directly** — the app creates `Employee Checkin`, and the one thing it does to an existing attendance is cancel it when a punch in it is undone, so that HRMS marks the day again.

### Offline punches

An online punch gets its time from the server. A punch taken offline carries a time the **tablet** claims — the tablet clock plus the last offset it measured against the server. So it is not written to `Employee Checkin` blindly:

1. The kiosk stores the punch on the device (`localStorage`) together with the PIN or badge as entered. It holds no secret to verify anything — no PIN hashes, no badge IDs (only SHA-256 hashes of badges, to put a name on the confirmation screen).
2. When the site answers again, the kiosk sends its queue. Each punch becomes a `Timeclock Queued Punch` with claimed time, arrival time and clock offset, and is checked there: PIN or badge valid, employee enabled, the device clock was matched with the server at least once, the time is not in the future and not older than *Max. Age of Offline Punches* (default 72 h), the device was not locked at that time, and there is no punch in the same direction within two minutes (a punch whose answer got lost on the way).
3. A punch that passes is booked as a regular `Employee Checkin` at the claimed time, linked back to its queued punch. Anything else stays in **quarantine** for HR, with the reason. The PIN is never stored; an unknown badge is kept as a hash only. Syncs are idempotent — a retried request never books twice.
4. If the day already has an `Attendance` (typically *Absent*, marked during the outage), HRMS will skip the late punch. The queued punch then points at that attendance and the alert recipients get one email listing such cases, so HR can cancel and re-mark the day.

The confirmation screen says *saved offline* instead of *saved*: a wrong PIN typed offline is only noticed at sync time, and lands in quarantine.

That is the whole design decision, and it buys three things: every HRMS feature reading checkins keeps working (shifts, overtime, timesheets, geolocation fields, a biometric device running in parallel), corrections happen in the standard HR tooling your team already knows, and you can uninstall the app without losing a single punch.

## Requirements

- Frappe Framework + [Frappe HR (hrms)](https://github.com/frappe/hrms)

## Installation

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO
bench --site yoursite install-app timeclock
bench --site yoursite migrate
```

The built kiosk frontend ships with the repo — no Node step is needed for installation. If you develop on the frontend, rebuild before committing:

```bash
cd apps/timeclock/frontend
npm install
npm run build
```

## Setup

1. **Enable employees:** Employee form → *Time Clock* tab → check *Time Clock Enabled*, set a PIN. For QR: *Generate Badge*, then *Print Badge* (or let employees scan the on-screen QR).
2. **Create the kiosk user** — the account all terminals work under:
   - Desk → *New User* → email e.g. `kiosk@yourcompany.com`, user type **Website User** (no desk access), disable the welcome email and set a password
   - assign exactly one role: **Timeclock Kiosk** (created by the app) — it gates the kiosk API and nothing else; the user cannot read employee data beyond the kiosk grid
   - select it in *Timeclock Settings → Kiosk Auto-Login User*. An account that has System Manager or lacks the Timeclock Kiosk role is refused
   - **give every terminal its own key:** *Kiosk Devices → New*, enter a device ID (e.g. `front-door-1`), save, *Create Key*. The start URL `https://yoursite/kiosk#key=…` is shown once; enter it on the tablet. Devices heal themselves after reboots and session expiry, nobody types credentials
   - coming from a version with one shared token? See *Moving to device keys* below
3. **Auto Attendance (once):** create a `Shift Type` with *Enable Auto Attendance* (working hours from *First Check-in and Last Check-out*, direction *Strictly based on Log Type*) and assign it to your employees — without a shift, checkins are recorded but no Attendance is created.
   **On that same Shift Type, also tick "Automatically update Last Sync of Checkin".** You find it in the *Auto Attendance Settings* block, right column, directly below the *Last Sync of Checkin* field. HRMS only processes checkins up to `last_sync_of_checkin`, and that field is normally advanced by a biometric device's sync tool — a kiosk has none, so without this checkbox punches are recorded but **never turn into Attendance**. With it, HRMS' own hourly job advances the field, clamped to the end of each shift.
   *Did it work?* The *Last Sync of Checkin* field above turns read-only once the box is ticked.
4. **Open the kiosk** on the tablet with its start URL. The device is recorded on every punch and shown on the who's-in board; it follows from the key, not from anything the tablet claims.

### Device keys

- **Lost or stolen tablet:** open its *Kiosk Device* and press *Lock*. It is refused from its next request on, also in the middle of a running session, and shows that it is not authorized. All other terminals keep working.
- **Punches waiting on a locked tablet** are not dropped: they stay on the device, the tablet shows how many there are, and *Punches Waiting on Device* tells you too as soon as it was refused once. After *Unlock* they are sent. Those taken while the device was locked go to quarantine, the others are checked and booked as usual.
- **New Key** replaces the old one immediately. The tablet stops until it gets the new start URL, and keeps its waiting punches (same browser, same site address).
- **What the start URL gives away:** the key is in the part after `#`, which browsers do not send, so it does not appear in server or proxy logs. It is still readable on the tablet itself, in the kiosk browser's settings and history. If your kiosk browser drops the `#` part, `/kiosk?token=<key>` works too; then the key does end up in access logs.

### Moving to device keys

Updating changes nothing for terminals that are already running: *Allow Shared Access* stays on, and they keep punching with the shared token or login. Move them one at a time, whenever it suits you:

1. Open the device in *Kiosk Devices* and press *Create Key*. The tablet keeps working with its old URL meanwhile.
2. Enter the new start URL on the tablet. From its first contact on, nobody can punch under this device's name through shared access any more.
3. The list shows *Own Key*, *Key Not Used Yet* or *No Own Key* for every device. Once all show *Own Key*, switch *Allow Shared Access* off. Terminals still using it are signed out immediately; saving names the ones you missed.

While shared access is on, the names of terminals without their own key are only claimed, and a tablet that knows the shared token can come back under another name. Locking such a device is only safe together with a new token or with shared access switched off.

### Android tablet (kiosk mode)

Any Android 8+ tablet works. A proven setup — **step-by-step guide incl. all traps: [docs/freekiosk-setup.md](docs/freekiosk-setup.md)**:

#### Tested devices

| Device | Notes |
| --- | --- |
| Desktop browser + webcam | Chrome/Chromium with any standard webcam — handy for development and evaluation (camera needs `localhost` or HTTPS) |
| Samsung Galaxy Tab A11+ (SM-X230, 11″) | ✅ **Verified in production** — wall-mounted with FreeKiosk in Device Owner mode; the front camera reads the 40 mm badge QR in well under a second. 3D-printable wall mount: [MakerWorld — Wall Mount Samsung Tab A11](https://makerworld.com/en/models/2973635-wall-mount-samsung-tab-a11?from=search#profileId-3335232) |

- [FreeKiosk](https://github.com/RushB-fr/freekiosk) (MIT) as the lockdown shell: WebView mode with the device's start URL (nobody ever types credentials on the device), Device Owner via `adb shell dpm set-device-owner`, boot autostart, admin PIN. Note: FreeKiosk's built-in "Website Authentication" only answers HTTP Basic Auth challenges — it cannot fill the Frappe login form; the start URL with the device key does the sign-in
- Camera scanning needs a **secure context** — serve the site via HTTPS (or allow the origin explicitly in the shell)
- Enable the vendor's **battery protection / charge limit** — the tablet is plugged in 24/7
- Allow media autoplay in the WebView if you want confirmation sounds without a prior touch

## Troubleshooting

**Punches are recorded, but no Attendance is ever created.**
By far the most common one, and it fails silently — nothing errors, Attendance simply never appears. Check the Shift Type in this order:

1. Is an employee actually assigned to the shift? (*Shift Assignment*, or *Default Shift* on the Employee.) No shift → the checkin is stored with an empty `shift` field and auto attendance skips it.
2. Is **Enable Auto Attendance** ticked?
3. Is **Automatically update Last Sync of Checkin** ticked? *(Auto Attendance Settings → right column, below the Last Sync of Checkin field.)* This is the one people miss: HRMS only looks at checkins older than `Last Sync of Checkin`, and that field is normally advanced by a biometric device's sync tool. A kiosk has none, so without the checkbox the field never moves and every punch stays unprocessed.
4. Is **Process Attendance After** set to a date *before* the punches you are waiting for?

Also note Attendance appears only **after the shift has ended**, and the scheduler runs hourly — so do not expect a record mid-shift. To check without waiting:

```bash
bench --site yoursite execute hrms.hr.doctype.shift_type.shift_type.update_last_sync_of_checkin
bench --site yoursite execute hrms.hr.doctype.shift_type.shift_type.process_auto_attendance_for_all_shifts
```

**The kiosk shows "Offline – clocking in still works".**
The site did not answer. A deployment, a restart, a reverse proxy's error page and a dropped network all look identical from the kiosk, and it deliberately does not try to tell them apart — every operator signals them differently. Punches are stored on the device meanwhile; the kiosk retries every 15 seconds, books the queue and recovers by itself — no reload and no reboot needed. Check *Kiosk Devices* for the number of punches still waiting.

**The kiosk shows "No connection to the server" and punching is blocked.**
Offline mode is switched off in *Timeclock Settings*, or the kiosk has never loaded the employee list yet (a brand-new device that was offline from the start).

**Offline punches end up in quarantine with "The device clock was never matched with the server".**
The tablet stored them before it ever reached the site (e.g. set up and used without network). Check the times and use *Book Anyway*.

**The camera panel stays empty / no QR is read.**
`getUserMedia` requires a secure context: serve the site over HTTPS, or use `http://localhost` while developing. A camera already claimed by another app also yields an empty panel.

**The Timeclock tile is missing from the desk launcher.**
It is created on app install and re-ensured on every `bench migrate`, so `bench --site yoursite migrate` brings it back. The tile is only visible to System Manager and HR Manager — that is intentional, employees never see the app.

**The kiosk shows "This terminal is not authorized".**
The device is locked, its key was renewed, or it still uses shared access and that is switched off. Look it up in *Kiosk Devices*: unlock it, or create a new key and enter the new start URL. The kiosk tries again every two minutes. Waiting punches are kept.

**"Too many wrong PINs on this terminal".**
Forty wrong PINs within an hour pause PIN entry there (all terminals on shared access count as one). Badges keep working. If nobody can explain it, lock the device.

**A user gets "Not permitted" on the kiosk.**
The kiosk API is gated on the **Timeclock Kiosk** role. Website users need exactly that role; System Manager also works, but do not use an admin account for a wall-mounted device.

## Development

```bash
# backend: standard bench workflow
bench --site yoursite migrate

# frontend dev server (proxies to your bench)
cd apps/timeclock/frontend
npm run dev
```

Python code is formatted with `ruff` (tabs, line length 110, Frappe conventions). Backend tests: `bench --site yoursite run-tests --app timeclock`. CI (GitHub Actions) runs lint, the frontend build and the server tests against Frappe v16 + HRMS.

The tests create their own employees. An app that demands more of an Employee can complete them through the hook `timeclock_test_employee = "my_app.module.function"` (the function gets the unsaved document). Without it, the affected test classes are skipped with the reason.

The kiosk UI ships in German and English — switch via *Timeclock Settings → Kiosk Language*. Backend error messages follow the kiosk user's language (German translations included).

## Scope and limitations

A wall terminal is a trust-by-convenience device. It is worth being explicit about what this one does not do.

- **A PIN or a badge identifies, it does not authenticate.** Anyone who watches you type your PIN or photographs your badge QR can punch for you. Timeclock does not try to prevent buddy punching — there is no biometry and none is planned. What it offers instead is traceability: every punch carries its `device_id`, the who's-in board makes presence visible in real time, and *Generate Badge* invalidates a copied card immediately.
- **Rejected online scans leave no trace.** An unknown badge, or an employee who is not enabled, gets an error on screen and nothing is written anywhere. So *"but I did clock in"* cannot be checked afterwards, and a badge still in circulation after someone has left goes unnoticed. Offline punches already go through quarantine; the same log for online rejections is on the roadmap.
- **Offline punches carry a device-claimed time.** Online punches take their time from the **server** clock. Offline ones use the tablet clock corrected by its last measured offset, so they are verified and recorded with their provenance instead of being trusted (see *Offline punches*). A PIN typed offline stays on the device until the next sync, then it is deleted. A kiosk that is switched off or has no power stores nothing — the offline alert tells you about it.
- **The kiosk device is trusted as far as its key goes.** Whoever holds the start URL can list employee names and punch with a valid PIN or badge as that device, until you lock it or renew its key. Treat the URL like a password. A tablet without network does not know yet that it is locked: it keeps storing punches, and they are judged when it comes back.
- **What stays on the tablet.** Employee names and badge hashes for offline mode (removed when the server refuses the device), and waiting punches with the PIN as typed (removed once sent). A tablet that never comes online again keeps both.
- **The grid tells a little even without presence.** The suggested direction shows whether somebody is clocked in; the kiosk needs it to preselect *in* or *out*. Times and the green dot are only sent if *Show Presence on Kiosk* is on (new installations start with it off).
- **An undone punch is still an Employee Checkin.** HRMS' evaluation and this app skip it. Lists and custom reports that read Employee Checkin directly should filter on *Undone On* or *Skip Auto Attendance*.
- **Turning punches into attendance is HRMS' job, not this app's.** Timeclock adds no rules of its own; working hours, overtime and shift handling depend entirely on your Shift Type setup, including the one checkbox that fails silently (see Troubleshooting).
- **No compliance claims.** Recording punches is not the same as meeting your jurisdiction's working-time documentation duties. Review that with whoever is responsible for it.
- **Maturity.** In daily production use at one site (~30 employees, a single wall-mounted terminal). CI runs lint, the frontend build and the server tests against Frappe v16 + HRMS. The device registry is built for several terminals; larger deployments are untested.

## Roadmap

- **Quarantine log for rejected online scans** — unknown badges and disabled employees recorded like offline punches (hashed badge id, device, reason) instead of vanishing, with an expiry
- Wallet passes (Apple/Google) carrying the badge QR
- Reduced badge-management view for supervisors without full HR permissions

## License

[GPL-3.0](license.txt)
