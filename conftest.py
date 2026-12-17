"""Pytest configuration: isolate per-service DBs & JWT secret at import time before collection."""
from __future__ import annotations

import os
import secrets
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("JWT_SECRET", secrets.token_hex(32))
os.environ.setdefault("PATIENT_REF_HMAC_KEY", secrets.token_hex(32))
ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP_DB_DIR = Path(tempfile.mkdtemp(prefix="sh_pytest_dbs_"))
for _env_key, _fname in [
    ("IDENTITY_DB_URL", "identity.db"),
    ("PATIENT_DB_URL", "patient.db"),
    ("DOCTOR_DB_URL", "doctor.db"),
    ("APPOINTMENT_DB_URL", "appointment.db"),
    ("EMR_DB_URL", "emr.db"),
    ("LAB_DB_URL", "lab.db"),
    ("PHARMACY_DB_URL", "pharmacy.db"),
    ("BILLING_DB_URL", "billing.db"),
    ("BED_DB_URL", "bed.db"),
    ("NOTIFICATION_DB_URL", "notification.db"),
]:
    os.environ[_env_key] = f"sqlite:///{_TMP_DB_DIR / _fname}"
