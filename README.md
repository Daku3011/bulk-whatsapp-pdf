# Classroom Notes — WhatsApp Web Sender

A local teacher dashboard for sending opted-in class notes, worksheets, homework, circulars, report cards, and fee receipts through a visible WhatsApp Web session. It runs on Python 3.10+ on Windows 10/11 and Linux. It does not use cloud services, analytics, clipboard automation, OS file dialogs, or the WhatsApp Business API.

WhatsApp Web is a web interface and may change without notice. Inspect each recipient and use **Send test** before a real campaign. Send only to students or parents who have explicitly agreed to receive messages and follow applicable school, privacy, and WhatsApp rules. The randomized delay is a conservative pacing setting, not a way to bypass platform limits.

## Files and design

```text
teacher-wa-sender/
├── app.py                  # Local FastAPI dashboard and campaign controls
├── config.py               # Local paths and safe defaults
├── data_handler.py         # CSV/XLSX import, phone validation, templates, PDF paths
├── selectors.py            # WhatsApp Web DOM locator strategies
├── state_manager.py        # SQLite campaign checkpoints and delivery history
├── whatsapp_engine.py      # Persistent, headed Playwright Chromium session
├── templates/index.html
├── static/style.css
├── static/app.js
├── requirements.txt
├── sample_contacts.csv
├── setup_windows.bat
├── run_windows.bat
├── setup_linux.sh
└── run_linux.sh
```

The dashboard binds only to `127.0.0.1:8765`. Browser state, uploaded files, the SQLite ledger, screenshots, and reports are stored under `data/`. The first real send opens WhatsApp Web in headed Chromium. Scan the QR code in that window; the session is retained in `data/wa_session/`.

## Install and run

### Windows 10/11

1. Install Python 3.10 or newer from [python.org](https://www.python.org/downloads/) and enable the installer option to add Python to PATH.
2. In File Explorer, open this folder and double-click `setup_windows.bat` (or run it from Command Prompt).
3. After setup completes, double-click `run_windows.bat`.
4. The dashboard opens at `http://127.0.0.1:8765`. Keep the terminal open while using it.

### Linux (Ubuntu, Debian, Fedora; X11 or Wayland)

1. Install Python 3.10+, its venv package, and any OS packages listed by Playwright if needed. On Ubuntu/Debian, for example:

   ```sh
   sudo apt install python3 python3-venv
   ```

2. Make the scripts executable once, then set up and launch:

   ```sh
   chmod +x setup_linux.sh run_linux.sh
   ./setup_linux.sh
   ./run_linux.sh
   ```

3. Open `http://127.0.0.1:8765` if the default browser does not open automatically.

If Chromium reports missing system libraries, install them with `.venv/bin/python -m playwright install-deps chromium` (the command may need `sudo` or equivalent package-manager permissions). If the browser cannot open on a headless Linux machine, run the dashboard in a graphical desktop session; the WhatsApp window is intentionally headed for transparency and QR scanning.

## Contact sheet formats

The required contact fields can be in any order and with any column headers: map the **Phone** and **Name** columns after upload. Optional columns such as `Batch`, `RollNo`, `Subject`, `PDF_File`, and custom fields can be used as `{placeholders}` in message templates. Phone values may include spaces, dashes, parentheses, or a leading plus. Ten-digit local numbers use the configurable country code (default `91`); invalid phone lengths or blank names are flagged and cannot be selected.

**Shared PDF:** use a list such as:

```csv
Phone,Name,Batch,Subject
9876543210,Aarav Patel,Grade 8 A,Mathematics
```

Select **Shared PDF**, upload one file, and every selected recipient receives that file. Keep the message blank only if sending an attachment caption. Choose caption mode for one PDF bubble with the personalized text, or leave it off for a text message followed by the PDF.

**Individual PDFs:** provide a filename/path column in the sheet and choose a local PDF folder in the dashboard. For example:

```csv
Phone,Name,Batch,RollNo,PDF_File
9876543210,Aarav Patel,Grade 8 A,08,08.pdf
9876543211,Diya Shah,Grade 8 A,09,09.pdf
```

Put each PDF in the selected folder and choose `PDF_File` as the filename column. The app checks every selected contact before sending, rejects paths escaping that folder, and reports missing or non-PDF files individually. Use the text-only fallback checkbox if missing PDFs should still receive their message.

## Sending safely

1. Import a CSV/XLSX, map the Phone and Name columns, and select the intended contacts or Batch.
2. Write a message such as `Hello {Name}, your {Subject} notes are attached.` Unknown placeholders are called out during pre-flight. WhatsApp formatting (`*bold*`, `_italic_`), line breaks, Unicode, and emoji are preserved.
3. Choose Text only, Shared PDF, or Individual PDFs, then click **Validate selected contacts & PDFs**.
4. Enter your own test number and use **Send test** with a representative contact and PDF. This sends a real message; it is not a simulation.
5. To verify substitutions and paths without sending, enable **Dry run (simulation)** and start. Dry-run rows are recorded as `Skipped`, never as `Sent`.
6. Confirm opt-in and start the campaign. Pause takes effect after the current message; Stop finishes the current message and leaves remaining contacts pending.
7. Download the CSV or XLSX report. Status and event data are checkpointed in SQLite after each contact.

Interrupted contacts left in `Sending` at process restart become `Failed` with a manual-verification note. They are **not retried automatically**, because the app cannot determine whether WhatsApp submitted the message immediately before the interruption. Resume only continues pending contacts.

## Troubleshooting

- **QR/login required:** scan the QR code in the headed Chromium window. If WhatsApp logged the device out, relink it there. The dashboard log indicates when scanning is needed. If the saved browser profile is corrupted, close the app and back up/remove `data/wa_session/` before starting a fresh login.
- **Linux Chromium missing libraries:** run `.venv/bin/python -m playwright install-deps chromium`, then launch again. The setup script prints this command.
- **Port 8765 already in use:** close the other local app using the port, or change `APP_PORT` in `config.py` and update the dashboard URL if needed.
- **WhatsApp Web interface changed:** open `selectors.py` and adjust the centralized composer, attachment, document, file-input, login, and Send locator strategies. Inspect the WhatsApp page with browser developer tools, update one locator group at a time, and test with a single test-number send before a class campaign. Do not scatter selectors into `app.py` or `whatsapp_engine.py`.
- **Upload or message timed out:** raise the upload timeout in the dashboard, check connectivity, and review `data/error_screenshots/`. A failed contact is not automatically retried; verify its chat before any manual resend.
- **Report uses unreadable text in spreadsheet software:** CSV is UTF-8; Excel export is `.xlsx`. Import CSV as UTF-8 when prompted by spreadsheet software.

## Privacy

The app is local-only and does not transmit contact files to a service. `.gitignore` excludes the WhatsApp browser profile, uploaded contacts, PDFs, screenshots, reports, and SQLite campaign data. Do not share or commit those files.
