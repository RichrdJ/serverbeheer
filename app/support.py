"""Einde van de reguliere (gratis) beveiligingsupdates per besturingssysteem.

De datums zijn indicatief en bedoeld als signaal; controleer bij twijfel de leverancier.
"""
from __future__ import annotations

import re

UBUNTU = {
    "14.04": "2019-04-30", "16.04": "2021-04-30", "18.04": "2023-05-31",
    "20.04": "2025-05-31", "22.04": "2027-06-01", "24.04": "2029-05-31",
}
DEBIAN = {"9": "2020-07-18", "10": "2022-09-10", "11": "2024-08-14", "12": "2026-06-10", "13": "2028-08-09"}
WINDOWS_SERVER = {
    "2008": "2020-01-14", "2012": "2023-10-10", "2016": "2027-01-12",
    "2019": "2029-01-09", "2022": "2031-10-14", "2025": "2034-10-10",
}


def info(os_type: str, os_name: str, distro: str = "", version: str = "", pro: bool = False) -> dict | None:
    """Geeft {'eol': 'JJJJ-MM-DD', 'pro': bool} of None als de versie onbekend is."""
    eol = None
    if os_type == "windows":
        m = re.search(r"Server (\d{4})", os_name or "")
        if m:
            eol = WINDOWS_SERVER.get(m.group(1))
        elif "Windows 10" in (os_name or ""):
            eol = "2025-10-14"
    elif distro == "ubuntu":
        eol = UBUNTU.get(version)
    elif distro == "debian":
        eol = DEBIAN.get(version.split(".")[0])
    return {"eol": eol, "pro": bool(pro)} if eol else None
