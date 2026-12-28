import asyncio
import importlib.util
from pathlib import Path
import sys
from typing import Callable
from urllib.parse import quote

from playwright.async_api import BrowserContext, Page, async_playwright

from config import SCREENSHOT_DIR, SESSION_DIR

_selector_spec = importlib.util.spec_from_file_location(
    "teacher_wa_selectors", Path(__file__).with_name("selectors.py")
)
if _selector_spec is None or _selector_spec.loader is None:
    raise ImportError("Could not load the WhatsApp locator module.")
wa_selectors = importlib.util.module_from_spec(_selector_spec)
sys.modules[_selector_spec.name] = wa_selectors
_selector_spec.loader.exec_module(wa_selectors)


class UnregisteredNumberError(RuntimeError):
    pass


class LoginRequiredError(RuntimeError):
    pass


class WhatsAppEngine:
    def __init__(self, log: Callable[[str, str], None]):
        self.log = log
        self.playwright = None
        self.context: BrowserContext | None = None
        self.page: Page | None = None
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        if self.context:
            return
        self.playwright = await async_playwright().start()
        self.context = await self.playwright.chromium.launch_persistent_context(
            user_data_dir=str(SESSION_DIR),
            headless=False,
            accept_downloads=False,
            args=["--disable-dev-shm-usage"],
        )
        self.page = self.context.pages[0] if self.context.pages else await self.context.new_page()
        await self.page.goto("https://web.whatsapp.com/", wait_until="domcontentloaded")
        await self._wait_for_login()

    async def _wait_for_login(self) -> None:
        assert self.page
        deadline = asyncio.get_running_loop().time() + 300
        notified = False
        while asyncio.get_running_loop().time() < deadline:
            if await wa_selectors.is_login_screen(self.page):
                if not notified:
                    self.log("Scan the WhatsApp Web QR code in the browser window. Sending will continue after login.", "warning")
                    notified = True
            else:
                if await wa_selectors.wait_for_app_ready(self.page):
                    self.log("WhatsApp Web is ready.", "success")
                    return
            await asyncio.sleep(1)
        raise LoginRequiredError("WhatsApp Web login was not completed within five minutes.")

    async def _ensure_ready(self) -> Page:
        if not self.context or not self.page:
            await self.open()
        assert self.page
        if await wa_selectors.is_login_screen(self.page):
            self.log("WhatsApp Web needs a QR scan. Scan it in the Chromium window.", "warning")
            await self._wait_for_login()
        return self.page

    async def send(
        self,
        phone: str,
        message: str,
        pdf_path: Path | None,
        caption_mode: bool,
        upload_timeout: int,
    ) -> None:
        async with self._lock:
            page = await self._ensure_ready()
            number = "".join(character for character in phone if character.isdigit())
            url = f"https://web.whatsapp.com/send?phone={quote(number)}"
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                await page.locator(wa_selectors.COMPOSER_SELECTORS[0]).wait_for(
                    state="visible", timeout=15000
                )
            except Exception:
                if await wa_selectors.invalid_number_dialog(page):
                    raise UnregisteredNumberError("Not on WhatsApp: number rejected by WhatsApp Web.")
                await wa_selectors.composer(page)
            if await wa_selectors.invalid_number_dialog(page):
                raise UnregisteredNumberError("Not on WhatsApp: number rejected by WhatsApp Web.")

            if pdf_path:
                if message and not caption_mode:
                    await self._send_text(page, message)
                await self._send_pdf(page, pdf_path, message if caption_mode else "", upload_timeout)
            elif message:
                await self._send_text(page, message)

    async def _send_text(self, page: Page, message: str) -> None:
        before = await wa_selectors.outgoing_message_count(page)
        box = await wa_selectors.composer(page)
        await box.fill(message)
        await box.press("Enter")
        await self._confirm_submission(page, before, 30)

    async def _send_pdf(self, page: Page, pdf_path: Path, caption: str, timeout: int) -> None:
        before = await wa_selectors.outgoing_message_count(page)
        attachment = await wa_selectors.attachment_button(page)
        await attachment.click()
        try:
            document_option = await wa_selectors.document_menu_item(page)
            await document_option.click(timeout=5000)
        except Exception:
            pass
        upload = await wa_selectors.pdf_file_input(page)
        await upload.set_input_files(str(pdf_path), timeout=timeout * 1000)
        if caption:
            try:
                caption_box = await wa_selectors.caption_composer(page)
                await caption_box.wait_for(state="visible", timeout=timeout * 1000)
                await caption_box.fill(caption)
            except Exception as exc:
                raise RuntimeError(f"Could not enter the PDF caption: {exc}") from exc
        button = await wa_selectors.send_button(page, timeout=timeout)
        await button.click(timeout=timeout * 1000)
        await self._confirm_submission(page, before, timeout, button)

    async def _confirm_submission(
        self, page: Page, previous_count: int | None, timeout: int, submitted_button=None
    ) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if await wa_selectors.invalid_number_dialog(page):
                raise UnregisteredNumberError("Not on WhatsApp: number rejected by WhatsApp Web.")
            if previous_count is not None:
                current_count = await wa_selectors.outgoing_message_count(page)
                if current_count > previous_count:
                    return
                if submitted_button is not None:
                    try:
                        if not await submitted_button.is_visible():
                            return
                    except Exception:
                        pass
            try:
                if previous_count is None:
                    box = await wa_selectors.composer(page)
                    if not (await box.input_value()).strip():
                        return
            except Exception:
                pass
            await asyncio.sleep(0.5)
        raise TimeoutError("WhatsApp did not confirm submission before the configured timeout.")

    async def screenshot(self, label: str) -> Path | None:
        if not self.page:
            return None
        path = SCREENSHOT_DIR / f"{label}_{asyncio.get_running_loop().time():.0f}.png"
        try:
            await self.page.screenshot(path=str(path), full_page=True)
            return path
        except Exception:
            return None

    async def close(self) -> None:
        if self.context:
            await self.context.close()
            self.context = None
            self.page = None
        if self.playwright:
            await self.playwright.stop()
            self.playwright = None
