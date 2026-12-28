"""WhatsApp Web locators; also preserve the stdlib API because this file shares its name."""

from __future__ import annotations

import asyncio
import importlib.util
import re
import sysconfig
from pathlib import Path
from typing import Any

_stdlib_path = Path(sysconfig.get_path("stdlib")) / "selectors.py"
_stdlib_spec = importlib.util.spec_from_file_location("_teacher_stdlib_selectors", _stdlib_path)
if _stdlib_spec is None or _stdlib_spec.loader is None:
    raise ImportError("Could not load Python's standard selectors module.")
_stdlib_selectors = importlib.util.module_from_spec(_stdlib_spec)
_stdlib_spec.loader.exec_module(_stdlib_selectors)
for _name, _value in vars(_stdlib_selectors).items():
    if not _name.startswith("__"):
        globals()[_name] = _value


INVALID_NUMBER_TEXT = (
    "Phone number shared via url is invalid",
    "phone number is invalid",
    "not on WhatsApp",
)
LOGIN_TEXT = ("Scan the QR code", "Link with phone number", "Use WhatsApp on your computer")
APP_READY_SELECTORS = (
    '[data-testid="chat-list"]',
    '[aria-label="Chat list"]',
    '[data-testid="chatlist"]',
)
COMPOSER_SELECTORS = (
    '[data-testid="conversation-compose-box-input"]',
    'footer [contenteditable="true"][role="textbox"]',
    'footer [contenteditable="true"]',
)
CAPTION_SELECTORS = (
    '[data-testid="media-caption-input-container"] [contenteditable="true"]',
    '[contenteditable="true"][data-tab]',
    '[contenteditable="true"]',
)
FILE_INPUT_SELECTORS = (
    'input[type="file"][accept*="pdf"]',
    'input[type="file"][accept*="application"]',
    'input[type="file"]',
)
SEND_BUTTON_NAMES = ("Send", "send", "Send document", "Send message")
ATTACH_BUTTON_NAMES = ("Attach", "Add attachment", "Attach file")
DOCUMENT_BUTTON_NAMES = ("Document", "New document", "Choose from computer")


async def visible_text_matches(page: Any, phrases: tuple[str, ...]) -> bool:
    body = (await page.locator("body").inner_text(timeout=3000)).casefold()
    return any(phrase.casefold() in body for phrase in phrases)


async def is_login_screen(page: Any) -> bool:
    try:
        return await page.locator('canvas[aria-label*="Scan"], [data-ref]').count() > 0 or (
            await visible_text_matches(page, LOGIN_TEXT)
        )
    except Exception:
        return False


async def invalid_number_dialog(page: Any) -> bool:
    try:
        return await visible_text_matches(page, INVALID_NUMBER_TEXT)
    except Exception:
        return False


async def wait_for_app_ready(page: Any, timeout: int = 2500) -> bool:
    for selector in APP_READY_SELECTORS:
        try:
            await page.locator(selector).wait_for(state="visible", timeout=timeout)
            return True
        except Exception:
            continue
    return False


async def composer(page: Any) -> Any:
    for selector in COMPOSER_SELECTORS:
        candidate = page.locator(selector).last
        try:
            if await candidate.is_visible(timeout=700):
                return candidate
        except Exception:
            continue
    textbox = page.get_by_role("textbox").last
    if await textbox.is_visible(timeout=1000):
        return textbox
    raise RuntimeError("WhatsApp message composer was not found.")


async def send_button(page: Any, timeout: int = 20) -> Any:
    deadline = asyncio.get_running_loop().time() + max(1, timeout)
    for name in SEND_BUTTON_NAMES:
        candidate = page.get_by_role("button", name=name, exact=True).last
        remaining_ms = int((deadline - asyncio.get_running_loop().time()) * 1000)
        if remaining_ms <= 0:
            break
        try:
            if await candidate.is_visible(timeout=min(500, remaining_ms)):
                return candidate
        except Exception:
            continue
    candidates = [
        page.get_by_role("button", name=re.compile("send", re.IGNORECASE)).last,
        page.locator(
            '[aria-label*="send" i], [title*="send" i], [data-testid*="send" i], '
            '[role="button"]:has([data-icon="send"]), button:has([data-icon="send"]), '
            '[tabindex="0"]:has([data-icon="send"])'
        ).last,
    ]
    for candidate in candidates:
        remaining_ms = int((deadline - asyncio.get_running_loop().time()) * 1000)
        if remaining_ms <= 0:
            break
        try:
            await candidate.wait_for(state="visible", timeout=remaining_ms)
            return candidate
        except Exception:
            continue
    raise RuntimeError("WhatsApp Send button was not found.")


async def attachment_button(page: Any) -> Any:
    for name in ATTACH_BUTTON_NAMES:
        candidate = page.get_by_role("button", name=name, exact=False).last
        try:
            if await candidate.is_visible(timeout=500):
                return candidate
        except Exception:
            continue
    candidate = page.locator('button[aria-label*="Attach"], [data-testid*="attach"]').last
    if await candidate.is_visible(timeout=1000):
        return candidate
    raise RuntimeError("WhatsApp attachment button was not found.")


async def document_menu_item(page: Any) -> Any:
    for name in DOCUMENT_BUTTON_NAMES:
        candidate = page.get_by_text(name, exact=True).last
        try:
            if await candidate.is_visible(timeout=700):
                return candidate
        except Exception:
            continue
    raise RuntimeError("WhatsApp Document attachment option was not found.")


async def pdf_file_input(page: Any) -> Any:
    for selector in FILE_INPUT_SELECTORS:
        candidate = page.locator(selector).last
        try:
            if await candidate.count() and await candidate.is_enabled():
                return candidate
        except Exception:
            continue
    raise RuntimeError("WhatsApp document file input was not found.")


async def caption_composer(page: Any) -> Any:
    for selector in CAPTION_SELECTORS:
        candidate = page.locator(selector).last
        try:
            if await candidate.is_visible(timeout=700):
                return candidate
        except Exception:
            continue
    raise RuntimeError("WhatsApp PDF caption field was not found.")


async def outgoing_message_count(page: Any) -> int:
    candidates = (
        '[data-testid="msg-container"]',
        '[data-testid="message-out"]',
        '[data-id] [data-testid="msg-container"]',
    )
    for selector in candidates:
        locator = page.locator(selector)
        try:
            count = await locator.count()
            if count:
                return count
        except Exception:
            continue
    return 0
