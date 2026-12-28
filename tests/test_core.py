import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pandas as pd

from data_handler import ContactDataError, normalize_contacts, render_template, resolve_individual_pdf, sanitize_phone
from state_manager import StateManager
from whatsapp_engine import WhatsAppEngine, wa_selectors


class FakeLocator:
    def __init__(self, visible=False):
        self.clicked = False
        self.files = []
        self.visible = visible

    @property
    def last(self):
        return self

    async def click(self, **kwargs):
        self.clicked = True

    async def set_input_files(self, path, **kwargs):
        self.files.append(path)

    async def is_visible(self, **kwargs):
        return self.visible

    async def wait_for(self, **kwargs):
        if not self.visible:
            raise TimeoutError("not visible")


class FakeSendLocatorPage:
    def __init__(self, role_locator=None, css_locator=None):
        self.role_locator = role_locator or FakeLocator()
        self.css_locator = css_locator or FakeLocator()

    def get_by_role(self, role, name, exact=False):
        if isinstance(name, re.Pattern):
            return self.role_locator
        return FakeLocator()

    def locator(self, selector):
        return self.css_locator


class ContactDataTests(unittest.TestCase):
    def test_phone_normalization_and_invalid_phone(self):
        self.assertEqual(sanitize_phone("(987) 654-3210", "91"), ("+919876543210", None))
        normalized, error = sanitize_phone("123", "91")
        self.assertTrue(normalized.startswith("+"))
        self.assertIsNotNone(error)
        self.assertIsNotNone(sanitize_phone("98765abc10", "91")[1])
        self.assertIsNotNone(sanitize_phone("9876543210", "")[1])

    def test_dynamic_columns_and_unknown_template_field(self):
        frame = pd.DataFrame([{"Phone": "9876543210", "Student": "નમસ્તે", "Batch": "A"}])
        contact = normalize_contacts(frame, "Phone", "Student", "91")[0]
        self.assertEqual(render_template("Hi {Name}, {Batch}", contact), "Hi નમસ્તે, A")
        with self.assertRaises(ContactDataError):
            render_template("Hi {Guardian}", contact)

    def test_pdf_path_cannot_escape_selected_folder(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "pdfs"
            root.mkdir()
            self.assertEqual(resolve_individual_pdf("student.pdf", root), (root / "student.pdf").resolve())
            with self.assertRaises(ContactDataError):
                resolve_individual_pdf("../outside.pdf", root)


class RecoveryTests(unittest.TestCase):
    def test_interrupted_sending_row_is_failed_not_pending(self):
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "state.sqlite3"
            manager = StateManager(database)
            manager.create_campaign("one", {}, "Hello {Name}", [{"Name": "A", "Phone": "+911234567890"}])
            with sqlite3.connect(database) as db:
                db.execute("UPDATE contacts SET status='Sending' WHERE campaign_id='one'")
                db.execute("UPDATE campaigns SET status='Running' WHERE id='one'")
            recovered = StateManager(database)
            row = recovered.contacts("one")[0]
            self.assertEqual(row["status"], "Failed")
            self.assertIn("verify delivery manually", row["error"])
            self.assertIsNone(recovered.next_pending("one"))
            self.assertEqual(recovered.get_campaign("one")["status"], "Interrupted")


class PdfAttachmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_button_finds_dynamic_accessible_name(self):
        expected = FakeLocator(visible=True)
        candidate = await wa_selectors.send_button(FakeSendLocatorPage(role_locator=expected))
        self.assertIs(candidate, expected)

    async def test_send_button_falls_back_to_icon_control(self):
        expected = FakeLocator(visible=True)
        candidate = await wa_selectors.send_button(FakeSendLocatorPage(css_locator=expected))
        self.assertIs(candidate, expected)

    async def test_pdf_attachment_awaits_async_locator_helpers(self):
        attachment = FakeLocator()
        document = FakeLocator()
        upload = FakeLocator()
        send = FakeLocator()
        engine = WhatsAppEngine(lambda *_: None)
        with (
            patch.object(wa_selectors, "outgoing_message_count", new=AsyncMock(return_value=0)),
            patch.object(wa_selectors, "attachment_button", new=AsyncMock(return_value=attachment)),
            patch.object(wa_selectors, "document_menu_item", new=AsyncMock(return_value=document)),
            patch.object(wa_selectors, "pdf_file_input", new=AsyncMock(return_value=upload)),
            patch.object(wa_selectors, "send_button", new=AsyncMock(return_value=send)),
            patch.object(engine, "_confirm_submission", new=AsyncMock()),
        ):
            await engine._send_pdf(None, Path("worksheet.pdf"), "", 30)

        self.assertTrue(attachment.clicked)
        self.assertTrue(document.clicked)
        self.assertEqual(upload.files, ["worksheet.pdf"])
        self.assertTrue(send.clicked)


if __name__ == "__main__":
    unittest.main()
