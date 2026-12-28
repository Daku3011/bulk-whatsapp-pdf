import re
from pathlib import Path
from typing import Any

import pandas as pd


class ContactDataError(ValueError):
    pass


def read_contacts(path: Path) -> pd.DataFrame:
    suffix = path.suffix.casefold()
    if suffix == ".csv":
        return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")
    if suffix == ".xlsx":
        return pd.read_excel(path, dtype=str, keep_default_na=False, engine="openpyxl")
    raise ContactDataError("Upload a .csv or .xlsx contact file.")


def sanitize_phone(value: Any, default_country_code: str = "91") -> tuple[str, str | None]:
    raw = str(value or "").strip()
    if not raw:
        return "", "Phone is empty."
    if re.search(r"[^0-9+\s()-]", raw) or ("+" in raw and not raw.startswith("+")):
        return "", "Phone contains unsupported characters or a misplaced plus sign."
    country = re.sub(r"[^0-9]", "", str(default_country_code or ""))
    if not 1 <= len(country) <= 4 or country.startswith("0"):
        return "", "Default country code must contain 1–4 digits and cannot start with zero."
    had_plus = raw.startswith("+")
    digits = re.sub(r"[^0-9]", "", raw)
    if not digits:
        return "", "Phone contains no digits."
    if not had_plus and len(digits) == 10:
        digits = country + digits
    elif not had_plus and digits.startswith("0") and len(digits) == 11:
        digits = country + digits[1:]
    if not 8 <= len(digits) <= 15:
        return ("+" + digits if digits else ""), "Phone must contain 8–15 digits after normalization."
    return "+" + digits, None


def normalize_contacts(
    frame: pd.DataFrame,
    phone_column: str,
    name_column: str,
    default_country_code: str = "91",
) -> list[dict[str, Any]]:
    if phone_column not in frame.columns or name_column not in frame.columns:
        raise ContactDataError("Select valid Phone and Name columns.")
    records: list[dict[str, Any]] = []
    for row_number, row in frame.fillna("").iterrows():
        payload = {str(key): str(value).strip() for key, value in row.to_dict().items()}
        phone, error = sanitize_phone(payload.get(phone_column), default_country_code)
        name = payload.get(name_column, "").strip()
        errors = [error] if error else []
        if not name:
            errors.append("Name is empty.")
        payload["Phone"] = phone
        payload["Name"] = name
        payload["_source_row"] = int(row_number) + 2
        payload["_valid"] = not errors
        payload["_validation_error"] = "; ".join(errors)
        payload["_selected"] = not errors
        records.append(payload)
    return records


def render_template(template: str, contact: dict[str, Any]) -> str:
    missing: list[str] = []

    def replace(match: re.Match[str]) -> str:
        key = match.group(1).strip()
        if key not in contact:
            missing.append(key)
            return match.group(0)
        return str(contact[key])

    rendered = re.sub(r"\{([^{}]+)\}", replace, template)
    if missing:
        raise ContactDataError("Template fields not found in imported columns: " + ", ".join(sorted(set(missing))))
    return rendered


def resolve_individual_pdf(value: str, folder: Path) -> Path | None:
    filename = str(value or "").strip()
    if not filename:
        return None
    root = folder.expanduser().resolve()
    candidate = (root / filename).resolve()
    if candidate != root and root not in candidate.parents:
        raise ContactDataError(f"PDF path escapes the selected folder: {filename}")
    return candidate


def report_dataframe(rows: list[dict[str, Any]]) -> pd.DataFrame:
    columns = ["Name", "Phone", "Status", "Timestamp", "Error", "Message"]
    return pd.DataFrame([{column: row.get(column, "") for column in columns} for row in rows], columns=columns)
