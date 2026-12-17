"""Deterministic synthetic data generator (fixed seed) for CityCare Multi-Specialty Hospital."""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEPARTMENTS = [
    {"id": "dept-derm", "name": "Dermatology", "block": "Outpatient Block A"},
    {"id": "dept-card", "name": "Cardiology", "block": "Outpatient Block B"},
    {"id": "dept-gen", "name": "General Medicine", "block": "Outpatient Block A"},
    {"id": "dept-peds", "name": "Pediatrics", "block": "Outpatient Block C"},
    {"id": "dept-emg", "name": "Emergency", "block": "24x7 Trauma Wing"},
]

DOCTORS = [
    {"id": "D-17", "name": "Dr. Asha Nair", "department": "Dermatology", "specialty": "Clinical Dermatology"},
    {"id": "D-18", "name": "Dr. Vikram Rao", "department": "Cardiology", "specialty": "Interventional Cardiology"},
    {"id": "D-19", "name": "Dr. Meera Iyer", "department": "General Medicine", "specialty": "Internal Medicine"},
    {"id": "D-20", "name": "Dr. Rohan Kapoor", "department": "Pediatrics", "specialty": "General Pediatrics"},
]

DRUGS = [
    {"drug_id": "DRG-001", "name": "Amoxicillin 500mg", "category": "antibiotic", "stock": 120, "reorder_level": 30, "unit_price": 12.0, "contraindicated_allergy": "penicillin", "max_daily_mg": 3000},
    {"drug_id": "DRG-002", "name": "Paracetamol 500mg", "category": "analgesic", "stock": 250, "reorder_level": 50, "unit_price": 4.0, "contraindicated_allergy": "paracetamol", "max_daily_mg": 4000},
    {"drug_id": "DRG-003", "name": "Warfarin 5mg", "category": "anticoagulant", "stock": 40, "reorder_level": 15, "unit_price": 18.0, "contraindicated_allergy": "warfarin", "max_daily_mg": 10},
    {"drug_id": "DRG-004", "name": "Ibuprofen 400mg", "category": "nsaid", "stock": 18, "reorder_level": 20, "unit_price": 6.0, "contraindicated_allergy": "nsaid", "max_daily_mg": 2400},
]

LAB_TESTS = [
    {"code": "HB", "name": "Hemoglobin", "test_group": "hematology", "unit": "g/dL", "low": 12.0, "high": 17.5, "critical_low": 7.0, "critical_high": 20.0, "price": 25.0},
    {"code": "K", "name": "Serum Potassium", "test_group": "biochemistry", "unit": "mEq/L", "low": 3.5, "high": 5.1, "critical_low": 2.5, "critical_high": 6.2, "price": 30.0},
    {"code": "GLU", "name": "Fasting Glucose", "test_group": "biochemistry", "unit": "mg/dL", "low": 70.0, "high": 100.0, "critical_low": 45.0, "critical_high": 450.0, "price": 20.0},
]

KB_DOCUMENTS = [
    {
        "id": "kb-faq-visiting",
        "title": "CityCare Visiting Hours & Outpatient Policy",
        "category": "faq",
        "content": "Outpatient clinics operate Monday to Saturday 08:00 to 20:00. Inpatient visiting hours are 16:00 to 19:00 daily. Emergency department is open 24x7.",
    },
    {
        "id": "kb-triage-protocol",
        "title": "CityCare Triage Protocol (Synthetic Training Reference)",
        "category": "triage",
        "content": "Red flags requiring immediate emergency escalation: severe chest pain, difficulty breathing, acute stroke signs (face droop, arm weakness, slurred speech), uncontrolled bleeding, loss of consciousness. Non-urgent rashes or mild fever route to Dermatology or General Medicine.",
    },
    {
        "id": "kb-drug-interactions",
        "title": "Pharmacy Interaction & Allergy Reference",
        "category": "pharmacy",
        "content": "Warfarin + Ibuprofen (NSAID) carries high bleeding risk; avoid co-administration or require pharmacist override with documented reason. Amoxicillin is contraindicated in patients with documented penicillin allergy.",
    },
    {
        "id": "kb-lab-guidance",
        "title": "Laboratory Reference & Critical Value Guidance",
        "category": "lab",
        "content": "Serum Potassium > 6.2 mEq/L or < 2.5 mEq/L is a critical value requiring immediate physician notification within 1 minute. Hemoglobin < 7.0 g/dL is critical.",
    },
    {
        "id": "kb-billing-tariff",
        "title": "Billing & Insurance Claim Pre-Check Rules",
        "category": "billing",
        "content": "Insurance claims require: signed patient consent, itemized consultation/lab/pharmacy/bed charges, discharge summary (for IPD), and valid policy number. Missing discharge summary or consent blocks submission.",
    },
]


def generate_synthetic_dataset(seed: int = 42) -> dict:
    rng = random.Random(seed)
    base_date = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
    patients = [
        {
            "patient_id": "PAT-1001",
            "name": "Aarav Sharma",
            "dob": "1990-05-14",
            "phone": "+91-9000000001",
            "consent": True,
            "allergies": ["penicillin"],
        },
        {
            "patient_id": "PAT-1002",
            "name": "Priya Menon",
            "dob": "1985-11-22",
            "phone": "+91-9000000002",
            "consent": True,
            "allergies": [],
        },
    ]
    slots = []
    for doc in DOCTORS:
        for offset in range(4):
            t = base_date + timedelta(minutes=30 * offset)
            slots.append(
                {
                    "slot_id": f"SLOT-{doc['id']}-{offset+1}",
                    "doctor_id": doc["id"],
                    "department": doc["department"],
                    "slot_time": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "status": "free",
                }
            )
    rng.shuffle(slots)
    return {
        "departments": DEPARTMENTS,
        "doctors": DOCTORS,
        "patients": patients,
        "slots": slots,
        "drugs": DRUGS,
        "lab_tests": LAB_TESTS,
        "kb_documents": KB_DOCUMENTS,
    }


if __name__ == "__main__":
    out_path = Path(__file__).parent / "synthetic_seed.json"
    data = generate_synthetic_dataset()
    out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    print(f"Generated synthetic dataset -> {out_path}")
