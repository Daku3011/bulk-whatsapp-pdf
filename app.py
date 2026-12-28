import asyncio
import io
import logging
import random
import re
import threading
import uuid
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pandas as pd
import uvicorn
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from config import (
    APP_HOST,
    APP_PORT,
    DEFAULT_BATCH_SIZE,
    DEFAULT_COOLDOWN_SECONDS,
    DEFAULT_COUNTRY_CODE,
    DEFAULT_DAILY_WARNING_LIMIT,
    DEFAULT_DELAY_MAX,
    DEFAULT_DELAY_MIN,
    DEFAULT_UPLOAD_TIMEOUT_SECONDS,
    MAX_PDF_WARNING_MB,
    PDF_DIR,
    REPORT_DIR,
    UPLOAD_DIR,
)
from data_handler import (
    ContactDataError,
    normalize_contacts,
    read_contacts,
    render_template,
    report_dataframe,
    resolve_individual_pdf,
    sanitize_phone,
)
from state_manager import state
from whatsapp_engine import LoginRequiredError, UnregisteredNumberError, WhatsAppEngine


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("teacher-wa-sender")


@asynccontextmanager
async def lifespan(_: FastAPI):
    def open_dashboard() -> None:
        try:
            webbrowser.open(f"http://{APP_HOST}:{APP_PORT}")
        except Exception:
            logger.info("Open http://%s:%s in your browser.", APP_HOST, APP_PORT)

    threading.Timer(1.2, open_dashboard).start()
    yield
    global engine
    if campaign_task and not campaign_task.done():
        if stop_event:
            stop_event.set()
        if pause_event:
            pause_event.set()
        await campaign_task
    if engine:
        await engine.close()
        engine = None


app = FastAPI(title="Teacher WhatsApp Sender", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

imports: dict[str, dict[str, Any]] = {}
engine: WhatsAppEngine | None = None
active_campaign: str | None = None
campaign_task: asyncio.Task | None = None
pause_event: asyncio.Event | None = None
stop_event: asyncio.Event | None = None


def current_engine() -> WhatsAppEngine:
    global engine
    if engine is None:
        engine = WhatsAppEngine(lambda message, level="info": log_event(message, level))
    return engine


def log_event(message: str, level: str = "info", campaign_id: str | None = None) -> None:
    target = campaign_id or active_campaign
    if target:
        state.event(target, message, level)
    logger.info("%s: %s", level.upper(), message)


def pdf_for_contact(contact: dict[str, Any], settings: dict[str, Any]) -> Path | None:
    if settings.get("pdf_mode") == "shared":
        raw_path = settings.get("shared_pdf", "")
        return Path(raw_path).expanduser().resolve() if raw_path else None
    if settings.get("pdf_mode") == "individual":
        column = settings.get("pdf_column", "PDF_File")
        filename = contact.get(column, "")
        folder = Path(settings.get("pdf_folder", "")).expanduser()
        return resolve_individual_pdf(str(filename), folder) if filename else None
    return None


def validate_contact(contact: dict[str, Any], settings: dict[str, Any], template: str) -> tuple[str, str, Path | None]:
    if not contact.get("_valid", True):
        return "Skipped", contact.get("_validation_error", "Invalid contact."), None
    try:
        message = render_template(template, contact)
    except ContactDataError as exc:
        return "Failed", str(exc), None
    try:
        pdf_path = pdf_for_contact(contact, settings)
    except (OSError, ValueError, ContactDataError) as exc:
        return "Failed", str(exc), None
    if settings.get("pdf_mode") == "shared" and not pdf_path:
        return "Failed", "Choose a shared PDF or select text-only mode.", None
    if settings.get("pdf_mode") == "individual" and not pdf_path:
        if settings.get("send_text_without_pdf"):
            return "Ready", "No individual PDF mapped; text-only message will be sent.", None
        return "Failed", "No PDF filename is set for this contact.", None
    if pdf_path:
        if pdf_path.suffix.casefold() != ".pdf":
            return "Failed", f"Not a PDF file: {pdf_path.name}", pdf_path
        if not pdf_path.is_file():
            return "Failed", f"PDF file not found: {pdf_path}", pdf_path
    return "Ready", "", pdf_path


def validate_settings(settings: dict[str, Any]) -> None:
    try:
        minimum = int(settings.get("delay_min", DEFAULT_DELAY_MIN))
        maximum = int(settings.get("delay_max", DEFAULT_DELAY_MAX))
        cooldown = int(settings.get("cooldown_seconds", DEFAULT_COOLDOWN_SECONDS))
        batch_size = int(settings.get("batch_size", DEFAULT_BATCH_SIZE))
        timeout = int(settings.get("upload_timeout", DEFAULT_UPLOAD_TIMEOUT_SECONDS))
        daily_warning_limit = int(settings.get("daily_warning_limit", DEFAULT_DAILY_WARNING_LIMIT))
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "Pacing and timeout settings must be whole numbers.") from exc
    if minimum < 0 or maximum < minimum or maximum > 3600:
        raise HTTPException(400, "Delay range must be between 0 and 3600 seconds, with max >= min.")
    if cooldown < 0 or batch_size < 1 or timeout < 10 or daily_warning_limit < 1:
        raise HTTPException(
            400,
            "Cooldown must be non-negative; batch size and daily warning limit positive; upload timeout at least 10 seconds.",
        )
    settings.update(
        delay_min=minimum,
        delay_max=maximum,
        cooldown_seconds=cooldown,
        batch_size=batch_size,
        upload_timeout=timeout,
        daily_warning_limit=daily_warning_limit,
    )


async def wait_while_paused() -> bool:
    while pause_event and not pause_event.is_set():
        if stop_event and stop_event.is_set():
            return False
        await asyncio.sleep(0.25)
    return not (stop_event and stop_event.is_set())


async def interruptible_delay(seconds: float) -> bool:
    deadline = asyncio.get_running_loop().time() + seconds
    while asyncio.get_running_loop().time() < deadline:
        if not await wait_while_paused():
            return False
        await asyncio.sleep(min(0.5, max(0, deadline - asyncio.get_running_loop().time())))
    return True


async def run_campaign(campaign_id: str) -> None:
    global active_campaign
    active_campaign = campaign_id
    campaign = state.get_campaign(campaign_id)
    if not campaign:
        return
    settings = campaign["settings"]
    template = campaign["message_template"]
    sent_this_run = 0
    daily_warning_logged = False
    state.set_campaign_status(campaign_id, "Running")
    log_event("Campaign started. Send only to students or parents who have agreed to receive messages.", campaign_id=campaign_id)
    try:
        while await wait_while_paused():
            if stop_event and stop_event.is_set():
                state.set_campaign_status(campaign_id, "Stopped")
                log_event("Campaign stopped. Pending contacts are saved for a later resume.", "warning", campaign_id)
                return
            row = state.next_pending(campaign_id)
            if not row:
                break
            contact = row["payload"]
            status, error, pdf_path = validate_contact(contact, settings, template)
            try:
                message = render_template(template, contact)
            except ContactDataError:
                message = ""
            if status != "Ready":
                state.contact_result(row["id"], status, error, message)
                log_event(f"{contact.get('Name', 'Contact')}: {status} — {error}", "warning", campaign_id)
                continue
            if settings.get("dry_run"):
                state.contact_result(row["id"], "Skipped", "Dry run: validated but not sent.", message)
                log_event(f"Dry run validated {contact.get('Name', 'contact')} ({contact.get('Phone', '')}).", campaign_id=campaign_id)
                continue
            if not await wait_while_paused():
                state.contact_result(row["id"], "Pending", "Stopped before send; safe to resume.", message)
                state.set_campaign_status(campaign_id, "Stopped")
                return
            try:
                await current_engine().send(
                    contact.get("Phone", ""),
                    message,
                    pdf_path,
                    bool(settings.get("caption_mode")),
                    int(settings.get("upload_timeout", DEFAULT_UPLOAD_TIMEOUT_SECONDS)),
                )
                state.contact_result(row["id"], "Sent", "", message)
                sent_this_run += 1
                log_event(f"Sent to {contact.get('Name', 'contact')} ({contact.get('Phone', '')}).", "success", campaign_id)
            except UnregisteredNumberError as exc:
                state.contact_result(row["id"], "Failed", str(exc), message)
                log_event(f"{contact.get('Name', 'Contact')}: {exc}", "warning", campaign_id)
            except LoginRequiredError as exc:
                screenshot = await current_engine().screenshot(campaign_id)
                reason = f"{exc}; scan the QR code, then resume."
                state.contact_result(row["id"], "Failed", reason, message)
                state.set_campaign_status(campaign_id, "Paused")
                log_event(reason + (f" Screenshot: {screenshot}" if screenshot else ""), "error", campaign_id)
                if pause_event:
                    pause_event.clear()
                return
            except Exception as exc:
                screenshot = await current_engine().screenshot(campaign_id)
                reason = f"{type(exc).__name__}: {exc}"
                state.contact_result(row["id"], "Failed", reason, message)
                log_event(
                    f"{contact.get('Name', 'Contact')}: {reason}"
                    + (f" Screenshot saved to {screenshot}" if screenshot else ""),
                    "error",
                    campaign_id,
                )
            total_sent_today = state.daily_sent_count()
            warning_limit = int(settings.get("daily_warning_limit", DEFAULT_DAILY_WARNING_LIMIT))
            if total_sent_today >= warning_limit and not daily_warning_logged:
                log_event(
                    f"Daily reminder: {total_sent_today} messages have been recorded today (warning threshold {warning_limit}).",
                    "warning",
                    campaign_id,
                )
                daily_warning_logged = True
            if sent_this_run and sent_this_run % int(settings["batch_size"]) == 0:
                log_event(f"Batch break: pausing for {settings['cooldown_seconds']} seconds.", campaign_id=campaign_id)
                if not await interruptible_delay(float(settings["cooldown_seconds"])):
                    state.set_campaign_status(campaign_id, "Stopped")
                    return
            elif await state_is_pending(campaign_id):
                if not await interruptible_delay(random.uniform(settings["delay_min"], settings["delay_max"])):
                    state.set_campaign_status(campaign_id, "Stopped")
                    return
        if pause_event and not pause_event.is_set():
            state.set_campaign_status(campaign_id, "Paused")
        elif stop_event and stop_event.is_set():
            state.set_campaign_status(campaign_id, "Stopped")
        else:
            state.set_campaign_status(campaign_id, "Completed")
            log_event("Campaign finished.", "success", campaign_id)
    except Exception as exc:
        state.set_campaign_status(campaign_id, "Failed")
        log_event(f"Campaign halted: {type(exc).__name__}: {exc}", "error", campaign_id)
        logger.exception("Campaign runner failed")


async def state_is_pending(campaign_id: str) -> bool:
    summary = state.summary(campaign_id)
    return summary["counts"].get("Pending", 0) > 0


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(Path(__file__).parent / "templates" / "index.html")


@app.get("/api/config")
async def get_config() -> dict[str, Any]:
    return {
        "country_code": DEFAULT_COUNTRY_CODE,
        "delay_min": DEFAULT_DELAY_MIN,
        "delay_max": DEFAULT_DELAY_MAX,
        "batch_size": DEFAULT_BATCH_SIZE,
        "cooldown_seconds": DEFAULT_COOLDOWN_SECONDS,
        "daily_warning_limit": DEFAULT_DAILY_WARNING_LIMIT,
        "upload_timeout": DEFAULT_UPLOAD_TIMEOUT_SECONDS,
        "daily_sent": state.daily_sent_count(),
    }


@app.post("/api/import/upload")
async def upload_contacts(file: UploadFile = File(...)) -> dict[str, Any]:
    suffix = Path(file.filename or "").suffix.casefold()
    if suffix not in (".csv", ".xlsx"):
        raise HTTPException(400, "Upload a .csv or .xlsx file.")
    content = await file.read()
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(413, "Contact file must be 10 MB or smaller.")
    path = UPLOAD_DIR / f"{uuid.uuid4().hex}{suffix}"
    path.write_bytes(content)
    try:
        frame = read_contacts(path)
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(400, f"Could not read contact file: {exc}") from exc
    if frame.empty:
        raise HTTPException(400, "The contact file has no rows.")
    import_id = uuid.uuid4().hex
    headers = [str(column) for column in frame.columns]
    raw_rows = frame.fillna("").astype(str).to_dict(orient="records")
    imports[import_id] = {"path": path, "headers": headers, "rows": raw_rows}
    suggested_phone = next((h for h in headers if h.casefold() in ("phone", "mobile", "phone number")), "")
    suggested_name = next((h for h in headers if h.casefold() in ("name", "student", "student name")), "")
    return {
        "import_id": import_id,
        "headers": headers,
        "rows": raw_rows,
        "suggested": {"phone": suggested_phone, "name": suggested_name},
    }


@app.post("/api/import/normalize")
async def normalize_import(payload: dict[str, Any]) -> dict[str, Any]:
    source = imports.get(str(payload.get("import_id", "")))
    if not source:
        raise HTTPException(404, "Upload the contact file again; this temporary import has expired.")
    try:
        frame = pd.DataFrame(source["rows"])
        contacts = normalize_contacts(
            frame,
            str(payload.get("phone_column", "")),
            str(payload.get("name_column", "")),
            re.sub(r"\D", "", str(payload.get("country_code", DEFAULT_COUNTRY_CODE))),
        )
    except ContactDataError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"headers": source["headers"], "contacts": contacts}


@app.post("/api/pdf/upload")
async def upload_pdf(file: UploadFile = File(...)) -> dict[str, str]:
    if Path(file.filename or "").suffix.casefold() != ".pdf":
        raise HTTPException(400, "Choose a PDF file.")
    content = await file.read()
    if not content.startswith(b"%PDF"):
        raise HTTPException(400, "The selected file does not look like a PDF.")
    path = PDF_DIR / f"{uuid.uuid4().hex}_{Path(file.filename or 'file.pdf').name}"
    path.write_bytes(content)
    return {"path": str(path), "name": Path(file.filename or path.name).name}


@app.post("/api/preflight")
async def preflight(payload: dict[str, Any]) -> dict[str, Any]:
    settings = dict(payload.get("settings") or {})
    template = str(payload.get("template") or "")
    contacts = payload.get("contacts") or []
    selected = [contact for contact in contacts if contact.get("_selected", True)]
    results = []
    warnings = []
    for contact in selected:
        status, error, path = validate_contact(contact, settings, template)
        size_mb = round(path.stat().st_size / 1024 / 1024, 1) if path and path.is_file() else None
        warning = f"PDF is {size_mb} MB; upload may take longer." if size_mb and size_mb > MAX_PDF_WARNING_MB else ""
        if warning:
            warnings.append(f"{contact.get('Name', 'Contact')}: {warning}")
        results.append(
            {
                "name": contact.get("Name", ""),
                "phone": contact.get("Phone", ""),
                "status": status,
                "error": error,
                "pdf": str(path) if path else "",
                "size_mb": size_mb,
                "warning": warning,
            }
        )
    return {"selected": len(selected), "ready": sum(row["status"] == "Ready" for row in results), "results": results, "warnings": warnings}


@app.post("/api/campaign/start")
async def start_campaign(payload: dict[str, Any]) -> dict[str, str]:
    global campaign_task, pause_event, stop_event, active_campaign
    if campaign_task and not campaign_task.done():
        raise HTTPException(409, "A campaign is already running.")
    if not payload.get("opt_in_confirmed"):
        raise HTTPException(400, "Confirm that every selected recipient has agreed to receive these messages.")
    settings = dict(payload.get("settings") or {})
    validate_settings(settings)
    settings.setdefault("daily_warning_limit", DEFAULT_DAILY_WARNING_LIMIT)
    contacts = [item for item in payload.get("contacts", []) if item.get("_selected", True)]
    if not contacts:
        raise HTTPException(400, "Select at least one contact.")
    template = str(payload.get("template") or "")
    if not template.strip() and settings.get("pdf_mode") == "none":
        raise HTTPException(400, "Enter a message or attach a PDF.")
    campaign_id = uuid.uuid4().hex
    state.create_campaign(campaign_id, settings, template, contacts)
    active_campaign = campaign_id
    pause_event = asyncio.Event()
    pause_event.set()
    stop_event = asyncio.Event()
    campaign_task = asyncio.create_task(run_campaign(campaign_id))
    return {"campaign_id": campaign_id}


@app.post("/api/campaign/{campaign_id}/pause")
async def pause_campaign(campaign_id: str) -> dict[str, str]:
    if campaign_id != active_campaign or not campaign_task or campaign_task.done():
        raise HTTPException(409, "No active campaign to pause.")
    assert pause_event
    pause_event.clear()
    state.set_campaign_status(campaign_id, "Paused")
    state.event(campaign_id, "Campaign paused by teacher.", "warning")
    return {"status": "Paused"}


@app.post("/api/campaign/{campaign_id}/resume")
async def resume_campaign(campaign_id: str) -> dict[str, str]:
    global campaign_task, pause_event, stop_event, active_campaign
    campaign = state.get_campaign(campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found.")
    if campaign_task and not campaign_task.done():
        if campaign_id != active_campaign:
            raise HTTPException(409, "Another campaign is active.")
        if pause_event:
            pause_event.set()
        return {"status": "Running"}
    active_campaign = campaign_id
    pause_event = asyncio.Event()
    pause_event.set()
    stop_event = asyncio.Event()
    campaign_task = asyncio.create_task(run_campaign(campaign_id))
    return {"status": "Running"}


@app.post("/api/campaign/{campaign_id}/stop")
async def stop_campaign(campaign_id: str) -> dict[str, str]:
    if campaign_id != active_campaign or not campaign_task or campaign_task.done():
        raise HTTPException(409, "No active campaign to stop.")
    assert stop_event
    stop_event.set()
    if pause_event:
        pause_event.set()
    return {"status": "Stopping"}


@app.get("/api/campaign/{campaign_id}")
async def campaign_status(campaign_id: str) -> dict[str, Any]:
    campaign = state.get_campaign(campaign_id)
    if not campaign:
        raise HTTPException(404, "Campaign not found.")
    rows = state.contacts(campaign_id)
    summary = state.summary(campaign_id)
    statuses = [{"name": row["payload"].get("Name", ""), "status": row["status"]} for row in rows]
    status_counts = summary["counts"]
    return {
        "id": campaign_id,
        "status": campaign["status"],
        "summary": summary,
        "contacts": statuses,
        "can_resume": status_counts.get("Pending", 0) > 0 and campaign["status"] not in ("Running",),
    }


@app.get("/api/campaigns")
async def campaign_list() -> list[dict[str, Any]]:
    campaigns = state.list_campaigns()
    for campaign in campaigns:
        campaign["summary"] = state.summary(campaign["id"])
    return campaigns


@app.get("/api/campaign/{campaign_id}/events")
async def campaign_events(campaign_id: str, after: int = 0) -> list[dict[str, Any]]:
    if not state.get_campaign(campaign_id):
        raise HTTPException(404, "Campaign not found.")
    return state.events(campaign_id, after)


@app.post("/api/test-send")
async def test_send(payload: dict[str, Any]) -> dict[str, str]:
    phone, error = sanitize_phone(payload.get("phone", ""), str(payload.get("country_code", DEFAULT_COUNTRY_CODE)))
    if error:
        raise HTTPException(400, error)
    settings = dict(payload.get("settings") or {})
    validate_settings(settings)
    contact = payload.get("contact") or {"Name": "Teacher"}
    try:
        message = render_template(str(payload.get("template") or ""), contact)
    except ContactDataError as exc:
        raise HTTPException(400, str(exc)) from exc
    status, reason, pdf_path = validate_contact(contact, settings, str(payload.get("template") or ""))
    if status != "Ready":
        raise HTTPException(400, reason)
    try:
        await current_engine().send(
            phone,
            message,
            pdf_path,
            bool(settings.get("caption_mode")),
            int(settings.get("upload_timeout", DEFAULT_UPLOAD_TIMEOUT_SECONDS)),
        )
    except Exception as exc:
        raise HTTPException(502, f"Test send failed: {type(exc).__name__}: {exc}") from exc
    return {"status": "Sent", "message": f"Test sent to {phone}."}


@app.get("/api/campaign/{campaign_id}/report.csv")
async def report_csv(campaign_id: str) -> StreamingResponse:
    rows = state.contacts(campaign_id)
    if not rows:
        raise HTTPException(404, "No report data found.")
    report_rows = []
    for row in rows:
        payload = row["payload"]
        report_rows.append(
            {
                "Name": payload.get("Name", ""),
                "Phone": payload.get("Phone", ""),
                "Status": row["status"],
                "Timestamp": row["timestamp"] or "",
                "Error": row["error"],
                "Message": row["rendered_message"],
            }
        )
    output = io.StringIO()
    report_dataframe(report_rows).to_csv(output, index=False, encoding="utf-8")
    report_path = REPORT_DIR / f"{campaign_id}.csv"
    report_path.write_text(output.getvalue(), encoding="utf-8")
    return StreamingResponse(
        iter([output.getvalue().encode("utf-8-sig")]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="campaign_{campaign_id}.csv"'},
    )


@app.get("/api/campaign/{campaign_id}/report.xlsx")
async def report_xlsx(campaign_id: str) -> StreamingResponse:
    rows = state.contacts(campaign_id)
    if not rows:
        raise HTTPException(404, "No report data found.")
    report_rows = [
        {
            "Name": row["payload"].get("Name", ""),
            "Phone": row["payload"].get("Phone", ""),
            "Status": row["status"],
            "Timestamp": row["timestamp"] or "",
            "Error": row["error"],
            "Message": row["rendered_message"],
        }
        for row in rows
    ]
    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        report_dataframe(report_rows).to_excel(writer, index=False, sheet_name="Delivery report")
    report_path = REPORT_DIR / f"{campaign_id}.xlsx"
    report_path.write_bytes(output.getvalue())
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="campaign_{campaign_id}.xlsx"'},
    )


if __name__ == "__main__":
    uvicorn.run(app, host=APP_HOST, port=APP_PORT, log_level="info")
